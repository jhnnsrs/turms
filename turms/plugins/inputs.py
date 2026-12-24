import ast
import re
import textwrap
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from keyword import iskeyword
from typing import ClassVar

from graphql import (
    GraphQLInputObjectType,
    GraphQLInputType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLScalarType,
    GraphQLSchema,
    StringValueNode,
    Undefined,
)
from graphql.type.definition import (
    GraphQLEnumType,
)
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from turms import nodes
from turms.config import GeneratorConfig, GraphQLTypes, PythonType
from turms.errors import GenerationError
from turms.plugins.base import Plugin, PluginConfig, rename_deprecated_keys
from turms.plugins.funcs import generate_input_annotation as generate_param_annotation
from turms.referencer import (
    ReferenceRegistry,
    create_reference_registry_from_documents,
)
from turms.registry import ClassRegistry
from turms.schema_lookup import get_default_value
from turms.split import BY_USE
from turms.utils import (
    annotate_field_metadata,
    compose_field_documentation,
    generate_alias_keywords,
    generate_pydantic_config,
    get_additional_bases_for_type,
    is_oneof_input_type,
    parse_documents,
)


class InputsPluginConfig(PluginConfig):
    model_config = SettingsConfigDict(
        extra="forbid", env_prefix="TURMS_PLUGINS_INPUTS_"
    )
    type: str = "turms.plugins.inputs.InputsPlugin"
    input_bases: list[str] = ["pydantic.BaseModel"]
    skip_underscore: bool = True
    skip_unreferenced: bool = True
    typed_init: bool = False
    """Give each input a constructor signature of its own, seen by type checkers only.

    Without it a checker reads the constructor off the fields, and refuses the string,
    list or shorthand that the model would have validated. With it, lists take any
    iterable and the coercible maps apply; the fields keep their exact types."""
    coercible_scalars: dict[str, PythonType] = {}
    """What a constructor takes for a scalar, on top of the global map (see ``typed_init``)."""
    coercible_inputs: dict[str, PythonType] = {}
    """What a constructor takes beside an input model, on top of the global map (see
    ``typed_init``)."""
    coercible_fields: dict[str, PythonType] = {}
    """What a constructor takes for one field beside its type, by ``Input.field`` in
    GraphQL names (see ``typed_init``). A validator of the model does the coercion."""
    union_coercions: dict[str, PythonType] = {}
    """What turns a shorthand into a member of a ``@unionElementOf`` union, by the union's
    name: a function that takes whatever was given and returns it, or the member it stands
    for. The union's tag chooses the member, so a validator of a member's own comes too
    late. What the function takes is declared in ``coercible_inputs``."""

    @model_validator(mode="after")
    def _coercions_need_a_constructor(self) -> "InputsPluginConfig":
        if self.typed_init:
            return self
        if self.coercible_scalars or self.coercible_inputs or self.coercible_fields:
            raise ValueError(
                "the inputs plugin's coercible_* maps widen the constructors that "
                "typed_init generates: set typed_init to true"
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def _rename_deprecated(cls, values: object) -> object:
        return rename_deprecated_keys(values, {"inputtype_bases": "input_bases"})

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_options(cls, values: object) -> object:
        if isinstance(values, dict) and "allow_population_by_field_name" in values:
            raise ValueError(
                "'allow_population_by_field_name' was never read by the inputs "
                "plugin and was removed in turms 2.0. Use the top-level "
                "'options.populate_by_name' instead."
            )
        return values


def generate_input_annotation(
    type: GraphQLInputType,
    parent: str,
    config: GeneratorConfig,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
    is_optional: bool = True,
) -> ast.expr:
    if isinstance(type, GraphQLNonNull):
        return generate_input_annotation(
            type.of_type, parent, config, plugin_config, registry, is_optional=False
        )

    annotation: ast.expr
    if isinstance(type, GraphQLScalarType):
        annotation = registry.reference_scalar(type.name)
    elif isinstance(type, GraphQLInputObjectType):
        annotation = registry.reference_inputtype(type.name, parent)
    elif isinstance(type, GraphQLEnumType):
        annotation = registry.reference_enum(
            type.name, parent, allow_forward=not config.force_plugin_order
        )
    elif isinstance(type, GraphQLList):
        item = generate_input_annotation(
            type.of_type, parent, config, plugin_config, registry
        )
        freeze = config.freeze
        if (
            freeze.enabled
            and GraphQLTypes.INPUT in freeze.types
            and freeze.convert_list_to_tuple
        ):
            registry.register_import("typing.Tuple")
            annotation = nodes.subscript("Tuple", item, ast.Constant(value=...))
        else:
            registry.register_import("typing.List")
            annotation = nodes.subscript("List", item)
    else:
        raise NotImplementedError(f"Unknown input type {repr(type)}")

    return nodes.optional(annotation, registry) if is_optional else annotation


def generate_input_field_annotation(
    value_type: GraphQLInputType,
    parent: str,
    config: GeneratorConfig,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
    omittable: bool,
) -> ast.expr:
    """Builds an input field's annotation. A NonNull field that is nonetheless
    omittable on the client (because it carries a schema default) defaults to
    ``None``, so its annotation must be wrapped in ``Optional[...]`` even though
    the GraphQL type is NonNull."""
    annotation = generate_input_annotation(
        value_type, parent, config, plugin_config, registry, is_optional=True
    )
    if omittable and isinstance(value_type, GraphQLNonNull):
        return nodes.optional(annotation, registry)
    return annotation


def generate_input_field_value(
    field_name: str,
    value_key: str,
    omittable: bool,
    description: str | None,
    registry: ClassRegistry,
    config: GeneratorConfig,
) -> ast.expr | None:
    """Builds the AnnAssign value for an input field. Emits a ``Field(...)`` call
    carrying the alias, the ``None`` default (for omittable fields) and the GraphQL
    field description; falls back to a bare ``None``/required value when no
    ``Field`` metadata is needed.

    Never called for a discriminated-union tag field -- those are emitted by the
    ``discriminators`` loop in :func:`generate_input_type` and skipped here, which
    matters because pydantic rejects a split alias on a discriminator."""
    has_alias = field_name != value_key
    # A bare ``= None`` suffices for a plain optional field; only reach for a
    # ``Field(...)`` call when there is real metadata (an alias or a description)
    # to carry.
    if not has_alias and not description:
        return ast.Constant(value=None) if omittable else None

    keywords = []
    if has_alias:
        keywords.extend(
            generate_alias_keywords(field_name, value_key, config, registry)
        )
    if omittable:
        keywords.append(ast.keyword(arg="default", value=ast.Constant(value=None)))
    if description:
        keywords.append(
            ast.keyword(arg="description", value=ast.Constant(value=description))
        )

    registry.register_import("pydantic.Field")
    return ast.Call(
        func=ast.Name(id="Field", ctx=ast.Load()),
        args=[],
        keywords=keywords,
    )


@dataclass
class Discriminator:
    discriminator: str
    value: str


def generate_typed_init(
    name: str,
    type: GraphQLInputObjectType,
    config: GeneratorConfig,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
    discriminators: list[Discriminator] | None = None,
) -> list[ast.stmt]:
    """The constructor a type checker sees, or nothing where it would say what the
    fields already say."""
    if not plugin_config.typed_init:
        return []

    params: list[ast.arg] = []
    defaults: list[ast.expr | None] = []
    widened = False

    for discriminator in discriminators or []:
        tag = ast.Constant(value=discriminator.value)
        params.append(
            ast.arg(
                arg=discriminator.discriminator,
                annotation=nodes.subscript("Literal", tag),
            )
        )
        defaults.append(tag)

    tags = {d.discriminator for d in discriminators or []}
    for value_key, value in type.fields.items():
        field_name = registry.generate_node_name(value_key)
        if field_name in tags:
            continue
        omittable = get_default_value(value) is not Undefined or not isinstance(
            value.type, GraphQLNonNull
        )
        annotation = generate_param_annotation(
            value.type, registry, plugin_config, parent=name
        )
        coercible = plugin_config.coercible_fields.get(f"{type.name}.{value_key}")
        if coercible:
            registry.register_import(coercible)
            registry.register_import("typing.Union")
            annotation = nodes.subscript("Union", annotation, nodes.ref(coercible))
        if omittable and isinstance(value.type, GraphQLNonNull):
            annotation = nodes.optional(annotation, registry)
        exact = generate_input_field_annotation(
            value.type, name, config, plugin_config, registry, omittable
        )
        widened = widened or ast.unparse(annotation) != ast.unparse(exact)
        # A single alias is the only name the checker, and maybe the model, knows.
        param = field_name if config.options.alias_mode == "split" else value_key
        if iskeyword(param) or any(param == taken.arg for taken in params):
            return []  # names no signature can spell: leave it to the fields
        params.append(ast.arg(arg=param, annotation=annotation))
        defaults.append(ast.Constant(value=None) if omittable else None)

    if not widened:
        return []

    registry.register_import("typing.TYPE_CHECKING")
    registry.register_import("typing.TypeVar")
    registry.register_builtin("_signature_only")
    receiver = "self"
    while any(param.arg == receiver for param in params):
        receiver += "_"
    init = ast.parse(f"@_signature_only\ndef __init__({receiver}) -> None: ...").body
    for node in init:
        if isinstance(node, ast.FunctionDef):
            node.args.kwonlyargs = params
            node.args.kw_defaults = defaults
    return init


def check_union_coercions(
    unions: Collection[str], union_coercions: dict[str, PythonType]
) -> None:
    """Refuse a ``union_coercions`` entry that names no union, which would never run."""
    for name in union_coercions:
        if name not in unions:
            raise GenerationError(
                f"union_coercions names '{name}', which no input is a @unionElementOf"
            )


def check_coercible_fields(
    schema: GraphQLSchema, coercible_fields: dict[str, PythonType]
) -> None:
    """Refuse a ``coercible_fields`` entry that names no field of the schema."""
    for path in coercible_fields:
        type_name, _, field_name = path.partition(".")
        type = schema.type_map.get(type_name)
        if (
            not isinstance(type, GraphQLInputObjectType)
            or field_name not in type.fields
        ):
            raise GenerationError(
                f"coercible_fields names '{path}', which is no field of an input type"
            )


def generate_input_type(
    name: str,
    type: GraphQLInputObjectType,
    config: GeneratorConfig,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
    key: str,
    discriminators: list[Discriminator] | None = None,
) -> ast.ClassDef:
    additional_bases = get_additional_bases_for_type(type.name, config, registry)

    fields = (
        [ast.Expr(value=ast.Constant(value=type.description))]
        if type.description
        else [ast.Expr(value=ast.Constant(value="No documentation"))]
    )

    for discriminator in discriminators or []:
        registry.register_import("typing.Literal")
        registry.register_import("pydantic.Field")
        fields.append(
            ast.AnnAssign(
                target=ast.Name(discriminator.discriminator, ctx=ast.Store()),
                annotation=ast.Subscript(
                    value=ast.Name("Literal", ctx=ast.Load()),
                    slice=ast.Constant(value=discriminator.value),
                    ctx=ast.Load(),
                ),
                value=ast.Call(
                    func=ast.Name(id="Field", ctx=ast.Load()),
                    args=[],
                    keywords=[
                        ast.keyword(
                            arg="default", value=ast.Constant(value=discriminator.value)
                        )
                    ],
                ),
                simple=1,
            )
        )

    # A union member normally declares the discriminator as an ordinary field
    # (`kind: ElementKind! = LASER`), because it *is* an ordinary field on the
    # wire. The Literal emitted above is the same field, narrowed to the one
    # value this member answers to, so emitting it again here would shadow the
    # Literal with the open enum and leave pydantic unable to discriminate.
    #
    # The Literal is emitted under the *raw GraphQL* name, while the loop below
    # styles each field first, so a multi-word discriminator (`elementKind`)
    # would fail to match and be emitted twice. It also must never pick up an
    # alias: pydantic rejects a split alias on a discriminator ("Alias [...] is
    # not supported in a discriminated union"). Refuse rather than mis-emit.
    for _d in discriminators or []:
        _styled = registry.generate_node_name(_d.discriminator)
        if _styled != _d.discriminator:
            raise GenerationError(
                f"Discriminator '{_d.discriminator}' on '{type.name}' is styled to "
                f"'{_styled}', so it would need an alias -- which pydantic forbids "
                "on a discriminated-union tag field. Rename the field in the schema "
                "or use a styler that leaves it unchanged."
            )

    discriminator_names = {d.discriminator for d in discriminators or []}

    for value_key, value in type.fields.items():
        field_name = registry.generate_node_name(value_key)
        if field_name in discriminator_names:
            continue
        # A field is omittable (and thus optional, defaulting to None) when it is
        # nullable OR carries a schema default. For a default we no longer bake the
        # value: the field is omitted on serialization (exclude_unset) so the
        # server applies its own default.
        has_default = get_default_value(value) is not Undefined
        # A null default carries no useful information; only mark non-null defaults.
        default_string = (
            str(get_default_value(value))
            if has_default and get_default_value(value) is not None
            else None
        )
        omittable = has_default or not isinstance(value.type, GraphQLNonNull)

        annotation = generate_input_field_annotation(
            value.type, name, config, plugin_config, registry, omittable
        )
        # Record the GraphQL schema default (as a string) and deprecation as
        # Annotated markers.
        annotation = annotate_field_metadata(
            annotation,
            registry,
            default_value_ast=(
                ast.Constant(value=default_string)
                if default_string is not None
                else None
            ),
            deprecation_reason=value.deprecation_reason,
        )
        # The Field carries only the plain GraphQL description; the deprecation
        # reason and default are folded into the inline comment documentation
        # (unless opted out).
        documentation = compose_field_documentation(
            description=value.description,
            deprecation_reason=value.deprecation_reason,
            default_string=default_string,
            include_metadata=config.document_field_metadata,
        )

        assign = ast.AnnAssign(
            target=ast.Name(field_name, ctx=ast.Store()),
            annotation=annotation,
            value=generate_input_field_value(
                field_name, value_key, omittable, value.description, registry, config
            ),
            simple=1,
        )

        # Emit the inline comment only when it documents more than the plain
        # description already on the Field.
        if config.document_field_metadata and (
            value.deprecation_reason or default_string is not None
        ):
            fields += [assign, ast.Expr(value=ast.Constant(value=documentation))]
        else:
            fields += [assign]

    if discriminators:
        # The discriminator carries a default and is never explicitly set, so an
        # exclude_unset dump (the proxy contract) would drop it from the wire —
        # but the server needs it to discriminate. Mark it as set on every
        # construction so it always serializes.
        names = ", ".join(repr(d.discriminator) for d in discriminators)
        # ``context: object``: pydantic declares it ``Any``, and a generated
        # module carries no lint suppression (comments do not survive the AST), so the
        # override takes the widest honest type, which it may (it never reads it).
        fields += ast.parse(
            "def model_post_init(self, context: object, /) -> None:\n"
            f"    self.__pydantic_fields_set__.update({{{names}}})\n"
        ).body

    return ast.ClassDef(
        name,
        bases=[
            *additional_bases,
            *(
                ast.Name(id=base.split(".")[-1], ctx=ast.Load())
                for base in plugin_config.input_bases
            ),
        ],
        decorator_list=[],
        keywords=[],
        type_params=[],
        body=registry.class_fields_for(
            key,
            fields
            + generate_typed_init(
                name, type, config, plugin_config, registry, discriminators
            )
            + generate_pydantic_config(
                GraphQLTypes.INPUT, config, registry, typename=key
            ),
        ),
    )


def validate_oneof_input_type(type: GraphQLInputObjectType) -> None:
    """Enforce the spec constraints on a ``@oneOf`` input: every field must be
    nullable and must not carry a default value."""
    for value_key, value in type.fields.items():
        if isinstance(value.type, GraphQLNonNull):
            raise GenerationError(
                f"@oneOf input type '{type.name}' has a non-nullable field "
                f"'{value_key}'. The spec requires all fields of a @oneOf input "
                "to be nullable."
            )
        if get_default_value(value) is not Undefined:
            raise GenerationError(
                f"@oneOf input type '{type.name}' has a default value on field "
                f"'{value_key}'. The spec forbids defaults on @oneOf input fields."
            )


def get_oneof_member_map(
    type: GraphQLInputObjectType,
) -> dict[str, GraphQLInputObjectType] | None:
    """Field-name → member-type map when the ``@oneOf`` input follows the tagged
    input-union pattern: every field is a distinct, non-oneOf input object type.
    Returns ``None`` when the type cannot be modelled as a direct union of its
    member models (scalar/enum fields, duplicated member types, or oneOf
    members, whose tag could not be recovered from the value's type)."""
    members: dict[str, GraphQLInputObjectType] = {}
    for value_key, value in type.fields.items():
        member = value.type
        if not isinstance(member, GraphQLInputObjectType) or is_oneof_input_type(
            member
        ):
            return None
        members[value_key] = member
    if len({member.name for member in members.values()}) != len(members):
        return None
    return members or None


def _pascal(name: str) -> str:
    return name[:1].upper() + name[1:]


def _snake(name: str) -> str:
    interim = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", interim).lower()


def generate_union_alias(
    alias_name: str, member_names: list[str], registry: ClassRegistry
) -> ast.Assign:
    if len(member_names) == 1:
        value = ast.Name(id=member_names[0], ctx=ast.Load())
    else:
        registry.register_import("typing.Union")
        value = ast.Subscript(
            value=ast.Name("Union", ctx=ast.Load()),
            slice=ast.Tuple(
                elts=[ast.Name(id=name, ctx=ast.Load()) for name in member_names],
                ctx=ast.Load(),
            ),
            ctx=ast.Load(),
        )
    return ast.Assign(
        targets=[ast.Name(id=alias_name, ctx=ast.Store())],
        value=value,
    )


def generate_oneof_wrapper_input(
    key: str,
    type: GraphQLInputObjectType,
    config: GeneratorConfig,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.AST]:
    """Generate a ``@oneOf`` input as a union of per-field wrapper classes, each
    carrying its single field as required. A wrapper serializes to the tagged
    wire form ``{fieldName: value}`` through the ordinary
    ``model_dump(by_alias=True, exclude_unset=True)`` proxy contract."""
    tree = []
    additional_bases = get_additional_bases_for_type(type.name, config, registry)
    member_names = []

    for value_key, value in type.fields.items():
        try:
            classname = registry.generate_inputtype(f"{type.name}{_pascal(value_key)}")
        except AssertionError as e:
            raise GenerationError(
                f"Cannot generate wrapper class for field '{value_key}' of @oneOf "
                f"input '{type.name}': the name '{type.name}{_pascal(value_key)}' "
                "is already taken by another type."
            ) from e
        member_names.append(classname)

        field_name = registry.generate_node_name(value_key)
        annotation = generate_input_annotation(
            value.type, classname, config, plugin_config, registry, is_optional=False
        )
        annotation = annotate_field_metadata(
            annotation, registry, deprecation_reason=value.deprecation_reason
        )
        docstring = (
            value.description
            or f"'{value_key}' variant of the @oneOf input '{type.name}'"
        )

        tree.append(
            ast.ClassDef(
                classname,
                bases=additional_bases
                + [
                    ast.Name(id=base.split(".")[-1], ctx=ast.Load())
                    for base in plugin_config.input_bases
                ],
                decorator_list=[],
                keywords=[],
                body=[
                    ast.Expr(value=ast.Constant(value=docstring)),
                    ast.AnnAssign(
                        target=ast.Name(field_name, ctx=ast.Store()),
                        annotation=annotation,
                        value=generate_input_field_value(
                            field_name,
                            value_key,
                            False,
                            value.description,
                            registry,
                            config,
                        ),
                        simple=1,
                    ),
                ]
                + generate_pydantic_config(
                    GraphQLTypes.INPUT, config, registry, typename=key
                ),
            )
        )

    alias_name = registry.generate_inputtype(key)
    tree.append(generate_union_alias(alias_name, member_names, registry))
    return tree


def generate_oneof_direct_union(
    key: str,
    type: GraphQLInputObjectType,
    members: dict[str, GraphQLInputObjectType],
    registry: ClassRegistry,
) -> list[ast.stmt]:
    """Generate a ``@oneOf`` input following the tagged input-union pattern as a
    direct union of the member models, with a ``WrapSerializer`` restoring the
    ``{fieldName: memberDict}`` wire form. Must be emitted after all member
    classes (the tag dict references them at module level)."""
    alias_name = registry.generate_inputtype(key)
    serializer_name = f"_serialize_{_snake(alias_name)}"

    member_classnames = {
        value_key: registry.get_inputtype_class(member.name)
        for value_key, member in members.items()
    }
    tags = ", ".join(
        f"{classname}: {value_key!r}"
        for value_key, classname in member_classnames.items()
    )
    union = ", ".join(dict.fromkeys(member_classnames.values()))
    if len(member_classnames) > 1:
        registry.register_import("typing.Union")
        union = f"Union[{union}]"

    registry.register_import("typing.Annotated")
    registry.register_import("typing.Dict")
    registry.register_import("pydantic.WrapSerializer")
    registry.register_import("pydantic.SerializerFunctionWrapHandler")

    source = textwrap.dedent(
        f'''
        def {serializer_name}(
            value: {union}, handler: SerializerFunctionWrapHandler
        ) -> Dict[str, object]:
            """Wire serializer for the @oneOf input '{type.name}': wraps the
            serialized member under its field tag."""
            tags = {{{tags}}}
            tag = tags.get(type(value))
            if tag is None:
                for member_class, member_tag in tags.items():
                    if isinstance(value, member_class):
                        tag = member_tag
                        break
            if tag is None:
                raise ValueError(
                    f"{{type(value)!r}} is not a member of the @oneOf input '{type.name}'"
                )
            return {{tag: handler(value)}}


        {alias_name} = Annotated[{union}, WrapSerializer({serializer_name})]
        '''
    )
    return ast.parse(source).body


@dataclass
class InputUnions:
    """The ``@unionElementOf`` unions found so far."""

    members: dict[str, list[str]] = field(default_factory=dict)
    """By union, the classes generated for its members."""
    discriminators: dict[str, str] = field(default_factory=dict)

    def discriminate(self, union: str, discriminator: str, member: str) -> None:
        known = self.discriminators.setdefault(union, discriminator)
        if known != discriminator:
            raise GenerationError(
                f"Discriminator mismatch for union '{union}': expected "
                f"'{known}', got '{discriminator}' on '{member}'."
            )

    def add(self, union: str, name: str) -> None:
        members = self.members.setdefault(union, [])
        if name not in members:
            members.append(name)


def _memberships(
    type: GraphQLInputObjectType,
    unions: InputUnions,
    ref_registry: ReferenceRegistry | None,
) -> dict[str, Discriminator]:
    """The unions this input is a member of, and what tells it apart in each.

    ``@unionElementOf`` is repeatable: a member may belong to several unions.
    """
    memberships: dict[str, Discriminator] = {}
    keys: dict[str, str] = {}
    for directive in (type.ast_node.directives or ()) if type.ast_node else ():
        if directive.name.value != "unionElementOf":
            continue
        args = {
            arg.name.value: arg.value.value
            for arg in directive.arguments or ()
            if isinstance(arg.value, StringValueNode)
        }
        union, discriminator, key = map(args.get, ("union", "discriminator", "key"))
        if union is None or discriminator is None or key is None:
            raise GenerationError(
                f"@unionElementOf on '{type.name}' needs 'union', "
                "'discriminator' and 'key' arguments."
            )
        if ref_registry is not None and union not in ref_registry.inputs:
            continue  # the union is not generated
        unions.discriminate(union, discriminator, type.name)
        # One field answers for every union that shares the discriminator's name
        if keys.setdefault(discriminator, key) != key:
            raise GenerationError(
                f"'{type.name}' uses discriminator '{discriminator}' with "
                f"conflicting keys '{keys[discriminator]}' and '{key}'."
            )
        memberships[union] = Discriminator(discriminator=discriminator, value=key)
    return memberships


def _is_external_member(
    type: GraphQLInputObjectType, memberships: Iterable[str], registry: ClassRegistry
) -> bool:
    """Whether another module owns this member, which then has to own its unions too:
    a union names its members as classes of its own module."""
    external = registry.external_module_map
    if type.name in external:
        generated = [union for union in memberships if union not in external]
        if generated:
            raise GenerationError(
                f"'{type.name}' comes from {external[type.name]} "
                f"but its union(s) {generated} are generated here. A "
                "@unionElementOf union and its members must come from the same place."
            )
        return True

    elsewhere = [union for union in memberships if union in external]
    if elsewhere:
        raise GenerationError(
            f"'{type.name}' is generated here but its union(s) {elsewhere} "
            "come from an external module. A @unionElementOf union and its "
            "members must come from the same place."
        )
    return False


def _discriminated_union(
    type: GraphQLInputObjectType,
    unions: InputUnions,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
) -> ast.Assign:
    """The alias a ``@unionElementOf`` placeholder is generated as."""
    registry.refuse_class_fields(
        type.name,
        "a @unionElementOf placeholder is generated as a union alias, not a class",
    )
    registry.register_import("typing.Annotated")
    registry.register_import("pydantic.Field")
    discriminator = nodes.keyword("discriminator", unions.discriminators[type.name])
    notes: list[ast.expr] = [nodes.call("Field", keywords=[discriminator])]
    coercion = plugin_config.union_coercions.get(type.name)
    if coercion:
        registry.register_import(coercion)
        registry.register_import("pydantic.BeforeValidator")
        notes.append(nodes.call("BeforeValidator", nodes.ref(coercion)))
    members = nodes.union(unions.members[type.name], registry, collapse=False)
    return nodes.assign(
        registry.generate_inputtype(type.name),
        nodes.subscript("Annotated", members, *notes),
    )


def generate_inputs(
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: InputsPluginConfig,
    registry: ClassRegistry,
) -> list[ast.AST]:
    tree: list[ast.AST] = []
    inputs = {
        key: value
        for key, value in client_schema.type_map.items()
        if isinstance(value, GraphQLInputObjectType)
    }

    ref_registry = None
    if plugin_config.skip_unreferenced and (config.documents or config.gql_sources):
        ref_registry = create_reference_registry_from_documents(
            client_schema, parse_documents(client_schema, config.documents, config)
        )

    def is_skipped(name: str) -> bool:
        return (ref_registry is not None and name not in ref_registry.inputs) or (
            plugin_config.skip_underscore and name.startswith("_")
        )

    # The members of unions first: a union names their classes
    unions = InputUnions()
    placed: set[str] = set()
    for key, type in inputs.items():
        memberships = _memberships(type, unions, ref_registry)
        if not memberships:
            continue
        placed.add(key)
        if _is_external_member(type, memberships, registry):
            continue
        name = registry.generate_inputtype(type.name)
        for union in memberships:
            unions.add(union, name)
        by_name = {d.discriminator: d for d in memberships.values()}
        tree.append(
            generate_input_type(
                name, type, config, plugin_config, registry, key, [*by_name.values()]
            )
        )

    check_union_coercions(unions.members, plugin_config.union_coercions)

    # A direct oneOf union reads its member classes when it is imported: it goes last
    pending: list[
        tuple[str, GraphQLInputObjectType, dict[str, GraphQLInputObjectType]]
    ] = []

    for key, type in inputs.items():
        if key in registry.external_module_map or key in placed or is_skipped(key):
            continue

        if is_oneof_input_type(type):
            registry.refuse_class_fields(
                key,
                "a @oneOf input is generated as a union of its variants, not a class",
            )
            validate_oneof_input_type(type)
            members = get_oneof_member_map(type)
            if members and not any(is_skipped(m.name) for m in members.values()):
                pending.append((key, type, members))
            else:
                tree += generate_oneof_wrapper_input(
                    key, type, config, plugin_config, registry
                )
        elif key in unions.members:
            tree.append(_discriminated_union(type, unions, plugin_config, registry))
        else:
            name = registry.generate_inputtype(key)
            tree.append(
                generate_input_type(name, type, config, plugin_config, registry, key)
            )

    for key, type, members in pending:
        tree += generate_oneof_direct_union(key, type, members, registry)
    return tree


class InputsPlugin(Plugin):
    """Generate pydantic Models for GraphQL inputs

    This plugin generates pydantic models for all GraphQL inputtypes in
    your schema. It will generate a model for each inputtype in your schema.

    """

    module: ClassVar[str | None] = BY_USE
    config: InputsPluginConfig = Field(default_factory=InputsPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:
        for base in self.config.input_bases:
            registry.register_import(base)

        check_coercible_fields(client_schema, self.config.coercible_fields)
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
        return generate_inputs(client_schema, config, plugin_config, registry)
