import ast
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import ClassVar, Protocol, TypeAlias, TypeVar, runtime_checkable

from graphql import (
    ConstDirectiveNode,
    ConstValueNode,
    GraphQLArgument,
    GraphQLEnumType,
    GraphQLEnumValue,
    GraphQLField,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLInterfaceType,
    GraphQLList,
    GraphQLNamedType,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLSchema,
    GraphQLType,
    GraphQLUnionType,
    Undefined,
)
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig, ImportableFunctionMixin
from turms.names import distinct_names, free_name, member_name
from turms.plugins.base import Plugin, PluginConfig, rename_deprecated_keys
from turms.registry import ClassRegistry
from turms.schema_lookup import get_default_value
from turms.settle import BUILTINS, names_read, qualified
from turms.utils import (
    convert_default_value_to_ast,
    get_additional_bases_for_type,
    interface_is_extended_by_other_interfaces,
    is_oneof_input_type,
    parse_value_node,
)

#: Where strawberry can apply a directive: in the schema, and not in a document.
_SCHEMA_LOCATIONS = {
    *("SCHEMA", "SCALAR", "OBJECT", "FIELD_DEFINITION", "ARGUMENT_DEFINITION"),
    *("INTERFACE", "UNION", "ENUM", "ENUM_VALUE"),
    *("INPUT_OBJECT", "INPUT_FIELD_DEFINITION"),
}

NamedT = TypeVar("NamedT", bound=GraphQLNamedType)


@runtime_checkable
class StrawberryGenerateFunc(ImportableFunctionMixin, Protocol):
    def __call__(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        plugin_config: "StrawberryPluginConfig",
        registry: ClassRegistry,
    ) -> list[ast.AST]: ...  # pragma: no cover


GenerateFunc: TypeAlias = Callable[
    [GraphQLSchema, GeneratorConfig, "StrawberryPluginConfig", ClassRegistry],
    list[ast.AST],
]


def _strawberry(name: str) -> ast.expr:
    return ast.Attribute(value=nodes.ref("strawberry"), attr=name, ctx=ast.Load())


def _call(name: str, keywords: Sequence[ast.keyword], *args: ast.expr) -> ast.Call:
    """``strawberry.<name>(...)``."""
    return ast.Call(func=_strawberry(name), args=[*args], keywords=[*keywords])


def _decorator(name: str, keywords: Sequence[ast.keyword]) -> ast.expr:
    """``@strawberry.<name>``, called only if there is something to say."""
    return _call(name, keywords) if keywords else _strawberry(name)


def _default_keyword(default: ast.expr) -> ast.keyword:
    """``default=``, or a factory for what can be changed."""
    if isinstance(default, (ast.List, ast.Dict)):
        factory = ast.Lambda(args=_arguments(), body=default)
        return ast.keyword(arg="default_factory", value=factory)
    return ast.keyword(arg="default", value=default)


def _arguments(
    args: Sequence[ast.arg] = (), defaults: Sequence[ast.expr] = ()
) -> ast.arguments:
    return ast.arguments(
        args=[*args],
        posonlyargs=[],
        kwonlyargs=[],
        kw_defaults=[],
        defaults=[*defaults],
    )


def _documented(description: str | None) -> list[ast.stmt]:
    return [nodes.docstring(description)] if description else []


def _description_keywords(
    field: GraphQLField | GraphQLInputField | GraphQLArgument | GraphQLEnumValue,
) -> list[ast.keyword]:
    keywords = []
    if field.description:
        keywords.append(nodes.keyword("description", field.description))
    if field.deprecation_reason:
        keywords.append(nodes.keyword("deprecation_reason", field.deprecation_reason))
    return keywords


def _types(
    schema: GraphQLSchema, kind: type[NamedT], plugin_config: "StrawberryPluginConfig"
) -> Iterator[tuple[str, NamedT]]:
    """The types of one kind that the config does not skip."""
    for name, type_ in schema.type_map.items():
        if isinstance(type_, kind) and not _skipped(name, plugin_config):
            yield name, type_


