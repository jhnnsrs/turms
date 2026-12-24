"""Documents the GraphQL spec allows, and what their classes have to make of an answer."""

import pytest

from .spec import run_client

SCHEMA = """
interface Node { id: ID! }
interface Named implements Node { id: ID! name(upper: Boolean = false): String }
type A implements Node & Named {
  id: ID! name(upper: Boolean = false): String x: Int b: B
  bs(first: Int): [B!] grid: [[Int!]!]! cells: [[B]]
}
type B implements Node { id: ID! y: Int a: A }
union U = A | B
type Query { a: A node: Node nodes: [Node!]! named: Named u: U us: [U] }
type Mutation { m(i: Int): A n: A }
type Subscription { s: A }
"""

A_WITH_B = "{'a': {'b': {'id': '1', 'y': 2}}}"

#: By name: the document, what the server answers, and what has to be true of ``op``
CASES: dict[str, tuple[str, str, str]] = {
    # A field may be selected twice: what is selected of it is merged (FieldsInSetCanMerge)
    "one field twice": (
        "query Op { a { b { id } b { y } x x } }",
        "{'a': {'b': {'id': '1', 'y': 2}, 'x': 1}}",
        "op.a.b.id == '1' and op.a.b.y == 2",
    ),
    "a root field twice": (
        "query Op { a { x } a { id } }",
        "{'a': {'id': '1', 'x': 1}}",
        "op.a.id == '1' and op.a.x == 1",
    ),
    "a field and a fragment with it": (
        "query Op { a { b { id } ...F } } fragment F on A { b { y } }",
        A_WITH_B,
        "op.a.b.id == '1' and op.a.b.y == 2 and isinstance(op.a, F)",
    ),
    "two fragments with one field": (
        "query Op { a { ...E ...F } } fragment F on A { b { y } } fragment E on A { b { id } }",
        A_WITH_B,
        "op.a.b.id == '1' and op.a.b.y == 2 and isinstance(op.a, E)",
    ),
    "a fragment and the one it spreads with one field": (
        "query Op { a { ...F } } fragment F on A { b { y } ...E } fragment E on A { b { id } }",
        A_WITH_B,
        "op.a.b.id == '1' and op.a.b.y == 2",
    ),
    "a field and an inline fragment with it": (
        "query Op { a { b { id } ... on A { b { y } } } }",
        A_WITH_B,
        "op.a.b.id == '1' and op.a.b.y == 2",
    ),
    "a field of an interface and of one implementation": (
        "query Op { node { ... on A { b { id } } ... on A { b { y } x } } }",
        "{'node': {'__typename': 'A', 'b': {'id': '1', 'y': 2}, 'x': 1}}",
        "op.node.b.id == '1' and op.node.b.y == 2 and op.node.x == 1",
    ),
    "a field that is optional once and always there once": (
        "query Op($i: Boolean!) { a { grid @include(if: $i) grid } }",
        "{'a': {'grid': [[1]]}}",
        "OpA.model_fields['grid'].is_required()",
    ),
    "a field that is merged and partly optional": (
        "query Op($i: Boolean!) { a { b { id } b @include(if: $i) { a { id } } } }",
        "{'a': {'b': {'id': '1'}}}",
        "op.a.b.id == '1' and op.a.b.a is None",
    ),
    # Aliases
    "one field with two aliases": (
        "query Op { a { one: bs(first: 1) { id } two: bs(first: 2) { y } } }",
        "{'a': {'one': [{'id': '1'}], 'two': [{'y': 2}]}}",
        "op.a.two[0].y == 2 and op.a.one[0].id == '1'",
    ),
    "aliases that swap two fields": (
        "query Op { a { x: id id: x } }",
        "{'a': {'x': 's', 'id': 3}}",
        "op.a.x == 's' and op.a.id == 3",
    ),
    "__typename with an alias": (
        "query Op { a { kind: __typename } u { kind: __typename } node { kind: __typename } }",
        "{'a': {'kind': 'A'}, 'u': {'__typename': 'A', 'kind': 'A'}, 'node': {'__typename': 'B', 'kind': 'B'}}",
        "op.a.kind == 'A' and op.u.kind == 'A' and op.node.kind == 'B'",
    ),
    "nothing but __typename": (
        "query Op { __typename a { __typename } u { __typename } node { __typename } }",
        "{'__typename': 'Query', 'a': {}, 'u': {'__typename': 'B'}, 'node': {'__typename': 'A'}}",
        "op.u.typename == 'B' and op.node.typename == 'A'",
    ),
    # Inline fragments: without a type, nested, on any type that overlaps
    "an inline fragment without a type": (
        "query Op($i: Boolean!) { a { ... { x } ... @include(if: $i) { grid } } }",
        "{'a': {'x': 1}}",
        "op.a.x == 1 and op.a.grid is None",
    ),
    "one without a type on an interface": (
        "query Op { node { ... { id } } }",
        "{'node': {'__typename': 'A', 'id': '1'}}",
        "op.node.id == '1'",
    ),
    "one without a type on a union": (
        "query Op { u { ... { ... on A { id } } } }",
        "{'u': {'__typename': 'A', 'id': '1'}}",
        "op.u.id == '1'",
    ),
    "one on an interface inside an interface": (
        "query Op { node { ... on Named { name ... on A { x } } } }",
        "{'node': {'__typename': 'A', 'name': 'n', 'x': 1}}",
        "op.node.name == 'n' and op.node.x == 1",
    ),
    "one on an interface the type implements": (
        "query Op { a { ... on Node { id } ... on Named { name ... on A { x } } } }",
        "{'a': {'id': '1', 'name': 'n', 'x': 1}}",
        "op.a.id == '1' and op.a.name == 'n' and op.a.x == 1",
    ),
    "one on an interface inside a union": (
        "query Op { us { ... on Node { id } ... on A { x } } }",
        "{'us': [{'__typename': 'A', 'id': '1', 'x': 1}, {'__typename': 'B', 'id': '2'}]}",
        "op.us[0].id == '1' and op.us[0].x == 1 and op.us[1].id == '2'",
    ),
    "one on a union the type is a member of": (
        "query Op { a { ... on U { ... on A { x } ... on B { y } } } }",
        "{'a': {'x': 1}}",
        "op.a.x == 1",
    ),
    "a union some members of which are not selected": (
        "query Op { us { ... on A { x } } }",
        "{'us': [{'__typename': 'A', 'x': 1}, {'__typename': 'B'}, None]}",
        "op.us[0].x == 1 and op.us[1].typename == 'B' and op.us[2] is None",
    ),
    # Fragments, on any type that overlaps
    "a fragment on a union": (
        "query Op { u { ...F } } fragment F on U { ... on A { x } ... on B { y } }",
        "{'u': {'__typename': 'B', 'y': 1}}",
        "op.u.y == 1",
    ),
    "a fragment on a union inside a member": (
        "query Op { a { ...F } } fragment F on U { ... on A { x } }",
        "{'a': {'x': 1}}",
        "op.a.x == 1",
    ),
    "a fragment on an interface inside a union": (
        "query Op { u { ...F } } fragment F on Node { id }",
        "{'u': {'__typename': 'A', 'id': '1'}}",
        "op.u.id == '1'",
    ),
    "a fragment on another interface": (
        "query Op { nodes { ...F } } fragment F on Named { name }",
        "{'nodes': [{'__typename': 'A', 'name': 'n'}, {'__typename': 'B'}]}",
        "op.nodes[0].name == 'n' and op.nodes[1].typename == 'B'",
    ),
    "a fragment on the interface an interface implements": (
        "query Op { named { ...F name } } fragment F on Node { id }",
        "{'named': {'__typename': 'A', 'name': 'n', 'id': '1'}}",
        "op.named.name == 'n' and op.named.id == '1'",
    ),
    "a fragment spread twice": (
        "query Op { a { ...F ...F b { ...G } } } fragment F on A { x b { ...G } } fragment G on B { y }",
        "{'a': {'x': 1, 'b': {'y': 2}}}",
        "op.a.b.y == 2 and isinstance(op.a.b, G)",
    ),
    "a fragment beside one that spreads it": (
        "query Op { a { ...D ...F } } fragment F on A { ...D x } fragment D on A { id }",
        "{'a': {'x': 1, 'id': '2'}}",
        "isinstance(op.a, F) and isinstance(op.a, D)",
    ),
    "fragments that spread each other in another order": (
        "query Op { a { ...F ...D ...E } } fragment F on A { ...D ...E } fragment E on A { ...D x } fragment D on A { id }",
        "{'a': {'x': 1, 'id': '2'}}",
        "op.a.x == 1 and op.a.id == '2'",
    ),
    "a fragment spread in an inline fragment before it is defined": (
        "query Op { node { ... on A { ...F } } } fragment F on A { ... on Node { ...G } } fragment G on Node { id }",
        "{'node': {'__typename': 'A', 'id': '1'}}",
        "op.node.id == '1'",
    ),
    "a fragment that is skipped": (
        "query Op($i: Boolean!) { a { ...F @include(if: $i) id } } fragment F on A { x grid }",
        "{'a': {'id': '1'}}",
        "op.a.grid is None and isinstance(op.a, F)",
    ),
    "an inline fragment that is skipped": (
        "query Op($i: Boolean!) { node { id ... on A @skip(if: $i) { grid } } }",
        "{'node': {'__typename': 'A', 'id': '1'}}",
        "op.node.grid is None",
    ),
    # The root
    "a fragment on the root": (
        "query Op { ...F } fragment F on Query { a { x } }",
        "{'a': {'x': 1}}",
        "op.a.x == 1",
    ),
    "inline fragments on the root": (
        "query Op { ... on Query { a { x } } ... { node { id } } }",
        "{'a': {'x': 1}}",
        "op.a.x == 1 and op.node is None",
    ),
    "a fragment on the root of a mutation": (
        "mutation Op { ...F first: m(i: 1) { x } } fragment F on Mutation { n { id } }",
        "{'n': {'id': '1'}, 'first': {'x': 1}}",
        "op.n.id == '1' and op.first.x == 1",
    ),
    "a fragment on the root of a subscription": (
        "subscription Op { ...F } fragment F on Subscription { s { x } }",
        "{'s': {'x': 1}}",
        "op.s.x == 1",
    ),
    # Classes whose names would be the same
    "a nested field and an alias of its path": (
        "query Op { a { b { id } } aB: a { x } }",
        "{'a': {'b': {'id': '1'}}, 'aB': {'x': 1}}",
        "op.a.b.id == '1' and op.aB.x == 1",
    ),
    "one alias for two types": (
        "query Op { nodes { ... on A { k: b { id } } ... on B { k: a { x } } } }",
        "{'nodes': [{'__typename': 'A', 'k': {'id': '1'}}, {'__typename': 'B', 'k': {'x': 1}}]}",
        "op.nodes[0].k.id == '1' and op.nodes[1].k.x == 1",
    ),
    "lists of lists": (
        "query Op { a { grid cells { y } } }",
        "{'a': {'grid': [[1], []], 'cells': [[None, {'y': 1}], None]}}",
        "op.a.cells[0][1].y == 1 and op.a.grid == [[1], []]",
    ),
}


@pytest.mark.parametrize(("document", "answer", "holds"), CASES.values(), ids=CASES)
def test_an_answer_is_read_whole(document: str, answer: str, holds: str) -> None:
    run_client(
        SCHEMA, document, f"op = Op.model_validate({answer})\nassert {holds}, op"
    )


def test_an_interface_nothing_implements() -> None:
    run_client(
        "interface I { a: Int } type Query { i: I }",
        "query Op { i { a } }",
        "assert Op.model_validate({'i': {'__typename': 'Later', 'a': 1}}).i.a == 1",
    )
