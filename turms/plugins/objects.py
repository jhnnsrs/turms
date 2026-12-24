import ast
from typing import ClassVar

from graphql import (
    GraphQLField,
    GraphQLInterfaceType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLType,
    GraphQLUnionType,
)
from graphql.type.definition import (
    GraphQLEnumType,
)
from graphql.utilities.build_client_schema import GraphQLSchema
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig, GraphQLTypes
from turms.errors import GenerationError
from turms.plugins.base import Plugin, PluginConfig, rename_deprecated_keys
from turms.registry import ClassRegistry
from turms.split import BY_USE
from turms.utils import (
    annotate_field_metadata,
    compose_field_documentation,
    generate_pydantic_config,
    get_additional_bases_for_type,
    import_bases,
    interface_is_extended_by_other_interfaces,
)


class ObjectsPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(env_prefix="TURMS_PLUGINS_OBJECTS_")
    type: str = "turms.plugins.objects.ObjectsPlugin"
    object_bases: list[str] = ["pydantic.BaseModel"]
    skip_underscore: bool = False
    skip_double_underscore: bool = True

    @model_validator(mode="before")
    @classmethod
    def _rename_deprecated(cls, values: object) -> object:
        return rename_deprecated_keys(values, {"types_bases": "object_bases"})


def generate_object_field_annotation(
    graphql_type: GraphQLType,
    parent: str,
    config: GeneratorConfig,
    registry: ClassRegistry,
    is_optional: bool = True,
) -> ast.expr:
    if isinstance(graphql_type, GraphQLNonNull):
        return generate_object_field_annotation(
            graphql_type.of_type, parent, config, registry, is_optional=False
        )

    annotation: ast.expr
    if isinstance(graphql_type, GraphQLScalarType):
        annotation = registry.reference_scalar(graphql_type.name)
    elif isinstance(graphql_type, GraphQLInterfaceType):
        annotation = registry.reference_interface(graphql_type.name, parent)
    elif isinstance(graphql_type, GraphQLObjectType):
        annotation = registry.reference_object(graphql_type.name, parent)
    elif isinstance(graphql_type, GraphQLEnumType):
        annotation = registry.reference_enum(
            graphql_type.name, parent, allow_forward=not config.force_plugin_order
        )
    elif isinstance(graphql_type, GraphQLUnionType):
        registry.register_import("typing.Union")
        annotation = nodes.subscript(
            "Union",
            *(
                generate_object_field_annotation(
                    member, parent, config, registry, is_optional=False
                )
                for member in graphql_type.types
            ),
        )
    elif isinstance(graphql_type, GraphQLList):
        item = generate_object_field_annotation(
            graphql_type.of_type, parent, config, registry
        )
        freeze = config.freeze
        if (
            freeze.enabled
            and GraphQLTypes.OBJECT in freeze.types
            and freeze.convert_list_to_tuple
        ):
            registry.register_import("typing.Tuple")
            annotation = nodes.subscript("Tuple", item, ast.Constant(value=...))
        else:
            registry.register_import("typing.List")
            annotation = nodes.subscript("List", item)
    else:
        raise NotImplementedError(f"Unknown output type {repr(graphql_type)}")

    return nodes.optional(annotation, registry) if is_optional else annotation


def _field(
    key: str,
    field: GraphQLField,
    parent: str,
    config: GeneratorConfig,
    registry: ClassRegistry,
) -> list[ast.stmt]:
    """A field of an object, with its documentation after it."""
    name = registry.generate_node_name(key)
    keywords: list[ast.keyword] = []
    if not isinstance(field.type, GraphQLNonNull):
        keywords.append(nodes.keyword("default", None))
    if name != key:
        keywords.append(nodes.keyword("alias", key))
    if keywords:
        registry.register_import("pydantic.Field")

    annotation = annotate_field_metadata(
        generate_object_field_annotation(field.type, parent, config, registry),
        registry,
        deprecation_reason=field.deprecation_reason,
    )
    value = nodes.call("Field", keywords=keywords) if keywords else None
    documentation = compose_field_documentation(
        description=field.description,
        deprecation_reason=field.deprecation_reason,
        include_metadata=config.document_field_metadata,
    )
    return [
        nodes.field(name, annotation, value),
        *([nodes.docstring(documentation)] if documentation else []),
    ]


def generate_types(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: ObjectsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    implementations: dict[str, list[str]] = {}
    """By interface, the classes that implement it."""
    interfaces: dict[str, str] = {}
    """By interface, its own class."""

    types = [
        type
        for type in client_schema.type_map.values()
        if isinstance(type, (GraphQLObjectType, GraphQLInterfaceType))
        and not (plugin_config.skip_underscore and type.name.startswith("_"))
        and not (plugin_config.skip_double_underscore and type.name.startswith("__"))
    ]
    # Interfaces first: their implementations inherit from them
    types.sort(key=lambda type: isinstance(type, GraphQLObjectType))

    for type in types:
        bases = get_additional_bases_for_type(type.name, config, registry)
        if isinstance(type, GraphQLInterfaceType):
            name = interfaces[type.name] = registry.generate_interface(type.name)
        else:
            name = registry.generate_objecttype(type.name)

        for interface in type.interfaces:
            implementations.setdefault(interface.name, []).append(name)
            others = set(type.interfaces) - {interface}
            if not interface_is_extended_by_other_interfaces(interface, others):
                bases.append(nodes.ref(registry.inherit_interface(interface.name)))

        body: list[ast.stmt] = []
        if type.description:
            body.append(nodes.docstring(type.description))
        for key, field in type.fields.items():
            body += _field(key, field, name, config, registry)
        body += generate_pydantic_config(
            GraphQLTypes.OBJECT, config, registry, type.name
        )
        tree.append(
            nodes.class_def(
                name,
                [*bases, *import_bases(plugin_config.object_bases, registry)],
                registry.class_fields_for(type.name, body),
            )
        )

    for interface, classes in implementations.items():
        members = nodes.union(classes, registry, collapse=False)
        tree.append(nodes.assign(interface, members))

    unimplemented = {
        interface: name
        for interface, name in interfaces.items()
        if interface not in implementations
    }
    if unimplemented and config.always_resolve_interfaces:
        raise GenerationError(
            f"Interfaces {unimplemented.keys()} have no types implementing it. And we have set always_resolve_interfaces to true. Make sure your schema is correct"
        )
    for interface, name in unimplemented.items():
        registry.warn(f"Interface {interface} has no types implementing it")
        tree.append(nodes.assign(interface, nodes.ref(name)))

    return tree


class ObjectsPlugin(Plugin):
    """Generate Pydantic models for GraphQL objects

    This plugin generates Pydantic models for GraphQL ObjectTypes and Interfaces in your graphql schema.

    Attention: This plugin is not made for client side usage. Most likely you are looking for the
    operations, fragments and funcs plugin (that generates client side validation and query function
    for your documents (your operations, fragments and queries).


    """

    module: ClassVar[str | None] = BY_USE
    config: ObjectsPluginConfig = Field(default_factory=ObjectsPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:

        return generate_types(client_schema, config, self.config, registry)