def _skipped(name: str, plugin_config: "StrawberryPluginConfig") -> bool:
    if name.startswith("__"):
        return plugin_config.skip_double_underscore or plugin_config.skip_underscore
    return plugin_config.skip_underscore and name.startswith("_")


def generate_annotation(
    type_: GraphQLType,
    parent: str,
    config: GeneratorConfig,
    registry: ClassRegistry,
    is_optional: bool = True,
    exact: bool = False,
) -> ast.expr:
    """The annotation of a field or an argument of the class ``parent``."""
    if isinstance(type_, GraphQLNonNull):
        return generate_annotation(
            type_.of_type, parent, config, registry, is_optional=False, exact=exact
        )

    annotation: ast.expr
    if isinstance(type_, GraphQLScalarType):
        if exact and type_.name == "ID" and "ID" not in config.scalar_definitions:
            annotation = _strawberry("ID")
        else:
            annotation = registry.reference_scalar(type_.name)
    elif isinstance(type_, GraphQLEnumType):
        annotation = registry.reference_enum(
            type_.name, parent, allow_forward=not config.force_plugin_order
        )
    elif isinstance(type_, GraphQLInputObjectType):
        annotation = registry.reference_inputtype(type_.name, parent)
    elif isinstance(type_, GraphQLInterfaceType):
        annotation = registry.reference_interface(type_.name, parent)
    elif isinstance(type_, GraphQLObjectType):
        annotation = registry.reference_object(type_.name, parent)
    elif isinstance(type_, GraphQLUnionType):
        members = [
            generate_annotation(member, parent, config, registry, is_optional=False)
            for member in type_.types
        ]
        annotation = nodes.union(members, registry)
        if exact:
            registry.register_import("typing.Annotated")
            keywords = [nodes.keyword("name", type_.name)]
            if type_.description:
                keywords.append(nodes.keyword("description", type_.description))
            annotation = nodes.subscript(
                "Annotated", annotation, _call("union", keywords)
            )
    elif isinstance(type_, GraphQLList):
        item = generate_annotation(type_.of_type, parent, config, registry, exact=exact)
        annotation = nodes.list_of(item, registry)
    else:
        raise NotImplementedError(f"Unknown type {type_!r}")  # pragma: no cover

    return nodes.optional(annotation, registry) if is_optional else annotation


def convert_valuenode_to_ast(value: ConstValueNode) -> ast.expr:
    """A value in the schema: an enum as the name of the member, which strawberry takes."""
    return convert_default_value_to_ast(parse_value_node(value)) or ast.Constant(None)


def _served_name(name: str) -> str:
    """What strawberry makes of a python name."""
    first, *rest = name.split("_")
    return first + "".join(part.capitalize() or "_" for part in rest)


def _class_keywords(
    type_: GraphQLNamedType,
    classname: str,
    style: str,
    plugin_config: "StrawberryPluginConfig",
    registry: ClassRegistry,
) -> list[ast.keyword]:
    """``name=``, if the class had to be named differently or ``exact`` asks for it."""
    key = type_.name
    keywords: list[ast.keyword] = []
    renamed = classname != free_name(registry.styled(key, style), ())
    if renamed or (plugin_config.exact and _served_name(classname) != key):
        keywords.append(nodes.keyword("name", key))
    if plugin_config.exact and type_.description:
        keywords.append(nodes.keyword("description", type_.description))
    return keywords


def _name_field(field: ast.stmt, key: str) -> None:
    """Add ``name=`` to the ``strawberry.field(...)`` of a field."""
    name = nodes.keyword("name", key)
    if isinstance(field, ast.AnnAssign):
        if not isinstance(field.value, ast.Call):
            field.value = _call("field", [])
        field.value.keywords.insert(0, name)
    elif isinstance(field, (ast.FunctionDef, ast.AsyncFunctionDef)):
        decorator = field.decorator_list[0]
        if not isinstance(decorator, ast.Call):
            decorator = ast.Call(func=decorator, args=[], keywords=[])
            field.decorator_list[0] = decorator
        decorator.keywords.insert(0, name)


