import ast
import glob
import re
from collections.abc import Sequence
from functools import lru_cache
from typing import Any, TypeAlias, TypeVar
from weakref import WeakKeyDictionary

from graphql import (
    BooleanValueNode,
    EnumValueNode,
    FloatValueNode,
    FragmentDefinitionNode,
    GraphQLEnumType,
    GraphQLInterfaceType,
    GraphQLList,
    GraphQLNamedType,
    GraphQLNonNull,
    GraphQLOutputType,
    GraphQLScalarType,
    GraphQLSchema,
    InlineFragmentNode,
    IntValueNode,
    ListTypeNode,
    ListValueNode,
    NamedTypeNode,
    NonNullTypeNode,
    NullValueNode,
    ObjectValueNode,
    OperationDefinitionNode,
    SelectionNode,
    SelectionSetNode,
    StringValueNode,
    TypeNode,
    Undefined,
    ValueNode,
    parse,
    print_ast,
    validate,
)
from graphql.language.ast import DocumentNode, FieldNode, NameNode, Node

from turms import nodes
from turms.config import GeneratorConfig
from turms.errors import (  # noqa: F401  (re-exported: see note below)
    # These four live in turms.errors alongside the rest of the hierarchy, but
    # stay importable from here because plugins have always imported them from
    # turms.utils.
    FragmentNotFoundError,
    GenerationError,
    InvalidDocuments,
    NoDocumentsFoundError,
    NoEnumFound,
    NoInputTypeFound,
    NoScalarEquivalentDefined,
    NoScalarFound,
)
from turms.gql import extract_gql_literals
from turms.registry import ClassRegistry

from .config import GraphQLTypes

NodeT = TypeVar("NodeT", bound=Node)

commentline_regex = re.compile(r"^.*#(.*)")
#: A line that is *only* a comment. Used to walk back over the block of `#` lines above an
#: operation: graphql-core puts the operation's `loc.start` on the last of them, so slicing
#: forward from there would keep that line alone and drop the rest of the block.
comment_only_regex = re.compile(r"^\s*#")


def merge_body_sequences(
    *sequences: Sequence[
        ast.AnnAssign | ast.Assign | ast.Expr | ast.ClassDef | ast.Pass
    ],
) -> list[ast.stmt]:
    """Merges a list of sequences into a single sequence"""
    merged: list[ast.stmt] = []
    for seq in sequences:
        merged.extend(seq)
    return merged


def merge_bases_sequences(
    *sequences: Sequence[ast.Name],
) -> list[ast.expr]:
    """Merges a list of sequences into a single sequence"""
    merged = []
    for seq in sequences:
        merged.extend(seq)  # type: ignore
    return merged  # type: ignore


def target_from_node(node: FieldNode) -> str:
    """Extacts the field name from a FieldNode. If alias is present, it will be used instead of the name"""
    return (
        node.alias.value if hasattr(node, "alias") and node.alias else node.name.value
    )


def capitalize_first(name: str) -> str:
    """Upper-case the first character, leaving the rest alone.

    ``str.capitalize`` also lower-cases the remainder, which turned a field
    ``myField`` into the class ``Myfield`` instead of ``MyField``.
    """
    if not name:
        return name
    return name[0].upper() + name[1:]


def field_is_conditional(node: FieldNode | InlineFragmentNode) -> bool:
    """Whether ``@skip`` / ``@include`` can make this selection absent.

    Accepts a field or an inline fragment: a directive on the fragment applies
    to every field inside it.

    A conditionally-included field must be generated as ``Optional[...] = None``
    regardless of the schema's nullability: when the directive excludes it, the
    server simply omits the key and a required field would fail validation.

    Literal conditions that can never exclude the field (``@skip(if: false)``,
    ``@include(if: true)``) are recognised so they do not widen the type
    needlessly.
    """
    for directive in node.directives or ():
        name = directive.name.value
        if name not in ("skip", "include"):
            continue

        condition = next(
            (arg.value for arg in directive.arguments or () if arg.name.value == "if"),
            None,
        )
        if isinstance(condition, BooleanValueNode):
            always_present = (
                condition.value is False if name == "skip" else condition.value is True
            )
            if always_present:
                continue

        return True

    return False


