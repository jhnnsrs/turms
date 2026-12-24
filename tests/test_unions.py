import ast
from pathlib import Path

import pytest
from graphql import GraphQLSchema, parse

from turms.config import GeneratorConfig
from turms.errors import GenerationError
from turms.plugins.enums import EnumsPlugin
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.funcs import (
    FuncsPlugin,
    FuncsPluginConfig,
    FunctionDefinition,
)
from turms.plugins.inputs import InputsPlugin
from turms.plugins.operations import OperationsPlugin
from turms.run import build_ast_schema, generate_ast
from turms.stylers.capitalize import CapitalizeStyler
from turms.stylers.default import DefaultStyler
from turms.stylers.snake_case import SnakeCaseStyler

from .utils import build_relative_glob, unit_test_with


def test_nested_input_funcs(union_schema: GraphQLSchema) -> None:
    config = GeneratorConfig(
        documents=build_relative_glob("/documents/unions/*.graphql"),
    )
    generated_ast = generate_ast(
        config,
        union_schema,
        stylers=[CapitalizeStyler(), SnakeCaseStyler()],
        plugins=[
            EnumsPlugin(),
            InputsPlugin(),
            FragmentsPlugin(),
            OperationsPlugin(),
            FuncsPlugin(
                config=FuncsPluginConfig(
                    definitions=[
                        FunctionDefinition(
                            type="mutation",
                            use="mocks.aquery",
                            is_async=False,
                        ),
                        FunctionDefinition(
                            type="mutation",
                            use="mocks.aquery",
                            is_async=True,
                        ),
                    ]
                ),
            ),
        ],
    )

    unit_test_with(
        generated_ast,
        'Nana(hallo={"__typename": "Foo","forward": "yes"}).hallo.forward',
    )


def test_fields_in_inline_fragment_on_union(union_schema: GraphQLSchema) -> None:
    config = GeneratorConfig(
        documents=build_relative_glob("/documents/unions/*.graphql"),
    )
    generated_ast = generate_ast(
        config,
        union_schema,
        stylers=[CapitalizeStyler(), SnakeCaseStyler()],
        plugins=[EnumsPlugin(), InputsPlugin(), FragmentsPlugin(), OperationsPlugin()],
    )

    unit_test_with(
        generated_ast,
        """
        assert Nana(hallo={'__typename': 'Foo', 'blip': 'A', 'forward': 'yes'}).hallo.blip == 'A'
        assert Nana(hallo={'__typename': 'Bar', 'nana': 1}).hallo.nana == 1
        assert Nana2(hallo={'__typename': 'Baz', 'bloop': 'C'}).hallo.bloop == 'C'
        assert Nana3(hallo={'__typename': 'Baz', 'bloop': 'C'}).hallo.bloop == 'C'
        assert Nana3(hallo={'__typename': 'Bar', 'nana': 1}).hallo.nana == 1
        assert Nana4(hallo={'__typename': 'Bar', 'nana': 1}).hallo.nana == 1
        """,
    )


def test_union_inline_fragment_fragment_spread_in_operation(
    union_schema: GraphQLSchema,
) -> None:
    """Union member inline in an operation must inherit fields from nested fragment spreads."""
    config = GeneratorConfig(
        documents=build_relative_glob("/documents/unions/*.graphql"),
    )
    generated_ast = generate_ast(
        config,
        union_schema,
        stylers=[CapitalizeStyler(), SnakeCaseStyler()],
        plugins=[EnumsPlugin(), InputsPlugin(), FragmentsPlugin(), OperationsPlugin()],
    )

    unit_test_with(
        generated_ast,
        "assert InlineSpreadOnUnion(hallo={'__typename': 'Bar', 'nana': 42}).hallo.nana == 42",
    )


ONE_SPREAD_SCHEMA = """
type Cat { name: String! }
type Dog { bark: String! }
union Pet = Cat | Dog

type Query {
  maybe: Pet
  always: Pet!
  several: [Pet]
}
"""


def _generate_from(document: str, tmp_path: Path) -> list[ast.AST]:
    (tmp_path / "pets.graphql").write_text(document)
    return generate_ast(
        GeneratorConfig(
            documents=str(tmp_path / "*.graphql"),
            omitted_document_rules=["no_unused_fragments"],
        ),
        build_ast_schema(parse(ONE_SPREAD_SCHEMA)),
        stylers=[DefaultStyler()],
        plugins=[FragmentsPlugin(), OperationsPlugin()],
    )


@pytest.mark.parametrize(
    "selection",
    ["...PetParts", "...CatParts", "... on Cat { name }"],
    ids=["a fragment on the union", "a fragment on one member", "an inline fragment"],
)
def test_a_nullable_union_stays_nullable_with_one_selection(
    selection: str, tmp_path: Path
) -> None:
    """Only several selections made it Optional, so a null the server may answer was refused."""
    generated_ast = _generate_from(
        f"""
        fragment CatParts on Cat {{ name }}
        fragment DogParts on Dog {{ bark }}
        fragment PetParts on Pet {{ ...CatParts ...DogParts }}
        query Pets {{
          maybe {{ {selection} }}
          always {{ {selection} }}
          several {{ {selection} }}
        }}
        """,
        tmp_path,
    )

    unit_test_with(
        generated_ast,
        """
        cat = {'__typename': 'Cat', 'name': 'Tom'}
        assert Pets(maybe=None, always=cat, several=[None, cat]).maybe is None
        assert Pets(maybe=cat, always=cat, several=None).maybe.name == 'Tom'
        try:
            Pets(maybe=None, always=None, several=None)
        except ValueError:
            pass
        else:
            raise AssertionError('`always` is never null')
        """,
    )


def test_a_union_nothing_is_selected_of_is_named(tmp_path: Path) -> None:
    with pytest.raises(GenerationError, match="'maybe' selects nothing"):
        _generate_from("query Pets { maybe { __typename } }", tmp_path)


def test_a_union_fragment_spreads_in_an_inline_fragment_by_its_class_name(
    tmp_path: Path,
) -> None:
    """The base was named as the document spells it, not as the styler does."""
    (tmp_path / "pets.graphql").write_text(
        """
        fragment catParts on Cat { name }
        fragment petParts on Pet { ... on Cat { ...catParts } }
        query Pets { always { ...petParts } }
        """
    )
    generated_ast = generate_ast(
        GeneratorConfig(documents=str(tmp_path / "*.graphql")),
        build_ast_schema(parse(ONE_SPREAD_SCHEMA)),
        stylers=[CapitalizeStyler()],
        plugins=[FragmentsPlugin(), OperationsPlugin()],
    )
    unit_test_with(
        generated_ast,
        "assert Pets(always={'__typename': 'Cat', 'name': 'Tom'}).always.name == 'Tom'",
    )
