import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from nacl.signing import SigningKey

from dosentelefon.carrier import Carrier
from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.carriers.postbox import PostboxCarrier
from dosentelefon.carriers.webdav import WebdavCarrier
from dosentelefon.command.outcome import WrongUse
from dosentelefon.command.private import load_key, read_private
from dosentelefon.errors import CarrierDown, NotGiven, TooMany
from dosentelefon.parcel import START

PATIENCE = 10
ADDRESS = re.compile(r"[!-~]+")
NOBODY = ("anonymous", "")
WORDS = {
    str: "a text in quotes",
    int: "a number",
    list: "a list of texts",
    dict: "a table",
    date: "a date",
}


def read_toml(text: str, path: Path) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise WrongUse(f"{path} is no valid TOML, correct it: {error}") from None


def entries(table: dict, place: str, /, **kinds: type) -> list:
    """
    Args:
        kinds: the type of each entry; the values come back in this order
    """
    if set(table) != set(kinds) or not all(
        fits(table[name], kind) for name, kind in kinds.items()
    ):
        needed = ", ".join(f"{name} ({WORDS[kind]})" for name, kind in kinds.items())
        raise WrongUse(f"{place} needs these entries and no other: {needed}")
    return [table[name] for name in kinds]


def fits(value: object, kind: type) -> bool:
    if kind is list:
        return type(value) is list and all(type(one) is str for one in value)
    return isinstance(value, kind)


class WatchedCarrier:
    """
    Args:
        carrier: the one that does the work; what became of it is kept in taken, the
            count of files it took, in down, whether it once took none, in missed,
            whether it did not give a file since the look began, and in unread, the
            boxes whose list was not read to its end; one that stalls is not asked again
    """

    def __init__(self, carrier: Carrier) -> None:
        self._carrier = carrier
        self._stalled = False
        self.taken = 0
        self.down = False
        self.clears = carrier.clears
        self.removes = carrier.removes
        self.begin_look()

    def begin_look(self) -> None:
        self.missed = False
        self.unread = set()

    def rested(self) -> "WatchedCarrier":
        """
        Returns: the same carrier, which is asked again although it stalled
        """
        return WatchedCarrier(self._carrier)

    def until(self, end: float) -> "WatchedCarrier":
        """
        Args:
            end: by time.monotonic, when also a call that is under way ends
        """
        return WatchedCarrier(self._carrier.until(end))

    def _ask(self, call: Callable, *words: Any) -> Any:
        if self._stalled:
            raise CarrierDown("it took too long before")
        begin = monotonic()
        try:
            return call(*words)
        except TooMany:
            raise
        except (CarrierDown, NotGiven):
            self._stalled = monotonic() - begin >= PATIENCE
            raise

    def put(self, box: str, name: str, data: bytes) -> None:
        try:
            self._ask(self._carrier.put, box, name, data)
        except CarrierDown:
            self.down = True
            raise
        self.taken += not name.startswith(START)

    def list(self, box: str, start: str, before: str) -> list[str]:
        self.unread.add(box)
        names = self._ask(self._carrier.list, box, start, before)
        if not names:
            self.unread.remove(box)
        return names

    def fetch(self, box: str, name: str) -> bytes:
        return self._fetch(self._carrier.fetch, box, name)

    def search(self, box: str, name: str, opens: Callable[[bytes], Any]) -> Any:
        return self._fetch(self._carrier.search, box, name, opens)

    def _fetch(self, call: Callable, *words: Any) -> Any:
        try:
            return self._ask(call, *words)
        except NotGiven:
            self.missed = True
            raise

    def remove(self, box: str, name: str) -> None:
        self._ask(self._carrier.remove, box, name)

    def list_all(self, end: float) -> None:
        self._carrier.list_all(end)

    def found(self) -> None:
        self._carrier.found()

    def clean(self, now: int, tell: Callable) -> bool:
        return self._carrier.clean(now, tell)


@dataclass(frozen=True)
class Settings:
    role: str
    folder: Path
    key: SigningKey
    carriers: dict[str, WatchedCarrier]


def place_in(home: Path, path: str) -> Path:
    """
    Args:
        home: the folder that a path in the settings starts from
    """
    try:
        return home / Path(path).expanduser()
    except RuntimeError:
        raise WrongUse(
            f"there is no home folder for {path}; write the whole path"
        ) from None


def check_address(address: str) -> None:
    parts = urlsplit(address)
    if not ADDRESS.fullmatch(address) or not parts.hostname or parts.port == 0:
        raise ValueError("this is no address of a server")


def make_carrier(table: dict, place: str, home: Path) -> Carrier:
    """
    Args:
        home: the folder that a path in the table starts from
    """
    if table.get("kind") == "folder":
        _, path = entries(table, place, kind=str, path=str)
        return FolderCarrier(place_in(home, path))
    if table.get("kind") == "postbox" and "address" not in table:
        _, adds, reads = entries(table, place, kind=str, adds=str, reads=str)
        links = (reach(link, *NOBODY, place) for link in (adds, reads))
        return PostboxCarrier(*links, False)
    if table.get("kind") not in ("webdav", "postbox"):
        raise WrongUse(
            f'{place} needs kind = "folder", kind = "webdav" or kind = "postbox"'
        )
    kind, address, user, file = entries(
        table, place, kind=str, address=str, user=str, password_file=str
    )
    password = read_private(place_in(home, file)).removesuffix("\n")
    server = reach(address, user, password, place)
    return server if kind == "webdav" else PostboxCarrier(server, server, True)


def reach(address: str, user: str, password: str, place: str) -> WebdavCarrier:
    try:
        check_address(address)
        return WebdavCarrier(address, user, password)
    except ValueError:
        raise WrongUse(
            f"{place} needs an address such as https://cloud.example/dav, with no "
            "user, no password and no blank in it"
        ) from None


def load_settings(path: Path) -> Settings:
    path = place_in(Path(), str(path))
    table = read_toml(read_private(path), path)
    role, folder, key_file, tables = entries(
        table, str(path), role=str, folder=str, key_file=str, carriers=dict
    )
    home = path.parent
    entries(tables, f"{path}: carriers", **dict.fromkeys(tables, dict))
    carriers = {
        name: WatchedCarrier(make_carrier(one, f"{path}: carriers.{name}", home))
        for name, one in tables.items()
    }
    key = load_key(place_in(home, key_file))
    return Settings(role, place_in(home, folder), key, carriers)
