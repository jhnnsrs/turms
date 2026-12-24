import ast
from collections.abc import Sequence
from typing import ClassVar

from graphql import GraphQLSchema
from graphql.type.definition import (
    GraphQLEnumType,
)
from pydantic import Field
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig
from turms.errors import GenerationError
from turms.names import member_name
from turms.plugins.base import Plugin, PluginConfig
from turms.referencer import create_reference_registry_from_documents
from turms.registry import ClassRegistry
from turms.utils import parse_documents


class EnumsPluginsError(GenerationError):
    pass


class EnumsPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(env_prefix="TURMS_PLUGINS_ENUMS_")
    type: str = "turms.plugins.enums.EnumsPlugin"
    skip_underscore: bool = False
    skip_double_underscore: bool = True
    skip_unreferenced: bool = True
    prepend: str = ""
    append: str = ""


def generate_enums(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: EnumsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.ClassDef]:
    tree: list[ast.ClassDef] = []

    enum_types = {
        key: value
        for key, value in client_schema.type_map.items()
        if isinstance(value, GraphQLEnumType)
    }

    if plugin_config.skip_unreferenced and (config.documents or config.gql_sources):
        ref_registry = create_reference_registry_from_documents(
            client_schema, parse_documents(client_schema, config.documents, config)
        )
    else:
        ref_registry = None

    for key, type in enum_types.items():
        if key in registry.external_module_map:
            # Another project owns it; referencing it will import it.
            continue

        if ref_registry and key not in ref_registry.enums:
            continue

        if plugin_config.skip_underscore and key.startswith("_"):
            continue

        if plugin_config.skip_double_underscore and key.startswith("__"):
            continue

        classname = registry.generate_enum(key)

        fields: list[ast.stmt] = (
            [ast.Expr(value=ast.Constant(value=type.description))]
            if type.description
            else [ast.Expr(value=ast.Constant(value="No documentation"))]
        )

        for value_key, value in type.values.items():
            if isinstance(value.value, str):
                servalue = value.value
            else:
                servalue = value.value.value

            assign = ast.Assign(
                targets=[ast.Name(id=member_name(value_key), ctx=ast.Store())],
                value=ast.Constant(value=servalue),
            )

            potential_comment = (
                value.description
                if not value.deprecation_reason
                else f"DEPRECATED: {value.description}"
            )

            if potential_comment:
                fields += [
                    assign,
                    ast.Expr(value=ast.Constant(value=potential_comment)),
                ]

            else:
                fields += [assign]

        # `class X(str, Enum)` inherits Enum.__str__, so `str(X.A)` is "X.A" and
        # f"{X.A}" renders "X.A" rather than the value -- the wart that
        # enum.StrEnum was added to fix. Restoring str's own __str__ gives
        # StrEnum semantics on every supported python version, and matters
        # because a value that reaches a log line, an f-string or a dict key
        # should read as the wire value the enum stands for.
        if "str" in type.values:
            registry.register_import("builtins")
        fields.append(
            ast.Assign(
                targets=[ast.Name(id="__str__", ctx=ast.Store())],
                value=nodes.parsed(
                    # A member may have that name
                    "builtins.str.__str__" if "str" in type.values else "str.__str__"
                ),
                lineno=1,
            )
        )

        tree.append(
            ast.ClassDef(
                classname,
                bases=[
                    ast.Name(id="str", ctx=ast.Load()),
                    ast.Name(id="Enum", ctx=ast.Load()),
                ],
                decorator_list=[],
                keywords=[],
                body=fields,
                type_params=[],
            )
        )

    return tree


class EnumsPlugin(Plugin):
    """The Enum plugin generates python enums from the GraphQL schema.

    It does not need documents but generates every enum from the loaded schema.

    By providing a config, you can skip enums that start with an underscore and
    prepend and append strings to the generated enums."""

    module: ClassVar[str | None] = "enums"
    config: EnumsPluginConfig = Field(default_factory=EnumsPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> Sequence[ast.AST]:
        enums = generate_enums(client_schema, config, self.config, registry)
        if enums:
            # Only when an enum is emitted: an unused import fails the
            # generated module's lint (F401).
            registry.register_import("enum.Enum")
        return enums
