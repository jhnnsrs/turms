"""``gql("...")`` string literals in Python sources, read as GraphQL documents.

A call counts only when its ``gql`` was imported from the project's generated
module, so with several projects each string goes to the schema it imports from.
"""

import ast
import functools
import glob
import logging
import os
from dataclasses import dataclass

from graphql import GraphQLSyntaxError, OperationDefinitionNode, parse

from turms.config import GeneratorConfig
from turms.errors import GenerationError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GqlLiteral:
    source: str
    path: str
    line: int


def _package(directory: str) -> list[str]:
    """Dotted parts of a directory's importable name: up the chain of __init__.py files."""
    directory = os.path.abspath(directory)
    parts: list[str] = []
    while os.path.isfile(os.path.join(directory, "__init__.py")):
        parts.insert(0, os.path.basename(directory))
        directory = os.path.dirname(directory)
    return parts


def module_of(path: str) -> str:
    """Importable name of a .py file."""
    stem = os.path.splitext(os.path.basename(path))[0]
    package = _package(os.path.dirname(path))
    return ".".join(package if stem == "__init__" else [*package, stem])


def generated_modules(config: GeneratorConfig) -> tuple[str, ...]:
    """Modules a ``gql`` may be imported from: ``gql_module``, else the out_dir package and its generated file."""
    if config.gql_module:
        return (config.gql_module,)
    out_dir = os.path.abspath(config.out_dir)
    # out_dir itself gets no __init__.py from turms, so only its parents are walked
    package = ".".join([*_package(os.path.dirname(out_dir)), os.path.basename(out_dir)])
    stem = os.path.splitext(config.generated_name)[0]
    return (package, f"{package}.{stem}")


def _absolute(node: ast.ImportFrom, path: str) -> str:
    if not node.level:
        return node.module or ""
    package = _package(os.path.dirname(path))
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted(node.value)
        return f"{parent}.{node.attr}" if parent else None
    return None


def _callees(
    tree: ast.Module, path: str, targets: tuple[str, ...], function: str
) -> set[str]:
    """Dotted names under which this file can call the generated ``gql``."""
    callees: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _absolute(node, path)
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name == function and module in targets:
                    callees.add(local)
                elif f"{module}.{alias.name}" in targets:
                    callees.add(f"{local}.{function}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in targets:
                    callees.add(f"{alias.asname or alias.name}.{function}")
    return callees


@functools.lru_cache(maxsize=4096)
def _extract_file(
    path: str, mtime_ns: int, targets: tuple[str, ...], function: str
) -> tuple[GqlLiteral, ...]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if function not in text:
        return ()  # also spares half-edited files that never call gql
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as e:
        raise GenerationError(f"{path}:{e.lineno}: {e.msg}") from e

    callees = _callees(tree, path, targets, function)
    if not callees:
        return ()

    found: list[GqlLiteral] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _dotted(node.func) not in callees:
            continue
        argument = (
            node.args[0]
            if node.args
            else next((k.value for k in node.keywords if k.arg == "source"), None)
        )
        if not (isinstance(argument, ast.Constant) and isinstance(argument.value, str)):
            logger.warning(
                f"{path}:{node.lineno}: gql() needs a string literal, skipped"
            )
            continue
        try:
            parse(argument.value)
        except GraphQLSyntaxError as e:
            raise GenerationError(f"{path}:{node.lineno}: {e.message}") from e
        found.append(GqlLiteral(argument.value, path, node.lineno))
    return tuple(found)


def extract_gql_literals(config: GeneratorConfig) -> list[GqlLiteral]:
    """Every ``gql`` literal under ``gql_sources``, first occurrence of each string."""
    if not config.gql_sources:
        return []
    targets = generated_modules(config)
    seen: dict[str, GqlLiteral] = {}
    for path in sorted(glob.glob(config.gql_sources, recursive=True)):
        if not path.endswith(".py"):
            continue
        for literal in _extract_file(
            path, os.stat(path).st_mtime_ns, targets, config.gql_function
        ):
            seen.setdefault(literal.source, literal)
    return list(seen.values())


def gql_operation_names(config: GeneratorConfig) -> set[str]:
    """Operations written inline; the client and funcs plugins leave them out."""
    return {
        definition.name.value
        for literal in extract_gql_literals(config)
        for definition in parse(literal.source).definitions
        if isinstance(definition, OperationDefinitionNode) and definition.name
    }
