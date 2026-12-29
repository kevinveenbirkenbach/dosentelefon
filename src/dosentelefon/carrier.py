import heapq
import re
from collections.abc import Callable, Iterable
from typing import Any, Protocol

FILE_NAME = re.compile(r"[a-z0-9_-]{1,100}")
MOST_NAMES = 100


class Carrier(Protocol):
    """
    Args:
        clears: whether read removes a file that can never become a message
        removes: whether remove does anything, which it does not for a guest who may
            only read
    """

    clears: bool
    removes: bool

    def put(self, box: str, name: str, data: bytes) -> None: ...

    def list(self, box: str, start: str, before: str) -> list[str]:
        """
        Args:
            start: only names that begin with it
            before: only names that come earlier in order
        Returns: the last MOST_NAMES names, the last one first
        """

    def fetch(self, box: str, name: str) -> bytes: ...

    def search(self, box: str, name: str, opens: Callable[[bytes], Any]) -> Any:
        """
        Args:
            opens: gives what is in a file of 64 MiB at most, or raises Refused
        Returns:
            what opens gives for the file with this name; where others can add one
            with the same name, for the first that opens does not refuse
        """

    def remove(self, box: str, name: str) -> None: ...


def last_names(names: Iterable[str], start: str, before: str) -> list[str]:
    """
    Returns: what list has to return, out of all names a box holds
    """
    wanted = (name for name in names if name.startswith(start) and name < before)
    return heapq.nlargest(MOST_NAMES, filter(FILE_NAME.fullmatch, wanted))
