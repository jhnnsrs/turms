"""Short spellings of the syntax tree nodes that generated code is made of."""

import ast
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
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


def parsed(source: str) -> ast.expr:
    return ast.parse(source, mode="eval").body


#: What python 3.9 has a builtin for (PEP 585).
_BUILTINS = {
    "typing.List": "list",
    "typing.Dict": "dict",
    "typing.Tuple": "tuple",
    "typing.Set": "set",
    "typing.FrozenSet": "frozenset",
    "typing.Type": "type",
}


def imported(path: str, registry: "ClassRegistry") -> ast.Name:
    """The name of what is imported from ``path``: ``list`` for ``typing.List``, if the
    target python has it."""
    if registry.config.use_builtin_generics and path in _BUILTINS:
        return ref(_BUILTINS[path])
    registry.register_import(path)
    return ref(path)


def _generic(path: str, registry: "ClassRegistry", *items: ast.expr) -> ast.Subscript:
    return subscript(imported(path, registry).id, *items)


def list_of(item: ast.expr, registry: "ClassRegistry") -> ast.Subscript:
    return _generic("typing.List", registry, item)


def tuple_of(item: ast.expr, registry: "ClassRegistry") -> ast.Subscript:
    """A tuple of any length."""
    return _generic("typing.Tuple", registry, item, ast.Constant(value=...))


def dict_of(value: ast.expr, registry: "ClassRegistry") -> ast.Subscript:
    """A dict with strings as its keys."""
    return _generic("typing.Dict", registry, ref("str"), value)


def _quoted(annotation: ast.expr) -> str | None:
    """The source of an annotation that is a string, like the forward reference ``'Country'``."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return annotation.value
    return None


def _joined(members: Sequence[ast.expr]) -> ast.expr:
    """``a | b | c``: one string if any of them is, as ``'Country' | None`` raises."""
    if any(_quoted(member) is not None for member in members):
        sources = (_quoted(member) or ast.unparse(member) for member in members)
        return ast.Constant(value=" | ".join(sources))
    joined = members[0]
    for member in members[1:]:
        joined = ast.BinOp(left=joined, op=ast.BitOr(), right=member)
    return joined


def optional(annotation: ast.expr, registry: "ClassRegistry") -> ast.expr:
    if registry.config.use_union_operator:
        return _joined([annotation, ast.Constant(value=None)])
    return _generic("typing.Optional", registry, annotation)


def union(members: Sequence[ast.expr], registry: "ClassRegistry") -> ast.expr:
    if len(members) == 1:
        return members[0]
    if registry.config.use_union_operator:
        return _joined(members)
    return _generic("typing.Union", registry, *members)


class _Unquoter(ast.NodeTransformer):
    """Turns the forward references inside an annotation back into plain names."""

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        if isinstance(node.value, ast.Name) and node.value.id == "Literal":
            return node  # its strings are values
        return self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        source = _quoted(node)
        return node if source is None else parsed(source)


def quoted(annotation: ast.expr) -> ast.Constant:
    """The whole annotation as one string."""
    return ast.Constant(value=ast.unparse(_Unquoter().visit(annotation)))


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
    name: str,
    bases: Sequence[ast.expr],
    body: Sequence[ast.stmt],
    decorators: Sequence[ast.expr] = (),
) -> ast.ClassDef:
    return ast.ClassDef(
        name,
        bases=[*bases],
        keywords=[],
        body=[*body] or [ast.Pass()],
        decorator_list=[*decorators],
        type_params=[],
    )