def non_typename_fields(
    node: FieldNode
    | FragmentDefinitionNode
    | InlineFragmentNode
    | OperationDefinitionNode,
) -> list[SelectionNode]:
    """Returns all selections on a node that are not __typename.

    ``__typename`` is re-emitted separately as a ``Literal`` discriminator
    (see ``generate_typename_field``), so it must never reach the ordinary
    field path -- as a class attribute the leading double underscore would be
    name-mangled and silently dropped by pydantic.
    """
    if not node.selection_set:
        return []
    return [
        field
        for field in node.selection_set.selections
        if not (isinstance(field, FieldNode) and field.name.value == "__typename")
    ]


@lru_cache(maxsize=1)
def _source_lines(body: str) -> list[str]:
    """The lines of a source, as graphql counts them. Every operation asks for them."""
    return re.split(r"\r\n|[\n\r]", body)


def inspect_operation_for_documentation(
    operation: OperationDefinitionNode,
) -> str | None:
    """Checks for operation level documentatoin"""

    if not operation.loc:
        raise GenerationError(
            "Could not find loc for operation. This should not happen"
        )

    if not operation.selection_set:
        raise GenerationError(
            "Could not find selection set for operation. This should not happen"
        )

    first_operation = operation.selection_set.selections[0]
    if not first_operation.loc:
        raise GenerationError(
            "Could not find loc for first operation. This should not happen"
        )

    lines = _source_lines(operation.loc.source.body)
    end = first_operation.loc.start_token.line - 1
    start = operation.loc.start_token.line - 1

    # The comment block right above an operation documents it. Any other line ends the
    # block, a blank one too, so a neighbour's comment or a heading is never taken.
    while start > 0 and comment_only_regex.match(lines[start - 1]):
        start -= 1

    definition = lines[start:end]
    doc: list[str] = []
    for line in definition:
        if line and line != "":
            x = commentline_regex.match(line)
            if x:
                doc.append(x.group(1))

    return "\n".join(doc) if doc else None


def generate_typename_field(
    typename: str, registry: ClassRegistry, config: GeneratorConfig
) -> ast.AnnAssign:
    """Generates the typename field a specific type, this will be used to determine the type of the object in the response"""

    registry.register_import("pydantic.Field")
    registry.register_import("typing.Literal")

    keywords = [
        ast.keyword(arg="alias", value=ast.Constant(value="__typename")),
        ast.keyword(arg="default", value=ast.Constant(value=typename)),
    ]
    if config.exclude_typenames:
        keywords.append(ast.keyword(arg="exclude", value=ast.Constant(value=True)))

    return ast.AnnAssign(
        target=ast.Name(id="typename", ctx=ast.Store()),
        annotation=ast.Subscript(
            value=ast.Name("Literal", ctx=ast.Load()),
            slice=ast.Constant(value=typename),
            ctx=ast.Load(),
        ),
        value=ast.Call(
            func=ast.Name(id="Field", ctx=ast.Load()),
            args=[],
            keywords=keywords,
        ),
        simple=1,
    )


