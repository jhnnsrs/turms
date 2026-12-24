import ast
import logging
from collections import defaultdict, deque
from collections.abc import Sequence
from typing import ClassVar, Literal

from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLInterfaceType,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLUnionType,
    InlineFragmentNode,
    SelectionSetNode,
)
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms.config import GeneratorConfig, GraphQLTypes
from turms.documents import generate_document, register_fragment
from turms.errors import GenerationError
from turms.plugins.base import Plugin, PluginConfig, rename_deprecated_keys
from turms.recurse import catch_bases_of_spreads, type_field_node
from turms.registry import ClassRegistry
from turms.schema_lookup import get_field_def
from turms.split import BY_USE
from turms.utils import (
    field_is_conditional,
    generate_generic_typename_field,
    generate_pydantic_config,
    generate_typename_field,
    get_additional_bases_for_type,
    get_interface_bases,
    merge_bases_sequences,
    merge_body_sequences,
    non_typename_fields,
    parse_documents,
)

logger = logging.getLogger(__name__)


def find_fragment_dependencies_recursive(
    selection_set: SelectionSetNode,
    fragment_definitions: dict[str, FragmentDefinitionNode],
    visited: set[str],
) -> set[str]:
    """Recursively find all fragment dependencies within a selection set."""
    dependencies: set[str] = set()
    if selection_set is None:
        return dependencies

    for selection in selection_set.selections:
        # If we encounter a fragment spread, add it to dependencies
        if isinstance(selection, FragmentSpreadNode):
            spread_name = selection.name.value
            dependencies.add(spread_name)
            # Recursively add dependencies of the spread fragment
            if spread_name in fragment_definitions and spread_name not in visited:
                visited.add(spread_name)  # Prevent cycles in recursion
                fragment = fragment_definitions[spread_name]
                dependencies.update(
                    find_fragment_dependencies_recursive(
                        fragment.selection_set, fragment_definitions, visited
                    )
                )
        # If it's a field with a nested selection set, dive deeper
        elif isinstance(selection, FieldNode) and selection.selection_set:
            dependencies.update(
                find_fragment_dependencies_recursive(
                    selection.selection_set, fragment_definitions, visited
                )
            )

    return dependencies


def build_recursive_dependency_graph(
    document: DocumentNode,
) -> defaultdict[str, set[str]]:
    """Build a dependency graph for fragments, accounting for deep nested fragment spreads."""
    fragment_definitions = {
        definition.name.value: definition
        for definition in document.definitions
        if isinstance(definition, FragmentDefinitionNode)
    }
    dependencies: defaultdict[str, set[str]] = defaultdict(set)

    # Populate the dependency graph with deeply nested fragment dependencies
    for fragment_name, fragment in fragment_definitions.items():
        visited: set[str] = (
            set()
        )  # Track visited fragments to avoid cyclic dependencies
        dependencies[fragment_name] = find_fragment_dependencies_recursive(
            fragment.selection_set, fragment_definitions, visited
        )

    return dependencies


def topological_sort(dependency_graph: defaultdict[str, set[str]]) -> list[str]:
    """Perform a topological sort on fragments based on recursive dependencies."""
    sorted_fragments: list[str] = []
    no_dependency_fragments = deque(
        [frag for frag, deps in dependency_graph.items() if not deps]
    )
    resolved = set(no_dependency_fragments)

    while no_dependency_fragments:
        fragment = no_dependency_fragments.popleft()
        sorted_fragments.append(fragment)

        # Remove this fragment from other fragments' dependencies
        for frag, deps in dependency_graph.items():
            if fragment in deps:
                deps.remove(fragment)
                if not deps and frag not in resolved:
                    no_dependency_fragments.append(frag)
                    resolved.add(frag)

    # Add any remaining fragments that may have been missed if they were independent
    sorted_fragments.extend(
        frag for frag in dependency_graph if frag not in sorted_fragments
    )

    return sorted_fragments


class FragmentsPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(env_prefix="TURMS_PLUGINS_FRAGMENTS_")
    type: str = "turms.plugins.fragments.FragmentsPlugin"
    fragment_bases: list[str] = []
    object_bases: list[str] = []
    fragments_glob: str | None = None
    extract_documentation: bool = True
    generate_meta_class: bool = True

    @model_validator(mode="before")
    @classmethod
    def _rename_deprecated(cls, values: object) -> object:
        return rename_deprecated_keys(
            values, {"add_documentation": "extract_documentation"}
        )


