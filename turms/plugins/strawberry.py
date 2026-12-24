import ast
from collections.abc import Callable, Iterator, Sequence
from typing import ClassVar, Protocol, TypeAlias, TypeVar, runtime_checkable

from graphql import (
    BooleanValueNode,
    ConstDirectiveNode,
    ConstValueNode,
    EnumValueNode,
    FloatValueNode,
    GraphQLArgument,
    GraphQLEnumType,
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
    IntValueNode,
    ListValueNode,
    NullValueNode,
    ObjectValueNode,
    StringValueNode,
    Undefined,
)
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig, ImportableFunctionMixin
from turms.plugins.base import Plugin, PluginConfig, rename_deprecated_keys
from turms.registry import ClassRegistry
from turms.schema_lookup import get_default_value
from turms.utils import (
    convert_default_value_to_ast,
    get_additional_bases_for_type,
    interface_is_extended_by_other_interfaces,
    is_oneof_input_type,
)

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
    field: GraphQLField | GraphQLInputField,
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
) -> ast.expr:
    """The annotation of a field or an argument of the class ``parent``."""
    if isinstance(type_, GraphQLNonNull):
        return generate_annotation(
            type_.of_type, parent, config, registry, is_optional=False
        )

    annotation: ast.expr
    if isinstance(type_, GraphQLScalarType):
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
    elif isinstance(type_, GraphQLList):
        item = generate_annotation(type_.of_type, parent, config, registry)
        annotation = nodes.list_of(item, registry)
    else:
        raise NotImplementedError(f"Unknown type {type_!r}")  # pragma: no cover

    return nodes.optional(annotation, registry) if is_optional else annotation


def convert_valuenode_to_ast(value: ConstValueNode) -> ast.expr:
    if isinstance(value, NullValueNode):
        return ast.Constant(value=None)
    if isinstance(
        value, (StringValueNode, IntValueNode, FloatValueNode, BooleanValueNode)
    ):
        return ast.Constant(value=value.value)
    if isinstance(value, EnumValueNode):
        return ast.Constant(value=value)
    if isinstance(value, ListValueNode):
        return ast.List(
            elts=[convert_valuenode_to_ast(item) for item in value.values],
            ctx=ast.Load(),
        )
    if isinstance(value, ObjectValueNode):
        return ast.Dict(
            keys=[ast.Constant(value=field.name.value) for field in value.fields],
            values=[convert_valuenode_to_ast(field.value) for field in value.fields],
        )
    raise NotImplementedError(f"Unknown default value {value!r}")


