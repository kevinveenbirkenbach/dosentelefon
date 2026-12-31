import re
import secrets
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from hashlib import sha256
from math import inf
from typing import Any
from urllib.parse import quote

from dosentelefon.carrier import MOST_NAMES, last_names
from dosentelefon.carriers.joining import JOIN, LIST
from dosentelefon.carriers.webdav import (
    GONE,
    MOST_LISTING,
    MOST_OWNER_LISTING,
    PARCEL_SECONDS,
    SECONDS,
    Call,
    WebdavCarrier,
    demand,
)
from dosentelefon.device import LOG
from dosentelefon.envelope import CLOCK_SKEW, MOST_BYTES, most_in
from dosentelefon.errors import (
    CarrierDown,
    NotGiven,
    Refused,
    Spoiled,
    TooMany,
    Unsigned,
)
from dosentelefon.parcel import START

MESSAGE = "msg"
ENDINGS = {START: "zip", JOIN: "join", LIST: "list", "": MESSAGE}
NO_FILE_NAMES = {"", ".", ".."}
MARKER = "postbox-of-dosentelefon"
KEPT = 14 * 24 * 3600
FRESH = 5
MOST_SILENT = 3
NO_KEY = "0" * 16
KEYED = re.compile(r"[a-z0-9_]+-([0-9a-f]{16})-")
LISTED = re.compile(r"-([0-9]{10})-([0-9a-f]{16})-([0-9a-f]{16})")
LISTED_LENGTH = 45
FLAT = re.compile(
    r"([0-9]{10})-([a-z0-9_]{1,32})-([a-z0-9_]{1,32})"
    r"-([0-9a-f]{16})-([0-9a-f]{16})-([0-9a-f]{16})\.(msg|zip|join|list)"
)


@dataclass(frozen=True)
class Flat:
    """
    Args:
        time: seconds since 1970 of the upload, as the one who uploaded says
        key: how the key of the recipient begins that the file is for, so that a
            device with another key leaves it alone; zeros where a name has none
        mark: of the name the library uses, so that a second upload is told
        chance: random, so that nobody can take the name of a file before it comes
    """

    time: str
    recipient: str
    sender: str
    key: str
    mark: str
    chance: str
    ending: str

    def __str__(self) -> str:
        people = f"{self.recipient}-{self.sender}"
        rest = f"{self.key}-{self.mark}-{self.chance}"
        return f"{self.time}-{people}-{rest}.{self.ending}"


def flat_of(name: str) -> Flat | None:
    found = FLAT.fullmatch(name)
    return Flat(*found.groups()) if found else None


def mark_of(name: str) -> str:
    return sha256(name.encode()).hexdigest()[:16]


def split_name(box: str, name: str) -> tuple[str, str, str, str]:
    """
    Returns: the recipient, the sender, the start of the key and the ending
    """
    start = next(start for start in ENDINGS if name.startswith(start))
    rest = name.removeprefix(start)
    recipient, found = rest.split("-", 1)[0], KEYED.match(rest)
    one, _, other = box.partition("-")
    if recipient not in (one, other):
        raise Refused("the name does not belong into this box")
    sender = other if recipient == one else one
    return recipient, sender, found[1] if found else NO_KEY, ENDINGS[start]


