import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from nacl.signing import SigningKey

from dosentelefon.carrier import Carrier
from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.carriers.webdav import WebdavCarrier
from dosentelefon.command.entries import entries, read_toml
from dosentelefon.command.outcome import WrongUse
from dosentelefon.command.private import load_key, read_private
from dosentelefon.errors import CarrierDown, NotGiven

PATIENCE = 10
ADDRESS = re.compile(r"[!-~]+")


class WatchedCarrier:
    """
    Args:
        carrier: the one that does the work; what became of it is kept in taken, the
            count of files it took, in down, whether it once took none, in missed,
            whether it did not give a file, and in unread, the boxes whose list was
            not read to its end; one that stalls is not asked again
    """

    def __init__(self, carrier: Carrier) -> None:
        self._carrier = carrier
        self._stalled = False
        self.taken = 0
        self.down = False
        self.missed = False
        self.unread = set()

    def _ask(self, call: Callable, *words: str | bytes) -> list[str] | bytes | None:
        if self._stalled:
            raise CarrierDown("it took too long before")
        begin = monotonic()
        try:
            return call(*words)
        except (CarrierDown, NotGiven):
            self._stalled = monotonic() - begin >= PATIENCE
            raise

    def put(self, box: str, name: str, data: bytes) -> None:
        try:
            self._ask(self._carrier.put, box, name, data)
        except CarrierDown:
            self.down = True
            raise
        self.taken += 1

    def list(self, box: str, start: str, before: str) -> list[str]:
        self.unread.add(box)
        names = self._ask(self._carrier.list, box, start, before)
        if not names:
            self.unread.remove(box)
        return names

    def fetch(self, box: str, name: str) -> bytes:
        try:
            return self._ask(self._carrier.fetch, box, name)
        except NotGiven:
            self.missed = True
            raise

    def remove(self, box: str, name: str) -> None:
        self._ask(self._carrier.remove, box, name)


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
    if table.get("kind") != "webdav":
        raise WrongUse(f'{place} needs kind = "folder" or kind = "webdav"')
    _, address, user, file = entries(
        table, place, kind=str, address=str, user=str, password_file=str
    )
    password = read_private(place_in(home, file)).removesuffix("\n")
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
