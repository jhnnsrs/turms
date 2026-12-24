import ast
import logging
from collections import defaultdict, deque
from collections.abc import Sequence
from typing import ClassVar

from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLInterfaceType,
    GraphQLNamedType,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLUnionType,
    InlineFragmentNode,
    SelectionSetNode,
)
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig, GraphQLTypes
from turms.documents import generate_document, register_fragment
from turms.errors import GenerationError
from turms.plugins.base import Plugin, PluginConfig, rename_deprecated_keys
from turms.recurse import (
    Scope,
    catch_bases_of_spreads,
    generate_implementations,
    select_of_interface,
    type_condition,
    type_field_node,
)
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
    get_object_bases,
    import_bases,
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


def _docstring(
    type: GraphQLNamedType, plugin_config: FragmentsPluginConfig
) -> ast.Expr:
    described = type.description if plugin_config.extract_documentation else None
    return nodes.docstring(described or "No documentation")


def generate_fragment(
    f: FragmentDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: FragmentsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.stmt]:
    """Generate the classes of a fragment, and register them for who spreads it."""
    type = client_schema.get_type(f.type_condition.name.value)
    if not type:
        raise GenerationError(
            f"Could not find type {f.type_condition.name.value} in schema. "
            f"Please check your schema and try again."
        )

    name = registry.generate_fragment(f.name.value)
    register_fragment(f, registry)
    registry.register_fragment_type(f.name.value, type)

    scope = Scope(client_schema, config, registry, [])
    if isinstance(type, GraphQLInterfaceType):
        _interface_fragment(f, name, type, plugin_config, scope)
    elif isinstance(type, GraphQLObjectType):
        _object_fragment(f, name, type, plugin_config, scope)
    elif isinstance(type, GraphQLUnionType):
        _union_fragment(f, name, type, plugin_config, scope)
    return scope.tree


def _interface_fragment(
    f: FragmentDefinitionNode,
    name: str,
    type: GraphQLInterfaceType,
    plugin_config: FragmentsPluginConfig,
    scope: Scope,
) -> None:
    """A base with what is selected of the interface, and a class of it for each
    implementation and for those the schema does not know yet."""
    registry, config = scope.registry, scope.config
    selections = non_typename_fields(f)
    selected = select_of_interface(selections, type, name, scope)
    shared = [_docstring(type, plugin_config), *selected.shared]

    base = f"{name}Base"
    scope.tree.extend(
        [
            nodes.class_def(
                base,
                [
                    *get_additional_bases_for_type(type.name, config, registry),
                    *get_interface_bases(config, registry),
                ],
                registry.class_fields_for(type.name, shared),
            ),
            nodes.class_def(
                f"{name}Catch",
                [*catch_bases_of_spreads(selections, type, scope), nodes.ref(base)],
                [
                    nodes.docstring(f"Catch all class for {base}"),
                    generate_generic_typename_field(registry, config),
                    *shared,
                ],
            ),
        ]
    )
    registry.register_interface_fragment_implementations(
        f.name.value, generate_implementations(type, name, base, selected, scope)
    )


