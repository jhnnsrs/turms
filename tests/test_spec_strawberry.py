"""Schemas the GraphQL spec allows, written as strawberry classes and served again."""

import itertools
import sys
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
import strawberry
from graphql import build_schema, lexicographic_sort_schema, print_schema

from turms.config import GeneratorConfig
from turms.plugins.strawberry import StrawberryPlugin, StrawberryPluginConfig
from turms.run import generate_ast
from turms.stylers.base import Styler
from turms.stylers.capitalize import CapitalizeStyler
from turms.stylers.snake_case import SnakeCaseStyler

from .spec import valid_schema
from .utils import parse_to_code

_count = itertools.count()


@pytest.fixture(autouse=True)
def _modules() -> Iterator[None]:
    """Strawberry finds the names of an annotation in the module of its class."""
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.startswith("served_"):
            del sys.modules[name]


def served(sdl: str, exact: bool = True, styled: bool = False) -> strawberry.Schema:
    schema = valid_schema(sdl)
    stylers: list[Styler] = [CapitalizeStyler(), SnakeCaseStyler()] if styled else []
    plugin = StrawberryPlugin(config=StrawberryPluginConfig(exact=exact))
    code = parse_to_code(generate_ast(GeneratorConfig(), schema, [plugin], stylers))
    module = ModuleType(f"served_{next(_count)}")
    sys.modules[module.__name__] = module
    exec(compile(code, module.__name__, "exec"), module.__dict__)

    roots: dict[str, Any] = {
        kind: getattr(module, root.name)
        for kind in ("query", "mutation", "subscription")
        if (root := getattr(schema, f"{kind}_type"))
    }
    types = [
        value
        for value in vars(module).values()
        if getattr(value, "__module__", None) == module.__name__
        and hasattr(value, "__strawberry_definition__")
        and value not in roots.values()
    ]
    return strawberry.Schema(**roots, types=types)


def _comparable(sdl: str) -> str:
    # In python, what may be left out has a default: None
    printed = print_schema(lexicographic_sort_schema(build_schema(sdl)))
    return printed.replace(" = null", "")


