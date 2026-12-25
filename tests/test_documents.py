"""The document a generated class carries, put together from fragment texts."""

import subprocess
import sys
from pathlib import Path

import pytest
from graphql import GraphQLSchema, build_schema, parse, validate

from turms.config import GeneratorConfig
from turms.plugins.base import Plugin
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.objects import ObjectsPlugin, ObjectsPluginConfig
from turms.plugins.operations import OperationsPlugin
from turms.run import (
    build_schema_from_schema_type,
    generate_ast,
    generate_module_code,
    write_modules,
)

from .utils import parse_to_code

SCHEMA = """
"A vector"
type Vec { x: Float y: Float next: Vec }
type Query { vec: Vec other: Vec }
"""


def _generate(
    tmp_path: Path, split: bool = False, defer_build: bool = False, **files: str
) -> dict[str, str]:
    for name, source in files.items():
        (tmp_path / f"{name}.graphql").write_text(source)
    return generate_module_code(
        GeneratorConfig(
            documents=str(tmp_path / "*.graphql"), split=split, defer_build=defer_build
        ),
        build_schema(SCHEMA),
        plugins=[FragmentsPlugin(), OperationsPlugin()],
    )


def _run(tmp_path: Path, modules: dict[str, str], script: str) -> str:
    package = tmp_path / "api"
    write_modules({**modules, "__init__.py": ""}, str(package))
    done = subprocess.run(
        [sys.executable, "-c", f"from api.schema import *\n{script}"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture
def schema() -> GraphQLSchema:
    return build_schema(SCHEMA)


@pytest.mark.parametrize("split", [False, True])
def test_a_document_carries_exactly_the_fragments_it_needs(
    tmp_path: Path, split: bool, schema: GraphQLSchema
) -> None:
    """Also one whose name begins like another's, which used to be mixed up."""
    modules = _generate(
        tmp_path,
        split=split,
        a="fragment Vec on Vec { y }\nfragment Vec3_b on Vec { x next { ...Deep } }",
        b="fragment Deep on Vec { x }\nquery Q { vec { ...Vec3_b } }\n"
        "query R { other { ...Vec } }",
    )
    document = _run(tmp_path, modules, "print(Q.Meta.document)")
    assert not validate(schema, parse(document))
    assert [line for line in document.splitlines() if " on Vec" in line] == [
        "fragment Deep on Vec {",
        "fragment Vec3_b on Vec {",
    ]
    code = "".join(modules.values())
    assert code.count("fragment Deep on Vec") == 1
    assert code.count("A vector") == 3, "on each fragment, on no nested class"


def test_a_comment_ending_a_file_leaves_the_next_one_alone(tmp_path: Path) -> None:
    modules = _generate(
        tmp_path, a="fragment V on Vec { x } # done", b="query Q { vec { ...V } }"
    )
    assert "class Q(" in modules["schema.py"]

    sdl = tmp_path / "sdl"
    sdl.mkdir()
    (sdl / "a.gql").write_text("type Query { a: B } # done")
    (sdl / "b.gql").write_text("type B { a: Int }")
    assert build_schema_from_schema_type(str(sdl / "*.gql")).get_type("B")


@pytest.mark.parametrize("split", [False, True])
def test_a_deferred_model_builds_on_first_use(tmp_path: Path, split: bool) -> None:
    modules = _generate(
        tmp_path,
        split=split,
        defer_build=True,
        a="fragment V on Vec { x next { y } }\nquery Q { vec { ...V } }",
    )
    assert "model_rebuild()" not in "".join(modules.values())
    out = _run(
        tmp_path,
        modules,
        "print(Q.__pydantic_complete__)\n"
        "print(Q.model_validate({'vec': {'x': 1, 'next': None}}).vec.x)\n"
        "print(Q.__pydantic_complete__, Q.Arguments.model_config['defer_build'])",
    )
    assert out.split() == ["False", "1.0", "True", "True"]


def test_a_model_shares_the_models_it_nests(tmp_path: Path) -> None:
    """Pydantic copies a nested model that is not built yet, also in a cycle."""
    modules = _generate(
        tmp_path,
        defer_build=True,
        a="fragment V on Vec { x next { y } }\nquery Q { vec { ...V } }",
    )
    out = _run(
        tmp_path,
        modules,
        "Q.model_rebuild()\n"
        "print(V.__pydantic_complete__, 'Prebuilt' in repr(Q.__pydantic_validator__))\n"
        "from api.schema import _DeferredModel\n"
        "class A(_DeferredModel):\n    b: 'B | None' = None\n"
        "class B(_DeferredModel):\n    a: A\n"
        "print(A.model_validate({'b': {'a': {'b': None}}}).b.a.b, B(a=A()).a.b)",
    )
    assert out.split() == ["True", "True", "None", "None"]


def test_a_base_of_ones_own_decides_when_it_builds() -> None:
    """Such classes are rebuilt as ever, and only who asked for defer_build is told."""
    schema = build_schema("type Query { a: A } type A { b: B } type B { a: A }")
    said: list[str] = []

    def log(message: str, level: str = "INFO") -> None:
        said.append(message)

    def generate(config: GeneratorConfig) -> str:
        own = ObjectsPluginConfig(object_bases=["mocks.ExtraArg"])
        plugins: list[Plugin] = [ObjectsPlugin(config=own)]
        return parse_to_code(generate_ast(config, schema, plugins=plugins, log=log))

    assert "A.model_rebuild()" in generate(GeneratorConfig())
    assert not said
    generate(GeneratorConfig(defer_build=True))
    assert "defer_build changes nothing" in said[0]


def test_the_meta_of_a_fragment_is_one_of_the_fragment_it_spreads(
    tmp_path: Path,
) -> None:
    modules = _generate(
        tmp_path,
        a="fragment Point on Vec { x } fragment Full on Vec { ...Point y }"
        " query Get { vec { ...Full } }",
    )
    out = _run(
        tmp_path,
        modules,
        "print(issubclass(Full.Meta, Point.Meta), Full.Meta.name, Point.Meta.name)",
    )
    assert out.split() == ["True", "Full", "Point"]
