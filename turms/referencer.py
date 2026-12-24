from collections.abc import Iterable

from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLEnumType,
    GraphQLInputObjectType,
    GraphQLNamedType,
    GraphQLScalarType,
    GraphQLSchema,
    InlineFragmentNode,
    OperationDefinitionNode,
    SelectionNode,
    StringValueNode,
    get_named_type,
    print_ast,
    type_from_ast,
)

from turms.schema_lookup import get_field_def


class ReferenceRegistry:
    def __init__(self) -> None:
        self.fragments: set[str] = set()
        self.enums: set[str] = set()
        self.inputs: set[str] = set()
        self.scalars: set[str] = set()
        self.operations: set[str] = set()
        self.union_members: dict[str, list[GraphQLInputObjectType]] = {}

    def register_fragment(self, type_name: str) -> None:
        self.fragments.add(type_name)

    def register_enum(self, type_name: str) -> None:
        self.enums.add(type_name)

    def register_input(self, type_name: str) -> None:
        self.inputs.add(type_name)

    def register_scalar(self, type_name: str) -> None:
        self.scalars.add(type_name)

    def is_input_registered(self, type_name: str) -> bool:
        return type_name in self.inputs


def _find_in_selections(
    selections: Iterable[SelectionNode],
    type: GraphQLNamedType | None,
    schema: GraphQLSchema,
    registry: ReferenceRegistry,
) -> None:
    """Register what is selected of ``type``, and of what its fields answer."""
    for selection in selections:
        if isinstance(selection, FragmentSpreadNode):
            registry.register_fragment(selection.name.value)

        elif isinstance(selection, InlineFragmentNode):
            condition = selection.type_condition
            on_type = schema.get_type(condition.name.value) if condition else type
            _find_in_selections(
                selection.selection_set.selections, on_type, schema, registry
            )

        elif isinstance(selection, FieldNode):
            if selection.name.value == "__typename":
                continue
            definition = type and get_field_def(schema, type, selection)
            assert definition, f"{type} has no field '{selection.name.value}'"
            answer = get_named_type(definition.type)
            if isinstance(answer, GraphQLScalarType):
                registry.register_scalar(answer.name)
            elif isinstance(answer, GraphQLEnumType):
                registry.register_enum(answer.name)
            elif selection.selection_set:
                _find_in_selections(
                    selection.selection_set.selections, answer, schema, registry
                )


def _union_members(schema: GraphQLSchema) -> dict[str, list[GraphQLInputObjectType]]:
    """By the name of a union, the inputs declared ``@unionElementOf(union: ...)`` it."""
    members: dict[str, list[GraphQLInputObjectType]] = {}
    for candidate in schema.type_map.values():
        if not isinstance(candidate, GraphQLInputObjectType) or not candidate.ast_node:
            continue
        for directive in candidate.ast_node.directives or ():
            if directive.name.value != "unionElementOf":
                continue
            for argument in directive.arguments or ():
                if argument.name.value == "union" and isinstance(
                    argument.value, StringValueNode
                ):
                    members.setdefault(argument.value.value, []).append(candidate)
    return members


def _find_in_input(type: GraphQLNamedType, registry: ReferenceRegistry) -> None:
    """Register an input type, and what its fields take."""
    if isinstance(type, GraphQLScalarType):
        registry.register_scalar(type.name)
    elif isinstance(type, GraphQLEnumType):
        registry.register_enum(type.name)
    elif isinstance(type, GraphQLInputObjectType):
        if registry.is_input_registered(type.name):
            return  # inputs may take each other
        registry.register_input(type.name)
        for field in type.fields.values():
            _find_in_input(get_named_type(field.type), registry)
        # A union's members may reach types the flat input never names.
        for member in registry.union_members.get(type.name, ()):
            _find_in_input(member, registry)


def create_reference_registry_from_documents(
    schema: GraphQLSchema, document: DocumentNode
) -> ReferenceRegistry:
    """The types and fragments the documents use."""
    registry = ReferenceRegistry()
    registry.union_members = _union_members(schema)

    for definition in document.definitions:
        if isinstance(definition, FragmentDefinitionNode):
            type = schema.get_type(definition.type_condition.name.value)
        elif isinstance(definition, OperationDefinitionNode):
            type = schema.get_root_type(definition.operation)
            for variable in definition.variable_definitions or ():
                taken = get_named_type(type_from_ast(schema, variable.type))
                assert taken, f"{print_ast(variable.type)} is not in the schema"
                _find_in_input(taken, registry)
        else:
            continue
        _find_in_selections(definition.selection_set.selections, type, schema, registry)

    return registry