SCHEMAS = {
    "arguments that may be left out": "type Query { a(x: Int, y: Int!, z: String): Int }",
    "defaults of arguments": """
        enum E { A B }
        type Query {
          a(x: Int = 1, y: String! = "s", b: Boolean! = false, f: Float = 1.5, e: E = B): Int
          b(x: [Int!] = [1, 2], z: [[Int]!]! = [[1]], n: Int = null, o: Int = 0): Int
        }
    """,
    "defaults of inputs": """
        enum E { A B } input J { q: Int = 2 }
        input I { a: Int = 1 b: [Int!]! = [1] e: E! = B j: J = {q: 3} s: String es: [E!] = [A] }
        type Query { a(x: I): Int }
    """,
    "names in snake case": """
        type Query { foo_bar(some_arg: Int): Int fooBar: Int a_b: B_c } type B_c { x_y: Int }
        input I_n { p_q: Int }
    """,
    "names in lower case": """
        type Query { a: thing b(i: inp): en } type thing { x: Int }
        input inp { x: Int } enum en { a }
    """,
    "keywords": "type Query { class: Int from(import: Int): Int a: None } type None { def: Int }",
    "members of enums": "enum E { None class mro name value _x_ } type Query { e: E }",
    "fields named like types": """
        scalar Date
        type Query { a: A int: Int str: String list: [Int] b: Int s: String l: [Int] }
        type A { int: String str: Int n: Int list: [Int] l: [Int] Date: Date d: Date }
        input I { int: String str: Int n: Int list: [Int] l: [Int] }
    """,
    "an underscore in front": """
        type Query { _id: Int _a(_b: Int): Int _: Int } input I { _and: [I!] }
    """,
    "types named like what the module uses": """
        type Query { a: Enum b: Field c: strawberry d: str e: String f: E }
        type Enum { x: Int } type Field { y: Int } type strawberry { z: Int }
        type str { x: Int } enum E { A }
    """,
    "arguments strawberry has a use for": """
        type Query { a(self: Int, info: Int, root: Int, parent: Int): Int }
    """,
    "a directive with every kind of argument": """
        enum L { READ WRITE } input O { a: Int }
        directive @auth(level: L! = READ, n: Int, l: [String!], o: O, some_arg: String!)
          on FIELD_DEFINITION | OBJECT
        type Query @auth(some_arg: "x", level: WRITE, n: 3, l: ["a"], o: {a: 1}) {
          a: Int @auth(some_arg: "y", n: 2, level: READ)
        }
    """,
    "a directive everywhere": """
        directive @c(a: Int) on ENUM | ENUM_VALUE | INPUT_OBJECT | INPUT_FIELD_DEFINITION
          | ARGUMENT_DEFINITION | SCALAR | INTERFACE | UNION | SCHEMA
        enum E @c(a: 1) { A @c(a: 2) } input I @c(a: 3) { x: Int @c(a: 4) }
        type Query { a(i: I @c(a: 5)): E }
    """,
    "a directive that repeats": """
        directive @t(name: String!) repeatable on OBJECT
        type Query @t(name: "a") @t(name: "b") { a: Int }
    """,
    "a directive named like a type": """
        directive @user(a: Int) on OBJECT type Query { u: user } type user @user(a: 1) { x: Int }
    """,
    "a directive without arguments": """
        directive @flag on OBJECT | FIELD_DEFINITION type Query @flag { a: Int @flag }
    """,
    "scalars": """
        scalar Date @specifiedBy(url: "https://x.y") scalar my_scalar scalar class
        type Query { d: Date j(x: Date = "2020"): my_scalar c: class }
    """,
    "descriptions and deprecations": """
        "q" type Query { "f" a("arg" x: Int): Int @deprecated(reason: "no") e: E u: U }
        "e" enum E { "m" A @deprecated(reason: "x") B } "i" input I { "x" x: Int }
        type X { x: Int } "u" union U = Query | X
    """,
    "interfaces": """
        interface A { a: Int n: A l: [A] } interface B implements A { a: Int n: A l: [A] b: Int }
        type T implements B & A { a: Int n: T! l: [T!]! b: Int } type Query { a: A b: B t: T }
    """,
    "unions": """
        type X { x: Int } type Y { x: Int } union U = X | Y union One = X
        type Query { u: U us: [U!]! o: One }
    """,
    "cycles": """
        type Query { a(i: I): A } type A { b: B a: A q: Query } type B { a: [A!]! }
        input I { j: J i: [I!] } input J { i: I }
    """,
    "roots with other names": """
        schema { query: Q mutation: M subscription: S }
        type Q { a: Int } type M { b(x: Int): Int c: Int } type S { s(x: Int!): Int! }
    """,
    "one of several inputs": "input O @oneOf { a: Int b: String } type Query { a(o: O): Int }",
    "ids": "type Query { a(l: [ID!]): ID! b: [[ID!]!] }",
}


@pytest.mark.parametrize("styled", [False, True], ids=["plain", "styled"])
@pytest.mark.parametrize("sdl", SCHEMAS.values(), ids=list(SCHEMAS))
def test_exact_serves_the_schema_it_was_given(sdl: str, styled: bool) -> None:
    assert _comparable(str(served(sdl, styled=styled))) == _comparable(sdl)


@pytest.mark.parametrize("styled", [False, True], ids=["plain", "styled"])
@pytest.mark.parametrize("sdl", SCHEMAS.values(), ids=list(SCHEMAS))
def test_every_schema_can_be_served(sdl: str, styled: bool) -> None:
    assert served(sdl, exact=False, styled=styled)


def test_an_argument_may_be_left_out() -> None:
    schema = served("type Query { a(x: Int, y: Int! = 1, z: [Int]): Int }", exact=False)
    assert schema.execute_sync("{ a }").errors is None


def test_a_nullable_argument_with_a_default_takes_null() -> None:
    schema = served("type Query { a(x: Int = 1): Int }", exact=False)
    assert schema.execute_sync("{ a(x: null) }").errors is None


def test_a_directive_for_documents_is_left_out() -> None:
    schema = served("directive @client(a: Int) on FIELD type Query { a: Int }")
    assert "@client" not in str(schema)