def _settle_fields(
    classname: str,
    fields: Mapping[str, ast.stmt],
    plugin_config: "StrawberryPluginConfig",
    registry: ClassRegistry,
) -> list[ast.stmt]:
    """The fields of a class, by their GraphQL name, so that none hides another one or
    what an annotation names."""
    read: set[str] = {"strawberry"}
    bound: set[str] = set()
    annotated: list[ast.AnnAssign | ast.arg] = []
    functions: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for field in fields.values():
        if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name):
            annotated.append(field)
            if field.value:
                bound.add(field.target.id)
        elif isinstance(field, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(field)
            annotated += field.args.args
            bound.add(field.name)
    for part in annotated:
        read |= names_read(part.annotation) if part.annotation else set()
    for function in functions:
        read |= names_read(function.returns) if function.returns else set()

    hidden = bound & read
    if builtin := hidden & BUILTINS:
        registry.register_import("builtins")
        for part in annotated:
            if part.annotation:
                part.annotation = qualified(part.annotation, builtin)
        for function in functions:
            if function.returns:
                function.returns = qualified(function.returns, builtin)

    names = registry.model_fields.setdefault(classname, {})
    # Who has the name already keeps it
    for key in sorted(fields, key=lambda key: registry.generate_node_name(key) != key):
        old = registry.generate_node_name(key)
        new = names[key] = free_name(old, {*names.values(), *(hidden - builtin)})
        field = fields[key]
        if new != old or (plugin_config.exact and _served_name(new) != key):
            _name_field(field, key)
        if isinstance(field, ast.AnnAssign):
            field.target = ast.Name(id=new, ctx=ast.Store())
        elif isinstance(field, (ast.FunctionDef, ast.AsyncFunctionDef)):
            field.name = new
    return list(fields.values())


def _directive_field(
    name: str,
    argument: GraphQLArgument,
    parent: str,
    config: GeneratorConfig,
    plugin_config: "StrawberryPluginConfig",
    registry: ClassRegistry,
) -> ast.AnnAssign:
    default = convert_default_value_to_ast(get_default_value(argument))
    if default is None and not isinstance(argument.type, GraphQLNonNull):
        default = ast.Constant(value=None)
    # The enums and inputs come later
    ahead = config.model_copy(update={"force_plugin_order": False})
    return nodes.field(
        registry.generate_node_name(name),
        generate_annotation(
            argument.type, parent, ahead, registry, exact=plugin_config.exact
        ),
        _call("field", [_default_keyword(default)]) if default else None,
    )


def default_generate_directives(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: "StrawberryPluginConfig",
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    for directive in client_schema.directives:
        name = directive.name
        if name in plugin_config.builtin_directives or _skipped(name, plugin_config):
            continue
        locations: list[ast.expr] = [
            nodes.parsed(f"Location.{location.name}")
            for location in directive.locations
            if location.name in _SCHEMA_LOCATIONS
        ]
        if not locations:
            registry.warn(f"@{name} is for documents: no class is generated for it")
            continue
        registry.register_import("strawberry.schema_directive.Location")
        classname = registry.style_directive_class(name)
        keywords = [
            ast.keyword(arg="locations", value=ast.List(elts=locations, ctx=ast.Load()))
        ]
        served = _served_name(classname)
        if classname != name or (
            plugin_config.exact and served[0].lower() + served[1:] != name
        ):
            keywords.append(nodes.keyword("name", name))
        if directive.is_repeatable:
            keywords.append(nodes.keyword("repeatable", True))
        fields = {
            key: _directive_field(
                key, argument, classname, config, plugin_config, registry
            )
            for key, argument in directive.args.items()
        }
        body = _settle_fields(classname, fields, plugin_config, registry)
        tree.append(
            nodes.class_def(classname, [], body, [_call("schema_directive", keywords)])
        )
    return tree


def default_generate_enums(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: "StrawberryPluginConfig",
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    for key, type_ in _types(client_schema, GraphQLEnumType, plugin_config):
        registry.register_import("enum.Enum")
        body = _documented(type_.description)
        for value_key, value in type_.values.items():
            # An enum of a schema written in python holds the members of that enum
            held = value.value if isinstance(value.value, str) else value.value.value
            member, keywords = member_name(value_key), []
            if member != value_key:
                keywords.append(nodes.keyword("name", value_key))
            if plugin_config.exact:
                keywords += _description_keywords(value)
            keywords += generate_directive_keywords(value, plugin_config, registry)
            constant = ast.Constant(value=held)
            said = _call("enum_value", keywords, constant) if keywords else constant
            body.append(nodes.assign(member, said))
            description = value.description
            if value.deprecation_reason:
                description = f"DEPRECATED: {description}"
            body += _documented(description)
        classname = registry.generate_enum(key)
        keywords = _class_keywords(
            type_, classname, "style_enum_name", plugin_config, registry
        ) + generate_directive_keywords(type_, plugin_config, registry)
        tree.append(
            nodes.class_def(
                classname, [nodes.ref("Enum")], body, [_decorator("enum", keywords)]
            )
        )
    return tree


class StrawberryPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(env_prefix="TURMS_PLUGINS_STRAWBERRY_")
    type: str = "turms.plugins.strawberry.StrawberryPlugin"
    generate_directives: bool = True
    generate_scalars: bool = True
    builtin_directives: list[str] = [
        "include",
        "skip",
        "deprecated",
        "specifiedBy",
        "oneOf",
    ]
    builtin_scalars: list[str] = ["String", "Boolean", "DateTime", "Int", "Float", "ID"]
    generate_enums: bool = True
    generate_types: bool = True
    generate_inputs: bool = True
    input_bases: list[str] = []

    @model_validator(mode="before")
    @classmethod
    def _rename_deprecated(cls, values: object) -> object:
        return rename_deprecated_keys(values, {"inputtype_bases": "input_bases"})

    skip_underscore: bool = False
    skip_double_underscore: bool = True
    resolver_info_argument: bool = False
    exact: bool = False
    """Serve the schema as it is written. Strawberry otherwise makes ``fooBar`` of
    ``foo_bar`` and names a union after its members, an ``ID`` is a ``String``, and most
    descriptions stay in the code."""

    # Functional configuration:
    generate_directives_func: StrawberryGenerateFunc = default_generate_directives
    generate_enums_func: StrawberryGenerateFunc = default_generate_enums


def generate_directive_keywords(
    definition: GraphQLNamedType
    | GraphQLField
    | GraphQLInputField
    | GraphQLArgument
    | GraphQLEnumValue,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry | None = None,
) -> list[ast.keyword]:
    """``directives=[...]``, if the schema applies any to this type or field."""

    def class_of(name: str) -> str:
        return registry.style_directive_class(name) if registry else name

    def parameter(directive: str, name: str) -> str:
        fields = registry.model_fields if registry else {}
        return fields.get(class_of(directive), {}).get(name, name)

    applied: Sequence[ConstDirectiveNode] = (
        (definition.ast_node.directives or ()) if definition.ast_node else ()
    )
    calls: list[ast.expr] = [
        nodes.call(
            class_of(directive.name.value),
            keywords=[
                ast.keyword(
                    arg=parameter(directive.name.value, argument.name.value),
                    value=convert_valuenode_to_ast(argument.value),
                )
                for argument in directive.arguments or ()
            ],
        )
        for directive in applied
        if directive.name.value not in plugin_config.builtin_directives
    ]
    if not calls:
        return []
    return [ast.keyword(arg="directives", value=ast.List(elts=calls, ctx=ast.Load()))]


def _input_field(
    key: str,
    field: GraphQLInputField,
    parent: str,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
    one_of: bool = False,
) -> ast.AnnAssign:
    """A field of an input. One that a caller may leave out needs a default in python,
    or the constructor asks for it: for one of a ``@oneOf`` input, which may have no
    default in GraphQL, it is ``UNSET``."""
    keywords = _description_keywords(field)
    default = convert_default_value_to_ast(get_default_value(field))
    if one_of:
        default = _strawberry("UNSET")
    elif default is None and not isinstance(field.type, GraphQLNonNull):
        default = ast.Constant(value=None)
    if default is not None:
        keywords.append(_default_keyword(default))
    keywords += generate_directive_keywords(field, plugin_config, registry)
    return nodes.field(
        registry.generate_node_name(key),
        generate_annotation(
            field.type, parent, config, registry, exact=plugin_config.exact
        ),
        _call("field", keywords) if keywords else None,
    )


def generate_inputs(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    for key, type_ in _types(client_schema, GraphQLInputObjectType, plugin_config):
        name = registry.generate_inputtype(key)
        keywords = _class_keywords(
            type_, name, "style_input_name", plugin_config, registry
        ) + generate_directive_keywords(type_, plugin_config, registry)
        one_of = is_oneof_input_type(type_)
        if one_of:
            keywords.append(nodes.keyword("one_of", True))
        fields = {
            field_key: _input_field(
                field_key, field, name, config, plugin_config, registry, one_of
            )
            for field_key, field in type_.fields.items()
        }
        tree.append(
            nodes.class_def(
                name,
                [
                    *get_additional_bases_for_type(type_.name, config, registry),
                    *nodes.refs(plugin_config.input_bases),
                ],
                [
                    *_documented(type_.description),
                    *_settle_fields(name, fields, plugin_config, registry),
                ],
                [_decorator("input", keywords)],
            )
        )
    return tree


def _root_decorator(name: str, schema: GraphQLSchema) -> str | None:
    """The decorator of the fields of a root type, which are always resolvers."""
    roots = {
        "field": schema.query_type,
        "mutation": schema.mutation_type,
        "subscription": schema.subscription_type,
    }
    return next((d for d, root in roots.items() if root and root.name == name), None)


def _resolver_arguments(
    field: GraphQLField,
    parent: str,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
) -> ast.arguments:
    args = [ast.arg(arg="self")]
    if plugin_config.resolver_info_argument:
        info = nodes.imported("strawberry.types.Info", registry)
        args.append(ast.arg(arg="info", annotation=info))

    # Strawberry passes something else under these names
    names = distinct_names(
        ((key, registry.generate_parameter_name(key)) for key in field.args),
        taken={"self", "info", "root"},
    )

    def omittable(argument: GraphQLArgument) -> bool:
        return (
            not isinstance(argument.type, GraphQLNonNull)
            or get_default_value(argument) is not Undefined
        )

    defaults: list[ast.expr] = []
    # Those with a default have to follow those without
    for key, argument in sorted(
        field.args.items(), key=lambda item: omittable(item[1])
    ):
        annotation = generate_annotation(
            argument.type, parent, config, registry, exact=plugin_config.exact
        )
        plain, name = registry.generate_parameter_name(key), names[key]
        keywords = _description_keywords(argument) if plugin_config.exact else []
        keywords += generate_directive_keywords(argument, plugin_config, registry)
        if name != plain or (plugin_config.exact and _served_name(name) != key):
            keywords.insert(0, nodes.keyword("name", key))
        if keywords:
            registry.register_import("typing.Annotated")
            annotation = nodes.subscript(
                "Annotated", annotation, _call("argument", keywords)
            )
        args.append(ast.arg(arg=name, annotation=annotation))
        if omittable(argument):
            default = get_default_value(argument)
            defaults.append(
                ast.Constant(value=None if default is Undefined else default)
            )
    return _arguments(args, defaults)


def _type_field(
    key: str,
    field: GraphQLField,
    root: str | None,
    parent: str,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
) -> ast.stmt:
    """A plain field, or a resolver to fill in where it takes arguments or is a root's."""
    name = registry.generate_node_name(key)
    keywords = _description_keywords(field)
    keywords += generate_directive_keywords(field, plugin_config, registry)
    returns = generate_annotation(
        field.type, parent, config, registry, exact=plugin_config.exact
    )

    if not field.args and not root:
        return nodes.field(
            name, returns, _call("field", keywords) if keywords else None
        )

    args = _resolver_arguments(field, parent, config, plugin_config, registry)
    decorators: list[ast.expr] = [_call(root or "field", keywords)]
    body: list[ast.stmt] = [
        *_documented(field.description),
        ast.Return(value=ast.Constant(value=None)),
    ]
    if root == "subscription":
        generator = nodes.imported("collections.abc.AsyncGenerator", registry).id
        returns = nodes.subscript(generator, returns, ast.Constant(value=None))
        return ast.AsyncFunctionDef(
            name, args, body, decorators, returns, type_params=[]
        )
    return ast.FunctionDef(name, args, body, decorators, returns, type_params=[])


def _inherited(
    type_: GraphQLObjectType | GraphQLInterfaceType, registry: ClassRegistry
) -> list[ast.expr]:
    """The interfaces of a type, without those another one of them already has."""
    interfaces = set(type_.interfaces)
    return [
        nodes.ref(registry.inherit_interface(interface.name))
        for interface in type_.interfaces
        if not interface_is_extended_by_other_interfaces(
            interface, interfaces - {interface}
        )
    ]


def generate_types(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    types: list[tuple[str, GraphQLObjectType | GraphQLInterfaceType]] = [
        *_types(client_schema, GraphQLInterfaceType, plugin_config),
        *_types(client_schema, GraphQLObjectType, plugin_config),
    ]
    for key, type_ in types:
        if isinstance(type_, GraphQLInterfaceType):
            name = registry.generate_interface(key, with_base=False)
            decorator = "interface"
        else:
            name = registry.generate_objecttype(key)
            decorator = "type"
        bases = [
            *get_additional_bases_for_type(type_.name, config, registry),
            *_inherited(type_, registry),
        ]
        root = _root_decorator(key, client_schema)
        fields = {
            field_key: _type_field(
                field_key, field, root, name, config, plugin_config, registry
            )
            for field_key, field in type_.fields.items()
        }
        keywords = _class_keywords(
            type_, name, "style_object_name", plugin_config, registry
        ) + generate_directive_keywords(type_, plugin_config, registry)
        tree.append(
            nodes.class_def(
                name,
                bases,
                [
                    *_documented(type_.description),
                    *_settle_fields(name, fields, plugin_config, registry),
                ],
                [_decorator(decorator, keywords)],
            )
        )
    return tree


def generate_scalars(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    for key, scalar in client_schema.type_map.items():
        if (
            not isinstance(scalar, GraphQLScalarType)
            or key in plugin_config.builtin_scalars
        ):
            continue
        registry.register_import("typing.NewType")
        name = free_name(key, ())
        keywords = generate_directive_keywords(scalar, plugin_config, registry)
        if name != key or (plugin_config.exact and _served_name(key) != key):
            keywords.append(nodes.keyword("name", key))
        if scalar.specified_by_url:
            keywords.append(nodes.keyword("specified_by_url", scalar.specified_by_url))
        if scalar.description:
            keywords.append(nodes.keyword("description", scalar.description))
        for how in ("serialize", "parse_value"):
            keywords.append(
                ast.keyword(arg=how, value=nodes.parsed("lambda value: value"))
            )
        new_type = nodes.call("NewType", ast.Constant(value=name), nodes.ref("str"))
        tree.append(nodes.assign(name, _call("scalar", keywords, new_type)))
        registry.register_scalar(key, name)
    return tree


class StrawberryPlugin(Plugin):
    """Generate Strawberry models for GraphQL objects

    This plugin generates Pydantic models for GraphQL ObjectTypes and Interfaces in your graphql schema.

    Attention: This plugin is not made for client side usage. Most likely you are looking for the
    operations, fragments and funcs plugin (that generates client side validation and query function
    for your documents (your operations, fragments and queries).


    """

    models: ClassVar[bool] = False
    config: StrawberryPluginConfig = Field(default_factory=StrawberryPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:
        registry.register_import("strawberry")
        registry.reserve_classes({"strawberry", "Enum", *BUILTINS})
        if self.config.resolver_info_argument:
            registry.reserve_classes({"Info"})

        def run(generate: GenerateFunc, wanted: bool) -> list[ast.AST]:
            if not wanted:
                return []
            return generate(client_schema, config, self.config, registry)

        # In this order: what comes first is referenced by name, the rest as a string
        return [
            *run(self.config.generate_directives_func, self.config.generate_directives),
            *run(generate_scalars, self.config.generate_directives),
            *run(self.config.generate_enums_func, self.config.generate_enums),
            *run(generate_inputs, self.config.generate_inputs),
            *run(generate_types, self.config.generate_types),
        ]
