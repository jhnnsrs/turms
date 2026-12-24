"""Names the GraphQL spec allows, and python or pydantic have another use for."""

import pytest

from turms.plugins.client import ClientPlugin, ClientPluginConfig
from turms.plugins.enums import EnumsPlugin
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.inputs import InputsPlugin
from turms.plugins.operations import OperationsPlugin

from .spec import run_client, run_objects

#: By name: the fields of a type or an input, a value of them, and the attributes it has
FIELDS: dict[str, tuple[str, dict[str, object], dict[str, object]]] = {
    "keywords": (
        "class: Int from: String None: Int",
        {"class": 1, "from": "a", "None": 2},
        {"class_": 1, "from_": "a", "None_": 2},
    ),
    "builtins their own annotations name": (
        "str: Int int: String bool: Boolean list: [Int] float: Float other: [String] n: Int",
        {"str": 1, "int": "a", "bool": True, "list": [1], "other": ["b"], "n": 2},
        {"str": 1, "int": "a", "bool": True, "list": [1], "other": ["b"], "n": 2},
    ),
    "a builtin after the field that names it": (
        "n: Int! m: [Int] int: String",
        {"n": 1, "m": [2], "int": "a"},
        {"n": 1, "m": [2], "int": "a"},
    ),
    "what a class body calls": (
        "Field: Int Literal: Int Annotated: Int last: String",
        {"Field": 1, "Literal": 2, "Annotated": 3, "last": "a"},
        {"last": "a"},
    ),
    "an underscore in front": (
        "_id: Int! _and: [Int!] _: Int _1: Int _class: Int id: Int",
        {"_id": 1, "_and": [2], "_": 3, "_1": 4, "_class": 5, "id": 6},
        {"id_": 1, "and_": [2], "field_": 3, "field_1": 4, "class_": 5, "id": 6},
    ),
    "what a model is made of": (
        "model_config: Int model_dump: Int model_fields: Int model_name: Int",
        {"model_config": 1, "model_dump": 2, "model_fields": 3, "model_name": 4},
        {"model_config_": 1, "model_dump_": 2, "model_fields_": 3, "model_name": 4},
    ),
    "a scalar that is imported": (
        "date: Date other: Date",
        {"date": "2020-01-01", "other": "2020-01-02"},
        {},
    ),
}


def _checks(name: str, given: dict[str, object], attributes: dict[str, object]) -> str:
    return (
        f"value = {name}.model_validate({given})\n"
        "sent = value.model_dump(by_alias=True, exclude_unset=True, mode='json')\n"
        f"assert sent == {given}, sent\n"
        f"for name, held in {attributes}.items():\n"
        "    assert getattr(value, name) == held, name\n"
    )


@pytest.mark.parametrize("kind", ["object", "input", "input_split", "selection"])
@pytest.mark.parametrize(
    ("fields", "given", "attributes"), FIELDS.values(), ids=list(FIELDS)
)
def test_a_field_may_have_any_name(
    fields: str, given: dict[str, object], attributes: dict[str, object], kind: str
) -> None:
    dates = {"Date": "datetime.date"}
    if kind == "object":
        run_objects(
            f"scalar Date type Query {{ a: A }} type A {{ {fields} }}",
            _checks("A", given, attributes),
            scalar_definitions=dates,
        )
    elif kind == "selection":
        run_client(
            f"scalar Date type Query {{ a: A }} type A {{ {fields} }}",
            f"query Op {{ a {{ {' '.join(given)} }} }}",
            _checks("OpA", given, attributes),
            scalar_definitions=dates,
        )
    else:
        split = kind == "input_split"
        run_objects(
            f"scalar Date type Query {{ a(a: A): Int }} input A {{ {fields} }}",
            _checks("A", given, attributes),
            scalar_definitions=dates,
            options={"enabled": True, "alias_mode": "split" if split else "single"},
        )


