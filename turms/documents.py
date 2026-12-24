"""The document of an operation or fragment, put together from fragment texts.

A document carries the text of every fragment it spreads, however deep. Each text is
written once, as a module level string, and the documents that carry it name it.
"""

import ast

from graphql import (
    FragmentDefinitionNode,
    FragmentSpreadNode,
    Node,
    OperationDefinitionNode,
    Visitor,
    print_ast,
    visit,
)

from turms.errors import FragmentNotFoundError
from turms.registry import ClassRegistry


class _Spreads(Visitor):
    def __init__(self) -> None:
        super().__init__()
        self.names: set[str] = set()

    def enter_fragment_spread(self, node: FragmentSpreadNode, *_: object) -> None:
        self.names.add(node.name.value)


def spread_names(node: Node) -> set[str]:
    """The fragments ``node`` spreads itself, not those they spread in turn."""
    spreads = _Spreads()
    visit(node, spreads)
    return spreads.names


def register_fragment(node: FragmentDefinitionNode, registry: ClassRegistry) -> None:
    """Make a fragment known to the documents that spread it."""
    registry.register_fragment_document(
        node.name.value, print_ast(node), spread_names(node)
    )


def generate_document(
    node: OperationDefinitionNode | FragmentDefinitionNode, registry: ClassRegistry
) -> ast.expr:
    """The document of ``node`` as an expression: the fragments first, deepest on top."""
    carried: list[str] = []
    wanted = spread_names(node)
    while found := sorted(wanted.difference(carried)):
        carried = [*found, *carried]
        try:
            wanted = set().union(*(registry.fragment_spread_map[n] for n in found))
        except KeyError as e:
            raise FragmentNotFoundError(
                f"{node.name.value if node.name else 'A document'} needs the fragment "
                f"{e}, which no plugin generated before it."
            ) from e

    own: ast.expr = (
        registry.reference_fragment_text(node.name.value)
        if isinstance(node, FragmentDefinitionNode)
        else ast.Constant(value=print_ast(node))
    )
    if not carried:
        return own
    texts = [registry.reference_fragment_text(name) for name in carried]
    return ast.Call(
        func=ast.Attribute(
            value=ast.Constant(value="\n\n"), attr="join", ctx=ast.Load()
        ),
        args=[ast.Tuple(elts=[*texts, own], ctx=ast.Load())],
        keywords=[],
    )
