"""Tests for the custom ``unionElementOf`` directive (discriminated input unions).

Mirrors the mikro pattern: lean member inputs annotated with the repeatable
``@unionElementOf(union, discriminator, key)`` directive, and placeholder input
types that get replaced by an ``Annotated[Union[...], Field(discriminator=...)]``
alias. The injected ``Literal`` discriminator must survive the proxy contract's
``dict(by_alias=True, exclude_unset=True)`` dump, because the server requires it.
"""

import ast
from pathlib import Path

import pytest
from graphql import parse

from turms.config import GeneratorConfig, PythonType
from turms.errors import GenerationError
from turms.plugins.inputs import InputsPlugin, InputsPluginConfig
from turms.plugins.objects import ObjectsPlugin
from turms.plugins.operations import OperationsPlugin
from turms.run import build_ast_schema, generate_ast
from turms.stylers.default import DefaultStyler

from .utils import unit_test_with

schema_sdl = """
directive @unionElementOf(union: String!, discriminator: String!, key: String!) repeatable on INPUT_OBJECT

input AffineTransformInput @unionElementOf(union: "TransformInput", discriminator: "kind", key: "AFFINE") @unionElementOf(union: "RelationInput", discriminator: "kind", key: "AFFINE") {
  affine: [[Float!]!]!
}

input ScaleTransformInput @unionElementOf(union: "TransformInput", discriminator: "kind", key: "SCALE") @unionElementOf(union: "RelationInput", discriminator: "kind", key: "SCALE") {
  scale: [Float!]!
}

input FieldTransformInput @unionElementOf(union: "TransformInput", discriminator: "kind", key: "FIELD") {
  field: ID!
}

input TransformInput {
  kind: String!
  scale: [Float!]
  affine: [[Float!]!]
  field: ID
}

input RelationInput {
  kind: String!
  scale: [Float!]
  affine: [[Float!]!]
}

input CreateTransformationInput {
  name: String
  transform: TransformInput!
  relation: RelationInput
}

type Transformation {
  id: ID!
}

type Query {
  hello: String
}

type Mutation {
  createTransformation(input: CreateTransformationInput!): Transformation
}
"""

operation = """
mutation CreateTransformation($input: CreateTransformationInput!) {
  createTransformation(input: $input) {
    id
  }
}
"""


def _generate(
    tmp_path: Path, sdl: str = schema_sdl, inputs: InputsPlugin | None = None
) -> list[ast.AST]:
    doc = tmp_path / "ops.graphql"
    doc.write_text(operation)

    config = GeneratorConfig(
        documents=str(tmp_path / "**/*.graphql"),
    )
    return generate_ast(
        config,
        build_ast_schema(parse(sdl)),
        stylers=[DefaultStyler()],
        plugins=[inputs or InputsPlugin(), ObjectsPlugin(), OperationsPlugin()],
    )


def test_members_and_discriminated_union(tmp_path: Path) -> None:
    """Members get an injected Literal discriminator, the placeholder becomes a
    discriminated union, and repeatable directives put a member in two unions."""
    generated_ast = _generate(tmp_path)

    unit_test_with(
        generated_ast,
        """
        # The placeholder is an Annotated alias, not a class.
        assert not isinstance(TransformInput, type)
        assert not isinstance(RelationInput, type)

        # Discriminated validation from a dict picks the right member.
        parsed = CreateTransformationInput(transform={'kind': 'SCALE', 'scale': [2.0]})
        assert isinstance(parsed.transform, ScaleTransformInput), parsed.transform

        # A member of both unions is valid in both positions.
        both = CreateTransformationInput(
            transform=AffineTransformInput(affine=[[1.0]]),
            relation=AffineTransformInput(affine=[[1.0]]),
        )
        assert both.relation.kind == 'AFFINE'

        # FieldTransformInput is only a TransformInput member.
        CreateTransformationInput(transform=FieldTransformInput(field='1'))
        try:
            CreateTransformationInput(
                transform=FieldTransformInput(field='1'),
                relation=FieldTransformInput(field='1'),
            )
        except Exception:
            pass
        else:
            raise AssertionError('FieldTransformInput must not validate as RelationInput')
        """,
    )


def test_a_shorthand_for_a_member(tmp_path: Path) -> None:
    """It is turned into the member before the tag is looked for, wherever the union stands."""
    config = InputsPluginConfig(
        union_coercions={"TransformInput": PythonType("tests.utils.scale_of")}
    )
    unit_test_with(
        _generate(tmp_path, inputs=InputsPlugin(config=config)),
        """
        made = CreateTransformationInput(transform=2.0)
        assert made == CreateTransformationInput(transform=ScaleTransformInput(scale=[2.0]))
        wire = made.dict(by_alias=True, exclude_unset=True)
        assert wire == {'transform': {'kind': 'SCALE', 'scale': [2.0]}}, wire

        # The other union takes its members only.
        try:
            CreateTransformationInput(transform=2.0, relation=2.0)
        except Exception:
            pass
        else:
            raise AssertionError('RelationInput has no shorthand')
        """,
    )