def generate_alias_keywords(
    field_name: str,
    graphql_name: str,
    config: GeneratorConfig,
    registry: ClassRegistry,
) -> list[ast.keyword]:
    """The ``Field(...)`` keywords that carry a field's GraphQL name.

    Only called when the python name and the GraphQL name actually differ.

    Under ``alias_mode="split"`` the single ``alias=`` becomes a
    ``validation_alias``/``serialization_alias`` pair. Both spellings still
    validate (the python name is the first ``AliasChoices`` entry) and
    ``model_dump(by_alias=True)`` still emits the GraphQL name, so the wire
    format is unchanged -- but with no ``alias=`` field specifier present, a type
    checker synthesizes ``__init__`` from the python name instead of the GraphQL
    one. That is the whole point: ``populate_by_name`` is a runtime-only setting
    that type checkers do not read, so under ``"single"`` the snake_case spelling
    works but does not type-check.

    Never use this for a discriminated-union tag field: pydantic rejects a
    non-string alias on one ("Alias [...] is not supported in a discriminated
    union"). Tag fields carry no alias at all, so they never reach this helper.
    """
    if config.options.alias_mode == "split":
        registry.register_import("pydantic.AliasChoices")
        return [
            ast.keyword(
                arg="validation_alias",
                value=ast.Call(
                    func=ast.Name(id="AliasChoices", ctx=ast.Load()),
                    args=[
                        ast.Constant(value=field_name),
                        ast.Constant(value=graphql_name),
                    ],
                    keywords=[],
                ),
            ),
            ast.keyword(
                arg="serialization_alias", value=ast.Constant(value=graphql_name)
            ),
        ]

    return [ast.keyword(arg="alias", value=ast.Constant(value=graphql_name))]


def generate_generic_typename_field(
    registry: ClassRegistry, config: GeneratorConfig
) -> ast.AnnAssign:
    """Generates the typename field a specific type, this will be used to determine the type of the object in the response"""

    registry.register_import("pydantic.Field")

    keywords = [
        ast.keyword(arg="alias", value=ast.Constant(value="__typename")),
    ]
    if config.exclude_typenames:
        keywords.append(ast.keyword(arg="exclude", value=ast.Constant(value=True)))

    return ast.AnnAssign(
        target=ast.Name(id="typename", ctx=ast.Store()),
        annotation=ast.Name("str", ctx=ast.Load()),
        value=ast.Call(
            func=ast.Name(id="Field", ctx=ast.Load()),
            args=[],
            keywords=keywords,
        ),
        simple=1,
    )


def generate_pydantic_config(
    graphQLType: GraphQLTypes,
    config: GeneratorConfig,
    registry: ClassRegistry,
    typename: str | None = None,
) -> list[ast.Assign]:
    """Generates the ``model_config`` assignment for a specific type

    It will append the config class to the registry, and set the frozen
    attribute for the class to True, if the freeze config is enabled and
    the type appears in the freeze list.

    It will also add config attributes to the class, if the type appears in
    'additional_config' in the config file.

    """

    config_keywords: list[ast.keyword] = []

    if config.freeze.enabled:
        if graphQLType in config.freeze.types:
            if config.freeze.exclude and typename in config.freeze.exclude:
                pass
            elif config.freeze.include and typename not in config.freeze.include:
                pass
            else:
                config_keywords.append(
                    ast.keyword(arg="frozen", value=ast.Constant(value=True))
                )

    if config.options.enabled:
        if graphQLType in config.options.types:
            if config.options.exclude and typename in config.options.exclude:
                pass
            elif config.options.include and typename not in config.options.include:
                pass
            else:
                if config.options.extra is not None:
                    config_keywords.append(
                        ast.keyword(
                            arg="extra", value=ast.Constant(value=config.options.extra)
                        )
                    )

                if config.options.validate_assignment is not None:
                    config_keywords.append(
                        ast.keyword(
                            arg="validate_assignment",
                            value=ast.Constant(
                                value=config.options.validate_assignment
                            ),
                        )
                    )

                if config.options.populate_by_name is not None:
                    config_keywords.append(
                        ast.keyword(
                            arg="populate_by_name",
                            value=ast.Constant(value=config.options.populate_by_name),
                        )
                    )

                if config.options.from_attributes is not None:
                    config_keywords.append(
                        ast.keyword(
                            arg="from_attributes",
                            value=ast.Constant(value=config.options.from_attributes),
                        )
                    )

                if config.options.use_enum_values is not None:
                    config_keywords.append(
                        ast.keyword(
                            arg="use_enum_values",
                            value=ast.Constant(value=config.options.use_enum_values),
                        )
                    )

    if typename:
        if typename in config.additional_config:
            for key, value in config.additional_config[typename].items():
                config_keywords.append(
                    ast.keyword(arg=key, value=ast.Constant(value=value))
                )

    if len(config_keywords) > 0:
        registry.register_import("pydantic.ConfigDict")
        return [
            ast.Assign(
                targets=[ast.Name(id="model_config", ctx=ast.Store())],
                value=ast.Call(
                    func=ast.Name(id="ConfigDict", ctx=ast.Load()),
                    args=[],
                    keywords=config_keywords,
                ),
            )
        ]
    else:
        return []


