import ast
from collections.abc import Callable, Collection, Iterable
from enum import Enum
from keyword import iskeyword

from graphql import (
    DirectiveLocation,
    FieldNode,
    GraphQLArgument,
    GraphQLDirective,
    GraphQLEnumType,
    GraphQLInputObjectType,
    GraphQLInputType,
    GraphQLInterfaceType,
    GraphQLNamedType,
    GraphQLObjectType,
    GraphQLSchema,
    TypeKind,
    Undefined,
    get_nullable_type,
    is_enum_type,
    is_input_object_type,
    is_list_type,
    is_non_null_type,
    print_ast,
    value_from_ast,
)

from turms import nodes
from turms.config import GeneratorConfig, LogFunction
from turms.errors import (
    NoEnumFound,
    NoInputTypeFound,
    NoScalarFound,
    RegistryError,
)
from turms.names import free_name
from turms.selections import Fragments
from turms.stylers.base import Styler

SCALAR_DEFAULTS: dict[str, str] = {
    "ID": "str",
    "String": "str",
    "Int": "int",
    "Boolean": "bool",
    "GenericScalar": "typing.Dict",
    "DateTime": "datetime.datetime",
    "Float": "float",
}

# The builtins generated into the output module (unless the user overrides
# them via config). Authored as source and parsed to AST for clarity. Every
# argument and return is annotated (no Any), so the generated module passes a
# strict lint. An annotation
# naming the class itself is quoted, and one spelled with ``|`` is quoted where
# the target python predates PEP 604 (see ``ClassRegistry.generate_builtins``).
_GRAPHQL_DEFAULT_SRC = """
class GraphQLDefault:
    'Records a GraphQL field schema default value. The client omits the field so the server applies its own default; this preserves the value for introspection.'

    def __init__(self, value: object) -> None:
        self.value = value

    def __repr__(self) -> str:
        return 'GraphQLDefault(' + repr(self.value) + ')'
"""

_DEPRECATED_SRC = """
class Deprecated:
    'Marks a field as deprecated, carrying the GraphQL deprecation reason.'

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason

    def __repr__(self) -> str:
        return 'Deprecated(' + repr(self.reason) + ')'
"""

# Before python 3.10 ``str | None`` raises when the signature is evaluated.
_DEPRECATED_PRE_PEP604_SRC = _DEPRECATED_SRC.replace(
    "reason: str | None", "reason: 'str | None'"
)

# Sentinel distinguishing "argument not provided" (omitted on serialize so the
# server applies its default) from an explicitly passed ``None``.
_UNSET_SRC = """
class UnsetType:
    'Sentinel for arguments the caller did not provide. Such fields are omitted on serialization so the GraphQL server applies its own default.'
    _instance: 'UnsetType | None' = None

    def __new__(cls) -> 'UnsetType':
        instance = cls._instance
        if instance is None:
            instance = super().__new__(cls)
            cls._instance = instance
        return instance

    def __repr__(self) -> str:
        return 'UNSET'

    def __bool__(self) -> bool:
        return False


UNSET = UnsetType()
"""

# What a non-null field with a schema default is validated with: it may be left out, but
# null is an error the server answers with, far from the line that gave it.
_NOT_NULL_SRC = """
def _not_null(value: object) -> object:
    'Refuses None for what is not nullable: only what is left out gets the default of the server.'
    if value is None:
        raise ValueError('is not nullable: leave it out to get the default of the server')
    return value
"""

# The signature a type checker reads an input's constructor off (``typed_init``). A
# decorator, not an ``if TYPE_CHECKING`` around each one: hundreds of branches in one
# module and pyright stops analysing it, dropping types without a word.
_SIGNATURE_ONLY_SRC = """
if TYPE_CHECKING:
    _Init = TypeVar('_Init')

    def _signature_only(init: _Init) -> _Init: ...
else:

    class _signature_only:
        'A constructor for type checkers to read: it takes itself out of its class, which keeps the constructor it inherits.'

        def __init__(self, init: object) -> None:
            pass

        def __set_name__(self, owner: type, name: str) -> None:
            delattr(owner, name)
"""

# What a caller provided, out of everything a function takes. ``builtins.object``: see
# ``turms.plugins.funcs.dict_str_object_annotation``.
_GIVEN_SRC = """
def _given(values: dict[str, builtins.object]) -> dict[str, builtins.object]:
    return {{key: value for key, value in values.items() if value is not {unset}}}
"""

# The base of the models with ``defer_build``. Pydantic shares a nested model that is
# built, and copies one that is not into each model around it. Building them only four
# deep gains about as much as all, and keeps clear of the recursion limit in a long cycle.
_DEFERRED_MODEL_SRC = '''
_build_lock = threading.RLock()
_building: set[type] = set()

class _DeferredModel(BaseModel):
    """Is built on its first use, after the models it nests: they are shared then."""
    model_config = ConfigDict(defer_build=True)

    @classmethod
    def model_rebuild(cls, *, force: bool = False, raise_errors: bool = True, _parent_namespace_depth: int = 2, _types_namespace: {namespace} = None) -> {result}:
        with _build_lock:
            _building.add(cls)
            try:
                return super().model_rebuild(force=force, raise_errors=raise_errors, _parent_namespace_depth=_parent_namespace_depth + 1, _types_namespace=_types_namespace)
            finally:
                _building.discard(cls)

    @classmethod
    def __get_pydantic_core_schema__(cls, source: type[BaseModel], handler: pydantic.GetCoreSchemaHandler, /) -> pydantic_core.CoreSchema:
        if not cls.__pydantic_complete__ and cls not in _building and len(_building) <= 4:
            cls.model_rebuild(raise_errors=False, _types_namespace={{}})
        return handler(source)
'''


