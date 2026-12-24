import glob
import json
from importlib import import_module
from typing import Any

from graphql import (
    get_introspection_query,
)
from pydantic import AnyHttpUrl

from turms.errors import GenerationError

IntrospectionResult = dict[str, Any]
DSLString = str


def import_class(module_path: str, class_name: str) -> Any:  # noqa: ANN401 - whatever the dotted path names
    """Import a module from a module_path and return the class"""
    module = import_module(module_path)
    return getattr(module, class_name)


def import_string(dotted_path: str) -> Any:  # noqa: ANN401 - whatever the dotted path names
    """
    Import a dotted module path and return the attribute/class designated by the
    last name in the path. Raise ImportError if the import failed. Simliar to
    djangos import_string, but without the cache.
    """

    try:
        module_path, class_name = dotted_path.rsplit(".", 1)
    except ValueError as err:
        raise ImportError(f"{dotted_path} doesn't look like a module path") from err

    try:
        return import_class(module_path, class_name)
    except AttributeError as err:
        raise ImportError(
            f"{module_path} does not define a {class_name} attribute/class"
        ) from err


def load_introspection_from_url(
    url: AnyHttpUrl, headers: dict[str, str] | None = None
) -> IntrospectionResult:
    """Introspect a GraphQL schema using introspection query

    Args:
        schema_url (str): The Schema url
        bearer_token (str, optional): A Bearer token. Defaults to None.

    Raises:
        GenerationError: An error occurred while generating the schema.

    Returns:
        dict: The introspection query response.
    """
    try:  # pragma: no cover
        import requests  # pragma: no cover
    except ImportError as e:  # pragma: no cover
        raise GenerationError(
            "The requests library is required to introspect a schema from a url"
        ) from e  # pragma: no cover

    jdata = json.dumps({"query": get_introspection_query()}).encode("utf-8")
    default_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        default_headers.update(headers)
    try:
        req = requests.post(url, data=jdata, headers=default_headers)  # type: ignore
        x = req.json()
    except Exception as e:
        raise GenerationError(f"Failed to fetch schema from {url}") from e
    if "errors" in x:  # pragma: no cover
        raise GenerationError(
            f"Failed to fetch schema from {url} Graphql error: {x['errors']}"
        )

    if "data" not in x:
        raise GenerationError(
            f"Failed to fetch schema from {url}. Did not receive data attripute: {x}"
        )

    return x["data"]


def load_dsl_from_url(
    url: AnyHttpUrl | str, headers: dict[str, str] | None = None
) -> DSLString:
    try:  # pragma: no cover
        import requests  # pragma: no cover
    except ImportError as e:  # pragma: no cover
        raise GenerationError(
            "The requests library is required to introspect a schema from a url"
        ) from e  # pragma: no cover

    default_headers: dict[str, str] = {}
    if headers:
        default_headers.update(headers)
    try:
        req = requests.get(url, headers=default_headers)  # type: ignore
        assert req.status_code == 200, "Incorrect status code"
        assert req.content, "No content"
        x = req.content.decode()
    except Exception as e:
        raise GenerationError(f"Failed to fetch schema from {url}") from e
    return x


def load_dsl_from_file(file_path: str) -> DSLString:
    """Load a GraphQL DSL file and return its content as a string"""
    with open(file_path, "rb") as f:
        return f.read().decode("utf-8-sig")


def load_introspection_from_file(file_path: str) -> IntrospectionResult:
    """Load a GraphQL introspection file and return its content as a string"""
    with open(file_path, "rb") as f:
        return json.loads(f.read().decode("utf-8-sig"))


ParseResult = tuple[DSLString | None, IntrospectionResult | None]


def load_dsl_from_glob(
    glob_string: str,
    allow_introspection: bool = True,
) -> DSLString:
    """Build a GraphQL schema from a glob string"""
    schema_glob = glob.glob(glob_string, recursive=True)
    schema_glob.sort()  # Ensure deterministic order
    if len(schema_glob) == 0:
        raise GenerationError(f"No files found for glob string {glob_string}")

    # Joined by a line break: a comment ending one file takes nothing of the next
    return "\n".join(load_dsl_from_file(file) for file in schema_glob)


def load_introspection_from_glob(
    glob_string: str,
) -> IntrospectionResult:
    schema_glob = glob.glob(glob_string, recursive=True)
    schema_glob.sort()  # Ensure deterministic order
    if len(schema_glob) == 0:
        raise GenerationError(f"No files found for glob string {glob_string}")

    if len(schema_glob) > 1:
        raise GenerationError(
            f"More than one file found for glob string {glob_string}. Introspection can only be loaded from one file."
        )

    return load_introspection_from_file(schema_glob[0])
