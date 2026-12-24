import ast
import logging
from typing import ClassVar

from graphql import GraphQLSchema, NonNullTypeNode
from graphql.language.ast import (
    FieldNode,
    OperationDefinitionNode,
    OperationType,
    VariableDefinitionNode,
)
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig, GraphQLTypes
from turms.documents import generate_document
from turms.plugins.base import Plugin, PluginConfig
from turms.recurse import Scope, type_field_node
from turms.registry import ClassRegistry
from turms.schema_lookup import get_field_def, get_operation_root_type
from turms.split import BY_USE
from turms.utils import (
    annotate_field_metadata,
    generate_alias_keywords,
    generate_pydantic_config,
    generate_typename_field,
    import_bases,
    inspect_operation_for_documentation,
    non_typename_fields,
    parse_documents,
    parse_value_node,
    recurse_type_annotation,
)

logger = logging.getLogger(__name__)


class OperationsPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(env_prefix="TURMS_PLUGINS_OPERATIONS_")
    type: str = "turms.plugins.operations.OperationsPlugin"
    query_bases: list[str] = []
    arguments_bases: list[str] = []
    mutation_bases: list[str] = []
    subscription_bases: list[str] = []
    operations_glob: str | None = None
    create_arguments: bool = True
    extract_documentation: bool = True
    arguments_populate_by_name: bool = False

    @model_validator(mode="before")
    @classmethod
    def _rename_v1_spelling(cls, values: object) -> object:
        """Accept ``arguments_allow_population_by_field_name``, the pydantic v1
        spelling, as a deprecated alias.

        Done here rather than with ``validation_alias`` because a validation alias
        on a ``BaseSettings`` field replaces the ``TURMS_PLUGINS_OPERATIONS_``
        env-var lookup instead of adding to it.
        """
        if (
            isinstance(values, dict)
            and "arguments_allow_population_by_field_name" in values
        ):
            values.setdefault(
                "arguments_populate_by_name",
                values.pop("arguments_allow_population_by_field_name"),
            )
        return values


def _class_of(
    o: OperationDefinitionNode,
    name: str,
    plugin_config: OperationsPluginConfig,
    registry: ClassRegistry,
) -> tuple[str, list[str]]:
    """The class name of an operation, and the bases configured for its kind."""
    if o.operation == OperationType.MUTATION:
        return registry.generate_mutation(name), plugin_config.mutation_bases
    if o.operation == OperationType.SUBSCRIPTION:
        return registry.generate_subscription(name), plugin_config.subscription_bases
    return registry.generate_query(name), plugin_config.query_bases


def _argument(
    variable: VariableDefinitionNode, config: GeneratorConfig, registry: ClassRegistry
) -> ast.AnnAssign:
    """The field of ``Arguments`` for a variable."""
    name = variable.variable.name.value
    field_name = registry.generate_parameter_name(name)
    required = isinstance(variable.type, NonNullTypeNode)
    omittable = not required or variable.default_value is not None

    annotation = recurse_type_annotation(variable.type, registry)
    if omittable and required:
        # The server fills in the default of what is left out
        annotation = nodes.optional(annotation, registry)
    default = (
        parse_value_node(variable.default_value)
        if variable.default_value is not None
        else None
    )
    annotation = annotate_field_metadata(
        annotation,
        registry,
        default_value_ast=(
            ast.Constant(value=str(default)) if default is not None else None
        ),
    )

    keywords: list[ast.keyword] = []
    if name != field_name:
        # A caller builds Arguments, so its aliases follow those of an input
        registry.register_import("pydantic.Field")
        keywords += generate_alias_keywords(field_name, name, config, registry)
    if omittable:
        keywords.append(nodes.keyword("default", None))
    return nodes.field(
        field_name,
        annotation,
        nodes.call("Field", keywords=keywords) if keywords else None,
    )


def _arguments_class(
    o: OperationDefinitionNode,
    config: GeneratorConfig,
    plugin_config: OperationsPluginConfig,
    registry: ClassRegistry,
) -> ast.ClassDef:
    body: list[ast.stmt] = [
        _argument(variable, config, registry)
        for variable in o.variable_definitions or ()
    ]
    if plugin_config.arguments_populate_by_name:
        registry.register_import("pydantic.ConfigDict")
        by_name = nodes.keyword("populate_by_name", True)
        body.append(
            nodes.assign("model_config", nodes.call("ConfigDict", keywords=[by_name]))
        )
    bases = plugin_config.arguments_bases or config.object_bases
    return nodes.class_def("Arguments", import_bases(bases, registry), body)


def generate_operation(
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.stmt]:
    """Generate the class of an operation, after the classes its fields need."""
    if o.name is None:
        raise ValueError(
            "Operation name is required. Please provide a name for the operation."
        )
    class_name, bases = _class_of(o, o.name.value, plugin_config, registry)
    root = get_operation_root_type(client_schema, o)
    scope = Scope(client_schema, config, registry, [])

    documentation = (
        inspect_operation_for_documentation(o)
        if plugin_config.extract_documentation
        else None
    )
    body: list[ast.stmt] = [
        nodes.docstring(documentation or "No documentation found for this operation.")
    ]
    if any(
        isinstance(selection, FieldNode) and selection.name.value == "__typename"
        for selection in o.selection_set.selections
    ):
        body.append(generate_typename_field(root.name, registry, config))

    fields: list[ast.AnnAssign] = []
    for selection in non_typename_fields(o):
        if not isinstance(selection, FieldNode):
            raise ValueError(f"Unsupported selection set node type: {type(selection)}")
        definition = get_field_def(client_schema, root, selection)
        assert definition, "Couldn't find field definition"
        generated = type_field_node(selection, class_name, definition, scope)
        fields += [node for node in generated if isinstance(node, ast.AnnAssign)]
        body += generated

    if len(fields) == 1:
        registry.register_operation_single(o.name.value, fields[0].annotation)

    if plugin_config.create_arguments:
        body.append(_arguments_class(o, config, plugin_config, registry))

    meta: list[ast.stmt] = [nodes.assign("document", generate_document(o, registry))]
    if config.domain:
        meta.append(nodes.assign("domain", ast.Constant(value=str(config.domain))))
    body.append(nodes.class_def("Meta", [], meta))
    body += generate_pydantic_config(GraphQLTypes(o.operation.value), config, registry)

    return [
        *scope.tree,
        nodes.class_def(
            class_name, import_bases(bases or config.object_bases, registry), body
        ),
    ]


class OperationsPlugin(Plugin):
    """Generate operations as classes

    This plugin created classes for operations. It will scan your documents and create classes for each operation.
    The class will have a `document` attribute that contains the query document, as well as contained "Arguments" class
    with the variables for the operation.

    This allows for the serialization of values in both directions.

    If you want to generate python functions instead, use the `funcs` plugin in ADDITION to this plugin.

    """

    module: ClassVar[str | None] = BY_USE
    config: OperationsPluginConfig = Field(default_factory=OperationsPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:
        plugin_tree = []

        glob = self.config.operations_glob or config.documents

        if not glob and not config.gql_sources:
            raise ValueError(
                "No documents found. Please provide a glob pattern for the documents."
            )

        documents = parse_documents(client_schema, glob, config)

        definitions = documents.definitions
        operations = [
            node for node in definitions if isinstance(node, OperationDefinitionNode)
        ]

        for operation in operations:
            plugin_tree += generate_operation(
                operation, client_schema, config, self.config, registry
            )

        return plugin_tree
