import heapq
import re
from collections.abc import Iterable
from typing import Protocol

FILE_NAME = re.compile(r"[a-z0-9_-]{1,100}")
MOST_NAMES = 100


class Carrier(Protocol):
    def put(self, box: str, name: str, data: bytes) -> None: ...

    def list(self, box: str, start: str, before: str) -> list[str]:
        """
        Args:
            start: only names that begin with it
            before: only names that come earlier in order
        Returns: the last MOST_NAMES names, the last one first
        """

    def fetch(self, box: str, name: str) -> bytes: ...

    def remove(self, box: str, name: str) -> None: ...


def last_names(names: Iterable[str], start: str, before: str) -> list[str]:
    """
    Returns: what list has to return, out of all names a box holds
    """
    wanted = (name for name in names if name.startswith(start) and name < before)
    return heapq.nlargest(MOST_NAMES, filter(FILE_NAME.fullmatch, wanted))
