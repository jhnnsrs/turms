"""Writes the generated code as several modules (``split``) and measures their size.

A class body belongs to the flow of the module around it, and pyright follows a
module only up to a size. Past it, it says nothing and gives less: an enum member
imported from such a module is a plain string to it. One module per kind of class
keeps each of them well below.
"""

import ast
from collections.abc import Iterator, Mapping, Sequence

from turms.errors import GenerationError

BASE_MODULE = "base"
"""Where the helpers the other modules share go (``UNSET``, ``GraphQLDefault``, ...)."""

DOCUMENTS_MODULE = "documents"
"""Where the fragment texts go that the documents are put together from."""

_MODULE = "_turms_module"
"""The attribute a statement carries its module in, through what rewrites it."""

FLOW_LIMIT = 30720
"""The steps pyright follows in one module: its limit of 768, at 0.025 a step."""


def assign_module(tree: Sequence[ast.AST], module: str | None) -> None:
    """Note the module ``tree`` is written to when the code is split."""
    for node in _flat(tree):
        setattr(node, _MODULE, module)


def _flat(value: object) -> Iterator[ast.AST]:
    """The nodes of a list, also of the lists plugins occasionally nest in it."""
    if isinstance(value, ast.AST):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _flat(item)


def _children(node: ast.AST) -> Iterator[ast.AST]:
    for _, value in ast.iter_fields(node):
        yield from _flat(value)


def flow_steps(tree: Sequence[ast.AST]) -> int:
    """About how many steps a type checker follows through a module.

    What is assigned, defined or called counts, in class bodies too. The body of a
    function does not: it is followed on its own.
    """
    steps = 0
    for node in _flat(tree):
        inner: Iterator[ast.AST] = _children(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            steps += 1
            inner = _flat(
                [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]
            )
        elif isinstance(node, ast.Lambda):
            continue
        elif isinstance(node, ast.AnnAssign):
            steps += 2 if node.value is not None else 1
        elif isinstance(node, (ast.ClassDef, ast.Assign, ast.Call, ast.alias)):
            steps += 1
        steps += flow_steps(list(inner))
    return steps


def _defined(node: ast.AST) -> set[str]:
    """The names a top level statement gives the module."""
    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        return {target.id for target in node.targets if isinstance(target, ast.Name)}
    if isinstance(node, ast.AnnAssign):
        return {node.target.id} if isinstance(node.target, ast.Name) else set()
    if isinstance(node, ast.If):
        return {
            name
            for inner in _flat([node.body, node.orelse])
            for name in _defined(inner)
        }
    return set()


def _used(node: ast.AST, in_type: bool = False) -> set[str]:
    """The names a statement reads, also those a quoted annotation names."""
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Constant):
        if in_type and isinstance(node.value, str):
            try:
                return _used(ast.parse(node.value, mode="eval").body, True)
            except SyntaxError:
                return set()  # the key of a lookup, not a type
        return set()
    if isinstance(node, ast.Subscript):
        of = ast.unparse(node.value).split(".")[-1]
        names = _used(node.value, in_type)
        if of == "Literal":
            return names  # its strings are values
        if of == "Annotated" and isinstance(node.slice, ast.Tuple):
            first, *notes = node.slice.elts
            return names.union(_used(first, True), *(_used(note) for note in notes))
        return names | _used(node.slice, True)
    if isinstance(node, ast.Call):
        in_type = False

    names: set[str] = set()
    for field, value in ast.iter_fields(node):
        if field in ("target", "targets"):
            continue  # what it assigns, such as an enum's member, it does not read
        typed = field in ("annotation", "returns") or in_type
        for child in _flat(value):
            names |= _used(child, typed)
    return names


def _imports_of(imports: Sequence[ast.AST], used: set[str]) -> list[ast.stmt]:
    """The part of ``imports`` a module needs that uses these names."""
    needed: list[ast.stmt] = []
    for node in imports:
        assert isinstance(node, (ast.Import, ast.ImportFrom))
        names = [
            alias
            for alias in node.names
            if (alias.asname or alias.name.split(".")[0]) in used
        ]
        if not names:
            continue
        if isinstance(node, ast.Import):
            needed.append(ast.Import(names=names))
        else:
            needed.append(
                ast.ImportFrom(module=node.module, names=names, level=node.level)
            )
    return needed


def _check_order(needs: Mapping[str, set[str]]) -> None:
    """Refuse modules that would import each other in a circle."""
    done: set[str] = set()

    def visit(module: str, path: tuple[str, ...]) -> None:
        if module in path:
            circle = " -> ".join([*path[path.index(module) :], module])
            raise GenerationError(
                f"The code cannot be split: its modules need each other ({circle}). "
                "Give the plugins that need each other the same `module`."
            )
        if module not in done:
            for needed in sorted(needs[module]):
                visit(needed, (*path, module))
            done.add(module)

    for module in needs:
        visit(module, ())


def split_tree(tree: Sequence[ast.AST], stem: str) -> dict[str, list[ast.stmt]]:
    """The generated tree as modules, by the name each has.

    ``stem`` is the module everything is imported from: it holds what belongs to no
    other module and exports the rest. The others are called ``<stem>_<module>``.
    """
    statements = [node for node in _flat(tree) if isinstance(node, ast.stmt)]
    imports = [n for n in statements if isinstance(n, (ast.Import, ast.ImportFrom))]

    bodies: dict[str, list[ast.stmt]] = {}
    copied: list[ast.stmt] = []
    owner: dict[str, str] = {}
    for node in statements:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        module = getattr(node, _MODULE, None)
        name = f"{stem}_{module}" if module else stem
        defined = _defined(node)
        if module == BASE_MODULE and all(n.startswith("_") for n in defined):
            copied.append(node)  # private to the module that uses it
            continue
        if not defined and not module:
            # `X.model_rebuild()` stays with X
            name = next((owner[n] for n in sorted(_used(node)) if n in owner), stem)
        bodies.setdefault(name, []).append(node)
        owner.update(dict.fromkeys(defined, name))

    bodies.setdefault(stem, [])
    uses: dict[str, set[str]] = {}
    for name, body in bodies.items():
        used = set[str]().union(*(_used(node) for node in body))
        helpers = [node for node in copied if _defined(node) & used]
        body[:0] = helpers
        uses[name] = used.union(*(_used(node) for node in helpers))

    needs = {
        name: {owner[n] for n in used if n in owner} - {name}
        for name, used in uses.items()
    }
    needs[stem] = bodies.keys() - {stem}
    _check_order(needs)

    modules: dict[str, list[ast.stmt]] = {}
    for name, body in bodies.items():
        head = _imports_of(imports, uses[name])
        for other in sorted(needs[name]):
            names = sorted(
                n
                for n, module in owner.items()
                if module == other and (not n.startswith("_") or n in uses[name])
            )
            if name == stem:
                # `X as X` tells a type checker that X is exported from here
                aliases = [ast.alias(name=n, asname=n) for n in names]
            else:
                aliases = [ast.alias(name=n) for n in names if n in uses[name]]
            if aliases:
                head.append(ast.ImportFrom(module=other, names=aliases, level=1))
        modules[name] = [*head, *body]
    return modules
