"""``split``: the generated code as several modules, and the warning that asks for it."""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

import pytest
from graphql import OperationType, build_ast_schema, parse
from pydantic import ValidationError

from turms.config import GeneratorConfig, LogFunction, print_logger
from turms.errors import GenerationError
from turms.plugins.enums import EnumsPlugin, EnumsPluginConfig
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.funcs import (
    FuncsPlugin,
    FuncsPluginConfig,
    FunctionDefinition,
)
from turms.plugins.inputs import InputsPlugin
from turms.plugins.operations import OperationsPlugin
from turms.run import generate_code, generate_module_code, write_modules
from turms.split import BY_USE, FLOW_LIMIT, assign_module, flow_steps, split_tree

SCHEMA = """
enum Colour { RED BLUE ID }

input CatFilter { colour: Colour, not: CatFilter, limit: Int = 3 }

type Cat { id: ID!, colour: Colour, friend: Cat }

type Query { cats(filter: CatFilter): [Cat!]! }
"""

DOCUMENTS = """
fragment ACat on Cat { id colour friend { id } }

query Cats($filter: CatFilter) { cats(filter: $filter) { ...ACat } }
"""


def parse_python(source: str) -> list[ast.stmt]:
    return ast.parse(source).body


def _modules(
    tmp_path: Path,
    schema: str = SCHEMA,
    log: LogFunction = print_logger,
    **config: Any,  # noqa: ANN401 - whatever the config takes
) -> dict[str, str]:
    documents = tmp_path / "documents.graphql"
    documents.write_text(DOCUMENTS)
    plugins = [
        EnumsPlugin(config=EnumsPluginConfig(skip_unreferenced=False)),
        InputsPlugin(),
        FragmentsPlugin(),
        OperationsPlugin(),
        FuncsPlugin(
            config=FuncsPluginConfig(
                definitions=[
                    FunctionDefinition(
                        type=OperationType.QUERY, use="mocks.query", is_async=False
                    )
                ]
            )
        ),
    ]
    return generate_module_code(
        GeneratorConfig(documents=str(documents), **config),
        build_ast_schema(parse(schema)),
        plugins=plugins,
        log=log,
    )


def _run(tmp_path: Path, modules: dict[str, str], script: str) -> str:
    (tmp_path / "mocks.py").write_text("def query(model, variables): ...\n")
    package = tmp_path / "api"
    write_modules(modules, str(package))
    done = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_everything_is_in_one_module_unless_split(tmp_path: Path) -> None:
    assert list(_modules(tmp_path)) == ["schema.py"]


def test_a_class_is_written_with_what_alone_uses_it(tmp_path: Path) -> None:
    modules = _modules(tmp_path, split=True)

    assert "class Colour(" in modules["_schema/enums.py"]
    # only the query uses the filter and the fragment
    assert "class CatFilter(" in modules["_schema/cats.py"]
    assert "class ACat(" in modules["_schema/cats.py"]
    assert "def cats(" in modules["schema.py"]
    assert not any("class " in line for line in modules["schema.py"].splitlines())


def test_what_several_use_has_a_module_and_what_needs_each_other_shares_one() -> None:
    tree = parse_python(
        "class A:\n    b: 'B'\nclass B:\n    a: 'A'\n"
        "class One:\n    a: A\nBoth = One | A\n'Either of them'\n"
        "class Two:\n    b: B\nB.model_rebuild()\n"
    )
    assign_module(tree[:6], BY_USE)
    modules = split_tree(tree, "schema")

    assert set(modules) == {
        "schema",
        "_schema/__init__",
        "_schema/a",
        "_schema/both",
        "_schema/two",
    }
    assert "Either of them" in ast.unparse(ast.Module(modules["_schema/both"], []))
    shared = ast.unparse(ast.Module(modules["_schema/a"], []))
    assert "class B" in shared and "B.model_rebuild()" in shared


def test_a_name_defined_twice_means_to_each_class_what_it_did() -> None:
    same = "class A:\n    a: int\n"
    other = "class A:\n    b: int\n"
    uses = "class One:\n    a: A\nclass Two:\n    a: A\n"

    once = parse_python(same + same + uses)
    assign_module(once, BY_USE)
    assert len(split_tree(once, "schema")["_schema/a"]) == 1

    differing = parse_python(same + uses + other + "class Three:\n    a: A\n")
    assign_module(differing, BY_USE)
    modules = split_tree(differing, "schema")
    assert set(modules) == {"schema", "_schema/__init__", "_schema/a"}


def test_file_names_do_not_collide() -> None:
    tree = parse_python("class Import: ...\nclass CatID: ...\nclass CatId: ...\n")
    assign_module(tree, BY_USE)
    assert {"_schema/import_", "_schema/cat_id", "_schema/cat_id_2"} <= set(
        split_tree(tree, "schema")
    )


def test_a_module_imports_only_what_it_uses(tmp_path: Path) -> None:
    modules = _modules(tmp_path, split=True)

    # RED, BLUE and ID are assigned there, not read
    assert "pydantic" not in modules["_schema/enums.py"]
    assert "from .enums import Colour\n" in modules["_schema/cats.py"]


@pytest.mark.parametrize("lazy", [False, True])
def test_the_split_modules_work_as_the_one_did(tmp_path: Path, lazy: bool) -> None:
    script = """
import json
from api.schema import ACat, CatFilter, Cats, Colour, cats
filter = CatFilter(colour=Colour.RED, **{"not": {"colour": "BLUE"}})
found = Cats(cats=[{"id": "1", "colour": "ID", "friend": {"id": "2"}}])
assert isinstance(found.cats[0], ACat)
print(json.dumps([filter.model_dump(mode="json"), found.model_dump(mode="json")]))
"""
    one = tmp_path / "one"
    several = tmp_path / "several"
    one.mkdir()
    several.mkdir()

    together = _run(one, _modules(one), script)
    assert json.loads(together)[1]["cats"][0]["friend"]["id"] == "2"
    split = _modules(several, split=True, lazy=lazy)
    assert _run(several, split, script) == together