def replace_node(node: NodeT, **changes: Any) -> NodeT:
    """A copy of an AST node with ``changes`` applied.

    graphql-core 3.3 made AST nodes frozen, so a node is never assigned into: it is
    rebuilt. Every field is carried over by name (``keys``, which 3.2 and 3.3 both
    define), so the copy keeps its ``loc`` and anything else it had.
    """
    fields = {key: getattr(node, key) for key in node.keys}
    fields.update(changes)
    return type(node)(**fields)


def _typename_field() -> FieldNode:
    return FieldNode(
        name=NameNode(value="__typename"),
        arguments=(),
        directives=(),
        selection_set=None,
    )


def add_typename_recursively(
    selection_set: SelectionSetNode | None, skip: bool = False
) -> SelectionSetNode | None:
    """``selection_set`` with ``__typename`` selected, and in every nested field's.

    Returns a new selection set rather than changing this one (AST nodes are
    frozen in graphql-core 3.3). ``skip`` leaves this level alone and still
    descends: an operation's root has no ``__typename`` of its own.
    """
    if selection_set is None:
        return None

    selections = [
        replace_node(field, selection_set=add_typename_recursively(field.selection_set))
        if isinstance(field, FieldNode) and field.selection_set
        else field
        for field in selection_set.selections
    ]

    has_typename = any(
        isinstance(field, FieldNode) and field.name.value == "__typename"
        for field in selections
    )
    if not has_typename and not skip:
        selections.append(_typename_field())

    return replace_node(selection_set, selections=tuple(selections))


def auto_add_typename_field_to_all_objects(document: DocumentNode) -> DocumentNode:
    definitions = [
        replace_node(
            definition,
            selection_set=add_typename_recursively(
                definition.selection_set,
                skip=isinstance(definition, OperationDefinitionNode),
            ),
        )
        if isinstance(definition, (OperationDefinitionNode, FragmentDefinitionNode))
        else definition
        for definition in document.definitions
    ]

    return replace_node(document, definitions=tuple(definitions))


_parsed: WeakKeyDictionary[GraphQLSchema, dict[object, DocumentNode]] = (
    WeakKeyDictionary()
)
"""The documents each schema was asked for: several plugins read the same ones."""


def parse_documents(
    client_schema: GraphQLSchema, scan_glob: str | None, config: GeneratorConfig
) -> DocumentNode:
    """The documents of a glob, checked against the schema."""
    if not scan_glob and not config.gql_sources:
        raise GenerationError("Couldnt find documents glob")

    x = glob.glob(scan_glob, recursive=True) if scan_glob else []
    x.sort()  # Ensure deterministic order

    sources: list[str] = []
    for file in x:
        with open(file, encoding="utf-8") as f:
            sources.append(f.read())
    # A blank line between files: a comment ending one takes nothing of the next
    dsl = "\n\n".join(sources)

    if config.gql_sources:
        literals = extract_gql_literals(config)
        dsl += "".join("\n" + literal.source for literal in literals)
        if not dsl.strip():
            # no gql strings written yet: still generate an (empty) gql function
            return DocumentNode(definitions=())

    if not dsl.strip():
        raise NoDocumentsFoundError(
            f"Glob {scan_glob} did not find documents. Or only empty documents"
        )

    rules = config.get_document_rules()
    known = _parsed.setdefault(client_schema, {})
    key = (dsl, tuple(rules))
    if key in known:
        return known[key]

    nodes = parse(dsl)

    errors = validate(client_schema, nodes, rules=rules)
    if len(errors) > 0:
        raise InvalidDocuments(
            "Invalid Documents \n" + "\n".join(str(e) for e in errors)
        )

    known[key] = auto_add_typename_field_to_all_objects(nodes)
    return known[key]