class PostboxCarrier:
    """One folder for all roles, which most of them reach by two links only.

    Args:
        adds: where files are added; a link that takes new files is enough
        reads: where files are listed and read; a link that reads is enough
        clears: whether this device is the owner of the folder, who removes files
    """

    def __init__(self, adds: WebdavCarrier, reads: WebdavCarrier, clears: bool) -> None:
        self._adds = adds
        self._reads = reads
        self.clears = self.removes = clears
        self._held = []
        self._until = 0.0

    def until(self, end: float) -> "PostboxCarrier":
        """
        Args:
            end: by time.monotonic, when also a call that is under way ends; the last
                list will do until then
        """
        adds, reads = self._adds.until(end), self._reads.until(end)
        limited = PostboxCarrier(adds, reads, self.clears)
        if self._until:
            limited._held, limited._until = self._held, end
        return limited

    def list_all(self, end: float) -> None:
        """
        Args:
            end: by time.monotonic, how long the server may be silent
        """
        reads = self._reads.until(end).patient()
        patient = PostboxCarrier(self._adds, reads, self.clears)
        self._held, self._until = patient._all(), patient._until

    def _all(self, seen: bool = False) -> list[Flat]:
        """
        Args:
            seen: whether the last list will do whatever its age, for only a file that
                was in it may go
        """
        if not self._until or (not seen and time.monotonic() >= self._until):
            names = map(flat_of, self._names())
            self._held = sorted(filter(None, names), key=str)
            self._until = time.monotonic() + FRESH
        return self._held

    def _names(self) -> set[str]:
        """
        Returns: the names of all in the folder, whose own path is the shortest one
        """
        most = MOST_OWNER_LISTING if self.clears else MOST_LISTING
        places = {place.rstrip("/") for place in self._reads.places("", most)}
        places.remove(min(places, key=len))
        return {place.rsplit("/", 1)[-1] for place in places} - NO_FILE_NAMES

    def _find(self, box: str, name: str, seen: bool = False) -> list[Flat]:
        """
        Args:
            name: one that list gave, which means one file, or one that put took, which
                means all files of this name, for anybody can add more of them
            seen: as in _all
        """
        recipient, sender, key, ending = split_name(box, name)
        listed = LISTED.fullmatch(name[-LISTED_LENGTH:])
        if listed and ending == MESSAGE:
            names = (listed[1], recipient, sender, key, *listed.group(2, 3))
            wanted = Flat(*names, ending)
            return [one for one in self._all(seen) if one == wanted]
        wanted = Flat("", recipient, sender, key, mark_of(name), "", ending)
        files = self._all(seen)
        return [one for one in files if replace(one, time="", chance="") == wanted]

    def put(self, box: str, name: str, data: bytes) -> None:
        recipient, sender, key, ending = split_name(box, name)
        now = f"{int(time.time()):010d}"
        chance = secrets.token_hex(8)
        flat = Flat(now, recipient, sender, key, mark_of(name), chance, ending)
        answer = self._adds.ask(Call("PUT", str(flat), data, {}), MOST_BYTES)
        demand((200, 201, 204), answer)
        self._until = 0.0

    def list(self, box: str, start: str, before: str) -> list[str]:
        wanted = split_name(box, start)
        names = (
            f"{start}{one.time}-{one.mark}-{one.chance}"
            for one in self._all()
            if (one.recipient, one.sender, one.key, one.ending) == wanted
        )
        return last_names(names, start, before)

    def fetch(self, box: str, name: str) -> bytes:
        for one in self._find(box, name):
            return self._reads.take(str(one), MOST_BYTES)
        raise Refused("there is no such file")

    def search(self, box: str, name: str, opens: Callable[[bytes], Any]) -> Any:
        why = Refused("there is no such file")
        most = most_in(name)
        seconds = PARCEL_SECONDS if name.startswith(START) else SECONDS
        end = time.monotonic() + seconds
        files = self._find(box, name)
        newest = files[-MOST_NAMES:]
        for one in secrets.SystemRandom().sample(files, len(files)):
            if time.monotonic() > end:
                raise TooMany("too many files of this name to try them all")
            try:
                return opens(self._reads.take(str(one), most))
            except Refused as reason:
                why = why if isinstance(why, NotGiven) else reason
                stays = isinstance(reason, Unsigned) and one in newest
                if self.clears and isinstance(reason, Spoiled) and not stays:
                    with suppress(CarrierDown):
                        self._drop(str(one))
        raise why

    def remove(self, box: str, name: str) -> None:
        if self.clears:
            for one in self._find(box, name, seen=True):
                demand(GONE, self._drop(str(one)))

    def _drop(self, name: str) -> tuple[int, bytes]:
        answer = self._reads.delete(quote(name))
        if answer[0] in GONE:
            self._held = [one for one in self._held if str(one) != name]
        return answer

    def found(self) -> None:
        """
        Raises: Refused when the folder holds anything but a postbox; else it is one now
        """
        names = self._names()
        if MARKER in names:
            return
        if not all(map(flat_of, names)):
            raise Refused(
                "the folder holds other files; a postbox needs one of its own"
            )
        mark = Call("PUT", MARKER, b"", {})
        demand((200, 201, 204), self._adds.ask(mark, MOST_BYTES))

    def clean(self, now: int, tell: Callable) -> bool:
        """
        Args:
            tell: gets the name of each file that has to go and what became of it
        Returns:
            whether all of them went
        """
        names, stay, silent = self._names(), 0, 0
        if MARKER not in names:
            raise Refused("this folder is no postbox; invite makes it one")
        server = self._reads.clock
        if server is None:
            LOG.warning("the server names no time; what lies in the future stays")
        elif abs(now - server) > CLOCK_SKEW:
            apart = abs(now - server)
            LOG.warning("the clocks here and on the server are %s seconds apart", apart)
        clocks = [now, inf if server is None else server]
        end = time.monotonic() + PARCEL_SECONDS
        for name in secrets.SystemRandom().sample([*names - {MARKER}], len(names) - 1):
            reason = why_away(flat_of(name), min(clocks), max(clocks))
            if reason:
                if time.monotonic() > end:
                    raise CarrierDown("it is too slow; clean again for the rest")
                silent += 1
                try:
                    answer = self._drop(name)
                    silent = 0
                    demand(GONE, answer)
                except CarrierDown as error:
                    if silent == MOST_SILENT:
                        raise
                    reason = f"stays: {error}"
                    stay += 1
                tell(name, reason)
        return stay == 0


def why_away(flat: Flat | None, early: float, late: float) -> str:
    """
    Args:
        early: the time of the clock here or of the one of the server, whichever is
            behind, and late the other one, for either of them can be wrong
    Returns:
        why the owner removes a file, or nothing
    """
    if flat is None:
        return "its name is not one of a message"
    if int(flat.time) > late + CLOCK_SKEW:
        return "its time lies in the future"
    return "it is over 14 days old" if int(flat.time) + KEPT <= early else ""