def _directive_field(
    name: str,
    argument: GraphQLArgument,
    parent: str,
    config: GeneratorConfig,
    registry: ClassRegistry,
) -> ast.AnnAssign:
    default = convert_default_value_to_ast(get_default_value(argument))
    return nodes.field(
        registry.generate_node_name(name),
        generate_annotation(argument.type, parent, config, registry),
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
        registry.register_import("strawberry.schema_directive.Location")
        locations: list[ast.expr] = [
            nodes.parsed(f"Location.{location.name}")
            for location in directive.locations
        ]
        keyword = ast.keyword(
            arg="locations", value=ast.List(elts=locations, ctx=ast.Load())
        )
        fields = [
            _directive_field(key, argument, name, config, registry)
            for key, argument in directive.args.items()
        ]
        tree.append(
            nodes.class_def(name, [], fields, [_call("schema_directive", [keyword])])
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
            body.append(nodes.assign(str(value_key), ast.Constant(value=held)))
            description = value.description
            if value.deprecation_reason:
                description = f"DEPRECATED: {description}"
            body += _documented(description)
        directives = generate_directive_keywords(type_, plugin_config)
        tree.append(
            nodes.class_def(
                registry.generate_enum(key),
                [nodes.ref("Enum")],
                body,
                [_decorator("enum", directives)],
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

    # Functional configuration:
    generate_directives_func: StrawberryGenerateFunc = default_generate_directives
    generate_enums_func: StrawberryGenerateFunc = default_generate_enums


def generate_directive_keywords(
    definition: GraphQLNamedType | GraphQLField, plugin_config: StrawberryPluginConfig
) -> list[ast.keyword]:
    """``directives=[...]``, if the schema applies any to this type or field."""
    applied: Sequence[ConstDirectiveNode] = (
        (definition.ast_node.directives or ()) if definition.ast_node else ()
    )
    calls: list[ast.expr] = [
        nodes.call(
            directive.name.value,
            keywords=[
                ast.keyword(
                    arg=argument.name.value,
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
    registry: ClassRegistry,
) -> ast.AnnAssign:
    """A field of an input. One that a caller may leave out needs a default in python,
    or the constructor asks for it."""
    keywords = _description_keywords(field)
    default = convert_default_value_to_ast(get_default_value(field))
    if default is None and not isinstance(field.type, GraphQLNonNull):
        default = ast.Constant(value=None)
    if default is not None:
        keywords.append(_default_keyword(default))
    return nodes.field(
        registry.generate_node_name(key),
        generate_annotation(field.type, parent, config, registry),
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
        keywords = generate_directive_keywords(type_, plugin_config)
        if is_oneof_input_type(type_):
            keywords.append(nodes.keyword("one_of", True))
        name = registry.generate_inputtype(key)
        fields = [
            _input_field(field_key, field, name, config, registry)
            for field_key, field in type_.fields.items()
        ]
        tree.append(
            nodes.class_def(
                name,
                [
                    *get_additional_bases_for_type(type_.name, config, registry),
                    *nodes.refs(plugin_config.input_bases),
                ],
                [*_documented(type_.description), *fields],
                [_decorator("input", keywords)],
            )
        )
    return tree


#: The root types, by the decorator of their fields, which are always resolvers.
_ROOT_DECORATORS = {
    "Query": "field",
    "Mutation": "mutation",
    "Subscription": "subscription",
}


def _has_default(argument: GraphQLArgument) -> bool:
    return get_default_value(argument) not in (None, Undefined)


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

    defaults: list[ast.expr] = []
    # Those with a default have to follow those without
    for key, argument in sorted(
        field.args.items(), key=lambda item: _has_default(item[1])
    ):
        annotation = generate_annotation(
            argument.type,
            parent,
            config,
            registry,
            is_optional=not _has_default(argument),
        )
        args.append(
            ast.arg(arg=registry.generate_parameter_name(key), annotation=annotation)
        )
        if _has_default(argument):
            defaults.append(ast.Constant(value=get_default_value(argument)))
    return _arguments(args, defaults)


def _type_field(
    key: str,
    field: GraphQLField,
    typename: str,
    parent: str,
    config: GeneratorConfig,
    plugin_config: StrawberryPluginConfig,
    registry: ClassRegistry,
) -> ast.stmt:
    """A plain field, or a resolver to fill in where it takes arguments or is a root's."""
    name = registry.generate_node_name(key)
    keywords = _description_keywords(field)
    keywords += generate_directive_keywords(field, plugin_config)
    returns = generate_annotation(field.type, parent, config, registry)

    if not field.args and typename not in _ROOT_DECORATORS:
        return nodes.field(
            name, returns, _call("field", keywords) if keywords else None
        )

    args = _resolver_arguments(field, parent, config, plugin_config, registry)
    decorators: list[ast.expr] = [
        _call(_ROOT_DECORATORS.get(typename, "field"), keywords)
    ]
    body: list[ast.stmt] = [
        *_documented(field.description),
        ast.Return(value=ast.Constant(value=None)),
    ]
    if typename == "Subscription":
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
        fields = [
            _type_field(field_key, field, key, name, config, plugin_config, registry)
            for field_key, field in type_.fields.items()
        ]
        directives = generate_directive_keywords(type_, plugin_config)
        tree.append(
            nodes.class_def(
                name,
                bases,
                [*_documented(type_.description), *fields],
                [_decorator(decorator, directives)],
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
        keywords = generate_directive_keywords(scalar, plugin_config)
        if scalar.description:
            keywords.append(nodes.keyword("description", scalar.description))
        for name in ("serialize", "parse_value"):
            keywords.append(
                ast.keyword(arg=name, value=nodes.parsed("lambda value: value"))
            )
        new_type = nodes.call("NewType", ast.Constant(value=key), nodes.ref("str"))
        tree.append(nodes.assign(key, _call("scalar", keywords, new_type)))
        registry.register_scalar(key, key)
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