def get_fragment_bases(
    kind: Literal["OBJECT"] | Literal["UNION"] | Literal["INTERFACE"],
    config: GeneratorConfig,
    pluginConfig: FragmentsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.Name]:
    bases: list[ast.Name] = []
    if pluginConfig.fragment_bases:
        for base in pluginConfig.fragment_bases:
            registry.register_import(base)

        bases += [
            ast.Name(id=base.split(".")[-1], ctx=ast.Load())
            for base in pluginConfig.fragment_bases
        ]

    if kind == "OBJECT":
        if pluginConfig.object_bases:
            for base in pluginConfig.object_bases:
                registry.register_import(base)

            bases += [
                ast.Name(id=base.split(".")[-1], ctx=ast.Load())
                for base in pluginConfig.object_bases
            ]

    for base in config.object_bases:
        registry.register_import(base)

    return bases + [
        ast.Name(id=base.split(".")[-1], ctx=ast.Load()) for base in config.object_bases
    ]


def generate_fragment(
    f: FragmentDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: FragmentsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.ClassDef | ast.Assign | ast.AnnAssign | ast.Expr]:
    """Generate a fragment class from a GraphQL fragment definition."""
    tree: list[ast.ClassDef | ast.Assign | ast.Expr] = []
    fields: list[ast.AnnAssign | ast.Expr] = []
    type = client_schema.get_type(f.type_condition.name.value)
    if not type:
        raise Exception(
            f"Could not find type {f.type_condition.name.value} in schema. "
            f"Please check your schema and try again."
        )

    name = registry.generate_fragment(
        f.name.value, isinstance(type, GraphQLInterfaceType)
    )

    register_fragment(f, registry)

    registry.register_fragment_type(f.name.value, type)

    if isinstance(type, GraphQLInterfaceType):
        implementing_types = client_schema.get_implementations(type)

        mother_class_fields: list[ast.AnnAssign | ast.Expr] = []
        base_fragment_name = registry.style_fragment_class(f.name.value)
        additional_bases = get_additional_bases_for_type(type.name, config, registry)

        if type.description and plugin_config.extract_documentation:
            mother_class_fields.append(
                ast.Expr(value=ast.Constant(value=type.description))
            )
        else:
            mother_class_fields.append(
                ast.Expr(value=ast.Constant(value="No documentation"))
            )

        sub_nodes = non_typename_fields(f)

        mother_class_name = base_fragment_name + "Base"

        # This is a map of the implementing types to their base classes
        # i.e eg subtype of the interface
        implementing_class_base_classes: dict[str, list[str]] = {}

        # This is a map of inlien fragments field on their respective types
        inline_fragment_fields: dict[str, list[ast.AnnAssign | ast.Expr]] = {}

        for sub_node in sub_nodes:
            if isinstance(sub_node, FragmentSpreadNode):
                # Spread nodes are like inheritance?
                try:
                    # We are dealing with a fragment that is an interface
                    implementation_map = (
                        registry.get_interface_fragment_implementations(
                            sub_node.name.value
                        )
                    )

                    for k, v in implementation_map.items():
                        implementing_class_base_classes.setdefault(k, []).append(v)

                except KeyError:
                    x = registry.get_fragment_type(sub_node.name.value)
                    implementing_class_base_classes.setdefault(x.name, []).append(
                        registry.inherit_fragment(sub_node.name.value)
                    )

            if isinstance(sub_node, FieldNode):
                field_type = type.fields[sub_node.name.value]
                mother_class_fields += type_field_node(
                    sub_node,
                    base_fragment_name,
                    field_type,
                    client_schema,
                    config,
                    tree,
                    registry,
                )

            if isinstance(sub_node, InlineFragmentNode):
                on_type_name = sub_node.type_condition.name.value

                inline_fields = []

                for field in sub_node.selection_set.selections:
                    if isinstance(field, FragmentSpreadNode):
                        # Narrowed to this one implementation, so the spread
                        # becomes a base class of that implementation only.
                        # Dropping it emitted a model missing every field the
                        # document still asks the server for.
                        try:
                            implementation_map = (
                                registry.get_interface_fragment_implementations(
                                    field.name.value
                                )
                            )
                        except KeyError:
                            implementing_class_base_classes.setdefault(
                                on_type_name, []
                            ).append(registry.inherit_fragment(field.name.value))
                        else:
                            implementation = implementation_map.get(on_type_name)
                            if implementation is None:
                                raise GenerationError(
                                    f"Fragment '{field.name.value}' spread inside "
                                    f"'... on {on_type_name}' has no implementation "
                                    f"for {on_type_name}. Known: "
                                    f"{sorted(implementation_map)}."
                                )
                            implementing_class_base_classes.setdefault(
                                on_type_name, []
                            ).append(implementation)
                        continue

                    if isinstance(field, InlineFragmentNode):
                        raise GenerationError(
                            "Nested inline fragments are not supported "
                            f"(inside '... on {on_type_name}'). Please flatten them "
                            "or use a named fragment."
                        )

                    if isinstance(field, FieldNode):
                        if field.name.value == "__typename":
                            continue

                        sub_type = client_schema.get_type(on_type_name)

                        field_definition = get_field_def(client_schema, sub_type, field)

                        if not field_definition:
                            raise Exception(
                                f"Could not find field definition for {on_type_name}.{field.name.value}"
                            )
                        inline_fields += type_field_node(
                            field,
                            name,
                            field_definition,
                            client_schema,
                            config,
                            tree,
                            registry,
                            force_optional=field_is_conditional(sub_node),
                        )

                # .extend, not .append: merge_body_sequences expects statements,
                # and appending the list itself nested it one level too deep.
                inline_fragment_fields.setdefault(on_type_name, []).extend(
                    inline_fields
                )

        mother_class = ast.ClassDef(
            mother_class_name,
            bases=merge_bases_sequences(
                additional_bases, get_interface_bases(config, registry)
            ),  # Todo: fill with base
            decorator_list=[],
            keywords=[],
            type_params=[],
            body=registry.class_fields_for(
                type.name,
                merge_body_sequences(
                    mother_class_fields if mother_class_fields else [ast.Pass()]
                ),
            ),
        )

        catch_class_name = f"{base_fragment_name}Catch"

        catch_class = ast.ClassDef(
            catch_class_name,
            bases=[
                *catch_bases_of_spreads(sub_nodes, type, client_schema, registry),
                ast.Name(id=mother_class_name, ctx=ast.Load()),
            ],
            decorator_list=[],
            keywords=[],
            type_params=[],
            body=merge_body_sequences(
                [
                    ast.Expr(
                        value=ast.Constant(
                            value=f"Catch all class for {mother_class_name}"
                        )
                    ),
                    generate_generic_typename_field(registry, config),
                ],
                mother_class_fields,
            ),
        )

        tree.append(mother_class)
        tree.append(catch_class)

        implementaionMap: dict[str, str] = {}

        for i in implementing_types.objects:
            class_name = f"{base_fragment_name}{i.name}"

            additional_bases = get_additional_bases_for_type(i.name, config, registry)

            ast_base_nodes = [
                ast.Name(id=x, ctx=ast.Load())
                for x in implementing_class_base_classes.get(i.name, [])
            ]
            implementaionMap[i.name] = class_name

            inline_fields = inline_fragment_fields.get(i.name, [])

            implementing_class = ast.ClassDef(
                class_name,
                bases=merge_bases_sequences(
                    ast_base_nodes,
                    [ast.Name(id=mother_class_name, ctx=ast.Load())],
                    additional_bases,
                    get_interface_bases(config, registry),
                ),  # Todo: fill with base
                decorator_list=[],
                keywords=[],
                type_params=[],
                body=registry.class_fields_for(
                    i.name,
                    merge_body_sequences(
                        [
                            *registry.describe_once(i),
                            generate_typename_field(i.name, registry, config),
                        ],
                        inline_fields,
                    ),
                ),
            )

            tree.append(implementing_class)

        registry.register_interface_fragment_implementations(
            f.name.value, implementaionMap
        )

        return tree

    elif isinstance(type, GraphQLObjectType):
        additional_bases = get_additional_bases_for_type(
            f.type_condition.name.value, config, registry
        )

        if type.description and plugin_config.extract_documentation:
            fields.append(ast.Expr(value=ast.Constant(value=type.description)))
        else:
            fields.append(ast.Expr(value=ast.Constant(value="No documentation")))

        fields += [generate_typename_field(type.name, registry, config)]
        meta_bases: list[ast.expr] = []

        for field in f.selection_set.selections:
            if isinstance(field, FragmentDefinitionNode):  # pragma: no cover
                continue

            if isinstance(field, FragmentSpreadNode):
                try:
                    implementationMap = registry.get_interface_fragment_implementations(
                        field.name.value
                    )
                    if type.name in implementationMap:
                        additional_bases = [
                            ast.Name(
                                id=implementationMap[type.name],
                                ctx=ast.Load(),
                            )
                        ] + additional_bases
                    else:
                        raise Exception(
                            f"Could not find implementation for {type.name} in {implementationMap}"
                        )
                except KeyError:
                    spread = registry.inherit_fragment(field.name.value)
                    # needs to be prepended (MRO)
                    additional_bases = [
                        ast.Name(id=spread, ctx=ast.Load())
                    ] + additional_bases
                    if isinstance(
                        registry.get_fragment_type(field.name.value), GraphQLObjectType
                    ):
                        # A nested class overrides the inherited one: it has to be one
                        meta_bases.insert(
                            0,
                            ast.Attribute(
                                value=ast.Name(id=spread, ctx=ast.Load()),
                                attr="Meta",
                                ctx=ast.Load(),
                            ),
                        )
                continue

            if isinstance(field, FieldNode):
                if field.name.value == "__typename":
                    continue

                field_definition = get_field_def(client_schema, type, field)
                assert field_definition, "Couldn't find field definition"

                fields += type_field_node(
                    field,
                    name,
                    field_definition,
                    client_schema,
                    config,
                    tree,
                    registry,
                )

        if plugin_config.generate_meta_class:
            meta_body = [
                ast.ClassDef(
                    "Meta",
                    bases=list({ast.unparse(b): b for b in meta_bases}.values()),
                    decorator_list=[],
                    keywords=[],
                    body=[
                        ast.Assign(
                            targets=[ast.Name(id="document", ctx=ast.Store())],
                            value=generate_document(f, registry),
                        ),
                        ast.Assign(
                            targets=[ast.Name(id="name", ctx=ast.Store())],
                            value=ast.Constant(value=f.name.value),
                        ),
                        ast.Assign(
                            targets=[ast.Name(id="type", ctx=ast.Store())],
                            value=ast.Constant(value=type.name),
                        ),
                    ],
                    type_params=[],
                )
            ]

        else:
            meta_body = []

        tree.append(
            ast.ClassDef(
                name,
                bases=merge_bases_sequences(
                    additional_bases,
                    get_fragment_bases("OBJECT", config, plugin_config, registry),
                ),
                decorator_list=[],
                keywords=[],
                type_params=[],
                body=registry.class_fields_for(
                    type.name,
                    merge_body_sequences(
                        fields,
                        generate_pydantic_config(
                            GraphQLTypes.FRAGMENT, config, registry
                        ),
                        meta_body,
                    ),
                ),
            )
        )
        return tree

    elif isinstance(type, GraphQLUnionType):
        base_fragment_name = registry.style_fragment_class(f.name.value)
        additional_bases = get_additional_bases_for_type(type.name, config, registry)

        sub_nodes = non_typename_fields(f)

        mother_class_name = base_fragment_name  # + "Base"

        member_class_base_classes: dict[str, list[str]] = {}

        inline_fragment_fields: dict[str, list[ast.Expr | ast.AnnAssign]] = {}

        for sub_node in sub_nodes:
            if isinstance(sub_node, FragmentSpreadNode):
                # Spread nodes are like inheritance
                on_type = registry.get_fragment_type(sub_node.name.value)
                if isinstance(on_type, GraphQLUnionType):
                    members = registry.get_union_fragment_members(sub_node.name.value)
                elif isinstance(on_type, GraphQLInterfaceType):
                    members = registry.get_interface_fragment_implementations(
                        sub_node.name.value
                    )
                else:
                    # A fragment on one member says something of that member only.
                    members = {
                        on_type.name: registry.inherit_fragment(sub_node.name.value)
                    }
                for k, v in members.items():
                    member_class_base_classes.setdefault(k, []).append(v)

            elif isinstance(sub_node, FieldNode):
                if sub_node.name.value == "__typename":
                    continue
                raise AssertionError("Union types should not have fields")

            elif isinstance(sub_node, InlineFragmentNode):
                on_type_name = sub_node.type_condition.name.value

                fields = []
                for field in sub_node.selection_set.selections:
                    if isinstance(field, FragmentSpreadNode):
                        member_class_base_classes.setdefault(on_type_name, []).append(
                            registry.inherit_fragment(field.name.value)
                        )
                        continue

                    if isinstance(field, FieldNode):
                        if field.name.value == "__typename":
                            continue

                        field_type = client_schema.get_type(on_type_name)
                        if not field_type:
                            raise Exception(
                                f"Could not find type {on_type_name} in schema. "
                                f"Please check your schema and try again."
                            )

                        field_definition = get_field_def(
                            client_schema, field_type, field
                        )
                        assert field_definition, (
                            f"Couldn't find field definition for {on_type_name}.{field.name.value}"
                        )

                        fields += type_field_node(
                            field,
                            name,
                            field_definition,
                            client_schema,
                            config,
                            tree,
                            registry,
                            force_optional=field_is_conditional(sub_node),
                        )

                inline_fragment_fields.setdefault(on_type_name, []).extend(fields)
            else:
                raise AssertionError(f"Unknown node type: {(sub_node)}")

        implementationMap: dict[str, str] = {}

        for i in type.types:
            class_name = f"{base_fragment_name}{i.name}"

            ast_base_nodes = [
                ast.Name(id=x, ctx=ast.Load())
                for x in member_class_base_classes.get(i.name, [])
            ]
            implementationMap[i.name] = class_name

            inline_fields = inline_fragment_fields.get(i.name, [])

            implementing_class = ast.ClassDef(
                class_name,
                bases=merge_bases_sequences(
                    ast_base_nodes,
                    get_fragment_bases("UNION", config, plugin_config, registry),
                ),
                decorator_list=[],
                keywords=[],
                type_params=[],
                body=registry.class_fields_for(
                    i.name,
                    merge_body_sequences(
                        [generate_typename_field(i.name, registry, config)],
                        inline_fields,
                    ),
                ),
            )

            tree.append(implementing_class)

        registry.register_union_fragment_members(f.name.value, implementationMap)

        registry.register_import("typing.Union")
        mother_class = ast.Assign(
            targets=[ast.Name(id=base_fragment_name, ctx=ast.Load())],
            value=ast.Subscript(
                value=ast.Name(id="Union", ctx=ast.Load()),
                slice=ast.Tuple(
                    elts=[
                        ast.Name(id=f"{base_fragment_name}{i.name}", ctx=ast.Load())
                        for i in type.types
                    ],
                    ctx=ast.Load(),
                ),
            ),
        )

        tree.append(mother_class)

        if type.description and plugin_config.extract_documentation:
            tree.append(ast.Expr(value=ast.Constant(value=type.description)))

        return tree