def get_additional_bases_for_type(
    typename: str, config: GeneratorConfig, registry: ClassRegistry
) -> list[ast.Name]:
    return import_bases(config.additional_bases.get(typename, []), registry)


def is_oneof_input_type(graphql_type: GraphQLNamedType) -> bool:
    """Whether an input object type is declared with the spec ``@oneOf`` directive.

    graphql-core 3.3+ exposes this as ``is_one_of``; on 3.2 the directive is only
    visible on the SDL ``ast_node`` (which is ``None`` for introspected schemas,
    where ``@oneOf`` is therefore undetectable)."""
    if getattr(graphql_type, "is_one_of", False):
        return True
    ast_node = getattr(graphql_type, "ast_node", None)
    if ast_node is None:
        return False
    return any(
        directive.name.value == "oneOf" for directive in ast_node.directives or ()
    )


def import_bases(bases: Sequence[str], registry: ClassRegistry) -> list[ast.Name]:
    """The names of configured base classes, imported."""
    for base in bases:
        registry.register_import(base)
    return [ast.Name(id=base.split(".")[-1], ctx=ast.Load()) for base in bases]


def get_object_bases(
    config: GeneratorConfig, registry: ClassRegistry
) -> list[ast.Name]:
    return import_bases(config.object_bases, registry)


def get_interface_bases(
    config: GeneratorConfig, registry: ClassRegistry
) -> list[ast.Name]:
    return import_bases(config.interface_bases or config.object_bases, registry)


def interface_is_extended_by_other_interfaces(
    interface: GraphQLInterfaceType, other_interfaces: set[GraphQLInterfaceType]
) -> bool:
    interfaces_implemented_by_other_interfaces = {
        nested_interface
        for other_interface in other_interfaces
        for nested_interface in other_interface.interfaces
    }
    return interface in interfaces_implemented_by_other_interfaces


def _reference_input(name: str, registry: ClassRegistry) -> ast.Name | ast.Constant:
    """What a variable's type is called: a scalar, an input or an enum."""
    try:
        return registry.reference_scalar(name)
    except NoScalarFound:
        pass
    try:
        return registry.reference_inputtype(name, "", allow_forward=False)
    except NoInputTypeFound:
        pass
    try:
        return registry.reference_enum(name, "", allow_forward=False)
    except NoEnumFound as e:
        raise NotImplementedError(
            f"Could not find corresponding type for type '{name}'. Did you register this scalar?"
        ) from e


def recurse_type_annotation(
    type: TypeNode,
    registry: ClassRegistry,
    optional: bool = True,
    overwrite_final: str | ast.expr | None = None,
) -> ast.expr:
    """The annotation of a variable; ``overwrite_final`` stands for its named type."""
    if isinstance(type, NonNullTypeNode):
        return recurse_type_annotation(
            type.type, registry, optional=False, overwrite_final=overwrite_final
        )

    annotation: ast.expr
    if isinstance(type, ListTypeNode):
        annotation = nodes.list_of(
            recurse_type_annotation(
                type.type, registry, overwrite_final=overwrite_final
            ),
            registry,
        )
    elif isinstance(overwrite_final, str):
        annotation = nodes.ref(overwrite_final)
    elif overwrite_final is not None:
        annotation = overwrite_final
    elif isinstance(type, NamedTypeNode):
        annotation = _reference_input(type.name.value, registry)
    else:
        raise NotImplementedError(f"No annotation for {print_ast(type)}")

    return nodes.optional(annotation, registry) if optional else annotation


