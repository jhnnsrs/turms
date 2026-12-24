"""Runs what turms generates for a small schema and document, both checked to be valid."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from graphql import (
    GraphQLSchema,
    OperationType,
    build_schema,
    parse,
    validate,
    validate_schema,
)

from turms.config import GeneratorConfig
from turms.plugins.base import Plugin
from turms.plugins.enums import EnumsPlugin
from turms.plugins.fragments import FragmentsPlugin
from turms.plugins.funcs import FuncsPlugin, FuncsPluginConfig, FunctionDefinition
from turms.plugins.input_funcs import InputFuncsPlugin
from turms.plugins.inputs import InputsPlugin
from turms.plugins.objects import ObjectsPlugin
from turms.plugins.operations import OperationsPlugin
from turms.run import generate_ast
from turms.stylers.base import Styler
from turms.stylers.capitalize import CapitalizeStyler
from turms.stylers.snake_case import SnakeCaseStyler

from .utils import unit_test_with


def valid_schema(sdl: str) -> GraphQLSchema:
    schema = build_schema(sdl)
    assert not validate_schema(schema)
    return schema


def client_plugins() -> list[Plugin]:
    functions = [
        FunctionDefinition(type=OperationType.QUERY, use="mocks.query"),
        FunctionDefinition(type=OperationType.MUTATION, use="mocks.query"),
        FunctionDefinition(type=OperationType.SUBSCRIPTION, use="mocks.subscribe"),
    ]
    return [
        EnumsPlugin(),
        InputsPlugin(),
        FragmentsPlugin(),
        OperationsPlugin(),
        FuncsPlugin(config=FuncsPluginConfig(definitions=functions)),
    ]


def object_plugins() -> list[Plugin]:
    return [EnumsPlugin(), InputsPlugin(), ObjectsPlugin(), InputFuncsPlugin()]


def run_client(
    sdl: str,
    document: str,
    check: str,
    styled: bool = False,
    plugins: list[Plugin] | None = None,
    **config: Any,
) -> None:
    """Generate a client for ``document`` and run ``check`` in its module."""
    schema = valid_schema(sdl)
    assert not validate(schema, parse(document))
    with TemporaryDirectory() as folder:
        Path(folder, "document.graphql").write_text(document)
        config["documents"] = f"{folder}/*.graphql"
        _run(schema, plugins or client_plugins(), check, styled, config)


def run_objects(sdl: str, check: str, styled: bool = False, **config: Any) -> None:
    """Generate the classes of the types of a schema and run ``check`` in their module."""
    _run(valid_schema(sdl), object_plugins(), check, styled, config)


def _run(
    schema: GraphQLSchema,
    plugins: list[Plugin],
    check: str,
    styled: bool,
    config: dict[str, Any],
) -> None:
    stylers: list[Styler] = [CapitalizeStyler(), SnakeCaseStyler()] if styled else []
    unit_test_with(
        generate_ast(GeneratorConfig(**config), schema, plugins, stylers), check
    )
