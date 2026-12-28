"""Names that neither python nor the module they are for has another use for."""

from collections.abc import Collection, Iterable
from keyword import iskeyword

#: What a module of models imports or takes from the builtins: no class may hide it.
MODULE_NAMES = frozenset(
    {
        *("str", "int", "float", "bool", "list", "dict", "tuple", "object"),
        *("BaseModel", "ConfigDict", "Field", "AliasChoices", "TypeAdapter"),
        "BeforeValidator",
        *("Annotated", "ClassVar", "Literal", "Enum", "UNSET", "UnsetType"),
        *("Optional", "Union", "List", "Dict", "Tuple", "Iterator", "AsyncIterator"),
        *("GraphQLDefault", "Deprecated"),
        *("Mapping", "pydantic", "pydantic_core", "threading"),
    }
)


def free_name(name: str, taken: Collection[str]) -> str:
    """The name, with as many ``_`` after it as it takes."""
    while iskeyword(name) or name in taken:
        name += "_"
    return name


def member_name(name: str) -> str:
    """The name of an enum member: python keeps ``mro`` and ``_sunder_`` to itself."""
    is_sunder = len(name) > 2 and name[0] == name[-1] == "_"
    return f"{name}_" if iskeyword(name) or name == "mro" or is_sunder else name


def distinct_names(
    names: Iterable[tuple[str, str]], taken: Collection[str]
) -> dict[str, str]:
    """By its key, a name for each parameter that no other one has."""
    found: dict[str, str] = {}
    for key, name in names:
        found[key] = free_name(name, {*taken, *found.values()})
    return found