def recurse_outputtype_annotation(
    type: GraphQLOutputType,
    registry: ClassRegistry,
    optional: bool = True,
    overwrite_final: str | None = None,
) -> ast.expr:
    """The annotation of what a function returns; ``overwrite_final`` is the class of
    what it selects."""
    if isinstance(type, GraphQLNonNull):
        return recurse_outputtype_annotation(
            type.of_type, registry, optional=False, overwrite_final=overwrite_final
        )

    annotation: ast.expr
    if isinstance(type, GraphQLList):
        annotation = nodes.list_of(
            recurse_outputtype_annotation(
                type.of_type, registry, overwrite_final=overwrite_final
            ),
            registry,
        )
    elif isinstance(type, GraphQLEnumType):
        annotation = registry.reference_enum(type.name, "", allow_forward=False)
    elif isinstance(type, GraphQLScalarType):
        annotation = registry.reference_scalar(type.name)
    else:
        assert overwrite_final, "Needs to be set"
        annotation = nodes.ref(overwrite_final)

    return nodes.optional(annotation, registry) if optional else annotation


def optional_label(label: str, config: GeneratorConfig) -> str:
    """Spells an optional type for the docstrings."""
    return f"{label} | None" if config.use_union_operator else f"Optional[{label}]"


def list_label(label: str, config: GeneratorConfig) -> str:
    """Spells a list type for the docstrings."""
    return f"list[{label}]" if config.use_builtin_generics else f"List[{label}]"


def recurse_outputtype_label(
    type: GraphQLOutputType,
    registry: ClassRegistry,
    optional: bool = True,
    overwrite_final: str | None = None,
) -> str:
    """What the docstring calls :func:`recurse_outputtype_annotation`."""
    if isinstance(type, GraphQLNonNull):
        return recurse_outputtype_label(
            type.of_type, registry, optional=False, overwrite_final=overwrite_final
        )

    if isinstance(type, GraphQLList):
        item = recurse_outputtype_label(
            type.of_type, registry, overwrite_final=overwrite_final
        )
        label = list_label(item, registry.config)
    elif isinstance(type, GraphQLEnumType):
        label = _label(registry.reference_enum(type.name, "", allow_forward=False))
    elif isinstance(type, GraphQLScalarType):
        label = _label(registry.reference_scalar(type.name))
    else:
        assert overwrite_final, "Needs to be set"
        label = overwrite_final

    return optional_label(label, registry.config) if optional else label


def _label(reference: ast.expr) -> str:
    """The name of a class, also of one that is quoted."""
    if isinstance(reference, ast.Constant):
        return str(reference.value)
    return ast.unparse(reference)


def recurse_type_label(
    type: TypeNode,
    registry: ClassRegistry,
    optional: bool = True,
) -> str:
    """What the docstring calls :func:`recurse_type_annotation`."""
    if isinstance(type, NonNullTypeNode):
        return recurse_type_label(type.type, registry, optional=False)

    if isinstance(type, ListTypeNode):
        label = list_label(recurse_type_label(type.type, registry), registry.config)
    elif isinstance(type, NamedTypeNode):
        label = _label(_reference_input(type.name.value, registry))
    else:
        raise NotImplementedError(f"No label for {print_ast(type)}")

    return optional_label(label, registry.config) if optional else label


ParsedValue: TypeAlias = None | str | int | float | bool | list["ParsedValue"] | dict


