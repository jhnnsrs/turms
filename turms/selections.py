"""What a selection set answers for one type.

GraphQL merges what is selected twice: ``{ a { x } ...F }`` answers one ``a``, with the
``x`` and with all ``F`` selects of it. A generated class inherits the fragments that
are spread on it, so only the fields no single base has in full are written again.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

from graphql import (
    BooleanValueNode,
    DirectiveNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLNamedType,
    GraphQLNonNull,
    GraphQLSchema,
    InlineFragmentNode,
    NamedTypeNode,
    OperationDefinitionNode,
    SelectionNode,
    SelectionSetNode,
    is_abstract_type,
    print_ast,
)

from turms.errors import GenerationError
from turms.schema_lookup import get_field_def

NodeT = TypeVar("NodeT", bound=SelectionNode)

#: The nodes that select a field, by the name it is answered under.
Collected = dict[str, list[FieldNode]]


def target_from_node(node: FieldNode) -> str:
    """The name a field is answered under: its alias, or else its own."""
    return node.alias.value if node.alias else node.name.value


def field_is_conditional(
    node: FieldNode | FragmentSpreadNode | InlineFragmentNode,
) -> bool:
    """Whether ``@skip`` / ``@include`` can make this selection absent.

    A directive on a fragment applies to every field inside it.

    A conditionally-included field must be generated as ``Optional[...] = None``
    regardless of the schema's nullability: when the directive excludes it, the
    server simply omits the key and a required field would fail validation.

    Literal conditions that can never exclude the field (``@skip(if: false)``,
    ``@include(if: true)``) are recognised so they do not widen the type
    needlessly.
    """
    for directive in node.directives or ():
        name = directive.name.value
        if name not in ("skip", "include"):
            continue

        condition = next(
            (arg.value for arg in directive.arguments or () if arg.name.value == "if"),
            None,
        )
        if isinstance(condition, BooleanValueNode):
            always_present = (
                condition.value is False if name == "skip" else condition.value is True
            )
            if always_present:
                continue

        return True

    return False


def is_discriminator(node: SelectionNode) -> bool:
    """The ``__typename`` that every class has a field for already."""
    return isinstance(node, FieldNode) and target_from_node(node) == "__typename"


def non_typename_fields(
    node: FieldNode
    | FragmentDefinitionNode
    | InlineFragmentNode
    | OperationDefinitionNode,
) -> list[SelectionNode]:
    """The selections of a node but ``__typename``, unless it has another name there.

    It is re-emitted separately as a ``Literal`` discriminator (see
    ``generate_typename_field``): as a class attribute, the leading double underscore
    would be name-mangled and silently dropped by pydantic."""
    if not node.selection_set:
        return []
    return [s for s in node.selection_set.selections if not is_discriminator(s)]


def _applies(
    condition: NamedTypeNode | None, type: GraphQLNamedType, schema: GraphQLSchema
) -> bool:
    """Whether every object of ``type`` is one the condition names."""
    if condition is None:
        return True
    on_type = schema.get_type(condition.name.value)
    return on_type is type or (
        is_abstract_type(on_type) and schema.is_sub_type(on_type, type)
    )


def _conditions(
    node: FieldNode | FragmentSpreadNode | InlineFragmentNode,
) -> tuple[DirectiveNode, ...]:
    """The directives that may leave a selection out."""
    if not field_is_conditional(node):
        return ()
    return tuple(
        d for d in node.directives or () if d.name.value in ("skip", "include")
    )


def applied(
    selections: Iterable[SelectionNode],
    type: GraphQLNamedType,
    schema: GraphQLSchema,
    conditions: tuple[DirectiveNode, ...] = (),
) -> Iterator[FieldNode | FragmentSpreadNode]:
    """The fields and spreads that select of ``type``, those of inline fragments in
    their place. What is conditional around one is a condition of its own."""
    for node in selections:
        if isinstance(node, InlineFragmentNode):
            if _applies(node.type_condition, type, schema):
                yield from applied(
                    node.selection_set.selections,
                    type,
                    schema,
                    (*conditions, *_conditions(node)),
                )
        elif isinstance(node, (FieldNode, FragmentSpreadNode)):
            if conditions:
                node = _conditional(node, conditions)
            yield node


def merged(same: Sequence[FieldNode]) -> FieldNode:
    """One field for all that are answered under its name."""
    first = next((node for node in same if not field_is_conditional(node)), same[0])
    if len(same) == 1 or first.selection_set is None:
        return first
    always = not field_is_conditional(first)
    selections: dict[str, SelectionNode] = {}
    for node in same:
        assert node.selection_set is not None
        inner: Iterable[SelectionNode] = node.selection_set.selections
        if conditions := _conditions(node) if always else ():
            inner = [_conditional(selection, conditions) for selection in inner]
        for selection in inner:
            selections.setdefault(print_ast(selection), selection)
    return _changed(
        first, selection_set=SelectionSetNode(selections=tuple(selections.values()))
    )


def _changed(node: NodeT, **changes: object) -> NodeT:
    """A copy of a node, which graphql-core 3.3 has frozen."""
    values = {key: getattr(node, key, None) for key in node.keys}
    return type(node)(**{**values, **changes})


def _conditional(node: NodeT, conditions: tuple[DirectiveNode, ...]) -> NodeT:
    directives = getattr(node, "directives", None) or ()
    return _changed(node, directives=(*directives, *conditions))


def _selected(same: Sequence[FieldNode]) -> frozenset[str]:
    """What is selected of a field, to compare."""
    selection_set = merged(same).selection_set
    return frozenset(map(print_ast, selection_set.selections if selection_set else ()))


def grouped(nodes: Iterable[SelectionNode]) -> Collected:
    found: Collected = {}
    for node in nodes:
        if isinstance(node, FieldNode) and not is_discriminator(node):
            found.setdefault(target_from_node(node), []).append(node)
    return found


@dataclass(frozen=True)
class Composed:
    """What the class of a type is made of."""

    spreads: list[str]
    """The fragments it inherits."""
    fields: list[FieldNode]
    """The fields it has itself."""


class Fragments:
    """The fragments generated so far, and what they select."""

    def __init__(self, schema: GraphQLSchema) -> None:
        self.schema = schema
        self.nodes: dict[str, FragmentDefinitionNode] = {}
        self._collected: dict[tuple[str, str], Collected] = {}
        self._inherited: dict[tuple[str, str], list[str]] = {}

    def add(self, fragment: FragmentDefinitionNode) -> None:
        self.nodes[fragment.name.value] = fragment

    def _fragment(self, name: str) -> FragmentDefinitionNode:
        try:
            return self.nodes[name]
        except KeyError:
            raise GenerationError(
                f"The fragment '{name}' is spread, but no plugin generated it before."
            ) from None

    def on(self, name: str, type: GraphQLNamedType) -> bool:
        """Whether a fragment says something of ``type``."""
        return _applies(self._fragment(name).type_condition, type, self.schema)

    def collect(
        self, selections: Iterable[SelectionNode], type: GraphQLNamedType
    ) -> Collected:
        """All that is selected of ``type``, also by the fragments that are spread."""
        found: Collected = {}
        for node in applied(selections, type, self.schema):
            if isinstance(node, FieldNode):
                for key, same in grouped([node]).items():
                    found.setdefault(key, []).extend(same)
            elif self.on(node.name.value, type):
                conditions = _conditions(node)
                for key, same in self.collected(node.name.value, type).items():
                    found.setdefault(key, []).extend(
                        _conditional(field, conditions) if conditions else field
                        for field in same
                    )
        return found

    def collected(self, name: str, type: GraphQLNamedType) -> Collected:
        """What a fragment selects of ``type``."""
        key = (name, str(type))
        if key not in self._collected:
            selections = self._fragment(name).selection_set.selections
            self._collected[key] = self.collect(selections, type)
        return self._collected[key]

    def inherited(self, name: str, type: GraphQLNamedType) -> list[str]:
        """The fragments the class of a fragment inherits, however deep."""
        key = (name, str(type))
        if key not in self._inherited:
            selections = self._fragment(name).selection_set.selections
            spreads = self.compose(selections, type).spreads
            self._inherited[key] = [
                *spreads,
                *(deep for spread in spreads for deep in self.inherited(spread, type)),
            ]
        return self._inherited[key]

    def _differs(
        self, inherited: list[FieldNode], same: list[FieldNode], type: GraphQLNamedType
    ) -> bool:
        """Whether a field is not what its class inherits: more or less is selected of
        it, or a condition leaves out what is required there."""
        if same[0].selection_set and _selected(inherited) != _selected(same):
            return True
        field, before = merged(same), merged(inherited)
        if field_is_conditional(field) == field_is_conditional(before):
            return False
        definition = get_field_def(self.schema, type, field)
        return definition is not None and isinstance(definition.type, GraphQLNonNull)

    def says(self, selections: Iterable[SelectionNode], type: GraphQLNamedType) -> bool:
        """Whether anything is selected of ``type``."""
        return any(
            isinstance(node, FieldNode) or self.on(node.name.value, type)
            for node in applied(selections, type, self.schema)
        )

    def compose(
        self,
        selections: Iterable[SelectionNode],
        type: GraphQLNamedType,
        shared: Mapping[str, list[FieldNode]] | None = None,
    ) -> Composed:
        """Split what is selected of ``type`` into what its class inherits and has itself.

        Args:
            selections: What is selected, of the type or of one it implements
            type: The type
            shared: The fields of the base that the classes of an interface have in common
        """
        shared = shared or {}
        selections = list(selections)
        direct = [
            node
            for node in applied(selections, type, self.schema)
            if isinstance(node, FieldNode) or self.on(node.name.value, type)
        ]
        names = list(
            dict.fromkeys(n.name.value for n in direct if not isinstance(n, FieldNode))
        )
        # A base that another one has already adds nothing, and may break the order
        deep = {d for name in names for d in self.inherited(name, type)}
        spreads = [name for name in names if name not in deep]

        own = grouped(direct)
        for key, same in shared.items():
            known = {print_ast(node) for node in same}
            if key in own and all(print_ast(node) in known for node in own[key]):
                del own[key]
        if not spreads and not (own.keys() & shared.keys()):
            return Composed([], [merged(same) for same in own.values()])

        everything = self.collect(selections, type)
        bases = [*(self.collected(name, type) for name in spreads), shared]
        fields = [merged(everything[key]) for key in own]
        for key, same in everything.items():
            if key not in own and self._differs(
                next(base[key] for base in bases if key in base), same, type
            ):
                fields.append(merged(same))
        return Composed(spreads, fields)