def _introspection_enum(name: str, members: type[Enum]) -> ast.ClassDef:
    """An enum that every schema has, and none declares."""
    return nodes.class_def(
        name,
        [nodes.ref("str"), nodes.ref("Enum")],
        [nodes.assign(member.name, ast.Constant(member.name)) for member in members],
    )


built_in_map = {
    "__TypeKind": _introspection_enum("__TypeKind", TypeKind),
    "__DirectiveLocation": _introspection_enum(
        "__DirectiveLocation", DirectiveLocation
    ),
    "UNSET": ast.parse(_UNSET_SRC).body,
    "GraphQLDefault": ast.parse(_GRAPHQL_DEFAULT_SRC).body[0],
    "Deprecated": ast.parse(_DEPRECATED_SRC).body[0],
    "_not_null": ast.parse(_NOT_NULL_SRC).body[0],
    "_DeferredModel": ast.parse(
        _DEFERRED_MODEL_SRC.format(
            namespace="Mapping[str, object] | None", result="bool | None"
        )
    ).body,
    "_signature_only": ast.parse(_SIGNATURE_ONLY_SRC).body,
}  # builtin map provides the default types for any schema if they are referenced

_PRE_PEP604 = {
    "Deprecated": ast.parse(_DEPRECATED_PRE_PEP604_SRC).body,
    "_DeferredModel": ast.parse(
        _DEFERRED_MODEL_SRC.format(
            namespace="Optional[Mapping[str, object]]", result="Optional[bool]"
        )
    ).body,
}