def test_lazy_loads_a_module_when_something_of_it_is_used(tmp_path: Path) -> None:
    script = """
import sys
import api.schema as schema
loaded = lambda: "api._schema.cats" in sys.modules
print(loaded(), "Cats" in dir(schema), hasattr(schema, "Dogs"), loaded())
try:
    schema.cats()  # the function loads the classes it needs
except AttributeError:
    pass  # the mocked executor returns nothing
print(loaded(), schema.Cats.__name__)
"""
    out = _run(tmp_path, _modules(tmp_path, split=True, lazy=True), script)
    assert out.split() == ["False", "True", "False", "False", "True", "Cats"]


def test_a_type_checker_sees_no_difference_with_lazy(tmp_path: Path) -> None:
    write_modules(_modules(tmp_path, split=True, lazy=True), str(tmp_path / "api"))
    (tmp_path / "use.py").write_text(
        "from api.schema import CatFilter, Cats, Colour, Dogs\n"
        "reveal_type(CatFilter().colour)\nreveal_type(Colour.RED)\n"
    )
    done = subprocess.run(
        [sys.executable, "-m", "basedpyright", "use.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert '"Dogs" is unknown import symbol' in done.stdout
    assert "Colour | None" in done.stdout
    assert "Literal[Colour.RED]" in done.stdout


def test_lazy_needs_split() -> None:
    with pytest.raises(ValidationError, match="split: true"):
        GeneratorConfig(lazy=True)


def test_a_new_run_clears_the_package_and_only_its_own(tmp_path: Path) -> None:
    modules = _modules(tmp_path, split=True)
    api = tmp_path / "api"
    write_modules({**modules, "_schema/gone.py": ""}, str(api))
    write_modules(modules, str(api))
    assert not (api / "_schema" / "gone.py").exists()
    assert (api / "_schema" / "cats.py").exists()

    (api / "_schema" / "__init__.py").write_text("")
    with pytest.raises(GenerationError, match="did not write"):
        write_modules(modules, str(api))
    assert (api / "_schema" / "cats.py").exists()


def test_modules_that_need_each_other_are_refused() -> None:
    tree = parse_python("class A:\n    b: 'B'\n") + parse_python("class B(A): ...\n")
    assign_module(tree[:1], "first")
    assign_module(tree[1:], "second")

    with pytest.raises(GenerationError, match="first, second"):
        split_tree(tree, "schema")


def test_the_merge_processor_cannot_split(tmp_path: Path) -> None:
    with pytest.raises(GenerationError, match="MergeProcessor"):
        _modules(
            tmp_path,
            split=True,
            processors=[{"type": "turms.processors.merge.MergeProcessor"}],
        )


def test_steps_are_counted_in_class_bodies_and_not_in_functions() -> None:
    # the class, a field with a value and its call; the def alone
    assert flow_steps(parse_python("class A:\n    b: int = Field(1)\n")) == 4
    assert flow_steps(parse_python("def f():\n    a = g()\n    b = g()\n")) == 1


def _large_schema(enums: int) -> str:
    return SCHEMA + "".join(
        f"enum E{i} {{ {' '.join(f'V{v}' for v in range(100))} }}\n"
        for i in range(enums)
    )


def test_a_module_too_large_to_be_followed_is_warned_about(tmp_path: Path) -> None:
    said: list[str] = []

    def log(
        message: str,
        level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO",
    ) -> None:
        if level == "WARNING":
            said.append(message)

    _modules(tmp_path, log=log)
    assert said == []

    _modules(tmp_path, _large_schema(FLOW_LIMIT // 100), log=log)
    assert len(said) == 1
    assert "split: true" in said[0]


@pytest.mark.parametrize(
    "classes, steps_below, seen",
    [(400, True, "Literal[Colour.RED]"), (900, False, "Literal['RED']")],
)
def test_past_the_limit_a_type_checker_loses_the_enums(
    tmp_path: Path, classes: int, steps_below: bool, seen: str
) -> None:
    """What the warning says, and that it is said at the size where it happens."""
    fields = "".join(f"    f{i}: int = Field(default={i})\n" for i in range(18))
    source = (
        "from enum import Enum\nfrom pydantic import BaseModel, Field\n"
        "class Colour(str, Enum):\n    RED = 'RED'\n"
    ) + "".join(f"class C{i}(BaseModel):\n{fields}" for i in range(classes))
    (tmp_path / "schema.py").write_text(source)
    (tmp_path / "use.py").write_text(
        "from schema import Colour\nreveal_type(Colour.RED)\n"
    )
    done = subprocess.run(
        [sys.executable, "-m", "basedpyright", "use.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert (flow_steps(parse_python(source)) <= FLOW_LIMIT) is steps_below
    assert seen in done.stdout


def test_generate_code_is_the_module_everything_is_imported_from(
    tmp_path: Path,
) -> None:
    documents = tmp_path / "documents.graphql"
    documents.write_text(DOCUMENTS)
    code = generate_code(
        GeneratorConfig(documents=str(documents), split=True),
        build_ast_schema(parse(SCHEMA)),
        plugins=[EnumsPlugin()],
    )
    assert code == "from ._schema.enums import Colour as Colour"
