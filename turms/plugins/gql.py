"""``gql("...")``: one overload per string literal found under ``gql_sources``,
returning the class generated for it. List after the operations and fragments plugins.
"""

import ast

from graphql import (
    FragmentDefinitionNode,
    GraphQLSchema,
    OperationDefinitionNode,
    OperationType,
    parse,
)
from pydantic import Field
from pydantic_settings import SettingsConfigDict

from turms.config import GeneratorConfig
from turms.errors import GenerationError
from turms.gql import GqlLiteral, extract_gql_literals, module_of
from turms.plugins.base import Plugin, PluginConfig
from turms.registry import ClassRegistry

TABLE = "_GQL_DOCUMENTS"


class GqlPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(env_prefix="TURMS_PLUGINS_GQL_")
    type: str = "turms.plugins.gql.GqlPlugin"
    fallback: bool = False
    """Type an unknown string as a deprecated overload returning Any instead of a type error."""


def class_for(literal: GqlLiteral, registry: ClassRegistry) -> str:
    definitions = parse(literal.source).definitions
    operations = [d for d in definitions if isinstance(d, OperationDefinitionNode)]
    fragments = [d for d in definitions if isinstance(d, FragmentDefinitionNode)]

    if len(operations) == 1 and operations[0].name:
        maps = {
            OperationType.QUERY: registry.query_class_map,
            OperationType.MUTATION: registry.mutation_class_map,
            OperationType.SUBSCRIPTION: registry.subscription_class_map,
        }
        name, classes = operations[0].name.value, maps[operations[0].operation]
    elif not operations and len(fragments) == 1:
        name, classes = fragments[0].name.value, registry.fragment_class_map
    else:
        raise GenerationError(
            f"{literal.path}:{literal.line}: a gql string holds one named operation, or one fragment"
        )

    if name not in classes:
        raise GenerationError(
            f"{literal.path}:{literal.line}: no class for {name}; list the gql plugin after the operations and fragments plugins"
        )
    return classes[name]


def generate_gql(
    entries: list[tuple[str, str]],
    function: str,
    fallback: bool,
    registry: ClassRegistry,
) -> list[ast.stmt]:
    registry.register_import("typing.Any")
    table = ", ".join(f"{source!r}: {classname}" for source, classname in entries)
    message = "gql string not generated, run turms: "
    body = f"""
    try:
        return {TABLE}[source]
    except KeyError:
        raise LookupError({message!r} + repr(source[:60])) from None
"""
    code = f"{TABLE}: dict[str, Any] = {{{table}}}\n"

    signatures = [f"(source: Literal[{s!r}]) -> type[{c}]" for s, c in entries]
    if entries:
        registry.register_import("typing.Literal")

    deprecated = ""

    if fallback:
        registry.register_import("typing_extensions.deprecated")
        deprecated = f"@deprecated({'gql string not generated yet, run turms'!r})\n"
        if not entries:
            return ast.parse(
                f"{code}{deprecated}def {function}(source: str) -> Any:{body}"
            ).body
        signatures.append("(source: str) -> Any")
    elif not entries:
        # nothing generated: every call is a type error
        registry.register_import("typing.NoReturn")
        return ast.parse(
            f"{code}def {function}(source: NoReturn) -> NoReturn:{body}"
        ).body
    elif len(entries) == 1:
        return ast.parse(f"{code}def {function}{signatures[0]}:{body}").body

    registry.register_import("typing.overload")
    for index, signature in enumerate(signatures):
        decorator = deprecated if index == len(signatures) - 1 else ""
        code += f"@overload\n{decorator}def {function}{signature}: ...\n"
    code += f"def {function}(source: str) -> Any:{body}"
    return ast.parse(code).body


class GqlPlugin(Plugin):
    """Types ``gql("...")`` calls in ``gql_sources`` by the exact string passed."""

    config: GqlPluginConfig = Field(default_factory=GqlPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:
        if not config.gql_sources:
            raise GenerationError(
                "The gql plugin needs gql_sources (a glob of .py files)"
            )
        entries = [
            (literal.source, class_for(literal, registry))
            for literal in extract_gql_literals(config)
        ]
        return list(
            generate_gql(entries, config.gql_function, self.config.fallback, registry)
        )

    def finalize(self, config: GeneratorConfig, registry: ClassRegistry) -> None:
        """Refuse a gql user the generated module imports (traits, bases, scalars): a circular import.

        Direct imports only; a cycle through a further module is not seen.
        """
        imported = registry.registered_imports
        for literal in extract_gql_literals(config):
            module = module_of(literal.path)
            cycle = next(
                (
                    n
                    for n in sorted(imported)
                    if n == module or n.startswith(module + ".")
                ),
                None,
            )
            if cycle:
                raise GenerationError(
                    f"{literal.path}:{literal.line}: the generated module imports {cycle}, "
                    f"so {module} cannot import gql from it (circular import). "
                    "Move the gql call to a module the generated code does not import."
                )
