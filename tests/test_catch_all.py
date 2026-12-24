"""A member of an interface that the schema did not know when the code was generated."""

from pathlib import Path

from graphql import build_ast_schema, parse
from pydantic import BaseModel

from turms.config import GeneratorConfig
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.operations import OperationsPlugin
from turms.run import generate_code

SCHEMA = """
interface Pet { id: ID!, name: String }
type Cat implements Pet { id: ID!, name: String, lives: Int }
type Query { pet: Pet }
"""

DOCUMENTS = """
fragment Named on Pet { name }
fragment CatParts on Cat { lives }
fragment APet on Pet { id ...Named ...CatParts }

query GetPet { pet { ...APet } }
query GetNamed { pet { id ...Named ... on Cat { lives } } }
"""


def _classes(tmp_path: Path) -> dict[str, type[BaseModel]]:
    documents = tmp_path / "documents.graphql"
    documents.write_text(DOCUMENTS)
    code = generate_code(
        GeneratorConfig(documents=str(documents)),
        build_ast_schema(parse(SCHEMA)),
        plugins=[FragmentsPlugin(), OperationsPlugin()],
    )
    namespace: dict[str, type[BaseModel]] = {}
    exec(code, namespace)  # noqa: S102 - the code generated just above
    return namespace


def test_what_is_asked_of_the_interface_is_kept_of_an_unknown_member(
    tmp_path: Path,
) -> None:
    classes = _classes(tmp_path)

    for operation in ("GetPet", "GetNamed"):
        read = classes[operation].model_validate(
            {"pet": {"__typename": "Dog", "id": "1", "name": "Rex"}}
        )
        kept = read.model_dump()["pet"]
        assert kept == {"typename": "Dog", "id": "1", "name": "Rex"}


def test_a_known_member_is_still_its_own_class(tmp_path: Path) -> None:
    read = _classes(tmp_path)["GetPet"].model_validate(
        {"pet": {"__typename": "Cat", "id": "1", "name": "Tom", "lives": 9}}
    )
    assert read.model_dump()["pet"]["lives"] == 9
    assert type(getattr(read, "pet")).__name__ == "GetPetPetBaseCat"  # noqa: B009