def parse_value_node(value_node: ValueNode) -> ParsedValue:
    """Parses a Value Node into a Python value using standard types.

    Args:
        value_node (ValueNode): The Argument Value Node

    Raises:
        NotImplementedError: If the Value Node is not supported

    Returns:
        ParsedValue: The parsed value
    """
    if isinstance(value_node, IntValueNode):
        return int(value_node.value)
    elif isinstance(value_node, FloatValueNode):
        return float(value_node.value)
    elif isinstance(value_node, StringValueNode):
        return value_node.value
    elif isinstance(value_node, BooleanValueNode):
        # graphql-core already gives us a bool here; comparing it to the string
        # "true" silently made every literal `true` come out as False.
        return bool(value_node.value)
    elif isinstance(value_node, EnumValueNode):
        # The member name, which is what the generated Enum is keyed by.
        return value_node.value
    elif isinstance(value_node, ListValueNode):
        return [parse_value_node(item) for item in value_node.values]
    elif isinstance(value_node, ObjectValueNode):
        return {
            field.name.value: parse_value_node(field.value)
            for field in value_node.fields
        }
    elif isinstance(value_node, NullValueNode):
        return None
    else:
        raise NotImplementedError(
            f"Cannot parse {type(value_node).__name__}: {print_ast(value_node)}"
        )


def convert_default_value_to_ast(value: object) -> ast.expr | None:
    """Converts a coerced Python default value (as stored on a GraphQL input
    field / argument) into an AST node usable as a pydantic field default."""
    if value is Undefined:
        return None
    if value is None:
        return ast.Constant(value=None)
    if isinstance(value, str):
        return ast.Constant(value=value)
    if isinstance(value, bool):
        return ast.Constant(value=value)
    if isinstance(value, int):
        return ast.Constant(value=value)
    if isinstance(value, float):
        return ast.Constant(value=value)
    if isinstance(value, list):
        return ast.List(
            elts=[convert_default_value_to_ast(x) for x in value], ctx=ast.Load()
        )
    if isinstance(value, dict):
        keys = []
        values = []
        for key, inner in value.items():
            keys.append(ast.Constant(value=key))
            values.append(convert_default_value_to_ast(inner))
        return ast.Dict(keys=keys, values=values)
    raise NotImplementedError(f"Unknown default value {repr(value)}")


def compose_field_documentation(
    description: str | None = None,
    deprecation_reason: str | None = None,
    default_string: str | None = None,
    include_metadata: bool = True,
) -> str | None:
    """Builds a field's human-readable documentation. When ``include_metadata`` is
    True the GraphQL deprecation reason and default value are folded into the text
    alongside the description; otherwise only the plain description is returned.
    Returns ``None`` when there is nothing to document."""
    if not include_metadata:
        return description or None

    parts = []
    if description:
        parts.append(description)
    if deprecation_reason:
        parts.append(f"DEPRECATED: {deprecation_reason}")
    if default_string is not None:
        parts.append(f"Default: {default_string}")
    return "\n".join(parts) if parts else None


def annotate_field_metadata(
    annotation: ast.expr,
    registry: ClassRegistry,
    default_value_ast: ast.expr | None = None,
    deprecation_reason: str | None = None,
) -> ast.expr:
    """Wraps a field annotation in ``Annotated[T, GraphQLDefault(...), Deprecated(...)]``
    when the field carries a GraphQL schema default and/or a deprecation reason.

    ``default_value_ast`` is a prebuilt ``ast.expr`` (pass ``None`` for no default
    marker; an explicit-null default passes ``ast.Constant(value=None)``). The
    marker classes are resolved through the registry, which either imports a
    user-provided override or emits a generated builtin."""
    markers: list[ast.expr] = []
    if default_value_ast is not None:
        marker = registry.reference_graphql_default()
        markers.append(ast.Call(func=marker, args=[default_value_ast], keywords=[]))
    if deprecation_reason is not None:
        reason = ast.Constant(value=deprecation_reason)
        marker = registry.reference_deprecated()
        markers.append(ast.Call(func=marker, args=[reason], keywords=[]))

    if not markers:
        return annotation

    registry.register_import("typing.Annotated")
    return nodes.subscript("Annotated", annotation, *markers)