def test_a_shorthand_for_no_union_is_refused(tmp_path: Path) -> None:
    config = InputsPluginConfig(
        union_coercions={
            "CreateTransformationInput": PythonType("tests.utils.scale_of")
        }
    )
    with pytest.raises(GenerationError, match="no input is a @unionElementOf"):
        _generate(tmp_path, inputs=InputsPlugin(config=config))


def test_discriminator_survives_exclude_unset(tmp_path: Path) -> None:
    """The injected discriminator is never explicitly set by the caller, but the
    server requires it: it must survive an exclude_unset dump."""
    generated_ast = _generate(tmp_path)

    unit_test_with(
        generated_ast,
        """
        wire = CreateTransformationInput(
            transform=AffineTransformInput(affine=[[1.0, 2.0]])
        ).dict(by_alias=True, exclude_unset=True)
        assert wire == {'transform': {'kind': 'AFFINE', 'affine': [[1.0, 2.0]]}}, wire

        args = CreateTransformation.Arguments(
            input=CreateTransformationInput(transform=ScaleTransformInput(scale=[2.0]))
        ).dict(by_alias=True, exclude_unset=True)
        assert args == {'input': {'transform': {'kind': 'SCALE', 'scale': [2.0]}}}, args
        """,
    )


def test_missing_directive_argument_is_error(tmp_path: Path) -> None:
    # Declare the args as optional so graphql-core accepts the SDL and turms'
    # own validation is what rejects the incomplete directive.
    sdl = schema_sdl.replace(
        "directive @unionElementOf(union: String!, discriminator: String!, key: String!) repeatable on INPUT_OBJECT",
        "directive @unionElementOf(union: String, discriminator: String, key: String) repeatable on INPUT_OBJECT",
    ).replace(
        'input FieldTransformInput @unionElementOf(union: "TransformInput", discriminator: "kind", key: "FIELD") {',
        'input FieldTransformInput @unionElementOf(union: "TransformInput", discriminator: "kind") {',
    )
    with pytest.raises(GenerationError, match="needs 'union'"):
        _generate(tmp_path, sdl=sdl)


def test_discriminator_mismatch_is_error(tmp_path: Path) -> None:
    sdl = schema_sdl.replace(
        '@unionElementOf(union: "TransformInput", discriminator: "kind", key: "FIELD")',
        '@unionElementOf(union: "TransformInput", discriminator: "type", key: "FIELD")',
    )
    with pytest.raises(GenerationError, match="Discriminator mismatch"):
        _generate(tmp_path, sdl=sdl)


# --------------------------------------------------------------------------- #
# External unions: a union and its members come from the same place
# --------------------------------------------------------------------------- #

TRANSFORM_UNION = [
    "TransformInput",
    "RelationInput",
    "AffineTransformInput",
    "ScaleTransformInput",
    "FieldTransformInput",
]


def _generate_with_external(tmp_path: Path, include: list[str]) -> list[ast.AST]:
    doc = tmp_path / "ops.graphql"
    doc.write_text(operation)
    config = GeneratorConfig(
        documents=str(tmp_path / "**/*.graphql"),
        external_modules=[
            {"module": "transforms", "kinds": ["input"], "include": include}
        ],
    )
    return generate_ast(
        config,
        build_ast_schema(parse(schema_sdl)),
        stylers=[DefaultStyler()],
        plugins=[InputsPlugin(), ObjectsPlugin(), OperationsPlugin()],
    )


def test_an_external_union_imports_the_union_and_generates_none_of_its_members(
    tmp_path: Path,
) -> None:
    from turms.run import parse_asts_to_string

    generated = parse_asts_to_string(_generate_with_external(tmp_path, TRANSFORM_UNION))

    assert "class CreateTransformationInput(_DeferredModel)" in generated
    assert "from transforms import" in generated
    for name in TRANSFORM_UNION:
        assert f"class {name}(" not in generated
        assert f"{name} = Annotated" not in generated


def test_an_external_member_of_a_generated_union_is_refused(tmp_path: Path) -> None:
    with pytest.raises(GenerationError, match="must come from the same place"):
        _generate_with_external(tmp_path, ["ScaleTransformInput"])


def test_a_generated_member_of_an_external_union_is_refused(tmp_path: Path) -> None:
    with pytest.raises(GenerationError, match="must come from the same place"):
        _generate_with_external(tmp_path, ["TransformInput", "RelationInput"])


def test_types_only_a_member_names_are_generated(tmp_path: Path) -> None:
    """A member can narrow a field of the flat input to a type of its own."""
    sdl = schema_sdl.replace(
        "  field: ID!\n}",
        "  field: ID!\n  options: FieldOptionsInput\n}\n\ninput FieldOptionsInput {\n  inverse: Boolean\n}",
        1,
    )
    unit_test_with(
        _generate(tmp_path, sdl),
        """
        FieldTransformInput(field='1', options=FieldOptionsInput(inverse=True))
        """,
    )
