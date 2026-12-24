"""Generates what a selection answers: a field with its annotation, and the classes
that annotation names."""

import ast
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from graphql import GraphQLSchema
from graphql.language.ast import (
    FieldNode,
    FragmentSpreadNode,
    InlineFragmentNode,
    SelectionNode,
)
from graphql.type.definition import (
    GraphQLEnumType,
    GraphQLField,
    GraphQLInterfaceType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLType,
    GraphQLUnionType,
)

from turms import nodes
from turms.config import GeneratorConfig, GraphQLTypes
from turms.errors import GenerationError
from turms.registry import ClassRegistry
from turms.schema_lookup import get_field_def
from turms.utils import (
    annotate_field_metadata,
    capitalize_first,
    compose_field_documentation,
    field_is_conditional,
    generate_generic_typename_field,
    generate_pydantic_config,
    generate_typename_field,
    get_additional_bases_for_type,
    get_interface_bases,
    get_object_bases,
    non_typename_fields,
    target_from_node,
)


@dataclass(frozen=True)
class Scope:
    """What every step of a selection needs, and the tree it adds its classes to."""

    schema: GraphQLSchema
    config: GeneratorConfig
    registry: ClassRegistry
    tree: list[ast.stmt]


def recurse_annotation(
    node: FieldNode, parent: str, type: GraphQLType, scope: Scope
) -> ast.expr:
    """The annotation of a field, after adding the classes it names to the tree.

    For ``x { a }`` a class ``X`` is generated here, and its ``a`` by
    :func:`type_field_node`, which asks this function for the annotation of ``a``.
    """
    if isinstance(type, GraphQLNonNull):
        return _annotation(node, parent, type.of_type, scope)
    return nodes.optional(_annotation(node, parent, type, scope), scope.registry)


def _annotation(
    node: FieldNode, parent: str, type: GraphQLType, scope: Scope
) -> ast.expr:
    """The annotation of a type that is not null."""
    if isinstance(type, GraphQLScalarType):
        return scope.registry.reference_scalar(type.name)
    if isinstance(type, GraphQLEnumType):
        return scope.registry.reference_enum(type.name, parent)
    if isinstance(type, GraphQLList):
        return _list_annotation(node, parent, type, scope)
    if isinstance(type, GraphQLObjectType):
        return _object_annotation(node, parent, type, scope)
    if isinstance(type, GraphQLInterfaceType):
        return _interface_annotation(node, parent, type, scope)
    if isinstance(type, GraphQLUnionType):
        return _union_annotation(node, parent, type, scope)
    raise NotImplementedError(f"No annotation for a {type!r} ('{node.name.value}')")


def _list_annotation(
    node: FieldNode, parent: str, type: GraphQLList[GraphQLType], scope: Scope
) -> ast.expr:
    item = recurse_annotation(node, parent, type.of_type, scope)
    freeze = scope.config.freeze
    if freeze.enabled and freeze.convert_list_to_tuple:
        scope.registry.register_import("typing.Tuple")
        return nodes.subscript("Tuple", item, ast.Constant(value=...))
    scope.registry.register_import("typing.List")
    return nodes.subscript("List", item)


def type_condition(fragment: InlineFragmentNode) -> str:
    """The ``X`` of ``... on X { }``."""
    if fragment.type_condition is None:
        raise GenerationError(
            "An inline fragment on an interface or a union has to name a type: "
            "'... on X { }'."
        )
    return fragment.type_condition.name.value


def _nested_inline_fragment(outer: InlineFragmentNode) -> GenerationError:
    on = f" on {outer.type_condition.name.value}" if outer.type_condition else ""
    return GenerationError(
        f"Nested inline fragments are not supported (inside '...{on}'). Please "
        "flatten them or use a named fragment."
    )


def _ungrouped(
    selections: Sequence[SelectionNode],
) -> Iterator[tuple[SelectionNode, bool]]:
    """The selections, those of an inline fragment in its place, and whether that
    fragment is conditional.

    For a concrete type, where an inline fragment only groups fields (mostly to
    @skip or @include them together).
    """
    for selection in selections:
        if not isinstance(selection, InlineFragmentNode):
            yield selection, False
            continue
        for inner in non_typename_fields(selection):
            if isinstance(inner, InlineFragmentNode):
                raise _nested_inline_fragment(selection)
            yield inner, field_is_conditional(selection)


