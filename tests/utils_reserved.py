"""Classes a generated client is mixed into, for the reserved_from tests."""

from pydantic import BaseModel


class WithGetBeastsField(BaseModel):
    get_beasts: int = 0


class WithGetBeastsMethod:
    def get_beasts(self) -> None: ...


class OldOperations:
    """Stands in for a group's mixin the previous generation had."""

    def create_beast(self) -> None: ...


class BeastApi(OldOperations):
    """Stands in for a previous generation of the client class being generated."""

    def get_beasts(self) -> None: ...


class ClientMixingInPreviousOutput(BeastApi):
    """A client that already mixes in the generated class, plus a name of its own."""

    def for_task(self) -> None: ...


class ReaderApi:
    """Another class of the previous generation, with less."""

    scopes: tuple[str, ...] = ("read",)


class WriterApi(ReaderApi):
    scopes: tuple[str, ...] = ("read", "write")


class ClientRestatingItsOwn(ReaderApi):
    """Says which of the two it means. The other name is its own, for all it looks alike."""

    scopes = WriterApi.scopes
    limits: tuple[str, ...] = ("read", "write")


class ClientOfBoth(ClientRestatingItsOwn, WriterApi):
    scopes = WriterApi.scopes
