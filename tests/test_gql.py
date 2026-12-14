"""The gql plugin: ``gql("...")`` literals in .py files, typed per string."""

import ast
from pathlib import Path

import pytest
from graphql import GraphQLSchema

from turms.config import GeneratorConfig
from turms.errors import GenerationError
from turms.gql import extract_gql_literals
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.gql import GqlPlugin
from turms.plugins.operations import OperationsPlugin, OperationsPluginConfig
from turms.run import generate_ast
from turms.stylers.default import DefaultStyler

from .utils import type_check_with, unit_test_with

QUERY = "\nquery get_beasts { beasts { ...Beast } }\n"
FRAGMENT = "fragment Beast on Beast { commonName taxClass }"

SOURCE = f'''
from app.api import gql
from other.api import gql as other_gql

GetBeasts = gql("""{QUERY}""")
BeastFragment = gql({FRAGMENT!r})
Elsewhere = other_gql("query nope {{ beasts {{ binomial }} }}")
'''


def generate(schema: GraphQLSchema, tmp_path: Path) -> list[ast.AST]:
    (tmp_path / "views.py").write_text(SOURCE)
    config = GeneratorConfig(gql_sources=str(tmp_path / "*.py"), gql_module="app.api")
    return generate_ast(
        config,
        schema,
        stylers=[DefaultStyler()],
        plugins=[FragmentsPlugin(), OperationsPlugin(), GqlPlugin()],
    )


def test_gql_returns_the_class_of_its_string(
    beast_schema: GraphQLSchema, tmp_path: Path
) -> None:
    generated = generate(beast_schema, tmp_path)

    unit_test_with(
        generated,
        f"""
        assert gql({QUERY!r}) is Get_beasts
        assert gql({FRAGMENT!r}) is Beast
        assert "Nope" not in globals()  # other_gql belongs to another project
        """,
    )


def test_unknown_string_is_a_type_error(
    beast_schema: GraphQLSchema, tmp_path: Path
) -> None:
    diagnostics = type_check_with(
        generate(beast_schema, tmp_path),
        f"""
        a: type[Get_beasts] = gql({QUERY!r})
        b = gql("query get_beasts {{ beasts {{ binomial }} }}")
        """,
    )
    if diagnostics is None:
        pytest.skip("no pyright-compatible type checker installed")

    # line 0 is the probe's star import: only the unknown string (b) errors
    assert {line for line, _ in diagnostics} == {2}


def test_strings_go_to_the_project_their_gql_is_imported_from(tmp_path: Path) -> None:
    """src layout, no gql_module: out_dir's importable name comes from __init__.py files."""
    package = tmp_path / "src" / "app"
    (package / "api").mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "views.py").write_text(
        "from app.api.schema import gql\n"
        "from .api.schema import gql as relative\n"
        "from other.api.schema import gql as other\n"
        'gql("query a { beasts { binomial } }")\n'
        'relative("query b { beasts { binomial } }")\n'
        'other("query c { beasts { binomial } }")\n'
    )
    config = GeneratorConfig(
        gql_sources=str(package / "*.py"), out_dir=str(package / "api")
    )

    assert [literal.line for literal in extract_gql_literals(config)] == [4, 5]


def test_gql_in_a_module_the_generated_code_imports_is_refused(
    beast_schema: GraphQLSchema, tmp_path: Path
) -> None:
    """A query base that calls gql would import schema.py half-initialised."""
    package = tmp_path / "app"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "bases.py").write_text(
        "from app.api.schema import gql\n"
        'gql("query get_beasts { beasts { binomial } }")\n'
    )
    config = GeneratorConfig(
        gql_sources=str(package / "*.py"), out_dir=str(package / "api")
    )

    with pytest.raises(GenerationError, match="circular import"):
        generate_ast(
            config,
            beast_schema,
            stylers=[DefaultStyler()],
            plugins=[
                OperationsPlugin(
                    config=OperationsPluginConfig(query_bases=["app.bases.Base"])
                ),
                GqlPlugin(),
            ],
        )