def _object_annotation(
    node: FieldNode, parent: str, type: GraphQLObjectType, scope: Scope
) -> ast.expr:
    registry, config = scope.registry, scope.config
    class_name = f"{parent}{capitalize_first(target_from_node(node))}"
    selections = non_typename_fields(node)

    body: list[ast.stmt] = [
        *registry.describe_once(type),
        generate_typename_field(type.name, registry, config),
    ]

    if len(selections) == 1 and isinstance(selections[0], FragmentSpreadNode):
        # The fragment alone: its class is the annotation. One on an interface has a
        # class for each implementation, and none of its own name.
        spread = selections[0].name.value
        implementation = registry.get_interface_fragment_implementation_or_none(
            spread, type.name
        )
        if implementation is not None:
            return nodes.ref(implementation)
        return registry.reference_fragment(spread, parent)

    bases: list[ast.Name] = []
    for selection, conditional in _ungrouped(selections):
        if isinstance(selection, FragmentSpreadNode):
            spread = selection.name.value
            implementation = registry.get_interface_fragment_implementation_or_none(
                spread, type.name
            )
            bases.append(nodes.ref(implementation or registry.inherit_fragment(spread)))
        elif isinstance(selection, FieldNode):
            body += type_field_node(
                selection,
                class_name,
                type.fields[selection.name.value],
                scope,
                force_optional=conditional,
            )

    if not bases:
        bases = get_additional_bases_for_type(type.name, config, registry)

    body += generate_pydantic_config(GraphQLTypes.OBJECT, config, registry)
    scope.tree.append(
        nodes.class_def(
            class_name,
            [*bases, *get_object_bases(config, registry)],
            registry.class_fields_for(type.name, body),
        )
    )
    return nodes.ref(class_name)


def _union_annotation(
    node: FieldNode, parent: str, type: GraphQLUnionType, scope: Scope
) -> ast.expr:
    members: list[str] = []
    for selection in non_typename_fields(node):
        if isinstance(selection, FragmentSpreadNode):
            members.append(scope.registry.inherit_fragment(selection.name.value))
        elif isinstance(selection, InlineFragmentNode):
            members.append(_union_member(selection, parent, scope))

    if not members:
        raise GenerationError(
            f"Field '{node.name.value}' selects nothing of the union "
            f"'{type.name}'. Please spread a fragment on it."
        )
    return nodes.union(members, scope.registry)


def _union_member(fragment: InlineFragmentNode, parent: str, scope: Scope) -> str:
    """Generate the class of ``... on X { }`` in a union, and return its name."""
    registry, config = scope.registry, scope.config
    on_type = type_condition(fragment)
    class_name = f"{parent}{on_type}InlineFragment"

    bases: list[ast.Name] = []
    body: list[ast.stmt] = []
    for selection in non_typename_fields(fragment):
        if isinstance(selection, FragmentSpreadNode):
            bases.append(nodes.ref(registry.inherit_fragment(selection.name.value)))
        elif isinstance(selection, FieldNode):
            member = scope.schema.get_type(on_type)
            if not isinstance(member, GraphQLObjectType):
                raise NotImplementedError(
                    "Inline fragments on non-object types are not supported. Please "
                    f"use a union type instead of {class_name}"
                )
            body += type_field_node(
                selection,
                class_name,
                member.fields[selection.name.value],
                scope,
                force_optional=field_is_conditional(fragment),
            )

    if not bases:
        # a fragment it spreads brings both of these
        body.insert(0, generate_typename_field(on_type, registry, config))
        bases = get_additional_bases_for_type(on_type, config, registry)

    body += generate_pydantic_config(GraphQLTypes.FRAGMENT, config, registry)
    scope.tree.append(
        nodes.class_def(
            class_name,
            [*bases, *get_object_bases(config, registry)],
            registry.class_fields_for(on_type, body),
        )
    )
    return class_name


