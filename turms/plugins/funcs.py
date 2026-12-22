from __future__ import annotations

import ast
import logging
import re
from typing import Any, Protocol

from graphql import (
    FragmentSpreadNode,
    GraphQLInputObjectType,
    GraphQLInputType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLSchema,
    NamedTypeNode,
    VariableNode,
    get_named_type,
)
from graphql.language.ast import (
    FieldNode,
    NonNullTypeNode,
    OperationDefinitionNode,
    OperationType,
    TypeNode,
)
from graphql.type.definition import (
    GraphQLEnumType,
)
from pydantic import BaseModel, Field
from pydantic_settings import SettingsConfigDict

from turms.config import GeneratorConfig, PythonType
from turms.gql import gql_operation_names
from turms.plugins.base import Plugin, PluginConfig
from turms.registry import ClassRegistry
from turms.schema_lookup import (
    get_field_def,
    get_operation_root_type,
    input_field_is_required,
)
from turms.utils import (
    capitalize_first,
    inspect_operation_for_documentation,
    is_oneof_input_type,
    non_typename_fields,
    parse_documents,
    recurse_outputtype_annotation,
    recurse_outputtype_label,
    recurse_type_annotation,
    recurse_type_label,
    target_from_node,
)

logger = logging.getLogger(__name__)


class Kwarg(BaseModel):
    key: str
    type: str
    description: str = "Specify that in turms.plugin.funcs.OperationsFuncPlugin"
    default: Any = None


class Arg(BaseModel):
    key: str
    type: str
    description: str = "Specify that in turms.plugin.funcs.OperationsFuncPlugin"


class OperationExtras(BaseModel):
    """Extra parameters a generated function takes and forwards on the call."""

    extra_args: list[Arg] = []
    extra_kwargs: list[Kwarg] = []


NO_EXTRAS = OperationExtras()


class FunctionDefinition(OperationExtras):
    type: OperationType
    is_async: bool = False
    use: str


class OperationFuncsConfig(PluginConfig):
    """What turning an operation into a typed python function needs.

    Shared by the funcs plugin (free functions calling a configured proxy) and
    the client plugin (methods of one class calling methods of ``self``).
    """

    prepend_sync: str = ""
    prepend_async: str = "a"
    collapse_lonely: bool = True
    global_args: list[Arg] = []
    global_kwargs: list[Kwarg] = []
    extract_documentation: bool = True
    expand_input_types: list[str] = []
    coercible_scalars: dict[str, PythonType] = {}
    coercible_inputs: dict[str, PythonType] = {}
    """Map of input type names to an additional python type accepted in generated
    function parameters. The annotation is generated as a Union of the input model
    and the given type (e.g. AxisInput: str -> Union[AxisInput, str]); the input
    model performs the actual coercion (e.g. via a before-validator)."""


class FuncsPluginConfig(OperationFuncsConfig):
    model_config = SettingsConfigDict(extra="forbid", env_prefix="TURMS_PLUGINS_FUNCS_")
    type: str = "turms.plugins.funcs.FuncsPlugin"
    funcs_glob: str | None = None
    definitions: list[FunctionDefinition] = []


