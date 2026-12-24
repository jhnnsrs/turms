"""Short spellings of the syntax tree nodes that generated code is made of."""

import ast
from collections.abc import Iterable, Sequence

from turms.registry import ClassRegistry


def ref(name: str) -> ast.Name:
    """A name that is read. Of a dotted path, the name its import gives it."""
    return ast.Name(id=name.split(".")[-1], ctx=ast.Load())


def refs(names: Iterable[str]) -> list[ast.Name]:
    return [ref(name) for name in names]


def subscript(of: str, *items: ast.expr) -> ast.Subscript:
    """``of[item]``, or ``of[a, b]``."""
    inner = items[0] if len(items) == 1 else ast.Tuple(elts=[*items], ctx=ast.Load())
    return ast.Subscript(value=ref(of), slice=inner, ctx=ast.Load())


def optional(annotation: ast.expr, registry: ClassRegistry) -> ast.Subscript:
    registry.register_import("typing.Optional")
    return subscript("Optional", annotation)


def union(
    members: Sequence[str], registry: ClassRegistry, collapse: bool = True
) -> ast.expr:
    """The union of these classes; of a single one the class, if it may ``collapse``."""
    if len(members) == 1 and collapse:
        return ref(members[0])
    registry.register_import("typing.Union")
    return ast.Subscript(
        value=ref("Union"),
        slice=ast.Tuple(elts=[*refs(members)], ctx=ast.Load()),
        ctx=ast.Load(),
    )


def docstring(text: str) -> ast.Expr:
    return ast.Expr(value=ast.Constant(value=text))


def keyword(name: str, value: str | bool | None) -> ast.keyword:
    """A keyword argument with a constant value."""
    return ast.keyword(arg=name, value=ast.Constant(value=value))


def call(
    function: str, *args: ast.expr, keywords: Sequence[ast.keyword] = ()
) -> ast.Call:
    return ast.Call(func=ref(function), args=[*args], keywords=[*keywords])


def field(name: str, annotation: ast.expr, value: ast.expr | None) -> ast.AnnAssign:
    """``name: annotation = value`` in a class body."""
    return ast.AnnAssign(
        target=ast.Name(id=name, ctx=ast.Store()),
        annotation=annotation,
        value=value,
        simple=1,
    )


def assign(name: str, value: ast.expr) -> ast.Assign:
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value)


def class_def(
    name: str, bases: Sequence[ast.expr], body: Sequence[ast.stmt]
) -> ast.ClassDef:
    return ast.ClassDef(
        name,
        bases=[*bases],
        keywords=[],
        body=[*body] or [ast.Pass()],
        decorator_list=[],
        type_params=[],
    )