@dataclass
class InterfaceSelection:
    """What is selected of an interface: of every implementation, and of one alone."""

    shared: list[ast.stmt] = field(default_factory=list)
    """The fields of the interface itself."""
    bases: dict[str, list[str]] = field(default_factory=dict)
    """By implementation, the classes of the fragments spread on it."""
    fields: dict[str, list[ast.stmt]] = field(default_factory=dict)
    """By implementation, the fields an inline fragment selects of it."""

    def add_base(self, implementation: str, name: str) -> None:
        self.bases.setdefault(implementation, []).append(name)


def select_of_interface(
    selections: Sequence[SelectionNode],
    type: GraphQLInterfaceType,
    parent: str,
    scope: Scope,
) -> InterfaceSelection:
    """Sort what is selected of an interface by who answers it."""
    registry = scope.registry
    selected = InterfaceSelection()
    for selection in selections:
        if isinstance(selection, FragmentSpreadNode):
            spread = selection.name.value
            implementations = registry.interfacefragments_impl_map.get(spread)
            if implementations is None:
                on_type = registry.get_fragment_type(spread)
                implementations = {on_type.name: registry.inherit_fragment(spread)}
            for implementation, name in implementations.items():
                selected.add_base(implementation, name)

        elif isinstance(selection, FieldNode):
            definition = type.fields[selection.name.value]
            selected.shared += type_field_node(selection, parent, definition, scope)

        elif isinstance(selection, InlineFragmentNode):
            _select_of_implementation(selection, parent, scope, selected)
    return selected


def _select_of_implementation(
    fragment: InlineFragmentNode,
    parent: str,
    scope: Scope,
    selected: InterfaceSelection,
) -> None:
    """Add what ``... on X { }`` selects: it says something of ``X`` alone."""
    registry = scope.registry
    on_type = type_condition(fragment)
    fields = selected.fields.setdefault(on_type, [])
    for selection in non_typename_fields(fragment):
        if isinstance(selection, FragmentSpreadNode):
            spread = selection.name.value
            implementations = registry.interfacefragments_impl_map.get(spread)
            if implementations is None:
                selected.add_base(on_type, registry.inherit_fragment(spread))
            elif on_type in implementations:
                selected.add_base(on_type, implementations[on_type])
            else:
                raise GenerationError(
                    f"Fragment '{spread}' spread inside '... on {on_type}' has no "
                    f"implementation for {on_type}. Known: {sorted(implementations)}."
                )

        elif isinstance(selection, InlineFragmentNode):
            raise _nested_inline_fragment(fragment)

        elif isinstance(selection, FieldNode):
            graphql_type = scope.schema.get_type(on_type)
            definition = graphql_type and get_field_def(
                scope.schema, graphql_type, selection
            )
            if not definition:
                raise GenerationError(
                    f"Field {selection.name.value} not found in type {on_type}"
                )
            fields += type_field_node(
                selection,
                parent,
                definition,
                scope,
                force_optional=field_is_conditional(fragment),
            )


def generate_implementations(
    type: GraphQLInterfaceType,
    prefix: str,
    base: str,
    selected: InterfaceSelection,
    scope: Scope,
) -> dict[str, str]:
    """Generate a class for each implementation; their names, by type."""
    registry, config = scope.registry, scope.config
    names: dict[str, str] = {}
    for implementation in scope.schema.get_implementations(type).objects:
        on_type = implementation.name
        names[on_type] = f"{prefix}{on_type}"
        body = [
            *registry.describe_once(implementation),
            generate_typename_field(on_type, registry, config),
            *selected.fields.get(on_type, ()),
        ]
        scope.tree.append(
            nodes.class_def(
                names[on_type],
                [
                    *nodes.refs(selected.bases.get(on_type, ())),
                    nodes.ref(base),
                    *get_additional_bases_for_type(on_type, config, registry),
                    *get_interface_bases(config, registry),
                ],
                registry.class_fields_for(on_type, body),
            )
        )
    return names


