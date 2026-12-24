"""One class whose methods are the operations of the API.

The generated class is a mixin. Each method builds the operation's variables and
hands the operation class and them to a method of ``self``: ``execute`` and
``aexecute`` for queries and mutations, ``subscribe`` and ``asubscribe`` for
subscriptions (the names are configurable). The generated module imports no
executor; those four come from the class the mixin is mixed into, or from one of
``client_bases``.

With ``group_by`` the operations are methods of one mixin per group, and a client is
a class of the groups it is made of.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from graphql import GraphQLSchema
from graphql.language.ast import (
    FragmentDefinitionNode,
    OperationDefinitionNode,
    OperationType,
)
from pydantic import PrivateAttr, model_validator
from pydantic_settings import SettingsConfigDict

from turms.class_fields import ClassField, Collector, build_collector, check_target
from turms.config import GeneratorConfig
from turms.errors import GenerationError
from turms.gql import gql_operation_names
from turms.plugins.base import Plugin
from turms.plugins.funcs import (
    NO_EXTRAS,
    OperationFuncsConfig,
    generate_async_func_name,
    generate_document_arg,
    generate_parameters,
    generate_passing_extra_args_for_onode,
    generate_passing_extra_kwargs_for_onode,
    generate_query_doc,
    generate_sync_func_name,
    generate_variable_assignments,
    get_return_type_annotation,
    is_collapsable,
)
from turms.registry import ClassRegistry
from turms.utils import capitalize_first, parse_documents

Method = ast.FunctionDef | ast.AsyncFunctionDef


class ClientPluginConfig(OperationFuncsConfig):
    model_config = SettingsConfigDict(
        extra="forbid", env_prefix="TURMS_PLUGINS_CLIENT_"
    )
    type: str = "turms.plugins.client.ClientPlugin"
    client_class: str
    """The name of the generated class."""
    client_bases: list[str] = []
    """Dotted paths of the bases of the generated class. A base that implements
    the delegate methods makes the class usable on its own."""
    documents: str | None = None
    """A glob of the documents to generate methods for; the project's documents
    by default."""
    sync_methods: bool = True
    """Generate a blocking method per operation (named with ``prepend_sync``)."""
    async_methods: bool = True
    """Generate an awaitable method per operation (named with ``prepend_async``)."""
    execute: str = "execute"
    """The method of ``self`` a blocking query or mutation calls, as
    ``self.execute(Operation, variables)``; it returns the operation model."""
    aexecute: str = "aexecute"
    """The method of ``self`` an awaitable query or mutation awaits, as
    ``await self.aexecute(Operation, variables)``; it returns the operation model."""
    subscribe: str = "subscribe"
    """The method of ``self`` a blocking subscription iterates, as
    ``for event in self.subscribe(Operation, variables)``; it yields operation
    models."""
    asubscribe: str = "asubscribe"
    """The method of ``self`` an awaitable subscription iterates, as
    ``async for event in self.asubscribe(Operation, variables)``; it yields
    operation models."""
    reserved_names: list[str] = []
    """Names the generated class must not define (e.g. fields of the class it is
    mixed into). An operation whose method would take one of them is an error."""
    reserved_from: list[str] = []
    """Dotted paths of classes the generated class will be mixed into. Every
    attribute they have (and every pydantic field they declare) is reserved:
    pydantic lets a field silently hide a same-named method, with only a warning."""
    client_fields: list[ClassField] = []
    """Class variables of the generated class, gathered from its operations: a name, a
    kind, an ``operation`` collector and how its values combine (see
    :mod:`turms.class_fields`). ``root_field_directive`` reads what the server says on
    the root fields the operations select, e.g. the scopes they need::

        client_fields:
          - name: __scopes__
            kind: tuple[str, ...]
            collector: {type: root_field_directive, directive: auth, argument: required_scopes}
            combine: union
    """
    group_by: dict[str, Any] | None = None
    """An ``operation`` collector that puts the operations into groups by the values it
    reads. Each group is a mixin of its own (``mikro_read`` is ``MikroReadOperations``)
    and ``client_class`` is all of them::

        group_by: {type: root_field_directive, directive: auth, argument: required_scopes}
    """
    clients: dict[str, list[str]] = {}
    """Further clients, by name, each of the groups whose values it lists::

        clients:
          MikroReader: [mikro_read]

    An operation with several values is in a client that lists them all, one with none
    in every client."""

    _grouping: Collector | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _check(self) -> ClientPluginConfig:
        if not self.client_class.isidentifier():
            raise ValueError(
                f"client_class must be an identifier, got {self.client_class!r}"
            )
        for delegate in self.delegates:
            if not delegate.isidentifier():
                raise ValueError(
                    f"delegate method names must be identifiers, got {delegate!r}"
                )
        if not (self.sync_methods or self.async_methods):
            raise ValueError(
                "at least one of sync_methods and async_methods must be on"
            )
        if self.group_by is not None:
            self._grouping = build_collector(self.group_by)
            if self._grouping.target != "operation":
                raise ValueError(
                    f"group_by: {self._grouping.type} does not read operations"
                )
        elif self.clients:
            raise ValueError("clients are made of groups: set group_by")
        for name in self.clients:
            if not name.isidentifier():
                raise ValueError(f"clients: {name!r} is not an identifier")
        return self

    @property
    def grouping(self) -> Collector | None:
        """What ``group_by`` names."""
        return self._grouping

    @property
    def delegates(self) -> set[str]:
        """The names of the methods of ``self`` the generated methods call."""
        return {self.execute, self.aexecute, self.subscribe, self.asubscribe}

    def delegate_for(self, operation: OperationType, is_async: bool) -> str:
        if operation == OperationType.SUBSCRIPTION:
            return self.asubscribe if is_async else self.subscribe
        return self.aexecute if is_async else self.execute


def _wraps_inherited(name: str, value: object) -> bool:
    """Whether a method calls the one it overrides: ``super().<name>(...)``."""
    code = getattr(inspect.unwrap(value), "__code__", None) if callable(value) else None
    return code is not None and {"super", name} <= set(code.co_names)


def names_reserved_by(
    dotted_paths: list[str], generated: Collection[str] = ()
) -> set[str]:
    """Every attribute and pydantic field name of the given classes.

    Attributes a class only has through a base named in ``generated``, or through that
    base's own bases in its module, are skipped: they are the previous output of what is
    being generated, and must not reserve the names it is about to emit again. So is an
    attribute that is one of theirs restated, as ``__scopes__ = Api.__scopes__`` in a class
    that has several of them to inherit from, and a method of theirs that a class wraps: one
    that calls the generated one through ``super()`` hides it on purpose.
    """
    names: set[str] = set()
    for path in dotted_paths:
        module_name, _, cls_name = path.rpartition(".")
        cls = getattr(importlib.import_module(module_name), cls_name)
        previous = {
            base
            for klass in cls.__mro__
            if klass.__name__ in generated
            for base in klass.__mro__
            if base.__module__ == klass.__module__
        }
        for klass in cls.__mro__:
            if klass in previous:
                continue
            names |= {
                name
                for name, value in vars(klass).items()
                if not any(
                    vars(base)[name] is value or _wraps_inherited(name, value)
                    for base in previous
                    if name in vars(base)
                )
            }
        names |= set(getattr(cls, "model_fields", {}) or {})
    return names


def generate_delegate_call(
    o: OperationDefinitionNode,
    is_async: bool,
    plugin_config: ClientPluginConfig,
    registry: ClassRegistry,
) -> ast.Call:
    """``self.<delegate>(<Operation>, variables, ...)``"""
    return ast.Call(
        func=ast.Attribute(
            value=ast.Name(id="self", ctx=ast.Load()),
            attr=plugin_config.delegate_for(o.operation, is_async),
            ctx=ast.Load(),
        ),
        args=generate_passing_extra_args_for_onode(NO_EXTRAS, plugin_config)
        + [
            generate_document_arg(o, registry),
            ast.Name(id="variables", ctx=ast.Load()),
        ],
        keywords=generate_passing_extra_kwargs_for_onode(NO_EXTRAS, plugin_config),
    )


def collapsed_field(o: OperationDefinitionNode, registry: ClassRegistry) -> str:
    field = o.selection_set.selections[0]
    return registry.generate_node_name(
        field.alias.value if field.alias else field.name.value
    )


def generate_delegation(
    o: OperationDefinitionNode,
    is_async: bool,
    collapse: bool,
    plugin_config: ClientPluginConfig,
    registry: ClassRegistry,
) -> ast.stmt:
    """The statement that hands the operation to ``self`` and returns its result."""
    call = generate_delegate_call(o, is_async, plugin_config, registry)

    def unwrap(value: ast.expr) -> ast.expr:
        if not collapse:
            return value
        return ast.Attribute(
            value=value, attr=collapsed_field(o, registry), ctx=ast.Load()
        )

    if o.operation != OperationType.SUBSCRIPTION:
        result: ast.expr = ast.Await(value=call) if is_async else call
        return ast.Return(value=unwrap(result))

    loop = ast.AsyncFor if is_async else ast.For
    return loop(
        target=ast.Name(id="event", ctx=ast.Store()),
        iter=call,
        body=[
            ast.Expr(
                value=ast.Yield(value=unwrap(ast.Name(id="event", ctx=ast.Load())))
            )
        ],
        orelse=[],
    )


def generate_method(
    o: OperationDefinitionNode,
    is_async: bool,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: ClientPluginConfig,
    registry: ClassRegistry,
) -> Method:
    collapse = plugin_config.collapse_lonely and is_collapsable(o)

    return_type = get_return_type_annotation(
        o, client_schema, registry, collapse=collapse
    )
    if o.operation == OperationType.SUBSCRIPTION:
        iterator = "AsyncIterator" if is_async else "Iterator"
        registry.register_import(f"collections.abc.{iterator}")
        return_type = ast.Subscript(
            value=ast.Name(id=iterator, ctx=ast.Load()), slice=return_type
        )

    parameters = generate_parameters(
        NO_EXTRAS, o, config, plugin_config, registry, client_schema
    )
    parameters.args.insert(0, ast.arg(arg="self"))

    body = [
        generate_query_doc(
            NO_EXTRAS, o, client_schema, config, plugin_config, registry, collapse
        ),
        *generate_variable_assignments(o, plugin_config, registry, client_schema),
        generate_delegation(o, is_async, collapse, plugin_config, registry),
    ]

    if is_async:
        return ast.AsyncFunctionDef(
            name=generate_async_func_name(o, plugin_config, config, registry),
            args=parameters,
            body=body,
            decorator_list=[],
            returns=return_type,
        )
    return ast.FunctionDef(
        name=generate_sync_func_name(o, plugin_config, config, registry),
        args=parameters,
        body=body,
        decorator_list=[],
        returns=return_type,
    )


def check_methods(
    methods: list[Method], names: set[str], plugin_config: ClientPluginConfig
) -> None:
    """Refuse a method that would shadow a reserved name or a delegate, a parameter named
    ``self``, and two methods with one name: inside a class the second would silently win.

    ``names`` are the classes being generated.
    """
    reserved = (
        set(plugin_config.reserved_names)
        | names_reserved_by(plugin_config.reserved_from, names)
        | plugin_config.delegates
        | {"self"}
    )
    fields = {field.name for field in plugin_config.client_fields}
    seen: set[str] = set()

    for name in sorted(fields & reserved):
        raise GenerationError(
            f"client_fields: {name!r} on {plugin_config.client_class} shadows a reserved name; rename it"
        )

    for method in methods:
        if method.name in reserved:
            raise GenerationError(
                f"Generated method {method.name!r} on {plugin_config.client_class} "
                "shadows a reserved name; rename the operation"
            )
        if method.name in fields:
            raise GenerationError(
                f"client_fields: {method.name!r} is both a class field and a method of "
                f"{plugin_config.client_class}; rename one"
            )
        if method.name in seen:
            raise GenerationError(
                f"Two operations generate the method {method.name!r} on "
                f"{plugin_config.client_class}"
            )
        seen.add(method.name)
        for arg in method.args.args[1:]:
            if arg.arg == "self":
                raise GenerationError(
                    f"Operation {method.name!r} has a variable named 'self', which "
                    "cannot be a method parameter; rename the variable"
                )


def generate_client_class(
    name: str,
    bases: list[str],
    summary: str,
    methods: list[Method],
    stamps: list[tuple[str, str, str]],
    plugin_config: ClientPluginConfig,
    registry: ClassRegistry,
) -> ast.ClassDef:
    """A class of operations: their methods, or the ``bases`` that have them."""
    registry.claim_client_class(name)
    delegates = ", ".join(
        f"``{delegate}``"
        for delegate in (
            plugin_config.execute,
            plugin_config.aexecute,
            plugin_config.subscribe,
            plugin_config.asubscribe,
        )
    )
    doc = ast.Expr(
        value=ast.Constant(
            value=(
                f"{summary} Generated by turms.\n\n"
                f"Each method hands its operation to {delegates} of ``self``, which "
                "the class this one is mixed into (or a base of it) provides."
            )
        )
    )
    body: list[ast.stmt] = [doc, *methods]
    return ast.ClassDef(
        name=name,
        bases=[ast.Name(id=base, ctx=ast.Load()) for base in bases],
        keywords=[],
        body=registry.with_class_vars(body, stamps) if stamps else body,
        decorator_list=[],
        type_params=[],
    )


@dataclass
class Group:
    """The operations that hold the same values, and the mixin they are methods of."""

    name: str
    values: tuple[str, ...]
    operations: list[OperationDefinitionNode] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if not self.values:
            return "The operations of this API that are in no group."
        return f"The operations of this API grouped under {', '.join(self.values)}."


def group_name(values: tuple[str, ...]) -> str:
    """``("mikro_read",)`` is ``MikroReadOperations``, several values are joined with ``And``."""
    if not values:
        return "UngroupedOperations"
    name = "And".join(
        "".join(capitalize_first(word) for word in re.split(r"[\W_]+", value))
        for value in values
    )
    if not name.isidentifier():
        raise GenerationError(f"group_by: {values} cannot name a class")
    return f"{name}Operations"


def group_operations(
    operations: list[OperationDefinitionNode],
    collect: Callable[[OperationDefinitionNode], tuple[object, ...]],
) -> list[Group]:
    """The operations by the values each holds, in the order of the values."""
    groups: dict[tuple[str, ...], Group] = {}
    for operation in operations:
        values = tuple(sorted({str(value) for value in collect(operation)}))
        if values not in groups:
            groups[values] = Group(group_name(values), values)
        groups[values].operations.append(operation)
    return [groups[values] for values in sorted(groups)]


def select_groups(client: str, wanted: list[str], groups: list[Group]) -> list[Group]:
    """The groups of a client: those whose every value it lists, so also those with none."""
    known = {value for group in groups for value in group.values}
    if unknown := sorted(set(wanted) - known):
        raise GenerationError(
            f"clients: {client} lists {', '.join(unknown)}, which no operation has; "
            f"there are {', '.join(sorted(known))}"
        )
    return [group for group in groups if set(group.values) <= set(wanted)]


class ClientPlugin(Plugin):
    """Generates one class whose methods are the operations of the API.

    Every method builds the operation's variables (typed and documented like the
    funcs plugin's functions) and hands them to a method of ``self``:

    ```python
    class BeastApi:
        def get_beasts(self) -> List[Beast]:
            return self.execute(GetBeastsQuery, {}).beasts

        async def aget_beasts(self) -> List[Beast]:
            return (await self.aexecute(GetBeastsQuery, {})).beasts

        def watch_beast(self, id: ID) -> Iterator[Beast]:
            for event in self.subscribe(WatchBeastSubscription, {"id": id}):
                yield event.watch_beast
    ```

    The class it is mixed into, or one of ``client_bases``, implements those four
    delegates; the generated module does not import an executor.
    """

    config: ClientPluginConfig

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:
        # The global coercible maps are the defaults; this plugin's entries win.
        plugin_config = self.config.model_copy(
            update={
                "coercible_scalars": {
                    **config.coercible_scalars,
                    **self.config.coercible_scalars,
                },
                "coercible_inputs": {
                    **config.coercible_inputs,
                    **self.config.coercible_inputs,
                },
            }
        )

        documents = parse_documents(
            client_schema, plugin_config.documents or config.documents, config
        )
        inline = gql_operation_names(config)
        operations = [
            node
            for node in documents.definitions
            if isinstance(node, OperationDefinitionNode)
            and not (node.name and node.name.value in inline)
        ]

        fragments = {
            node.name.value: node
            for node in documents.definitions
            if isinstance(node, FragmentDefinitionNode)
        }

        def collect_with(
            collector: Collector,
        ) -> Callable[[OperationDefinitionNode], tuple[object, ...]]:
            collector.check(client_schema, registry)
            return lambda operation: collector.collect_operation(
                client_schema, operation, fragments, registry
            )

        fields = [
            (field, collect_with(check_target(field, "operation", "client_fields")))
            for field in plugin_config.client_fields
        ]

        def stamps(
            operations: list[OperationDefinitionNode],
        ) -> list[tuple[str, str, str]]:
            return [
                field.stamp([collect(o) for o in operations], client_schema, registry)
                for field, collect in fields
            ]

        def methods(operations: list[OperationDefinitionNode]) -> list[Method]:
            # Awaitable first, as the funcs configs this replaces listed them.
            return [
                generate_method(
                    operation, is_async, client_schema, config, plugin_config, registry
                )
                for operation in operations
                for is_async in (True, False)
                if (
                    plugin_config.async_methods
                    if is_async
                    else plugin_config.sync_methods
                )
            ]

        for base in plugin_config.client_bases:
            registry.register_import(base)
        bases = [base.split(".")[-1] for base in plugin_config.client_bases]
        everything = "Every operation of this API as a method."

        grouping = plugin_config.grouping
        if grouping is None or not operations:
            generated = methods(operations)
            check_methods(generated, {plugin_config.client_class}, plugin_config)
            return [
                generate_client_class(
                    plugin_config.client_class,
                    bases,
                    everything,
                    generated,
                    stamps(operations),
                    plugin_config,
                    registry,
                )
            ]

        groups = group_operations(operations, collect_with(grouping))
        mixins = [(group, methods(group.operations)) for group in groups]
        clients = [
            (plugin_config.client_class, everything, groups),
            *(
                (
                    name,
                    f"The operations of this API within {', '.join(wanted)}.",
                    select_groups(name, wanted, groups),
                )
                for name, wanted in plugin_config.clients.items()
            ),
        ]
        check_methods(
            [method for _, of_group in mixins for method in of_group],
            {group.name for group in groups} | {name for name, _, _ in clients},
            plugin_config,
        )
        return [
            *(
                generate_client_class(
                    group.name,
                    bases,
                    group.summary,
                    of_group,
                    stamps(group.operations),
                    plugin_config,
                    registry,
                )
                for group, of_group in mixins
            ),
            # Its own fields are over all its operations: inherited, the first mixin's would win.
            *(
                generate_client_class(
                    name,
                    [group.name for group in chosen],
                    summary,
                    [],
                    stamps([o for group in chosen for o in group.operations]),
                    plugin_config,
                    registry,
                )
                for name, summary, chosen in clients
            ),
        ]