def camel_to_snake(name: str) -> str:
    name = re.sub("(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub("([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def generate_async_func_name(
    o: OperationDefinitionNode,
    plugin_config: OperationFuncsConfig,
    config: GeneratorConfig,
    registry: ClassRegistry,
) -> str:
    if not o.name:
        raise Exception("Operation name is None")
    return f"{plugin_config.prepend_async}{camel_to_snake(o.name.value)}"


def generate_sync_func_name(
    o: OperationDefinitionNode,
    plugin_config: OperationFuncsConfig,
    config: GeneratorConfig,
    registry: ClassRegistry,
) -> str:
    if not o.name:  # pragma: no cover
        raise Exception("Operation name is None")
    return f"{plugin_config.prepend_sync}{camel_to_snake(o.name.value)}"


def get_extra_args_for_onode(
    definition: OperationExtras,
    plugin_config: OperationFuncsConfig,
) -> list[Arg]:
    args = plugin_config.global_args
    return args + definition.extra_args


def generate_passing_extra_args_for_onode(
    definition: OperationExtras, plugin_config: OperationFuncsConfig
) -> list[ast.Name]:
    return [
        ast.Name(id=arg.key, ctx=ast.Load())
        for arg in get_extra_args_for_onode(definition, plugin_config)
    ]


def generate_passing_extra_kwargs_for_onode(
    definition: OperationExtras, plugin_config: OperationFuncsConfig
) -> list[ast.keyword]:
    return [
        ast.keyword(arg=kwarg.key, value=ast.Name(id=kwarg.key, ctx=ast.Load()))
        for kwarg in get_extra_kwargs_for_onode(definition, plugin_config)
    ]


def get_extra_kwargs_for_onode(
    definition: OperationExtras,
    plugin_config: OperationFuncsConfig,
) -> list[Kwarg]:
    kwargs = plugin_config.global_kwargs

    return kwargs + definition.extra_kwargs


def get_definitions_for_onode(
    operation_definition: OperationDefinitionNode,
    plugin_config: FuncsPluginConfig,
) -> list[FunctionDefinition]:
    """Checks the Plugin Config if the operation definition should be included
    in the generated functions

    Args:
        operation_definition (OperationDefinitionNode): _description_
        plugin_config (FuncsPluginConfig): _description_

    Returns:
        List[Arg]: _description_
    """

    definitions = [
        definition
        for definition in plugin_config.definitions
        if definition.type == operation_definition.operation
    ]

    return definitions


class Coercions(Protocol):
    """What a parameter accepts beside its exact type, by scalar and by input type."""

    coercible_scalars: dict[str, PythonType]
    coercible_inputs: dict[str, PythonType]


def generate_input_annotation(
    type: GraphQLInputType,
    registry: ClassRegistry,
    plugin_config: Coercions,
    is_optional: bool = True,
    parent: str | None = None,
) -> ast.expr:
    """The annotation of a parameter taking ``type``.

    ``parent`` is the class the parameter belongs to, when that class is still being
    generated: types that follow it are then referenced as strings."""
    if isinstance(type, GraphQLScalarType):
        if type.name in plugin_config.coercible_scalars:
            registry.register_import(plugin_config.coercible_scalars[type.name])
            slice = ast.Name(
                id=plugin_config.coercible_scalars[type.name].split(".")[-1],
                ctx=ast.Load(),
            )
        else:
            slice = registry.reference_scalar(type.name)

        if is_optional:
            registry.register_import("typing.Optional")
            return ast.Subscript(
                value=ast.Name("Optional", ctx=ast.Load()),
                slice=slice,
            )

        return slice

    if isinstance(type, GraphQLInputObjectType):
        slice = registry.reference_inputtype(type.name, parent or "SHOULD_NOT_BE_USED")
        if type.name in plugin_config.coercible_inputs:
            slice = coercible_input_union(
                slice, plugin_config.coercible_inputs[type.name], registry
            )

        if is_optional:
            registry.register_import("typing.Optional")
            return ast.Subscript(
                value=ast.Name("Optional", ctx=ast.Load()),
                slice=slice,
                ctx=ast.Load(),
            )
        return slice

    if isinstance(type, GraphQLEnumType):
        if is_optional:
            registry.register_import("typing.Optional")
            return ast.Subscript(
                value=ast.Name("Optional", ctx=ast.Load()),
                slice=registry.reference_enum(
                    type.name,
                    parent or "SHOULD_NOT_BE_USED",
                    allow_forward=parent is not None,
                ),
                ctx=ast.Load(),
            )
        return registry.reference_enum(
            type.name,
            parent or "SHOULD_NOT_BE_USED",
            allow_forward=parent is not None,
        )

    if isinstance(type, GraphQLNonNull):
        return generate_input_annotation(
            type.of_type, registry, plugin_config, is_optional=False, parent=parent
        )

    if isinstance(type, GraphQLList):
        registry.register_import("collections.abc.Iterable")

        def list_builder(x: ast.expr) -> ast.Subscript:
            return ast.Subscript(
                value=ast.Name("Iterable", ctx=ast.Load()), slice=x, ctx=ast.Load()
            )

        if is_optional:
            registry.register_import("typing.Optional")
            return ast.Subscript(
                value=ast.Name("Optional", ctx=ast.Load()),
                slice=list_builder(
                    generate_input_annotation(
                        type.of_type,
                        registry,
                        plugin_config,
                        is_optional=True,
                        parent=parent,
                    )
                ),
                ctx=ast.Load(),
            )

        return list_builder(
            generate_input_annotation(
                type.of_type,
                registry,
                plugin_config,
                is_optional=True,
                parent=parent,
            )
        )

    raise NotImplementedError(f"Unknown input type {type}")


def generate_input_description(
    type: GraphQLInputObjectType,
    registry: ClassRegistry,
    is_optional: bool = True,
) -> str:
    if isinstance(type, GraphQLScalarType):
        return type.description or ""

    if isinstance(type, GraphQLInputObjectType):
        return type.description or ""

    if isinstance(type, GraphQLEnumType):
        return type.name or ""

    if isinstance(type, GraphQLNonNull):
        return (
            generate_input_description(type.of_type, registry, is_optional=False)
            + " (required)"
        )

    if isinstance(type, GraphQLList):
        return (
            generate_input_description(type.of_type, registry, is_optional=True)
            + " (list)"
        )

    raise NotImplementedError(f"Unknown input type {type}")


def generate_input_type_descriptions(
    input_type: GraphQLInputObjectType, registry: ClassRegistry
) -> str:
    description = ""

    for value_key, value in input_type.fields.items():
        description += f"    {registry.generate_parameter_name(value_key)}: {value.description or generate_input_description(value.type, registry)}\n"

    return description


def coercible_input_union(
    inputtype_reference: ast.expr,
    coercible: PythonType,
    registry: ClassRegistry,
) -> ast.expr:
    """Builds ``Union[<InputType>, <coercible>]``: the input model reference with
    the additionally accepted (coercible) python type unioned onto it."""
    registry.register_import(coercible)
    registry.register_import("typing.Union")
    return ast.Subscript(
        value=ast.Name(id="Union", ctx=ast.Load()),
        slice=ast.Tuple(
            elts=[
                inputtype_reference,
                ast.Name(id=coercible.split(".")[-1], ctx=ast.Load()),
            ],
            ctx=ast.Load(),
        ),
        ctx=ast.Load(),
    )


def generate_variable_annotation(
    type_node: TypeNode,
    registry: ClassRegistry,
    plugin_config: OperationFuncsConfig,
) -> ast.expr:
    """The annotation for a non-expanded operation variable, honoring
    coercible_scalars and coercible_inputs on the final named type (the
    NonNull/List structure around it is kept as is)."""
    final = type_node
    while not isinstance(final, NamedTypeNode):
        final = final.type
    name = final.name.value

    scalar_coercible = plugin_config.coercible_scalars.get(name)
    if scalar_coercible:
        registry.register_import(scalar_coercible)
        return recurse_type_annotation(
            type_node, registry, overwrite_final=scalar_coercible.split(".")[-1]
        )

    input_coercible = plugin_config.coercible_inputs.get(name)
    if input_coercible:
        union = coercible_input_union(
            registry.reference_inputtype(name, "SHOULD_NOT_BE_USED"),
            input_coercible,
            registry,
        )
        return recurse_type_annotation(type_node, registry, overwrite_final=union)

    return recurse_type_annotation(type_node, registry)


def unset_union_annotation(annotation: ast.expr, registry: ClassRegistry) -> ast.expr:
    """Wraps a parameter annotation in ``Union[<annotation>, UnsetType]`` so the
    UNSET default is part of the parameter's type."""
    registry.register_import("typing.Union")
    return ast.Subscript(
        value=ast.Name(id="Union", ctx=ast.Load()),
        slice=ast.Tuple(
            elts=[annotation, registry.reference_unset_type()],
            ctx=ast.Load(),
        ),
        ctx=ast.Load(),
    )


def dict_str_object_annotation(registry: ClassRegistry) -> ast.expr:
    """Returns a ``Dict[str, object]`` annotation for an argument-assembly dict.

    ``object`` rather than ``Any``: these dicts are write-only buffers whose values come straight
    from the enclosing function's already-typed parameters, and whose keys are literals this
    generator emits -- so ``Any`` bought no checking and only disabled it. ``object`` still
    satisfies a ``Dict[str, Any]``/``Mapping[str, Any]`` parameter, so callers are unaffected;
    what it does refuse is ``**``-unpacking the buffer into a typed signature, which is why
    :mod:`turms.plugins.input_funcs` validates its dict instead of splatting it.

    Spelled ``builtins.object`` because a bare ``object`` is shadowable: a schema is free to name
    a field ``object`` (kraph's ``assertStructure`` does), which makes it a *parameter* of the
    generated function and turns the annotation into a reference to that parameter rather than
    the type. Qualifying it is the only spelling no field name can capture.
    """
    registry.register_import("typing.Dict")
    registry.register_import("builtins")
    return ast.Subscript(
        value=ast.Name(id="Dict", ctx=ast.Load()),
        slice=ast.Tuple(
            elts=[
                ast.Name(id="str", ctx=ast.Load()),
                ast.Attribute(
                    value=ast.Name(id="builtins", ctx=ast.Load()),
                    attr="object",
                    ctx=ast.Load(),
                ),
            ],
            ctx=ast.Load(),
        ),
        ctx=ast.Load(),
    )


#: Kept for third-party plugins that imported the old name. turms is published and this name
#: carries no underscore, so removing it outright would break them on upgrade.
dict_str_any_annotation = dict_str_object_annotation


def generate_input_type_params(
    input_type: GraphQLInputObjectType,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
) -> tuple[list[ast.arg], list[ast.arg], list[ast.expr]]:
    pos_args = []
    kw_args = []
    kw_values = []

    for value_key, value in input_type.fields.items():
        field_name = registry.generate_node_name(value_key)

        if input_field_is_required(value):
            pos_args.append(
                ast.arg(
                    arg=field_name,
                    annotation=generate_input_annotation(
                        value.type,
                        registry,
                        plugin_config,
                        is_optional=True,
                    ),
                )
            )
        else:
            kw_args.append(
                ast.arg(
                    arg=field_name,
                    annotation=unset_union_annotation(
                        generate_input_annotation(
                            value.type,
                            registry,
                            plugin_config,
                            is_optional=True,
                        ),
                        registry,
                    ),
                )
            )
            kw_values.append(registry.reference_unset())

    return pos_args, kw_args, kw_values


def generate_parameters(
    definition: OperationExtras,
    operation_definition: OperationDefinitionNode,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    client_schema: GraphQLSchema,
) -> ast.arguments:
    pos_args = []
    kw_args = []
    kw_values = []

    extra_args = get_extra_args_for_onode(definition, plugin_config)

    for arg in extra_args:
        registry.register_import(arg.type)
        pos_args.append(
            ast.arg(
                arg=arg.key,
                annotation=ast.Name(
                    id=arg.type.split(".")[-1],
                    ctx=ast.Load(),
                ),
            )
        )

    arg_variables = [
        v
        for v in operation_definition.variable_definitions or ()
        if isinstance(v.type, NonNullTypeNode) and not v.default_value
    ]
    kwarg_variables = [
        v
        for v in operation_definition.variable_definitions or ()
        if not isinstance(v.type, NonNullTypeNode) or v.default_value
    ]

    non_expandable_args = []

    for v in arg_variables:
        if v.variable.name.value in plugin_config.expand_input_types:
            input_type = v.type

            type = client_schema.type_map[input_type.type.name.value]

            expanded_pos_args, expanded_kw_args, expanded_kw_values = (
                generate_input_type_params(type, plugin_config, registry)
            )

            pos_args += expanded_pos_args
            kw_args += expanded_kw_args
            kw_values += expanded_kw_values

        else:
            non_expandable_args.append(v)

    for v in non_expandable_args:
        pos_args.append(
            ast.arg(
                arg=registry.generate_parameter_name(v.variable.name.value),
                annotation=generate_variable_annotation(
                    v.type, registry, plugin_config
                ),
            )
        )

    for v in kwarg_variables:
        # Optional variables default to the UNSET sentinel rather than a baked
        # value, so the convenience function can omit ones the caller never
        # provided (exclude_unset → server applies its own default). The sentinel
        # is part of the parameter's type: Union[<type>, UnsetType].
        kw_args.append(
            ast.arg(
                arg=registry.generate_parameter_name(v.variable.name.value),
                annotation=unset_union_annotation(
                    generate_variable_annotation(v.type, registry, plugin_config),
                    registry,
                ),
            )
        )
        kw_values.append(registry.reference_unset())

    extra_kwargs = get_extra_kwargs_for_onode(definition, plugin_config)

    for kwarg in extra_kwargs:
        registry.register_import(kwarg.type)

        annotation = ast.Name(
            id=kwarg.type.split(".")[-1],
            ctx=ast.Load(),
        )

        if kwarg.default is None:
            # if we set the default to None, we need to make the annotation optional
            # complies with PEP 484
            registry.register_import("typing.Optional")
            annotation = ast.Subscript(
                value=ast.Name(id="Optional", ctx=ast.Load()),
                slice=annotation,
            )

        kw_args.append(
            ast.arg(
                arg=kwarg.key,
                annotation=annotation,
            )
        )
        kw_values.append(ast.Constant(value=kwarg.default))

    return ast.arguments(
        args=pos_args + kw_args,
        posonlyargs=[],
        kwonlyargs=[],
        kw_defaults=[],
        defaults=kw_values,
    )


def _guarded_variable_assign(
    target_subscript: ast.Subscript,
    param_name: str,
    value_expr: ast.expr,
    registry: ClassRegistry,
) -> ast.If:
    """``if <param_name> is not UNSET: <target_subscript> = <value_expr>``"""
    return ast.If(
        test=ast.Compare(
            left=ast.Name(id=param_name, ctx=ast.Load()),
            ops=[ast.IsNot()],
            comparators=[registry.reference_unset()],
        ),
        body=[ast.Assign(targets=[target_subscript], value=value_expr)],
        orelse=[],
    )


def generate_variable_assignments(
    o: OperationDefinitionNode,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    client_schema: GraphQLSchema,
) -> list[ast.stmt]:
    """Builds the statements that assemble the ``variables`` dict for an
    operation, omitting any argument the caller left as ``UNSET``. Combined with
    ``exclude_unset`` serialization this lets the server apply its own defaults
    for omitted arguments while still transmitting an explicitly-passed ``None``."""
    stmts = []
    stmts.append(
        ast.AnnAssign(
            target=ast.Name(id="variables", ctx=ast.Store()),
            annotation=dict_str_object_annotation(registry),
            value=ast.Dict(keys=[], values=[]),
            simple=1,
        )
    )

    for v in o.variable_definitions or ():
        gql_name = v.variable.name.value
        is_required = isinstance(v.type, NonNullTypeNode) and not v.default_value

        outer_subscript = ast.Subscript(
            value=ast.Name(id="variables", ctx=ast.Load()),
            slice=ast.Constant(value=gql_name),
            ctx=ast.Store(),
        )

        if gql_name in plugin_config.expand_input_types:
            # The input is spread into one parameter per field; build the inner
            # dict, omitting fields the caller did not provide.
            input_type = client_schema.type_map[v.type.type.name.value]
            if is_oneof_input_type(input_type):
                registry.warn(
                    f"Input type '{input_type.name}' is a @oneOf input: expanding "
                    "it into separate parameters cannot enforce that exactly one "
                    "of them is provided."
                )
            inner_name = f"_{registry.generate_parameter_name(gql_name)}"
            stmts.append(
                ast.AnnAssign(
                    target=ast.Name(id=inner_name, ctx=ast.Store()),
                    annotation=dict_str_object_annotation(registry),
                    value=ast.Dict(keys=[], values=[]),
                    simple=1,
                )
            )
            for value_key, field in input_type.fields.items():
                field_param = registry.generate_node_name(value_key)
                field_subscript = ast.Subscript(
                    value=ast.Name(id=inner_name, ctx=ast.Load()),
                    slice=ast.Constant(value=value_key),
                    ctx=ast.Store(),
                )
                field_value = ast.Name(id=field_param, ctx=ast.Load())
                if input_field_is_required(field):
                    # required field → always present (positional parameter)
                    stmts.append(
                        ast.Assign(targets=[field_subscript], value=field_value)
                    )
                else:
                    stmts.append(
                        _guarded_variable_assign(
                            field_subscript, field_param, field_value, registry
                        )
                    )
            stmts.append(
                ast.Assign(
                    targets=[outer_subscript],
                    value=ast.Name(id=inner_name, ctx=ast.Load()),
                )
            )
        else:
            param = registry.generate_parameter_name(gql_name)
            param_value = ast.Name(id=param, ctx=ast.Load())
            if is_required:
                # required positional argument → always present
                stmts.append(ast.Assign(targets=[outer_subscript], value=param_value))
            else:
                stmts.append(
                    _guarded_variable_assign(
                        outer_subscript, param, param_value, registry
                    )
                )

    return stmts


def generate_document_arg(
    o: OperationDefinitionNode, registry: ClassRegistry
) -> ast.Name:
    return ast.Name(id=get_operation_class_name(o, registry), ctx=ast.Load())


def get_operation_class_name(
    o: OperationDefinitionNode, registry: ClassRegistry
) -> str:
    """Generates the name of the Operation Class for the given OperationDefinitionNode



    Args:
        o (OperationDefinitionNode): The graphql o node
        registry (ClassRegistry): The registry (used to get the operation class name)

    Raises:
        Exception: If the operation type is not supported

    Returns:
        str: _description_
    """
    if not o.name:
        raise Exception("Operation name is None")

    if o.operation == OperationType.QUERY:
        return registry.style_query_class(o.name.value)
    if o.operation == OperationType.MUTATION:
        return registry.style_mutation_class(o.name.value)
    if o.operation == OperationType.SUBSCRIPTION:
        return registry.style_subscription_class(o.name.value)

    raise Exception("Incorrect Operation Type ")  # pragma: no cover


def get_return_type_annotation(
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    registry: ClassRegistry,
    collapse: bool = True,
) -> ast.AST:
    """Gets the return type annotation for the given operation definition node

    Ulized an autocollapse feature to collapse the return type annotation if it is a single fragment,
    to not generate unnecessary classes

    """

    o_name = get_operation_class_name(o, registry)
    root = get_operation_root_type(client_schema, o)

    if collapse is True:
        root_operation = registry.get_operation_single_or_none(o.name.value)

        if root_operation:
            return root_operation

        collapsable_field = o.selection_set.selections[0]

        sub_nodes = non_typename_fields(collapsable_field)
        field_definition = get_field_def(client_schema, root, collapsable_field)

        if len(sub_nodes) == 0:  # pragma: no cover
            return recurse_outputtype_annotation(field_definition.type, registry)

        if len(sub_nodes) == 1:  # Dealing with one Element
            collapsable_fragment_field = sub_nodes[0]
            if isinstance(
                collapsable_fragment_field, FragmentSpreadNode
            ):  # Dealing with a on element fragment
                implementation = registry.get_interface_fragment_implementation_or_none(
                    collapsable_fragment_field.name.value,
                    get_named_type(field_definition.type).name,
                )
                overwrite_final = (
                    implementation
                    if implementation is not None
                    else registry.reference_fragment(
                        collapsable_fragment_field.name.value, "", allow_forward=False
                    ).id
                )
                return recurse_outputtype_annotation(
                    field_definition.type,
                    registry,
                    overwrite_final=overwrite_final,
                )

        field_name = (
            collapsable_field.name.value
            if not collapsable_field.alias
            else collapsable_field.alias.value
        )

        return recurse_outputtype_annotation(
            field_definition.type,
            registry,
            overwrite_final=f"{o_name}{capitalize_first(field_name)}",
        )

    return ast.Name(
        id=o_name,
        ctx=ast.Load(),
    )


def get_return_type_string(
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    registry: ClassRegistry,
    collapse: bool = True,
) -> tuple[str, bool]:
    o_name = get_operation_class_name(o, registry)

    root = get_operation_root_type(client_schema, o)

    if collapse is True:
        potential_return_field = o.selection_set.selections[0]

        sub_nodes = non_typename_fields(potential_return_field)
        potential_return_type = get_field_def(
            client_schema, root, potential_return_field
        )

        if len(sub_nodes) == 0:  # Dealing with a scalar type  # pragma: no cover
            return recurse_outputtype_label(potential_return_type.type, registry)

        if len(sub_nodes) == 1:  # Dealing with one Element
            collapsable_fragment_field = sub_nodes[0]

            if isinstance(
                collapsable_fragment_field, FragmentSpreadNode
            ):  # Dealing with a on element fragment
                implementation = registry.get_interface_fragment_implementation_or_none(
                    collapsable_fragment_field.name.value,
                    get_named_type(potential_return_type.type).name,
                )
                overwrite_final = (
                    implementation
                    if implementation is not None
                    else registry.reference_fragment(
                        collapsable_fragment_field.name.value, "", allow_forward=False
                    ).id
                )
                return recurse_outputtype_label(
                    potential_return_type.type,
                    registry,
                    overwrite_final=overwrite_final,
                )

        return recurse_outputtype_label(
            potential_return_type.type,
            registry,
            overwrite_final=f"{o_name}{capitalize_first(potential_return_field.name.value)}",
        )

    else:
        return o_name


def estimate_variable_name(
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    root: GraphQLObjectType,
    description_map: dict,
) -> None:
    if o.selection_set is None:
        return
    for field in o.selection_set.selections:
        if isinstance(field, FieldNode):
            for arg in field.arguments or ():
                the_field = get_field_def(client_schema, root, field)
                if isinstance(arg.value, VariableNode):
                    if arg.value.name.value in the_field.args:
                        mapped_description = the_field.args[
                            arg.value.name.value
                        ].description

                        if mapped_description:
                            if arg.value.name.value in description_map:
                                description_map[arg.value.name.value] = (
                                    f"{description_map[arg.value.name.value]} AND {mapped_description}"
                                )
                            else:
                                description_map[arg.value.name.value] = (
                                    mapped_description
                                )

            for sub in non_typename_fields(field):
                if isinstance(sub, FieldNode):
                    estimate_variable_name(
                        sub,
                        client_schema,
                        get_field_def(client_schema, root, field),
                        description_map,
                    )


def generate_query_doc(
    definition: OperationExtras,
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    collapse: bool = False,
) -> ast.Expr:
    x = get_operation_root_type(client_schema, o)

    get_operation_class_name(o, registry)

    return_type = get_return_type_string(o, client_schema, registry, collapse)

    header = f"{o.name.value} \n"

    operation_documentation = (
        inspect_operation_for_documentation(o)
        if plugin_config.extract_documentation
        else None
    )

    description_map = {}
    estimate_variable_name(o, client_schema, x, description_map)

    if not operation_documentation:
        op_descriptions_dict = {}

        for field in o.selection_set.selections:
            if isinstance(field, FieldNode):
                target = target_from_node(field)
                operation_type = get_field_def(client_schema, x, field)
                if operation_type.description:
                    op_descriptions_dict[target] = f"{operation_type.description}"

        if collapse and len(op_descriptions_dict) == 1:
            op_descriptions = [f"{v}" for k, v in op_descriptions_dict.items()]

        else:
            op_descriptions = [f"{k}: {v}" for k, v in op_descriptions_dict.items()]

        description = "\n".join([header] + op_descriptions)

    else:
        description = header + operation_documentation

    description += "\n\nArgs:\n"

    extra_args = get_extra_args_for_onode(definition, plugin_config)

    for arg in extra_args:
        description += f"    {arg.key} ({arg.type}): {arg.description}\n"

    for v in o.variable_definitions or ():
        if v.variable.name.value in plugin_config.expand_input_types:
            input_type = v.type

            type = client_schema.type_map[input_type.type.name.value]

            description += generate_input_type_descriptions(type, registry)

        else:
            field_description = description_map.get(
                v.variable.name.value, "No description"
            )

            if isinstance(v.type, NonNullTypeNode) and not v.default_value:
                description += f"    {registry.generate_parameter_name(v.variable.name.value)} ({recurse_type_label(v.type, registry)}): {field_description}\n"

    for v in o.variable_definitions or ():
        field_description = description_map.get(v.variable.name.value, "No description")

        if not isinstance(v.type, NonNullTypeNode) or v.default_value:
            description += f"    {registry.generate_parameter_name(v.variable.name.value)} ({recurse_type_label(v.type, registry)}, optional): {field_description}. {'' if not v.default_value else 'Defaults to ' + str(v.default_value.value)}\n"

    extra_kwargs = get_extra_kwargs_for_onode(definition, plugin_config)
    for kwarg in extra_kwargs:
        description += (
            f"    {kwarg.key} ({kwarg.type}, optional): {kwarg.description}\n"
        )

    description += "\nReturns:\n"
    description += f"    {return_type}\n"

    return ast.Expr(value=ast.Constant(value=description))


def genereate_async_call(
    definition: FunctionDefinition,
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    collapse: bool = False,
) -> ast.Return:
    registry.register_import(definition.use)

    if not collapse:
        return ast.Return(
            value=ast.Await(
                value=ast.Call(
                    func=ast.Name(
                        id=definition.use.split(".")[-1],
                        ctx=ast.Load(),
                    ),
                    keywords=generate_passing_extra_kwargs_for_onode(
                        definition, plugin_config
                    ),
                    args=generate_passing_extra_args_for_onode(
                        definition, plugin_config
                    )
                    + [
                        generate_document_arg(o, registry),
                        ast.Name(id="variables", ctx=ast.Load()),
                    ],
                )
            )
        )
    else:
        correct_attr = (
            o.selection_set.selections[0].alias.value
            if o.selection_set.selections[0].alias
            else o.selection_set.selections[0].name.value
        )

        return ast.Return(
            value=ast.Attribute(
                value=ast.Await(
                    value=ast.Call(
                        func=ast.Name(
                            id=definition.use.split(".")[-1],
                            ctx=ast.Load(),
                        ),
                        keywords=generate_passing_extra_kwargs_for_onode(
                            definition, plugin_config
                        ),
                        args=generate_passing_extra_args_for_onode(
                            definition, plugin_config
                        )
                        + [
                            generate_document_arg(o, registry),
                            ast.Name(id="variables", ctx=ast.Load()),
                        ],
                    )
                ),
                attr=registry.generate_node_name(correct_attr),
                ctx=ast.Load(),
            )
        )


def genereate_sync_call(
    definition: FunctionDefinition,
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    collapse: bool = False,
) -> ast.Return:
    registry.register_import(definition.use)
    if not collapse:
        return ast.Return(
            value=ast.Call(
                func=ast.Name(
                    id=definition.use.split(".")[-1],
                    ctx=ast.Load(),
                ),
                keywords=generate_passing_extra_kwargs_for_onode(
                    definition, plugin_config
                ),
                args=generate_passing_extra_args_for_onode(definition, plugin_config)
                + [
                    generate_document_arg(o, registry),
                    ast.Name(id="variables", ctx=ast.Load()),
                ],
            )
        )
    else:
        correct_attr = (
            o.selection_set.selections[0].alias.value
            if o.selection_set.selections[0].alias
            else o.selection_set.selections[0].name.value
        )

        return ast.Return(
            value=ast.Attribute(
                value=ast.Call(
                    func=ast.Name(
                        id=definition.use.split(".")[-1],
                        ctx=ast.Load(),
                    ),
                    keywords=generate_passing_extra_kwargs_for_onode(
                        definition, plugin_config
                    ),
                    args=generate_passing_extra_args_for_onode(
                        definition, plugin_config
                    )
                    + [
                        generate_document_arg(o, registry),
                        ast.Name(id="variables", ctx=ast.Load()),
                    ],
                ),
                attr=registry.generate_node_name(correct_attr),
                ctx=ast.Load(),
            )
        )


def genereate_async_iterator(
    definition: FunctionDefinition,
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    collapse: bool = False,
) -> ast.AsyncFor:
    registry.register_import(definition.use)
    if not collapse:
        return ast.AsyncFor(
            target=ast.Name(id="event", ctx=ast.Store()),
            iter=ast.Call(
                func=ast.Name(
                    id=definition.use.split(".")[-1],
                    ctx=ast.Load(),
                ),
                keywords=generate_passing_extra_kwargs_for_onode(
                    definition, plugin_config
                ),
                args=generate_passing_extra_args_for_onode(definition, plugin_config)
                + [
                    generate_document_arg(o, registry),
                    ast.Name(id="variables", ctx=ast.Load()),
                ],
            ),
            body=[
                ast.Expr(value=ast.Yield(value=ast.Name(id="event", ctx=ast.Load()))),
            ],
            orelse=[],
        )
    else:
        correct_attr = (
            o.selection_set.selections[0].alias.value
            if o.selection_set.selections[0].alias
            else o.selection_set.selections[0].name.value
        )

        return ast.AsyncFor(
            target=ast.Name(id="event", ctx=ast.Store()),
            iter=ast.Call(
                func=ast.Name(
                    id=definition.use.split(".")[-1],
                    ctx=ast.Load(),
                ),
                keywords=generate_passing_extra_kwargs_for_onode(
                    definition, plugin_config
                ),
                args=generate_passing_extra_args_for_onode(definition, plugin_config)
                + [
                    generate_document_arg(o, registry),
                    ast.Name(id="variables", ctx=ast.Load()),
                ],
            ),
            body=[
                ast.Expr(
                    value=ast.Yield(
                        value=ast.Attribute(
                            value=ast.Name(id="event", ctx=ast.Load()),
                            ctx=ast.Load(),
                            attr=registry.generate_node_name(correct_attr),
                        )
                    )
                ),
            ],
            orelse=[],
        )


def genereate_sync_iterator(
    definition: FunctionDefinition,
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
    collapse: bool = False,
) -> ast.For:
    registry.register_import(definition.use)
    if not collapse:
        return ast.For(
            target=ast.Name(id="event", ctx=ast.Store()),
            iter=ast.Call(
                func=ast.Name(
                    id=definition.use.split(".")[-1],
                    ctx=ast.Load(),
                ),
                keywords=generate_passing_extra_kwargs_for_onode(
                    definition, plugin_config
                ),
                args=generate_passing_extra_args_for_onode(definition, plugin_config)
                + [
                    generate_document_arg(o, registry),
                    ast.Name(id="variables", ctx=ast.Load()),
                ],
            ),
            body=[
                ast.Expr(value=ast.Yield(value=ast.Name(id="event", ctx=ast.Load()))),
            ],
            orelse=[],
        )
    else:
        correct_attr = (
            o.selection_set.selections[0].alias.value
            if o.selection_set.selections[0].alias
            else o.selection_set.selections[0].name.value
        )

        return ast.For(
            target=ast.Name(id="event", ctx=ast.Store()),
            iter=ast.Call(
                func=ast.Name(
                    id=definition.use.split(".")[-1],
                    ctx=ast.Load(),
                ),
                keywords=generate_passing_extra_kwargs_for_onode(
                    definition, plugin_config
                ),
                args=generate_passing_extra_args_for_onode(definition, plugin_config)
                + [
                    generate_document_arg(o, registry),
                    ast.Name(id="variables", ctx=ast.Load()),
                ],
            ),
            body=[
                ast.Expr(
                    value=ast.Yield(
                        value=ast.Attribute(
                            value=ast.Name(id="event", ctx=ast.Load()),
                            ctx=ast.Load(),
                            attr=registry.generate_node_name(correct_attr),
                        )
                    )
                ),
            ],
            orelse=[],
        )


def is_collapsable(o: OperationDefinitionNode) -> bool:
    assert o.selection_set is not None, "Operation needs to have at least a selection"
    return len(o.selection_set.selections) == 1


def generate_operation_func(
    definition: FunctionDefinition,
    o: OperationDefinitionNode,
    client_schema: GraphQLSchema,
    config: GeneratorConfig,
    plugin_config: OperationFuncsConfig,
    registry: ClassRegistry,
) -> list[ast.stmt]:
    tree = []

    collapse = plugin_config.collapse_lonely and is_collapsable(o)

    return_type = get_return_type_annotation(
        o, client_schema, registry, collapse=collapse
    )

    doc = generate_query_doc(
        definition, o, client_schema, config, plugin_config, registry, collapse
    )

    var_assignments = generate_variable_assignments(
        o, plugin_config, registry, client_schema
    )

    if definition.is_async:
        if o.operation == OperationType.SUBSCRIPTION:
            registry.register_import("collections.abc.AsyncIterator")

        tree.append(
            ast.AsyncFunctionDef(
                name=generate_async_func_name(o, plugin_config, config, registry),
                args=generate_parameters(
                    definition, o, config, plugin_config, registry, client_schema
                ),
                body=[
                    doc,
                    *var_assignments,
                    (
                        genereate_async_call(
                            definition,
                            o,
                            client_schema,
                            config,
                            plugin_config,
                            registry,
                            collapse,
                        )
                        if definition.type != OperationType.SUBSCRIPTION
                        else genereate_async_iterator(
                            definition,
                            o,
                            client_schema,
                            config,
                            plugin_config,
                            registry,
                            collapse,
                        )
                    ),
                ],
                decorator_list=[],
                returns=(
                    return_type
                    if definition.type != OperationType.SUBSCRIPTION
                    else ast.Subscript(
                        value=ast.Name(id="AsyncIterator", ctx=ast.Load()),
                        slice=return_type,
                    )
                ),
            )
        )

    if not definition.is_async:
        if o.operation == OperationType.SUBSCRIPTION:
            registry.register_import("collections.abc.Iterator")

        tree.append(
            ast.FunctionDef(
                name=generate_sync_func_name(o, plugin_config, config, registry),
                args=generate_parameters(
                    definition, o, config, plugin_config, registry, client_schema
                ),
                body=[
                    doc,
                    *var_assignments,
                    (
                        genereate_sync_call(
                            definition,
                            o,
                            client_schema,
                            config,
                            plugin_config,
                            registry,
                            collapse,
                        )
                        if definition.type != OperationType.SUBSCRIPTION
                        else genereate_sync_iterator(
                            definition,
                            o,
                            client_schema,
                            config,
                            plugin_config,
                            registry,
                            collapse,
                        )
                    ),
                ],
                decorator_list=[],
                returns=(
                    return_type
                    if definition.type != OperationType.SUBSCRIPTION
                    else ast.Subscript(
                        value=ast.Name(id="Iterator", ctx=ast.Load()), slice=return_type
                    )
                ),
            )
        )

    return tree


class FuncsPlugin(Plugin):
    """This plugin generates functions for each operation in the schema.

    Contratry to the `operations` plugin, this plugin generates real python function
    with type annotations and docstrings according to the operation definition.

    These functions the can be used to call a proxy function (specified through the config)
    to execute the operation.

    You can also specify a list of extra arguments and keyword arguments that will be passed to the proxy function.

    Please consult the examples for more information.

    Example:

    ```python

    async def aexecute(operation: Model, variables: Dict[str, Any], client = None):
        client = client # is the grahql client that can be passed as an extra argument (or retrieved from a contextvar)
        x = await client.aquery(
            # exclude_unset omits arguments the caller never set, letting the
            # server apply its own defaults while still sending explicit nulls.
            operation.Meta.document, operation.Arguments(**variables).model_dump(by_alias=True, exclude_unset=True)
        )# is the proxy function that will be called (u can validate the variables here)
        return operation(**x.data) # Serialize the result

    ```

    Subscriptions are supported and will map to an async iterator.


    """

    config: FuncsPluginConfig = Field(default_factory=FuncsPluginConfig)

    def generate_ast(
        self,
        client_schema: GraphQLSchema,
        config: GeneratorConfig,
        registry: ClassRegistry,
    ) -> list[ast.AST]:
        plugin_tree = []

        # Merge the global coercible_scalars/coercible_inputs with this plugin's
        # overrides (plugin entries win) so funcs and input_funcs can share a
        # global config.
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
            client_schema, plugin_config.funcs_glob or config.documents, config
        )
        inline = gql_operation_names(config)
        operations = [
            node
            for node in documents.definitions
            if isinstance(node, OperationDefinitionNode)
            and not (node.name and node.name.value in inline)
        ]

        for operation in operations:
            for definition in get_definitions_for_onode(operation, plugin_config):
                plugin_tree += generate_operation_func(
                    definition,
                    operation,
                    client_schema,
                    config,
                    plugin_config,
                    registry,
                )

        return plugin_tree