def test_two_fields_a_styler_makes_one_of() -> None:
    check = """
        a = {model}.model_validate({{'fooBar': 1, 'foo_bar': 'x'}})
        assert (a.foo_bar, a.foo_bar_) == ('x', 1)
        assert a.model_dump(by_alias=True) == {{'fooBar': 1, 'foo_bar': 'x'}}
    """
    fields = "{ fooBar: Int foo_bar: String }"
    objects = f"type Query {{ a: A }} type A {fields}"
    run_objects(objects, check.format(model="A"), styled=True)
    inputs = f"type Query {{ a(a: A): Int }} input A {fields}"
    run_objects(inputs, check.format(model="A"), styled=True)
    run_client(
        objects,
        "query Op { a { ...F foo_bar } } fragment F on A { fooBar }",
        """
        a = OpA.model_validate({'fooBar': 1, 'foo_bar': 'x'})
        assert (a.foo_bar, a.foo_bar_) == (1, 'x')
        """,
        styled=True,
    )


def test_a_field_named_like_the_class_it_answers_with() -> None:
    run_objects(
        "type Query { a: A } type A { B: B b: B A: Int c: [B!] } type B { id: Int a: A }",
        """
        a = A.model_validate({'B': {'id': 1}, 'b': {'id': 2, 'a': {'A': 3}}, 'c': []})
        assert (a.B_.id, a.b.a.A) == (1, 3)
        """,
    )


def test_a_field_named_typename() -> None:
    run_client(
        """
        interface I { typename: Int } type A implements I { typename: Int }
        type Query { i: I a: A }
        """,
        "query Op { i { typename } a { typename } }",
        """
        op = Op.model_validate({
            'i': {'__typename': 'A', 'typename': 1}, 'a': {'typename': 2}
        })
        assert (op.i.typename, op.i.typename_, op.a.typename_) == ('A', 1, 2)
        """,
    )


def test_a_field_named_like_the_classes_inside_an_operation() -> None:
    run_client(
        "type Query { Meta: Int Arguments: String document: Int }",
        "query Op { Meta Arguments document }",
        """
        op = Op.model_validate({'Meta': 1, 'Arguments': 'x', 'document': 3})
        assert (op.Meta_, op.Arguments_, op.document) == (1, 'x', 3)
        assert 'query Op' in Op.Meta.document
        """,
    )


def test_the_function_reads_the_field_that_was_renamed() -> None:
    run_client(
        "type Query { _id: Int }",
        "query Op { _id }",
        """
        def query(operation, variables):
            return operation.model_validate({'_id': 1})
        assert op() == 1
        """,
    )


def test_introspection() -> None:
    run_client(
        "type Query { a: Int }",
        'query Op { __schema { types { kind } directives { locations } } __type(name: "A") { name } }',
        """
        op = Op.model_validate({'__type': None, '__schema': {
            'types': [{'kind': 'NON_NULL'}], 'directives': [{'locations': ['FIELD']}]
        }})
        assert op.schema_.types[0].kind.value == 'NON_NULL'
        assert op.schema_.directives[0].locations[0].value == 'FIELD'
        assert op.type is None
        """,
    )


def test_an_enum_member_may_have_any_name() -> None:
    names = ["None", "class", "mro", "_x", "_x_", "_ignore_", "_missing_"]
    names += ["name", "value", "str", "count", "x"]
    run_objects(
        f"type Query {{ e: E }} enum E {{ {' '.join(names)} }}",
        f"""
        assert [member.value for member in E] == {names}
        assert [str(member) for member in E] == {names}
        assert Query.model_validate({{'e': 'class'}}).e is E.class_
        """,
    )


def test_a_type_named_like_what_the_module_uses() -> None:
    run_objects(
        """
        type Query { a: Field b: Literal c: BaseModel d(i: Optional): Enum e: str s: String }
        type Field { class: Int } type Literal { x: Int } type BaseModel { x: Int }
        input Optional { x: Int class: Int } enum Enum { A } type str { x: String }
        """,
        """
        q = Query.model_validate({'a': {'class': 1}, 'b': {'x': 2}, 'd': 'A',
                                  'e': {'x': 'y'}, 's': 'z'})
        assert (q.a.class_, q.b.x, q.d.value, q.e.x, q.s) == (1, 2, 'A', 'y', 'z')
        assert isinstance(q.a, Field_)
        """,
    )