def reorder_definitions(
    document: DocumentNode, sorted_fragments: list[str]
) -> list[FragmentDefinitionNode]:
    """Reorder document definitions to place fragments in dependency order."""
    fragment_definitions = {
        defn.name.value: defn
        for defn in document.definitions
        if isinstance(defn, FragmentDefinitionNode)
    }

    # Order fragments according to the topologically sorted order
    ordered_fragments = [
        fragment_definitions[name]
        for name in sorted_fragments
        if name in fragment_definitions
    ]

    # Combine operations and ordered fragments
    return ordered_fragments


class FragmentsPlugin(Plugin):
    """Plugin for generating fragments from
    documents

    The fragments plugin will generate classes for each fragment. It loads the documents,
    scans for fragments and generates the classes.

    If encountering a fragment on an interface it will generate a BASE class for that interface
    and then generate a class for each type referenced in the fragment. They will all inherit
    from the base class. The true type will be determined at runtime as all of the potential subtypes
    will be in the same union.

    """

    module: ClassVar[str | None] = BY_USE
    config: FragmentsPluginConfig = Field(default_factory=FragmentsPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> Sequence[ast.AST]:
        plugin_tree: list[ast.ClassDef | ast.AnnAssign | ast.Assign | ast.Expr] = []

        glob = self.config.fragments_glob or config.documents
        if not glob and not config.gql_sources:
            logger.warning(
                "No documents provided for fragments plugin. Skipping fragment generation."
            )
            return []

        documents = parse_documents(client_schema, glob, config)

        # Find dependencies and sort fragments topologically
        fragment_dependencies = build_recursive_dependency_graph(documents)

        sorted_fragments = topological_sort(fragment_dependencies)

        ordered_fragments = reorder_definitions(documents, sorted_fragments)

        if self.config.extract_documentation:
            # An object type is described on its own fragments, before any nested class
            for fragment in ordered_fragments:
                registry.mark_described(fragment.type_condition.name.value)

        for fragment in ordered_fragments:
            plugin_tree += generate_fragment(
                fragment, client_schema, config, self.config, registry
            )

        return plugin_tree