class ClassRegistry:
    """Class Registry is responsible for keeping track of all the classes that are generated
    as well as their names. It also keeps track of all the imports that are required for the
    generated code to work, as well as all the forward references that are required
    for the generated code to work (i.e. when a class references another class that has not
    yet been defined). Class Registry provides a facade to the rest of the code to abstract
    the logic behind the stylers."""

    def __init__(
        self, config: GeneratorConfig, stylers: list[Styler], log: LogFunction
    ) -> None:
        self.stylers: list[Styler] = stylers
        self._imports: set[str] = set()
        self._builtins: set[str] = set()
        self.config: GeneratorConfig = config

        self.scalar_map: dict[str, str] = {
            **SCALAR_DEFAULTS,
            **config.scalar_definitions,
        }
        # map of fragment typename to the strinigify graphql document
        self.fragment_document_map: dict[str, str] = {}
        # and to the fragments it spreads itself
        self.fragment_spread_map: dict[str, set[str]] = {}
        self._fragment_texts: set[str] = set()

        #: GraphQL types a class already carries the description of
        self._described: set[str] = set()

        #: The classes the client plugins generated.
        self._client_classes: set[str] = set()

        self.enum_class_map: dict[str, str] = {}
        self.inputtype_class_map: dict[str, str] = {}
        self.object_class_map: dict[str, str] = {}
        self.interface_reference_map: dict[str, str] = {}
        self.interface_baseclass_map: dict[str, str] = {}

        self.operation_class_map: dict[str, str] = {}
        self.fragment_class_map: dict[str, str] = {}
        self.query_class_map: dict[str, str] = {}
        self.subscription_class_map: dict[str, str] = {}
        self.mutation_class_map: dict[str, str] = {}

        self.registered_union_fragments: dict[str, str] = {}
        self.forward_references: set[str] = set()
        self.fragment_type_map: dict[str, GraphQLNamedType] = {}
        self._fragments: Fragments | None = None

        #: By the name of a class that a field answers with: what it was generated for,
        #: and the annotation it ended up as
        self._claimed: dict[str, tuple[FieldNode, GraphQLNamedType]] = {}
        self._annotations: dict[str, ast.expr] = {}

        #: The class of each kind of thing, by the kind and its name, and all names in use
        self._class_names: dict[tuple[str, str], str] = {}
        self._taken: set[str] = set()
        #: By function, the operation it runs
        self._functions: dict[str, str] = {}
        #: By class, the python name of each field, by the name it is answered under
        self.model_fields: dict[str, dict[str, str]] = {}

        # Maps for the interface fragments and union fragments
        self.interfacefragments_impl_map: dict[str, dict[str, str]] = {}
        self.unionfragment_members_map: dict[str, dict[str, str]] = {}

        #: The annotation of the root field, by operation, of those that select only one
        self.operation_single_operation_map: dict[str, ast.expr] = {}

        #: GraphQL typename -> the module another project already generated it into.
        #: Filled by :meth:`seed_external`, read on the resolved branch of
        #: ``reference_inputtype``/``reference_enum``.
        self.external_module_map: dict[str, str] = {}

        #: GraphQL typename -> ``(name, annotation, value source)`` per ``class_fields`` entry
        #: that collected something for it. Filled by :meth:`seed_class_fields`.
        self.class_field_map: dict[str, list[tuple[str, str, str]]] = {}

        self.log = log

    def seed_external(self, schema: GraphQLSchema) -> None:
        """Adopt the types ``config.external_modules`` says another project owns.

        Must run **before any plugin**. Left to referencing time, a missing input
        or enum does not fail loudly: ``recurse_type_annotation`` raises an opaque
        "did you register this scalar?", a fragment's enum field silently becomes
        a string annotation whose ``model_rebuild()`` then fails at import, and
        ``funcs`` forward-references the literal placeholder ``SHOULD_NOT_BE_USED``
        into a module-level ``SHOULD_NOT_BE_USED.model_rebuild()``.

        Seeding every type of the declared kinds is deliberate: an unreferenced
        one costs nothing, because the import is registered where the type is
        *referenced*, not here. ``include`` narrows that to the named types, and
        the project generates the rest itself -- or, when another external module
        declares no ``include``, that module takes the rest: modules with an
        ``include`` claim their names first, so a catch-all module never collides
        with them. Two claims on one name that are both explicit still collide.
        """
        explicit = [m for m in self.config.external_modules if m.include is not None]
        catch_all = [m for m in self.config.external_modules if m.include is None]
        claimed_explicitly: set[str] = set()
        for external in [*explicit, *catch_all]:
            include = set(external.include) if external.include is not None else None
            seeded: set[str] = set()
            for kind in external.kinds:
                if kind == "enum":
                    graphql_type, class_map, style = (
                        GraphQLEnumType,
                        self.enum_class_map,
                        "style_enum_name",
                    )
                else:
                    graphql_type, class_map, style = (
                        GraphQLInputObjectType,
                        self.inputtype_class_map,
                        "style_input_name",
                    )

                for typename, definition in schema.type_map.items():
                    if typename.startswith("__") or not isinstance(
                        definition, graphql_type
                    ):
                        continue
                    if include is not None and typename not in include:
                        continue
                    if include is None and typename in claimed_explicitly:
                        continue
                    seeded.add(typename)
                    if typename in self.external_module_map:
                        raise RegistryError(
                            f"{typename} is provided by both "
                            f"{self.external_module_map[typename]} and "
                            f"{external.module}. A type can only come from one "
                            "external module."
                        )
                    # Not taken yet: most of them are never imported
                    class_map[typename] = external.names.get(typename) or free_name(
                        self.styled(typename, style), ()
                    )
                    self.external_module_map[typename] = external.module

            if include is not None:
                claimed_explicitly |= seeded
            if include is not None and include - seeded:
                raise RegistryError(
                    f"external module {external.module} includes "
                    f"{sorted(include - seeded)}, which are not "
                    f"{' or '.join(external.kinds)} types of this schema."
                )

    def directive_definition(
        self,
        schema: GraphQLSchema,
        directive: str,
        argument: str | None,
        needs_sdl: bool = True,
    ) -> tuple[GraphQLDirective, GraphQLArgument | None]:
        """The directive and its argument a class field reads, refused when the schema cannot give them.

        Fails closed: a directive or an argument the schema does not declare is an error, and so
        is a schema that cannot show where a directive is applied (an introspected one), when the
        applications to read are the schema's own (``needs_sdl``).
        """
        definition = schema.get_directive(directive)
        if definition is None:
            raise RegistryError(
                f"class_fields: the schema declares no directive @{directive}"
            )
        if needs_sdl and definition.ast_node is None:
            raise RegistryError(
                f"class_fields: @{directive} has no SDL definition, so its applications are "
                "invisible (an introspected schema carries none). Generate from the SDL the server prints."
            )
        if argument is None:
            return definition, None
        found = definition.args.get(argument)
        if found is None:
            raise RegistryError(
                f"class_fields: @{directive} has no argument {argument!r} (it has {sorted(definition.args)})"
            )
        return definition, found

    def seed_class_fields(self, schema: GraphQLSchema) -> None:
        """Collect every ``config.class_fields`` entry off the schema's types, once.

        Must run **before any plugin**: every class a plugin generates for a type asks
        :meth:`class_fields_for` for its stamps. A type that collects nothing gets no stamp;
        one that is generated as no class (a union, an enum, a scalar) and collects something
        is an error.
        """
        from turms.class_fields import check_target

        for field in self.config.class_fields:
            collector = check_target(field, "type", "class_fields")
            collector.check(schema, self)
            for typename, definition in schema.type_map.items():
                if (
                    typename.startswith("__")
                    or getattr(definition, "ast_node", None) is None
                ):
                    continue
                groups = collector.collect_type(schema, definition, self)
                if not groups:
                    continue
                if not isinstance(
                    definition,
                    (GraphQLObjectType, GraphQLInterfaceType, GraphQLInputObjectType),
                ):
                    raise RegistryError(
                        f"class_fields: {typename} would carry {field.name}, but a "
                        f"{type(definition).__name__} is generated as no class to stamp"
                    )
                self.class_field_map.setdefault(typename, []).append(
                    field.stamp(groups, schema, self)
                )

    def _literal_or(self, annotation: str, value: object) -> str:
        """``Literal[value]`` for a single string, integer or boolean, else ``annotation``.

        The precise type is what lets a checker tell the stamped classes apart: a
        ``Protocol`` declaring ``__identifier__: ClassVar[Literal["@x/dataset"]]`` matches
        the dataset's classes and no lens's, where ``ClassVar[str]`` would match both.
        A float has no ``Literal``; a tuple keeps its element type.
        """
        if isinstance(value, (str, int, bool)):
            self.register_import("typing.Literal")
            return f"Literal[{value!r}]"
        return annotation

    def refuse_class_fields(self, typename: str, reason: str) -> None:
        """Fail where a type with stamps is generated as something other than a class.

        Called by the sites that emit a type as an alias (a ``@oneOf`` input, a
        ``@unionElementOf`` placeholder): the stamps would otherwise vanish silently.
        """
        stamps = self.class_field_map.get(typename)
        if stamps:
            raise RegistryError(
                f"class_fields: {typename} would carry "
                f"{', '.join(name for name, _, _ in stamps)}, but {reason}"
            )

    def class_fields_for(self, typename: str, body: list[ast.stmt]) -> list[ast.stmt]:
        """``body`` with the class variables ``typename``'s class fields stamp, after its docstring.

        Every site that builds a class *for a GraphQL type* passes its body through
        here, so a nested selection carries the same stamps as the type's fragment.
        A stamp named like one of the class's own fields is an error: pydantic would
        read the class variable as the field's default.
        """
        stamps = self.class_field_map.get(typename)
        if not stamps:
            return body

        fields = {
            statement.target.id
            for statement in body
            if isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
        }
        for name, _, _ in stamps:
            if name in fields:
                raise RegistryError(
                    f"class_fields: {name!r} is also a field of the class "
                    f"generated for {typename}. Pick a name no field takes (a dunder)."
                )
        return self.with_class_vars(body, stamps)

    def with_class_vars(
        self, body: list[ast.stmt], stamps: list[tuple[str, str, str]]
    ) -> list[ast.stmt]:
        """``body`` with ``name: ClassVar[annotation] = value`` per stamp, right after its docstring."""
        self.register_import("typing.ClassVar")
        statements: list[ast.stmt] = [
            ast.AnnAssign(
                target=ast.Name(id=name, ctx=ast.Store()),
                annotation=ast.Subscript(
                    value=ast.Name(id="ClassVar", ctx=ast.Load()),
                    slice=ast.parse(annotation, mode="eval").body,
                    ctx=ast.Load(),
                ),
                value=ast.parse(source, mode="eval").body,
                simple=1,
            )
            for name, annotation, source in stamps
        ]

        body = [statement for statement in body if not isinstance(statement, ast.Pass)]
        has_docstring = (
            bool(body)
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        )
        if has_docstring:
            return [body[0], *statements, *body[1:]]
        return [*statements, *body]

    def _reference_external(self, typename: str, classname: str) -> None:
        """Register the import a reference to an external type needs.

        Lazily, at reference time: registering every seeded name up front would
        put all of them in the generated import block whether used or not.
        """
        module = self.external_module_map.get(typename)
        if module:
            self._taken.add(classname)
            self.register_import(f"{module}.{classname}")

    def register_operation_single(
        self, operation_name: str, annotation_ast: ast.expr
    ) -> None:
        self.operation_single_operation_map[operation_name] = annotation_ast

    def get_operation_single_or_none(self, operation_name: str) -> ast.expr | None:
        return self.operation_single_operation_map.get(operation_name)

    def _class_name(self, kind: str, name: str, style: str | None = None) -> str:
        """The class of something in the schema or the documents: always the same, and no
        other one's."""
        if (kind, name) not in self._class_names:
            self._class_names[kind, name] = found = free_name(
                self.styled(name, style) if style else name, self._taken
            )
            self._taken.add(found)
        return self._class_names[kind, name]

    def styled(self, name: str, style: str) -> str:
        for styler in self.stylers:
            name = getattr(styler, style)(name)
        return name

    def reserve_classes(self, names: Iterable[str]) -> None:
        """Keep these names from the classes that are still to be named."""
        self._taken.update(names)

    def new_class(self, name: str) -> str:
        """A name for a class that is made of others, numbered if it is taken."""
        free, count = name, 1
        while free in self._taken:
            count += 1
            free = f"{name}{count}"
        self._taken.add(free)
        return free

    def style_inputtype_class(self, typename: str) -> str:
        return self._class_name("input", typename, "style_input_name")

    def generate_inputtype(self, typename: str) -> str:
        if typename in self.external_module_map:
            raise RegistryError(
                f"{typename} is generated here and also declared as coming from "
                f"{self.external_module_map[typename]}. Drop it from "
                "external_modules, or drop the plugin that generates it."
            )
        if typename in self.inputtype_class_map:
            raise RegistryError(
                f"{typename} was already registered; it cannot be registered anew."
            )
        classname = self.style_inputtype_class(typename)
        self.inputtype_class_map[typename] = classname
        return classname

    def get_inputtype_class(self, typename: str) -> str:
        return self.inputtype_class_map[typename]

    def reference_inputtype(
        self, typename: str, parent: str, allow_forward: bool = True
    ) -> ast.Name | ast.Constant:
        if typename in self.external_module_map:
            # Another project generated it; it is imported, so it is already bound
            # by the time this module's body runs and can never be a forward
            # reference -- not even to a class of the same name being generated here.
            classname = self.inputtype_class_map[typename]
            self._reference_external(typename, classname)
            return ast.Name(id=classname, ctx=ast.Load())
        classname = self.style_inputtype_class(typename)
        if typename not in self.inputtype_class_map or parent == classname:
            if not allow_forward:
                raise NoInputTypeFound(
                    f"Input type {typename} is not yet defined but referenced by {parent}. And we dont allow forward references"
                )
            self.forward_references.add(parent)
            return ast.Constant(value=classname)
        return ast.Name(id=self.inputtype_class_map[typename], ctx=ast.Load())

    def style_enum_class(self, typename: str) -> str:
        return self._class_name("enum", typename, "style_enum_name")

    def generate_enum(self, typename: str) -> str:
        if typename in self.external_module_map:
            raise RegistryError(
                f"{typename} is generated here and also declared as coming from "
                f"{self.external_module_map[typename]}. Drop it from "
                "external_modules, or drop the plugin that generates it."
            )
        if typename in self.enum_class_map:
            raise RegistryError(
                f"{typename} was already registered; it cannot be registered anew."
            )
        classname = self.style_enum_class(typename)
        self.enum_class_map[typename] = classname
        return classname

    def register_builtin(self, typename: str) -> None:
        """Register a builtin definition (from ``built_in_map``) to be emitted at
        the top of the generated module. Deduplicated via the builtins set."""
        self._builtins.add(typename)

    def reference_enum(
        self, typename: str, parent: str, allow_forward: bool = True
    ) -> ast.Constant | ast.Name:
        if typename in built_in_map:
            # Builtin enums (`class __TypeKind(str, Enum)`)
            self._builtins.add(typename)
            self.register_import("enum.Enum")
            self.forward_references.add(parent)
            return ast.Constant(value=typename)

        if typename in self.external_module_map:
            # See reference_inputtype: an imported name is never a forward reference.
            classname = self.enum_class_map[typename]
            self._reference_external(typename, classname)
            return ast.Name(id=classname, ctx=ast.Load())
        classname = self.style_enum_class(typename)
        if typename not in self.enum_class_map or parent == classname:
            if not allow_forward:
                raise NoEnumFound(
                    f"Input type {typename} is not yet defined but referenced by {parent}. And we dont allow forward references"
                )
            self.forward_references.add(parent)
            return ast.Constant(value=classname)
        # The map, not the freshly styled name: they agree unless an override
        # renamed the class, and then the map is the one that is right.
        return ast.Name(id=self.enum_class_map[typename], ctx=ast.Load())

    def style_directive_class(self, name: str) -> str:
        return self._class_name("directive", name)

    def style_objecttype_class(self, typename: str) -> str:
        return self._class_name("type", typename, "style_object_name")

    def generate_objecttype(self, typename: str) -> str:
        assert typename not in self.object_class_map, (
            "Type was already registered, cannot register annew"
        )
        classname = self.style_objecttype_class(typename)
        self.object_class_map[typename] = classname
        return classname

    def reference_object(
        self, typename: str, parent: str, allow_forward: bool = True
    ) -> ast.Name | ast.Constant:
        return self._reference_generic(
            typename,
            parent,
            self.style_objecttype_class,
            self.object_class_map,
            "Object",
            allow_forward,
        )

    def _reference_generic(
        self,
        typename: str,
        parent: str,
        style_func: Callable[[str], str],
        class_map: dict[str, str],
        error_class: str,
        allow_forward: bool = True,
    ) -> ast.Name | ast.Constant:
        classname = style_func(typename)
        if typename not in class_map or parent == classname:
            if not allow_forward:
                raise RegistryError(
                    f"""{error_class} type {typename} is not yet defined but referenced by {parent}. And we dont allow forward references"""
                )
            self.forward_references.add(parent)
            return ast.Constant(value=classname)
        return ast.Name(id=classname, ctx=ast.Load())

    def style_interface_class(self, typename: str) -> str:
        return self._class_name("type", typename, "style_object_name")

    def generate_interface(self, typename: str, with_base: bool = True) -> str:
        assert typename not in self.interface_baseclass_map, (
            "Type was already registered, cannot register annew"
        )
        classname = self.style_interface_class(typename)
        if with_base:
            self.interface_baseclass_map[typename] = classname + "Base"
        else:
            self.interface_baseclass_map[typename] = classname
        self.interface_reference_map[typename] = classname
        return self.interface_baseclass_map[typename]

    def inherit_interface(self, typename: str, allow_forward: bool = True) -> str:
        if typename not in self.interface_baseclass_map:
            raise RegistryError(
                f"Interface type {typename} is not yet defined but referenced. Please define it first."
            )
        return self.interface_baseclass_map[typename]

    def reference_interface(
        self, typename: str, parent: str, allow_forward: bool = True
    ) -> ast.Constant:
        # Interface need always be udpated later
        classname = self.style_interface_class(typename)
        self.forward_references.add(parent)
        return ast.Constant(value=classname)

    def style_fragment_class(self, typename: str) -> str:
        return self._class_name("fragment", typename, "style_fragment_name")

    def generate_fragment(self, fragmentname: str, is_interface: bool = False) -> str:
        assert fragmentname not in self.fragment_class_map, (
            f"Fragment {fragmentname} was already registered, cannot register annew"
        )
        classname = self.style_fragment_class(fragmentname)
        real_classname = classname if not is_interface else classname
        self.fragment_class_map[fragmentname] = real_classname
        return real_classname

    def fragments(self, schema: GraphQLSchema) -> Fragments:
        """The fragments generated so far."""
        if self._fragments is None:
            self._fragments = Fragments(schema)
        return self._fragments

    def claim_class(
        self, name: str, node: FieldNode, type: GraphQLNamedType
    ) -> tuple[str, ast.expr | None]:
        """A name for the class that ``node`` answers with, and its annotation if a
        field that selects the same was given that name before.

        ``a { b }`` and ``aB`` both ask for ``AB``: the second is numbered."""
        free, count = name, 1
        while free in self._taken:
            before = self._claimed.get(free)
            if before and before[1] is type and _selects(before[0]) == _selects(node):
                return free, self._annotations.get(free)
            count += 1
            free = f"{name}{count}"
        self._taken.add(free)
        self._claimed[free] = (node, type)
        return free, None

    def remember_class(self, name: str, annotation: ast.expr) -> None:
        self._annotations[name] = annotation

    def register_fragment_type(
        self, fragmentname: str, typename: GraphQLNamedType
    ) -> None:
        self.fragment_type_map[fragmentname] = typename

    def register_interface_fragment_implementations(
        self, fragmentname: str, implementationMap: dict[str, str]
    ) -> None:
        self.interfacefragments_impl_map[fragmentname] = implementationMap

    def get_interface_fragment_implementations(
        self, fragmentname: str
    ) -> dict[str, str]:
        return self.interfacefragments_impl_map[fragmentname]

    def register_union_fragment_members(
        self, fragmentname: str, membersMap: dict[str, str]
    ) -> None:
        self.unionfragment_members_map[fragmentname] = membersMap

    def get_union_fragment_members(self, fragmentname: str) -> dict[str, str]:
        return self.unionfragment_members_map[fragmentname]

    def get_fragment_type(self, fragmentname: str) -> GraphQLNamedType:
        return self.fragment_type_map[fragmentname]

    def reference_fragment(
        self, typename: str, parent: str, allow_forward: bool = True
    ) -> ast.Name | ast.Constant:
        return self._reference_generic(
            typename,
            parent,
            self.style_fragment_class,
            self.fragment_class_map,
            "Fragment",
            allow_forward,
        )

    def get_interface_fragment_implementation_or_none(
        self, fragmentname: str, typename: str
    ) -> str | None:
        """The class of an interface fragment that is spread on a concrete type.

        A fragment defined on an interface (e.g. ``fragment Layer on Layer``)
        is generated as one implementation class per concrete type
        (``LayerImageLayer``, ``LayerMeshLayer``, ...) rather than a single
        class named after the fragment. When such a fragment is spread into a
        field whose type is a concrete object (``createLayer: ImageLayer!``),
        the reference must point at that object's implementation class.

        ``None`` when ``fragmentname`` is not on an interface, or when ``typename``
        is none of its implementations.
        """
        return self.interfacefragments_impl_map.get(fragmentname, {}).get(typename)

    def inherit_fragment(self, typename: str, allow_forward: bool = True) -> str:
        if typename not in self.fragment_class_map:
            raise RegistryError(
                f"Fragment {typename} is not yet defined but referenced by. Please change the order in your fragments."
            )
        return self.fragment_class_map[typename]

    def generate_node_name(self, node_name: str) -> str:
        for styler in self.stylers:
            node_name = styler.style_node_name(node_name)

        if iskeyword(node_name):
            return node_name + "_"

        return node_name

    def generate_parameter_name(self, node_name: str) -> str:
        for styler in self.stylers:
            node_name = styler.style_parameter_name(node_name)

        if iskeyword(node_name):
            return node_name + "_"

        return node_name

    def answer_name(self, classname: str, key: str) -> str:
        """The attribute of a class that holds what is answered under ``key``."""
        fields = self.model_fields.get(classname, {})
        return fields.get(key) or self.generate_node_name(key)

    def name_function(self, name: str, operation: str) -> str:
        """A name for the function of an operation that hides nothing the module uses."""
        used = {imported.rpartition(".")[2] for imported in self._imports} | self._taken
        while iskeyword(name) or (
            self._functions.get(name) != operation
            and (name in self._functions or name in used)
        ):
            name += "_"
        self._functions[name] = operation
        return name

    def style_query_class(self, typename: str) -> str:
        return self._class_name("query", typename, "style_query_name")

    def generate_query(self, typename: str) -> str:
        assert typename not in self.query_class_map, (
            f"Type {typename} was already registered, cannot register annew"
        )
        classname = self.style_query_class(typename)
        self.query_class_map[typename] = classname
        return classname

    def style_mutation_class(self, typename: str) -> str:
        return self._class_name("mutation", typename, "style_mutation_name")

    def generate_mutation(self, typename: str) -> str:
        assert typename not in self.mutation_class_map, (
            f"Type {typename} was already registered, cannot register annew"
        )
        classname = self.style_mutation_class(typename)
        self.mutation_class_map[typename] = classname
        return classname

    def style_subscription_class(self, typename: str) -> str:
        return self._class_name("subscription", typename, "style_subscription_name")

    def generate_subscription(self, typename: str) -> str:
        assert typename not in self.subscription_class_map, (
            f"Type {typename} was already registered, cannot register annew"
        )
        classname = self.style_subscription_class(typename)
        self.subscription_class_map[typename] = classname
        return classname

    def register_import(self, name: str) -> None:
        if name in ("bool", "str", "int", "float", "dict", "list", "tuple"):
            return

        self._imports.add(name)

    @property
    def registered_imports(self) -> set[str]:
        return set(self._imports)

    def generate_imports(self) -> list[ast.AST]:
        """Generate the imports for the generated code. This is used to generate the"""
        imports: list[ast.AST] = []

        lone_top_imports: set[str] = set()
        top_level: dict[str, set[str]] = {}
        for name in self._imports:
            if "." not in name:
                lone_top_imports.add(name)
            else:
                top_level.setdefault(".".join(name.split(".")[:-1]), set()).add(
                    name.split(".")[-1]
                )

        # Sorted, like the forward references below: `_imports` and the per-module
        # name sets are sets, so unsorted iteration reorders the import block on
        # every run (PYTHONHASHSEED). That turns any regeneration into an
        # unreviewable diff even when no generated code actually changed.
        for lone_top_import in sorted(lone_top_imports):
            imports.append(ast.Import(names=[ast.alias(name=lone_top_import)]))

        for top_level_name in sorted(top_level):
            imports.append(
                ast.ImportFrom(
                    module=top_level_name,
                    names=[
                        ast.alias(name=name)
                        for name in sorted(top_level[top_level_name])
                    ],
                    level=0,
                )
            )

        return imports

    def generate_builtins(self) -> list[ast.AST]:
        """Generate the builtins for the generated code. This is used to generate the"""
        builtins: list[ast.AST] = []

        # Sorted for the same reason as the imports above: `_builtins` is a set.
        for built_in in sorted(self._builtins):
            node = (
                ast.parse(_GIVEN_SRC.format(unset=self.reference_unset().id)).body
                if built_in == "_given"
                else built_in_map[built_in]
            )
            if not self.config.use_union_operator:
                node = _PRE_PEP604.get(built_in, node)
            if isinstance(node, list):
                builtins.extend(node)
            else:
                builtins.append(node)

        return builtins

    def generate_forward_refs(self, deferred: Collection[str] = ()) -> list[ast.AST]:
        tree: list[ast.AST] = []

        for reference in sorted(self.forward_references.difference(deferred)):
            tree.append(
                ast.Expr(
                    value=ast.Call(
                        func=ast.Attribute(
                            value=ast.Name(
                                id=reference,
                                ctx=ast.Load(),
                            ),
                            attr="model_rebuild",
                            ctx=ast.Load(),
                        ),
                        keywords=[],
                        args=[],
                    )
                )
            )

        return tree

    def register_fragment_document(
        self, typename: str, document: str, spreads: set[str]
    ) -> None:
        assert typename not in self.fragment_document_map, (
            f"{typename} already registered"
        )
        self.fragment_document_map[typename] = document
        self.fragment_spread_map[typename] = spreads

    def reference_fragment_text(self, fragmentname: str) -> ast.Name:
        """The module level string that holds a fragment's own text."""
        self._fragment_texts.add(fragmentname)
        return ast.Name(id=f"_fragment_{fragmentname}", ctx=ast.Load())

    def generate_fragment_texts(self) -> list[ast.stmt]:
        """The fragment texts that were referenced, one string each."""
        return [
            ast.Assign(
                targets=[ast.Name(id=f"_fragment_{name}", ctx=ast.Store())],
                value=ast.Constant(value=text),
            )
            for name, text in self.fragment_document_map.items()
            if name in self._fragment_texts
        ]

    def claim_client_class(self, name: str) -> None:
        """Refuse a client class named like another class of the module: the last one would win."""
        taken = self._client_classes.union(
            *(
                classes.values()
                for classes in (
                    self.enum_class_map,
                    self.inputtype_class_map,
                    self.object_class_map,
                    self.interface_baseclass_map,
                    self.fragment_class_map,
                    self.query_class_map,
                    self.mutation_class_map,
                    self.subscription_class_map,
                )
            )
        )
        if name in taken:
            raise RegistryError(f"Two generated classes are named {name!r}")
        self._client_classes.add(name)

    def mark_described(self, typename: str) -> None:
        """Say that a class of its own describes this type."""
        self._described.add(typename)

    def describe_once(self, type_: GraphQLNamedType) -> list[ast.Expr]:
        """The type's description as a docstring, on the first class that asks for it.

        A type selected in many places has a class for each: one description will do."""
        if not type_.description or type_.name in self._described:
            return []
        self.mark_described(type_.name)
        return [ast.Expr(value=ast.Constant(value=type_.description))]

    def reference_given(self) -> ast.Name:
        """The function that drops the arguments a caller left ``UNSET``."""
        self.reference_unset()
        self.register_import("builtins")
        self.register_builtin("_given")
        return ast.Name(id="_given", ctx=ast.Load())

    def reference_unset(self) -> ast.Name:
        """Returns the name of the UNSET sentinel instance, importing the user's
        override (config.unset_instance) or generating the builtin bundle."""
        override = self.config.unset_instance
        if override:
            self.register_import(override)
            return ast.Name(id=override.split(".")[-1], ctx=ast.Load())
        self.register_builtin("UNSET")
        return ast.Name(id="UNSET", ctx=ast.Load())

    def reference_unset_type(self) -> ast.Name:
        """Returns the name of the UNSET sentinel type, importing the user's
        override (config.unset_type_class) or generating the builtin bundle."""
        override = self.config.unset_type_class
        if override:
            self.register_import(override)
            return ast.Name(id=override.split(".")[-1], ctx=ast.Load())
        self.register_builtin("UNSET")
        return ast.Name(id="UnsetType", ctx=ast.Load())

    def reference_graphql_default(self) -> ast.Name:
        """Returns the name of the GraphQLDefault metadata marker, importing the
        user's override (config.graphql_default_class) or generating the builtin."""
        override = self.config.graphql_default_class
        if override:
            self.register_import(override)
            return ast.Name(id=override.split(".")[-1], ctx=ast.Load())
        self.register_builtin("GraphQLDefault")
        return ast.Name(id="GraphQLDefault", ctx=ast.Load())

    def reference_deprecated(self) -> ast.Name:
        """Returns the name of the Deprecated metadata marker, importing the user's
        override (config.deprecated_class) or generating the builtin."""
        override = self.config.deprecated_class
        if override:
            self.register_import(override)
            return ast.Name(id=override.split(".")[-1], ctx=ast.Load())
        self.register_builtin("Deprecated")
        return ast.Name(id="Deprecated", ctx=ast.Load())

    def reference_not_null(self) -> ast.expr:
        """The validator that refuses an explicit ``None``. A default is not validated,
        so what is left out still reads as ``None``."""
        self.register_import("pydantic.BeforeValidator")
        self.register_builtin("_not_null")
        return nodes.call("BeforeValidator", nodes.ref("_not_null"))

    def register_scalar(self, scalar_type: str, python_type: str) -> None:
        self.scalar_map[scalar_type] = python_type

    def reference_scalar(self, scalar_type: str) -> ast.Name:
        if scalar_type in self.scalar_map:
            python_type = self.scalar_map[scalar_type]
            if "." in python_type:
                return nodes.imported(python_type, self)
            return nodes.ref(python_type)

        raise NoScalarFound(
            f"No python equivalent found for {scalar_type}. Please define in scalar_definitions"
        )

    def warn(self, message: str) -> None:
        self.log(message, level="WARNING")