def test_an_operation_a_fragment_and_a_type_with_one_name() -> None:
    run_client(
        "type Query { a(e: Foo): A } type A { x: Int } enum Foo { Y }",
        "query Foo($e: Foo) { a(e: $e) { ...Foo } } fragment Foo on A { x }",
        """
        assert Foo.Y.value == 'Y'
        op = Foo__.model_validate({'a': {'x': 1}})
        assert isinstance(op.a, Foo_)
        assert Foo__.Arguments(e='Y').e is Foo.Y
        """,
    )


def test_a_fragment_named_like_the_class_of_another_one() -> None:
    run_client(
        "interface I { a: Int } type A implements I { a: Int b: Int } type Query { i: I a: A }",
        "query Op { i { ...F } a { ...FA } } fragment F on I { a } fragment FA on A { b }",
        """
        op = Op.model_validate({'i': {'__typename': 'A', 'a': 1}, 'a': {'b': 2}})
        assert (op.i.a, op.a.b) == (1, 2)
        assert isinstance(op.a, FA) and not isinstance(op.i, FA)
        """,
    )


def test_operations_that_differ_in_case() -> None:
    run_client(
        "type Query { a: Int b: Int }",
        "query foo { a } query Foo { b }",
        """
        def query(operation, variables):
            return operation.model_validate({'a': 1, 'b': 2})
        assert (foo(), foo_()) == (1, 2)
        """,
        styled=True,
    )


@pytest.mark.parametrize("name", ["query", "op"])
def test_a_function_hides_neither_its_class_nor_what_it_calls(name: str) -> None:
    run_client(
        "type Query { a: Int }",
        f"query {name} {{ a }}",
        f"assert {name}_.__name__ == '{name}_'\nassert callable({name})",
    )


def test_variables_may_have_any_name() -> None:
    names = ["fooBar", "foo_bar", "query", "Op", "variables", "self", "class"]
    names += ["int", "_i", "UNSET", "_given"]
    declared = ", ".join(f"${name}: Int" for name in names)
    used = " ".join(f"a{at}: a(i: ${name})" for at, name in enumerate(names))
    run_client(
        "type Query { a(i: Int): Int }",
        f"query Op({declared}) {{ {used} }}",
        f"""
        import inspect
        sent = {{}}
        def query(operation, variables):
            sent.update(operation.Arguments(**variables).model_dump(
                by_alias=True, exclude_unset=True))
        op(*range({len(names)}))
        assert sent == {{name: at for at, name in enumerate({names})}}, sent
        sent.clear()
        op(query_=1)
        assert sent == {{'query': 1}}
        """,
        styled=True,
    )


def test_a_factory_of_an_input_whose_fields_would_be_one_parameter() -> None:
    run_objects(
        "type Query { a(a: A): Int } input A { fooBar: Int foo_bar: Int! A: Int _x: Int }",
        """
        import inspect
        made = [f for n, f in globals().items() if inspect.isfunction(f) and n.lower().startswith('a')]
        a = made[0](foo_bar_=1, foo_bar=2)
        assert a.model_dump(by_alias=True, exclude_unset=True) == {'fooBar': 2, 'foo_bar': 1}
        """,
        styled=True,
    )


def test_a_method_may_be_named_like_a_type() -> None:
    plugins = [EnumsPlugin(), InputsPlugin(), FragmentsPlugin(), OperationsPlugin()]
    client = ClientPlugin(config=ClientPluginConfig(client_class="Client"))
    run_client(
        "scalar Date type Query { a(i: [Int!], d: Date): [Int] }",
        """
        query list($i: [Int!]) { a(i: $i) } query int($i: [Int!]) { a(i: $i) }
        query date($d: Date) { a(d: $d) } query other($i: [Int!], $d: Date) { a(i: $i, d: $d) }
        """,
        """
        import inspect
        parameters = inspect.signature(Client.other).parameters
        assert 'list[' in str(parameters['i']) and 'date' in str(parameters['d'])
        assert callable(Client.list) and callable(Client.date)
        """,
        plugins=[*plugins, client],
        scalar_definitions={"Date": "datetime.date"},
    )
