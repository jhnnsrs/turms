"""``typed_init``: what a type checker accepts for an input is what its validators do."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from graphql import build_ast_schema, parse

from turms.config import FreezeConfig, GeneratorConfig, OptionsConfig, PythonType
from turms.errors import GenerationError
from turms.plugins.inputs import InputsPlugin, InputsPluginConfig
from turms.run import generate_ast
from turms.stylers.default import DefaultStyler
from turms.stylers.snake_case import SnakeCaseStyler

from .utils import parse_to_code

SDL = """
directive @unionElementOf(union: String!, discriminator: String!, key: String!) repeatable on INPUT_OBJECT

input LaserInput @unionElementOf(union: "PartInput", discriminator: "kind", key: "LASER") {
    kind: String! = "LASER"
    madeBy: String!
    after: LaterInput
}

input PartInput { kind: String! }

input PathInput {
    parts: [LaserInput!]!
    anchors: [LaterInput!]! = []
}

input LaterInput { size: Int! }

type Query { hello(path: PathInput): String }
""" + "\n".join(
    # As many as a real schema has: a checker gives up on a module with too many branches.
    f"input Filler{n}Input {{ name: String! }}"
    for n in range(800)
)

USE = """
LaserInput(made_by=Path("a"), after=LaterInput(size=1))
PathInput(parts=[LaserInput(made_by=Path("a"))], anchors=Path("b"))
exact: tuple[LaserInput, ...] = PathInput(parts=[]).parts
PathInput(parts=[])
PathInput(parts=[], anchors=None)  # refused
LaterInput(size=Path("a"))  # refused
LaserInput(made_by=1)  # refused
"""


def _generate(**inputs: object) -> str:
    return parse_to_code(
        generate_ast(
            GeneratorConfig(
                freeze=FreezeConfig(enabled=True),
                options=OptionsConfig(enabled=True, alias_mode="split"),
                coercible_scalars={"String": PythonType("pathlib.Path")},
            ),
            build_ast_schema(parse(SDL)),
            stylers=[DefaultStyler()],
            plugins=[
                InputsPlugin(
                    config=InputsPluginConfig.model_validate(
                        {"skip_unreferenced": False, **inputs}
                    )
                )
            ],
        )
    )


def test_a_checker_takes_what_the_maps_say(tmp_path: Path) -> None:
    code = _generate(
        typed_init=True, coercible_fields={"PathInput.anchors": "pathlib.Path"}
    )
    assert "made_by: str" in code  # the field itself stays exact
    module = tmp_path / "generated.py"
    module.write_text(code + USE)
    exec(compile(code, str(module), "exec"), {"__name__": "generated"})

    found = subprocess.run(
        [sys.executable, "-m", "basedpyright", "--level", "error", str(module)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    assert "too complex" not in found
    first = len(code.splitlines())
    refused = {
        first + at for at, line in enumerate(USE.splitlines()) if "refused" in line
    }
    reported = {
        int(line.split("generated.py:")[1].split(":")[0])
        for line in found.splitlines()
        if "generated.py:" in line and "error" in line
    }
    assert {at for at in reported if at >= first} == refused, found


def test_a_field_the_schema_lacks_is_refused() -> None:
    with pytest.raises(GenerationError, match=r"PathInput\.nope"):
        _generate(typed_init=True, coercible_fields={"PathInput.nope": "pathlib.Path"})


@pytest.mark.parametrize("alias_mode", ["split", "single"])
def test_names_a_signature_cannot_spell(alias_mode: str) -> None:
    """`self`, a keyword and two names styled into one still give a working module."""
    sdl = """
    input AInput { self: ID from: ID! }
    input BInput { distinct: ID DISTINCT: ID }
    input CInput { signatureOnly: ID next: AInput }
    type Query { hello(b: BInput): String }
    """
    code = parse_to_code(
        generate_ast(
            GeneratorConfig(
                options=OptionsConfig.model_validate({"alias_mode": alias_mode}),
                coercible_scalars={"ID": PythonType("pathlib.Path")},
            ),
            build_ast_schema(parse(sdl)),
            stylers=[DefaultStyler(), SnakeCaseStyler()],
            plugins=[
                InputsPlugin(
                    config=InputsPluginConfig(skip_unreferenced=False, typed_init=True)
                )
            ],
        )
    )
    module: dict[str, Any] = {"__name__": "generated"}
    exec(compile(code, "generated", "exec"), module)
    made = module["CInput"].model_validate({"next": {"from": "a", "self": "b"}})
    assert made.model_dump(by_alias=True, exclude_unset=True) == {
        "next": {"from": "a", "self": "b"}
    }
