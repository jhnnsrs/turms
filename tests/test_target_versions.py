"""What turms generates runs on the python it is generated for.

Each target gets the output of every plugin, for a schema that has a bit of everything.
The host runs what is for itself or an older python, and uv lends the other interpreters:
python 3.9 is a target, and none that turms itself runs on.
"""

import ast
import shutil
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest

from turms.config import GeneratorConfig, PythonVersion, parse_python_version
from turms.plugins.base import Plugin
from turms.plugins.client import ClientPlugin, ClientPluginConfig
from turms.plugins.enums import EnumsPlugin
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.inputs import InputsPlugin, InputsPluginConfig
from turms.plugins.operations import OperationsPlugin
from turms.plugins.strawberry import StrawberryPlugin, StrawberryPluginConfig
from turms.run import generate_module_code, write_modules
from turms.stylers.capitalize import CapitalizeStyler
from turms.stylers.snake_case import SnakeCaseStyler

from .spec import client_plugins, object_plugins, valid_schema
from .utils import mocks_code

SDL = """
directive @oneOf on INPUT_OBJECT

scalar When
enum Colour { RED BLUE @deprecated(reason: "faded") None }

"What to look for"
input Filter { colour: Colour = RED, AND: [Filter!], limit: Int = 3, when: When, names: [[String!]] = [["a"]] }
input Pick @oneOf { id: ID, name: String }

interface Animal { id: ID!, friends(first: Int = 2): [Animal!] }
type Cat implements Animal { id: ID!, friends(first: Int = 2): [Animal!], colour: Colour, born: When, old: Int @deprecated }
type Dog implements Animal { id: ID!, friends(first: Int = 2): [Animal!], owner: Person }
type Person { name: String!, pets: [Pet!]! }
union Pet = Cat | Dog

type Query { animals(filter: Filter, limit: Int = 3): [Animal!]!, pet(pick: Pick!): Pet }
type Mutation { rename(id: ID!, name: String = "x"): Animal }
type Subscription { born: Pet }
"""

DOCUMENT = """
fragment ACat on Cat { id colour born friends(first: 1) { id } }
fragment AnAnimal on Animal { id ...ACat ... on Dog { owner { name pets { ...ACat } } } }
query Animals($filter: Filter, $limit: Int = 3) { animals(filter: $filter, limit: $limit) { ...AnAnimal } }
query APet($pick: Pick!) { pet(pick: $pick) { ... on Dog { id } ...ACat } }
mutation Rename($id: ID!, $name: String) { rename(id: $id, name: $name) { id } }
subscription Born { born { ...ACat } }
"""

BUILD = """
base = pydantic.BaseModel
for model in list(vars(api).values()):
    if isinstance(model, type) and issubclass(model, base) and model is not base:
        model.model_rebuild()
"""
USE_CLIENT = (
    BUILD
    + """
cat = {"__typename": "Cat", "id": "1", "colour": "BLUE", "born": "2026-12-25", "friends": None}
dog = {"__typename": "Dog", "id": "2", "owner": {"name": "a", "pets": [cat]}}
found = api.Animals.model_validate({"animals": [cat, dog]}).animals
assert found[0].born.year == 2026 and found[1].owner.pets[0].colour.value == "BLUE"
sent = api.Animals.Arguments.model_validate({"filter": {"AND": [{"limit": 1}]}})
assert sent.model_dump(mode="json", by_alias=True, exclude_unset=True) == {"filter": {"AND": [{"limit": 1}]}}
"""
)
USE_OBJECTS = (
    BUILD
    + """
assert api.Filter.model_validate({"AND": [{"colour": "RED"}]})
assert api.Cat.model_validate({"id": "1", "friends": None, "colour": None, "born": None, "old": 1})
"""
)
USE_STRAWBERRY = """
import strawberry
assert "union Pet" in str(strawberry.Schema(api.Query, mutation=api.Mutation, types=[api.Cat, api.Dog]))
"""


