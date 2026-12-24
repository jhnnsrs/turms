"""Values the GraphQL spec allows as defaults and arguments, and shapes of types."""

import pytest

from .spec import run_client, run_objects

SCHEMA = r"""
enum E { X Y }
input P { e: E = Y n: Int! = 3 }
input O {
  p: P = {e: X, n: 1} l: [E!] = [X, Y] single: [Int] = 5 f: Float = 1 id: ID = 7
  nul: String = null r: P! = {} s: String = "a\"b\\n" es: [[E]] = [[X]] self: [O!]
  old: Int @deprecated(reason: "no \"more\"")
}
type Query { a(o: O, e: E = X, l: [Int!] = 1, f: Float, id: ID, p: P, s: String, ll: [[Int]]): Int }
"""

NOTHING_SENT = "assert {}.model_dump(by_alias=True, exclude_unset=True) == {{}}"


def test_what_has_a_default_is_left_to_the_server() -> None:
    run_client(SCHEMA, "query Op($o: O) { a(o: $o) }", NOTHING_SENT.format("O()"))
    run_objects(SCHEMA, NOTHING_SENT.format("O()"))


@pytest.mark.parametrize(
    ("declared", "used"),
    [
        ("$v: O = {p: {e: Y, n: 2}, l: [X]}", "o"),
        ("$v: P = null", "p"),
        ("$v: E = Y", "e"),
        ("$v: E! = X", "e"),
        ("$v: [Int!] = 3", "l"),
        ("$v: [Int!]! = [1, 2]", "l"),
        ("$v: [[Int]] = [[1, null], null]", "ll"),
        ("$v: Float = 1.5e300", "f"),
        ("$v: Float = 2", "f"),
        ("$v: ID = 12", "id"),
        (r'$v: String = "x\"y\\"', "s"),
        ('$v: String = """\n  a "block"\n    of \\""" text\n  """', "s"),
        ('$v: String = ""', "s"),
    ],
)
def test_a_variable_with_a_default(declared: str, used: str) -> None:
    run_client(
        SCHEMA,
        f"query Op({declared}) {{ a({used}: $v) }}",
        NOTHING_SENT.format("Op.Arguments()") + "\nassert op.__doc__",
    )


def test_text_with_every_kind_of_quote() -> None:
    sdl = r'''
    """A \""" quote \\ back\n slash """
    type Query {
      "say \"hi\" \\" a: Int
      """
      multi
        line é 漢字 😀 "
      """
      b(i: I): E
    }
    "x" input I { "ends with quote \"" f: Int }
    "e\\" enum E { "v\"" X @deprecated Y @deprecated(reason: "") }
    '''
    run_client(sdl, "query Op($i: I) { a b(i: $i) }", "assert E.X")
    run_objects(sdl, "assert '漢字' in open(__file__, encoding='utf-8').read()")


def test_inputs_that_take_each_other() -> None:
    run_client(
        """
        input A { b: B! as: [A!]! a: A } input B { a: A c: C } input C { b: [B] }
        type Query { q(a: A): Int }
        """,
        "query Op($a: A!) { q(a: $a) }",
        "assert A.model_validate({'b': {'c': {'b': [{}]}}, 'as': []}).b.c.b[0].a is None",
    )


def test_objects_that_answer_each_other() -> None:
    run_client(
        "type Query { a: A! } type A { b: B! } type B { a: A! c: Int }",
        "query Op { a { b { a { b { c } } } } }",
        "assert Op.model_validate({'a': {'b': {'a': {'b': {'c': 1}}}}}).a.b.a.b.c == 1",
    )


def test_a_type_that_narrows_the_fields_of_its_interface() -> None:
    run_client(
        """
        interface I { a: I b: [I] c: U } union U = X
        type X implements I { a: X b: [X!]! c: X! } type Query { i: I x: X }
        """,
        """
        query Op {
          i { a { a { __typename } } b { __typename } ... on X { bb: b { c { __typename } } } }
          x { c { a { __typename } } }
        }
        """,
        """
        x = {'__typename': 'X'}
        op = Op.model_validate({'i': {**x, 'a': {**x, 'a': x}, 'b': [x], 'bb': [{**x, 'c': x}]}})
        assert op.i.bb[0].c.typename == 'X' and op.i.a.a.typename == 'X'
        """,
    )


def test_a_schema_with_other_root_types_and_extensions() -> None:
    run_client(
        """
        schema { query: Q } extend schema { mutation: Mutate }
        type Q { a: Int } extend type Q { b: E } type Mutate { z(i: I): Int }
        enum E { X } extend enum E { Y } extend input I { c: Int } input I { d: Int }
        type Query { not_the_root: Int }
        """,
        "query Op { b } mutation Change($i: I) { z(i: $i) }",
        "assert Op.model_validate({'b': 'Y'}).b is E.Y\nassert I(c=1, d=2).c == 1",
    )