def _interface_annotation(
    node: FieldNode, parent: str, type: GraphQLInterfaceType, scope: Scope
) -> ast.expr:
    registry, config = scope.registry, scope.config
    selections = non_typename_fields(node)
    for selection in selections:
        if isinstance(selection, InlineFragmentNode):
            on_type = type_condition(selection)
            if not isinstance(scope.schema.get_type(on_type), GraphQLObjectType):
                raise ValueError(f"Type {on_type} is not an object type")

    name = f"{parent}{capitalize_first(target_from_node(node))}"
    description = registry.describe_once(type)
    selected = select_of_interface(selections, type, name, scope)

    # What every implementation answers. Only they are ever built.
    base = f"{name}Base"
    body = [
        *description,
        *selected.shared,
        *generate_pydantic_config(GraphQLTypes.FRAGMENT, config, registry),
    ]
    scope.tree.append(
        nodes.class_def(
            base,
            [
                *get_additional_bases_for_type(type.name, config, registry),
                *get_interface_bases(config, registry),
            ],
            registry.class_fields_for(type.name, body or [ast.Pass()]),
        )
    )
    members = generate_implementations(type, base, base, selected, scope)

    registry.register_import("typing.Annotated")
    annotation = nodes.subscript(
        "Annotated",
        nodes.union([*members.values()], registry, collapse=False),
        nodes.call("Field", keywords=[nodes.keyword("discriminator", "typename")]),
    )
    if not config.create_catchall:
        return annotation

    catch_all = f"{base}CatchAll"
    scope.tree.append(
        nodes.class_def(
            catch_all,
            [
                *catch_bases_of_spreads(selections, type, scope),
                nodes.ref(base),
                *get_interface_bases(config, registry),
            ],
            [
                nodes.docstring(f"Catch all class for {base}"),
                generate_generic_typename_field(registry=registry, config=config),
            ],
        )
    )
    return nodes.subscript("Union", annotation, nodes.ref(catch_all))


def catch_bases_of_spreads(
    selections: Sequence[SelectionNode], type: GraphQLInterfaceType, scope: Scope
) -> list[ast.Name]:
    """The catch-all classes of the fragments spread on an interface.

    A member the schema did not know when the code was generated still answers what
    is selected of the interface itself, so its catch-all has those fields too.
    """
    bases: list[ast.Name] = []
    for node in selections:
        if not isinstance(node, FragmentSpreadNode):
            continue
        on_type = scope.registry.get_fragment_type(node.name.value)
        if on_type is type or (
            isinstance(on_type, GraphQLInterfaceType)
            and scope.schema.is_sub_type(on_type, type)
        ):
            name = scope.registry.style_fragment_class(node.name.value)
            bases.append(nodes.ref(f"{name}Catch"))
    return bases


def type_field_node(
    node: FieldNode,
    parent: str,
    definition: GraphQLField,
    scope: Scope,
    force_optional: bool = False,
) -> list[ast.AnnAssign | ast.Expr]:
    """A selected field of the class ``parent``, with its documentation after it.

    Args:
        node: The selected field
        parent: The class it belongs to, which prefixes the classes it needs
        definition: The field in the schema
        scope: Where the classes it needs are added
        force_optional: The inline fragment around it is skipped or included
    """
    registry = scope.registry
    target = target_from_node(node)
    field_name = registry.generate_node_name(target)

    # What @skip and @include leave out is missing, whatever the schema says
    type: GraphQLType = definition.type
    if isinstance(type, GraphQLNonNull) and (
        force_optional or field_is_conditional(node)
    ):
        type = type.of_type

    keywords: list[ast.keyword] = []
    if not isinstance(type, GraphQLNonNull):
        keywords.append(nodes.keyword("default", None))
    if target != field_name:
        keywords.append(nodes.keyword("alias", target))
    if keywords:
        registry.register_import("pydantic.Field")

    annotation = annotate_field_metadata(
        recurse_annotation(node, parent, type, scope),
        registry,
        deprecation_reason=definition.deprecation_reason,
    )
    generated: list[ast.AnnAssign | ast.Expr] = [
        nodes.field(
            field_name,
            annotation,
            nodes.call("Field", keywords=keywords) if keywords else None,
        )
    ]

    if definition.deprecation_reason:
        registry.warn(
            f"Field {node.name.value} on {parent} is deprecated: "
            f"{definition.deprecation_reason}"
        )
    documentation = compose_field_documentation(
        description=definition.description,
        deprecation_reason=definition.deprecation_reason,
        include_metadata=scope.config.document_field_metadata,
    )
    if documentation:
        generated.append(nodes.docstring(documentation))
    return generated
