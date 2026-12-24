"""Keeps the fields of a schema apart from what python and pydantic have a use for.

GraphQL allows any ``/[_A-Za-z][_0-9A-Za-z]*/``, and two names a styler makes one of. A
field is only named differently where its class would not work: it then has the GraphQL
name as its alias, like one that a styler renamed.
"""

import ast
from collections.abc import Iterator
from keyword import iskeyword

from pydantic import BaseModel

from turms import nodes
from turms.names import free_name
from turms.registry import ClassRegistry
from turms.utils import generate_alias_keywords

BUILTINS = {"str", "int", "float", "bool", "list", "dict", "tuple", "object"}
#: What a model needs to be one. Pydantic only warns of the older ``copy`` or ``json``.
_MODEL = {name for name in dir(BaseModel) if name.startswith("model_")}


def _quotes(annotation: ast.AST) -> Iterator[ast.Constant]:
    """The forward references in an annotation, but no string that is a value."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        yield annotation
    elif isinstance(annotation, ast.Call):
        return
    elif isinstance(annotation, ast.Subscript) and (
        isinstance(annotation.value, ast.Name) and annotation.value.id == "Literal"
    ):
        return
    else:
        for child in ast.iter_child_nodes(annotation):
            yield from _quotes(child)


def names_read(expression: ast.AST) -> set[str]:
    """The names an expression reads, also inside its forward references."""
    names = {n.id for n in ast.walk(expression) if isinstance(n, ast.Name)}
    for quote in _quotes(expression):
        names |= names_read(nodes.parsed(str(quote.value)))
    return names


class _Qualifier(ast.NodeTransformer):
    """Spells builtins ``builtins.int``, which no field can hide."""

    def __init__(self, names: set[str]) -> None:
        self.names = names

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if node.id not in self.names:
            return node
        return ast.Attribute(value=nodes.ref("builtins"), attr=node.id, ctx=ast.Load())


def qualified(annotation: ast.expr, names: set[str]) -> ast.expr:
    for quote in _quotes(annotation):
        source = nodes.parsed(str(quote.value))
        if names_read(source) & names:
            quote.value = ast.unparse(_Qualifier(names).visit(source))
    return _Qualifier(names).visit(annotation)


def _alias(value: ast.expr | None) -> str | None:
    """The GraphQL name in a ``Field(...)``."""
    if isinstance(value, ast.Call):
        for keyword in value.keywords:
            if keyword.arg in ("alias", "serialization_alias") and isinstance(
                keyword.value, ast.Constant
            ):
                return str(keyword.value.value)
    return None


def _rename(
    field: ast.AnnAssign, name: str, key: str, split: bool, registry: ClassRegistry
) -> None:
    assert isinstance(field.target, ast.Name)
    field.target.id = name
    keywords: list[ast.keyword] = []
    if isinstance(field.value, ast.Call):
        keywords = [
            keyword
            for keyword in field.value.keywords
            if keyword.arg not in ("alias", "validation_alias", "serialization_alias")
        ]
    elif field.value is not None:
        keywords = [ast.keyword(arg="default", value=field.value)]
    alias = (
        generate_alias_keywords(name, key, registry.config, registry)
        if split
        else [nodes.keyword("alias", key)]
    )
    registry.register_import("pydantic.Field")
    field.value = nodes.call("Field", keywords=[*alias, *keywords])


def _is_tag(field: ast.AnnAssign) -> bool:
    """Whether a union is told apart by this field, which pydantic wants as it is."""
    return _alias(field.value) == "__typename" or (
        isinstance(field.annotation, ast.Subscript)
        and isinstance(field.annotation.value, ast.Name)
        and field.annotation.value.id == "Literal"
    )


def _fields(node: ast.ClassDef) -> Iterator[tuple[ast.AnnAssign, ast.Name]]:
    for statement in node.body:
        if isinstance(statement, ast.AnnAssign) and isinstance(
            statement.target, ast.Name
        ):
            of = statement.annotation
            if not (
                isinstance(of, ast.Subscript)
                and isinstance(of.value, ast.Name)
                and of.value.id == "ClassVar"
            ):
                yield statement, statement.target


def _settle_methods(node: ast.ClassDef, registry: ClassRegistry) -> None:
    """Have no method hide what the signature of another one names."""
    methods = [
        statement
        for statement in node.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    names = {method.name for method in methods}

    def visible(annotation: ast.expr | None) -> ast.expr | None:
        hidden = names_read(annotation) & names if annotation else None
        if not annotation or not hidden:
            return annotation
        if hidden & BUILTINS:
            registry.register_import("builtins")
            annotation = qualified(annotation, hidden & BUILTINS)
        # As a string it is not read when the class is made
        return nodes.quoted(annotation) if hidden - BUILTINS else annotation

    for method in methods:
        method.returns = visible(method.returns)
        for argument in (*method.args.args, *method.args.kwonlyargs):
            argument.annotation = visible(argument.annotation)


def settle_class(
    node: ast.ClassDef, registry: ClassRegistry, split: bool = False
) -> None:
    """Rename the fields of a model that would break it, or hide one another. A method
    keeps its name.

    Args:
        node: The class. One with a decorator is no model.
        registry: Remembers the names, by class
        split: Whether ``alias_mode`` applies to it, as it does to what callers build
    """
    if node.decorator_list:
        return
    for inner in node.body:
        if isinstance(inner, ast.ClassDef):
            settle_class(inner, registry, split=inner.name == "Arguments")

    _settle_methods(node, registry)
    known = registry.model_fields
    inherited = {
        key: name
        for base in reversed(node.bases)
        if isinstance(base, ast.Name)
        for key, name in known.get(base.id, {}).items()
    }
    names = known[node.name] = dict(inherited)
    fields = list(_fields(node))
    if not fields:
        return

    # A default is a name in the body of the class, where the annotations are read
    read: set[str] = set()
    for field, _ in fields:
        read |= names_read(field.annotation) | names_read(
            field.value or ast.Constant(None)
        )
    hidden = {t.id for f, t in fields if f.value is not None} & read
    if builtin := hidden & BUILTINS:
        registry.register_import("builtins")
        for field, _ in fields:
            field.annotation = qualified(field.annotation, builtin)

    inner_names = {
        s.name for s in node.body if isinstance(s, (ast.ClassDef, ast.FunctionDef))
    }
    unusable = _MODEL | inner_names | (hidden - builtin)
    used: dict[str, str] = {name: key for key, name in inherited.items()}
    renamed: dict[str, str] = {}

    def order(entry: tuple[ast.AnnAssign, ast.Name]) -> int:
        """Who keeps a name that several fields ask for."""
        field, target = entry
        if _is_tag(field):
            return 0
        styled = _alias(field.value) not in (None, target.id)
        return 2 if styled or target.id.startswith("_") else 1

    for field, target in sorted(fields, key=order):
        old, key = target.id, _alias(field.value) or target.id
        if _is_tag(field):
            names[key], used[old] = old, key
            continue
        new = inherited.get(key)
        if new is None:
            new = old.lstrip("_")
            if not (new.isidentifier() or iskeyword(new)):
                new = f"field{old}"
            taken = {n for n, of in used.items() if of != key} | unusable
            if new != old:
                taken |= set(dir(BaseModel))
            new = free_name(new, taken)
        names[key], used[new] = new, key
        if new != old:
            _rename(field, new, key, split, registry)
            renamed[old] = new

    if split and registry.config.options.alias_mode == "split":
        # The signature a type checker reads has the python names
        for statement in node.body:
            if isinstance(statement, ast.FunctionDef) and statement.name == "__init__":
                for argument in statement.args.kwonlyargs:
                    argument.arg = renamed.get(argument.arg, argument.arg)