def _object_fragment(
    f: FragmentDefinitionNode,
    name: str,
    type: GraphQLObjectType,
    plugin_config: FragmentsPluginConfig,
    scope: Scope,
) -> None:
    registry, config = scope.registry, scope.config
    body: list[ast.stmt] = [
        _docstring(type, plugin_config),
        generate_typename_field(type.name, registry, config),
    ]
    spreads: list[ast.expr] = []
    metas: list[ast.expr] = []

    for selection in non_typename_fields(f):
        if isinstance(selection, FragmentSpreadNode):
            spread = selection.name.value
            implementations = registry.interfacefragments_impl_map.get(spread)
            if implementations is None:
                parent = registry.inherit_fragment(spread)
                if isinstance(registry.get_fragment_type(spread), GraphQLObjectType):
                    # A nested class overrides the inherited one: it has to be one
                    metas.append(
                        ast.Attribute(
                            value=nodes.ref(parent), attr="Meta", ctx=ast.Load()
                        )
                    )
            elif type.name in implementations:
                parent = implementations[type.name]
            else:
                raise GenerationError(
                    f"Could not find implementation for {type.name} in {implementations}"
                )
            spreads.append(nodes.ref(parent))

        elif isinstance(selection, FieldNode):
            definition = get_field_def(scope.schema, type, selection)
            assert definition, "Couldn't find field definition"
            body += type_field_node(selection, name, definition, scope)

    body += generate_pydantic_config(GraphQLTypes.FRAGMENT, config, registry)
    if plugin_config.generate_meta_class:
        body.append(
            nodes.class_def(
                "Meta",
                list({ast.unparse(m): m for m in reversed(metas)}.values()),
                [
                    nodes.assign("document", generate_document(f, registry)),
                    nodes.assign("name", ast.Constant(value=f.name.value)),
                    nodes.assign("type", ast.Constant(value=type.name)),
                ],
            )
        )

    scope.tree.append(
        nodes.class_def(
            name,
            [
                *reversed(spreads),  # the last one first (MRO)
                *get_additional_bases_for_type(type.name, config, registry),
                *import_bases(plugin_config.fragment_bases, registry),
                *import_bases(plugin_config.object_bases, registry),
                *get_object_bases(config, registry),
            ],
            registry.class_fields_for(type.name, body),
        )
    )


def _union_fragment(
    f: FragmentDefinitionNode,
    name: str,
    type: GraphQLUnionType,
    plugin_config: FragmentsPluginConfig,
    scope: Scope,
) -> None:
    """A class for each member, and the union of them under the fragment's name."""
    registry, config = scope.registry, scope.config
    bases: dict[str, list[str]] = {}
    fields: dict[str, list[ast.stmt]] = {}

    for selection in non_typename_fields(f):
        if isinstance(selection, FragmentSpreadNode):
            spread = selection.name.value
            on_type = registry.get_fragment_type(spread)
            if isinstance(on_type, GraphQLUnionType):
                spread_members = registry.get_union_fragment_members(spread)
            elif isinstance(on_type, GraphQLInterfaceType):
                spread_members = registry.get_interface_fragment_implementations(spread)
            else:
                # A fragment on one member says something of that member only.
                spread_members = {on_type.name: registry.inherit_fragment(spread)}
            for member, parent in spread_members.items():
                bases.setdefault(member, []).append(parent)

        elif isinstance(selection, InlineFragmentNode):
            member = type_condition(selection)
            for inner in non_typename_fields(selection):
                if isinstance(inner, FragmentSpreadNode):
                    bases.setdefault(member, []).append(
                        registry.inherit_fragment(inner.name.value)
                    )
                elif isinstance(inner, FieldNode):
                    member_type = scope.schema.get_type(member)
                    definition = member_type and get_field_def(
                        scope.schema, member_type, inner
                    )
                    assert definition, (
                        f"{member}.{inner.name.value} is not in the schema"
                    )
                    fields.setdefault(member, []).extend(
                        type_field_node(
                            inner,
                            name,
                            definition,
                            scope,
                            force_optional=field_is_conditional(selection),
                        )
                    )

        else:
            raise AssertionError("Union types should not have fields")

    members = {member.name: f"{name}{member.name}" for member in type.types}
    for member, class_name in members.items():
        body = [
            generate_typename_field(member, registry, config),
            *fields.get(member, ()),
        ]
        scope.tree.append(
            nodes.class_def(
                class_name,
                [
                    *nodes.refs(bases.get(member, ())),
                    *import_bases(plugin_config.fragment_bases, registry),
                    *get_object_bases(config, registry),
                ],
                registry.class_fields_for(member, body),
            )
        )
    registry.register_union_fragment_members(f.name.value, members)

    scope.tree.append(
        nodes.assign(name, nodes.union([*members.values()], registry, collapse=False))
    )
    if type.description and plugin_config.extract_documentation:
        scope.tree.append(nodes.docstring(type.description))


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
        plugin_tree: list[ast.AST] = []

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
