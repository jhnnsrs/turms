"""Generates what a selection answers: a field with its annotation, and the classes
that annotation names."""

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from graphql import GraphQLSchema
from graphql.language.ast import (
    FieldNode,
    FragmentSpreadNode,
    SelectionNode,
)
from graphql.type.definition import (
    GraphQLEnumType,
    GraphQLField,
    GraphQLInterfaceType,
    GraphQLList,
    GraphQLNamedType,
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
from turms.selections import (
    Collected,
    applied,
    field_is_conditional,
    grouped,
    merged,
    non_typename_fields,
    target_from_node,
)
from turms.utils import (
    annotate_field_metadata,
    capitalize_first,
    compose_field_documentation,
    generate_generic_typename_field,
    generate_pydantic_config,
    generate_typename_field,
    get_additional_bases_for_type,
    get_interface_bases,
    get_object_bases,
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
    if isinstance(type, GraphQLUnionType):
        return _union_annotation(node, parent, type, scope)
    if isinstance(type, (GraphQLObjectType, GraphQLInterfaceType)):
        name = f"{parent}{capitalize_first(target_from_node(node))}"
        name, known = scope.registry.claim_class(name, node, type)
        if known is None:
            known = (
                _object_annotation(node, name, type, scope)
                if isinstance(type, GraphQLObjectType)
                else _interface_annotation(node, name, type, scope)
            )
            scope.registry.remember_class(name, known)
        return known
    raise NotImplementedError(f"No annotation for a {type!r} ('{node.name.value}')")


def _list_annotation(
    node: FieldNode, parent: str, type: GraphQLList[GraphQLType], scope: Scope
) -> ast.expr:
    item = recurse_annotation(node, parent, type.of_type, scope)
    freeze = scope.config.freeze
    if freeze.enabled and freeze.convert_list_to_tuple:
        return nodes.tuple_of(item, scope.registry)
    return nodes.list_of(item, scope.registry)


def spread_class(name: str, type: GraphQLType, registry: ClassRegistry) -> str:
    """The class of a fragment for ``type``: one on an interface or a union has a class
    for each type."""
    classes = registry.interfacefragments_impl_map.get(
        name
    ) or registry.unionfragment_members_map.get(name, {})
    return classes.get(str(type)) or registry.inherit_fragment(name)


def generate_fields(
    fields: Iterable[FieldNode], type: GraphQLNamedType, parent: str, scope: Scope
) -> list[ast.stmt]:
    """What is selected of ``type``, as fields of the class ``parent``."""
    body: list[ast.stmt] = []
    for selection in fields:
        definition = get_field_def(scope.schema, type, selection)
        if not definition:
            raise GenerationError(
                f"Field {selection.name.value} not found in type {type.name}"
            )
        body += type_field_node(selection, parent, definition, scope)
    return body


def _object_annotation(
    node: FieldNode, class_name: str, type: GraphQLObjectType, scope: Scope
) -> ast.expr:
    registry, config = scope.registry, scope.config
    selections = non_typename_fields(node)
    composed = registry.fragments(scope.schema).compose(selections, type)

    if len(selections) == 1 and composed.spreads and not composed.fields:
        # The fragment alone: its class is the annotation
        return nodes.ref(spread_class(composed.spreads[0], type, registry))

    body: list[ast.stmt] = [
        *registry.describe_once(type),
        generate_typename_field(type.name, registry, config),
        *generate_fields(composed.fields, type, class_name, scope),
        *generate_pydantic_config(GraphQLTypes.OBJECT, config, registry),
    ]
    bases = nodes.refs(spread_class(s, type, registry) for s in composed.spreads)
    if not bases:
        bases = get_additional_bases_for_type(type.name, config, registry)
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
    registry = scope.registry
    selections = non_typename_fields(node)
    if len(selections) == 1 and isinstance(selections[0], FragmentSpreadNode):
        name = selections[0].name.value
        if registry.get_fragment_type(name) is type:
            return nodes.ref(registry.inherit_fragment(name))

    # In the order they are selected in, and then those nothing is selected of
    fragments = registry.fragments(scope.schema)
    members = [
        member
        for selection in selections
        for member in type.types
        if fragments.says([selection], member)
    ]
    classes = [
        _union_member(node, member, parent, scope)
        for member in dict.fromkeys([*members, *type.types])
    ]
    return nodes.union(nodes.refs(classes), registry)


def _union_member(
    node: FieldNode, member: GraphQLObjectType, parent: str, scope: Scope
) -> str:
    """Generate the class of a member of a union, and return its name."""
    registry, config = scope.registry, scope.config
    selections = non_typename_fields(node)
    composed = registry.fragments(scope.schema).compose(selections, member)
    spreads = [s.name.value for s in selections if isinstance(s, FragmentSpreadNode)]
    if not composed.fields and composed.spreads in [[name] for name in spreads]:
        return spread_class(composed.spreads[0], member, registry)

    class_name, known = registry.claim_class(
        f"{parent}{member.name}InlineFragment", node, member
    )
    if known is not None:
        return class_name
    registry.remember_class(class_name, nodes.ref(class_name))
    body = generate_fields(composed.fields, member, class_name, scope)
    bases = nodes.refs(spread_class(s, member, registry) for s in composed.spreads)
    if not bases:
        # a fragment it spreads brings both of these
        body.insert(0, generate_typename_field(member.name, registry, config))
        bases = get_additional_bases_for_type(member.name, config, registry)

    body += generate_pydantic_config(GraphQLTypes.FRAGMENT, config, registry)
    scope.tree.append(
        nodes.class_def(
            class_name,
            [*bases, *get_object_bases(config, registry)],
            registry.class_fields_for(member.name, body),
        )
    )
    return class_name


def shared_fields(
    selections: Sequence[SelectionNode], type: GraphQLInterfaceType, scope: Scope
) -> Collected:
    """What is selected of the interface itself, and so of every implementation."""
    return grouped(applied(selections, type, scope.schema))


def generate_implementations(
    type: GraphQLInterfaceType,
    prefix: str,
    base: str,
    parent: str,
    selections: Sequence[SelectionNode],
    scope: Scope,
) -> dict[str, str]:
    """Generate a class for each implementation; their names, by type.

    Args:
        type: The interface
        prefix: What the name of each class starts with
        base: The class with what every implementation answers
        parent: What the names of the classes their fields need start with
        selections: What is selected of the interface
        scope: Where the classes are added
    """
    registry, config = scope.registry, scope.config
    fragments = registry.fragments(scope.schema)
    shared = shared_fields(selections, type, scope)
    names: dict[str, str] = {}
    for implementation in scope.schema.get_implementations(type).objects:
        on_type = implementation.name
        names[on_type] = registry.new_class(f"{prefix}{on_type}")
        composed = fragments.compose(selections, implementation, shared)
        body = [
            *registry.describe_once(implementation),
            generate_typename_field(on_type, registry, config),
            *generate_fields(composed.fields, implementation, parent, scope),
        ]
        scope.tree.append(
            nodes.class_def(
                names[on_type],
                [
                    *nodes.refs(
                        spread_class(spread, implementation, registry)
                        for spread in composed.spreads
                    ),
                    nodes.ref(base),
                    *get_additional_bases_for_type(on_type, config, registry),
                    *get_interface_bases(config, registry),
                ],
                registry.class_fields_for(on_type, body),
            )
        )
    return names


def _interface_annotation(
    node: FieldNode, name: str, type: GraphQLInterfaceType, scope: Scope
) -> ast.expr:
    registry, config = scope.registry, scope.config
    selections = non_typename_fields(node)
    description = registry.describe_once(type)
    shared = [merged(same) for same in shared_fields(selections, type, scope).values()]

    # What every implementation answers. Only they are ever built.
    base = f"{name}Base"
    body = [
        *description,
        *generate_fields(shared, type, name, scope),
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
    members = generate_implementations(type, base, base, name, selections, scope)

    annotation: ast.expr = nodes.ref(base)
    if members:
        registry.register_import("typing.Annotated")
        registry.register_import("pydantic.Field")
        annotation = nodes.subscript(
            "Annotated",
            nodes.union(nodes.refs(members.values()), registry),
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
    if not members:
        return nodes.ref(catch_all)
    return nodes.union([annotation, nodes.ref(catch_all)], registry)


def catch_bases_of_spreads(
    selections: Sequence[SelectionNode], type: GraphQLInterfaceType, scope: Scope
) -> list[ast.Name]:
    """The catch-all classes of the fragments spread on an interface.

    A member the schema did not know when the code was generated still answers what
    is selected of the interface itself, so its catch-all has those fields too.
    """
    registry = scope.registry
    composed = registry.fragments(scope.schema).compose(selections, type)
    return [
        nodes.ref(f"{registry.inherit_fragment(name)}Catch")
        for name in composed.spreads
        if isinstance(registry.get_fragment_type(name), GraphQLInterfaceType)
    ]


def type_field_node(
    node: FieldNode,
    parent: str,
    definition: GraphQLField,
    scope: Scope,
) -> list[ast.AnnAssign | ast.Expr]:
    """A selected field of the class ``parent``, with its documentation after it.

    Args:
        node: The selected field
        parent: The class it belongs to, which prefixes the classes it needs
        definition: The field in the schema
        scope: Where the classes it needs are added
    """
    registry = scope.registry
    target = target_from_node(node)
    field_name = registry.generate_node_name(target)
    if field_name == "typename":
        field_name += (
            "_"  # every class has one, that tells the members of a union apart
        )

    # What @skip and @include leave out is missing, whatever the schema says
    type: GraphQLType = definition.type
    if isinstance(type, GraphQLNonNull) and field_is_conditional(node):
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