def _selects(node: FieldNode) -> str:
    return print_ast(node.selection_set) if node.selection_set else ""


#: The python type a stamped directive argument of a builtin scalar holds.
_SCALAR_CLASS_VAR_TYPES = {
    "String": "str",
    "ID": "str",
    "Int": "int",
    "Float": "float",
    "Boolean": "bool",
}


def _class_var_annotation(
    type_: GraphQLInputType, registry: "ClassRegistry"
) -> ast.expr:
    """The annotation of a class variable holding a value of the GraphQL input type ``type_``."""
    inner = get_nullable_type(type_)
    annotation: ast.expr
    if is_list_type(inner):
        item = _class_var_annotation(inner.of_type, registry)
        annotation = nodes.tuple_of(item, registry)
    elif is_enum_type(inner):
        annotation = nodes.ref("str")
    elif is_input_object_type(inner):
        annotation = nodes.dict_of(nodes.imported("typing.Any", registry), registry)
    elif str(inner) in _SCALAR_CLASS_VAR_TYPES:
        annotation = nodes.ref(_SCALAR_CLASS_VAR_TYPES[str(inner)])
    else:
        annotation = nodes.imported("typing.Any", registry)
    if is_non_null_type(type_):
        return annotation
    return nodes.optional(annotation, registry)


def _frozen(value: object) -> object:
    """``value`` with every list a tuple, so its ``repr`` is a literal of an immutable value."""
    if isinstance(value, list):
        return tuple(_frozen(v) for v in value)
    if isinstance(value, dict):
        return {k: _frozen(v) for k, v in value.items()}
    return value


def _directive_argument_value(application, name: str, argument) -> object:  # noqa: ANN001 - graphql-core nodes
    """The python value of argument ``name`` of one directive application.

    An enum value is its name. An omitted argument takes the definition's default.
    """
    from turms.schema_lookup import get_default_value

    node = next(
        (a.value for a in application.arguments or () if a.name.value == name), None
    )
    if node is None:
        value = get_default_value(argument)
        if value is Undefined:
            raise RegistryError(
                f"class_fields: an application of @{application.name.value} gives no "
                f"{name!r} and the directive declares no default for it"
            )
    else:
        value = value_from_ast(node, argument.type)
        if value is Undefined:
            raise RegistryError(
                f"class_fields: @{application.name.value}({name}: ...) is not a valid "
                f"{argument.type}"
            )
    return _frozen(value)
