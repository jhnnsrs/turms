import os
from collections.abc import Generator

from watchfiles import Change, watch
from watchfiles.filters import BaseFilter


class GraphQLFilter(BaseFilter):  # pragma: no cover
    def __init__(self, python: bool = False, ignore: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.python = python
        self.ignore = {os.path.abspath(path) for path in ignore}

    def __call__(self, change: Change, path: str) -> bool:
        x = super().__call__(change, path)
        if not x:
            return False

        if self.python:  # gql_sources: .py files too, never the generated one
            if os.path.abspath(path) in self.ignore:
                return False
            if path.endswith(".py"):
                return True

        x = os.path.basename(path)
        fileending = x.split(".")[1]

        return fileending == "graphql"


def stream_changes(
    folder: str | None, python: bool = False, ignore: tuple[str, ...] = ()
) -> Generator[set[tuple[Change, str]], None, None]:  # pragma: no cover
    # A plain loop, not `yield from`: closing this generator leaves watch() as it was.
    for changes in watch(  # noqa: UP028
        ".", watch_filter=GraphQLFilter(python, ignore), debounce=2000, step=500
    ):
        yield changes