def _client_class() -> list[Plugin]:
    typed = InputsPluginConfig(typed_init=True)
    return [
        EnumsPlugin(),
        InputsPlugin(config=typed),
        FragmentsPlugin(),
        OperationsPlugin(),
        ClientPlugin(config=ClientPluginConfig(client_class="Api")),
    ]


def _strawberry() -> list[Plugin]:
    return [StrawberryPlugin(config=StrawberryPluginConfig(exact=True))]


#: By its name: the plugins, more configuration, and what to do with the module.
KINDS = {
    "client": (client_plugins, {}, USE_CLIENT),
    "eager": (client_plugins, {"defer_build": False}, USE_CLIENT),
    "split": (client_plugins, {"split": True}, USE_CLIENT),
    "lazy": (client_plugins, {"split": True, "lazy": True}, USE_CLIENT),
    "client_class": (
        _client_class,
        {
            "freeze": {"enabled": True},
            "options": {"enabled": True, "alias_mode": "split"},
        },
        USE_CLIENT,
    ),
    "objects": (object_plugins, {}, USE_OBJECTS),
    "strawberry": (_strawberry, {"skip_forwards": True}, USE_STRAWBERRY),
}
STYLES = ("auto", "legacy")
TARGETS = get_args(PythonVersion)


def _write(folder: Path, target: str) -> None:
    """A package for each kind and style, and ``main.py``, which uses them all."""
    (folder / "document.graphql").write_text(DOCUMENT)
    (folder / "mocks.py").write_text(mocks_code)
    main = "import importlib\nimport pydantic\n"
    for kind, (plugins, config, use) in KINDS.items():
        if kind == "strawberry" and target == "3.9":
            continue  # strawberry itself needs 3.10
        for style in STYLES:
            modules = generate_module_code(
                GeneratorConfig.model_validate(
                    {
                        "documents": str(folder / "document.graphql"),
                        "scalar_definitions": {"When": "datetime.date"},
                        "min_python_version": target,
                        "type_annotation_style": style,
                        **config,
                    }
                ),
                valid_schema(SDL),
                plugins=plugins(),
                stylers=[CapitalizeStyler(), SnakeCaseStyler()]
                if kind == "client_class"
                else [],
            )
            package = f"{kind}_{style}"
            write_modules({**modules, "__init__.py": ""}, str(folder / package))
            main += f"api = importlib.import_module('{package}.schema')\n{use}"
            main += f"print('{package}')\n"
    (folder / "main.py").write_text(main)


def _packages(target: str) -> list[str]:
    kinds = [kind for kind in KINDS if (kind, target) != ("strawberry", "3.9")]
    return [f"{kind}_{style}" for kind in kinds for style in STYLES]


def _run(folder: Path, *python: str) -> list[str]:
    done = subprocess.run(
        [*python, "main.py"], cwd=folder, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


@pytest.mark.parametrize("target", TARGETS)
def test_the_code_has_only_syntax_of_its_target(tmp_path: Path, target: str) -> None:
    _write(tmp_path, target)
    major, minor = parse_python_version(target)
    for file in tmp_path.rglob("*.py"):
        ast.parse(
            file.read_text(encoding="utf-8"), str(file), feature_version=(major, minor)
        )


@pytest.mark.parametrize("target", TARGETS)
def test_the_code_runs_on_the_host(tmp_path: Path, target: str) -> None:
    if parse_python_version(target) > sys.version_info[:2]:
        pytest.skip("for a newer python than this one")
    _write(tmp_path, target)
    assert _run(tmp_path, sys.executable) == _packages(target)


@pytest.mark.network
@pytest.mark.parametrize("target", TARGETS)
def test_the_code_runs_on_its_target(tmp_path: Path, target: str) -> None:
    """uv downloads the interpreter and pydantic if it has to."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    _write(tmp_path, target)
    needs = ["--with", "pydantic"]
    if target != "3.9":
        needs += ["--with", "strawberry-graphql"]
    python = [uv, "run", "--quiet", "--no-project", "--isolated", "--python", target]
    assert _run(tmp_path, *python, *needs, "python") == _packages(target)
