import re
from base64 import b64encode
from collections.abc import Callable
from contextlib import suppress
from copy import copy
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from html import unescape
from http.client import (
    HTTPConnection,
    HTTPException,
    HTTPResponse,
    HTTPSConnection,
    LineTooLong,
)
from math import inf
from socket import SHUT_RDWR, socket
from threading import Thread, Timer
from time import monotonic
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from dosentelefon.carrier import last_names
from dosentelefon.envelope import MOST_BYTES, check_size, most_in
from dosentelefon.errors import CarrierDown, NotGiven, Refused

SECONDS = 30
PARCEL_SECONDS = 900
MOST_LISTING = 8 * 1024 * 1024
MOST_OWNER_LISTING = 128 * 1024 * 1024
MOST_HEAD = 32 * 1024
PIECE = 1024 * 1024
NO_FILE = (404, 405, 501)
GONE = (200, 204, 404)
WHOLE = {"GET": (200,), "PROPFIND": (207,)}
OWN = {"X-Requested-With": "XMLHttpRequest"}
LOOPBACK = ("127.0.0.1", "::1", "localhost")
WANTED = re.compile(rb"(?:content-length|transfer-encoding|date):", re.IGNORECASE)
EARLY = re.compile(rb"HTTP/1\.[01] 1(?!01)[0-9]{2}[ \r\n]")
READ_ON = b"HTTP/1.1 100 Continue\r\n"
HREF = re.compile(rb"<(?:[\w.-]+:)?href(?:\s[^<>]*)?>([^<]*)<")


@dataclass(frozen=True)
class Call:
    """
    Args:
        place: below the address of the carrier
    """

    method: str
    place: str
    body: bytes
    headers: dict[str, str]


def read_most(answer: HTTPResponse, most: int) -> bytes:
    """
    Returns: what the answer holds, one byte more than most at most
    """
    data, piece = bytearray(), memoryview(bytearray(PIECE))
    while len(data) <= most:
        size = answer.readinto(piece[: most + 1 - len(data)])
        if not size:
            break
        data += piece[:size]
    return bytes(data)


def check_whole(answer: HTTPResponse, call: Call) -> None:
    """
    Raises: NotGiven for one file or listing, CarrierDown for any other answer
    """
    is_open = answer.length is None and not answer.chunked
    is_wanted = answer.status in WHOLE.get(call.method, ())
    if is_wanted and (answer.length or is_open):
        raise NotGiven("the answer may be cut off")
    if answer.length:
        raise CarrierDown("the answer was cut off")


def time_in(answer: HTTPResponse) -> int | None:
    """
    Returns: the seconds since 1970 that the answer names, None when it names no time
    """
    date = answer.headers.get("Date", "")
    if not date.endswith(" GMT"):
        return None
    try:
        return int(parsedate_to_datetime(date).timestamp())
    except (OverflowError, ValueError):
        return None


def cut(connection: socket) -> None:
    """
    Args:
        connection: one that may have ended already; one with TLS keeps it, so
            nothing another thread sends meanwhile goes out in the clear
    """
    with suppress(OSError):
        socket.shutdown(connection, SHUT_RDWR)


def connect(connection: HTTPConnection, seconds: float) -> None:
    """
    Args:
        seconds: how long the lookup of the name, all addresses and the handshake may
            take together, inf for no such limit; a thread that is late stays behind,
            for nothing can cut a lookup
    """
    if seconds == inf:
        connection.connect()
        return
    troubles = []

    def run() -> None:
        try:
            connection.connect()
        except (HTTPException, OSError, ValueError) as error:
            troubles.append(error)

    worker = Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise CarrierDown("it is too slow")
    if troubles:
        raise troubles[0]


def demand(good: tuple[int, ...], answer: tuple[int, bytes]) -> bytes:
    status, data = answer
    if status not in good:
        raise CarrierDown(f"the server answered {status}")
    return data


def read_over(status: bytes) -> bytes:
    """
    Args:
        status: the first line of an answer
    Returns:
        the same, or the one Python reads over for an answer that is not the last
    """
    return READ_ON if EARLY.match(status) else status


class ShortHead(HTTPResponse):
    def begin(self) -> None:
        file, size, is_status = self.fp, 0, True

        def readline(most: int) -> bytes:
            nonlocal size, is_status
            while True:
                line = file.readline(most)
                size += len(line)
                if size > MOST_HEAD:
                    raise LineTooLong("the head")
                text = line.removesuffix(b"\n").removesuffix(b"\r")
                if b"\r" in text or not (line or is_status):
                    raise HTTPException("the head has a stray end")
                if is_status:
                    is_status = not text
                    return read_over(line)
                if not text or WANTED.match(text):
                    is_status = not text
                    return line

        self.fp = SimpleNamespace(readline=readline, close=file.close)
        try:
            super().begin()
        finally:
            if self.fp is not None:
                self.fp = file


class WebdavCarrier:
    """
    Args:
        clock: the time the server named in its last answer, None when it named none
    """

    clears = False
    removes = True
    clock: int | None = None
    _patient = False

    def __init__(self, address: str, user: str, password: str) -> None:
        """
        Args:
            address: https folder that holds the boxes; http only on this device
        """
        parts = urlsplit(address)
        if parts.scheme != "https" and (
            parts.scheme != "http" or parts.hostname not in LOOPBACK
        ):
            raise ValueError("the address needs https")
        if "@" in parts.netloc:
            raise ValueError("the address must not hold a user or a password")
        try:
            usable = parts.port != 0
        except ValueError:
            usable = False
        if not usable:
            raise ValueError("the port of the address must be a number up to 65535")
        self._parts = parts
        self._end = inf
        self._login = "Basic " + b64encode(f"{user}:{password}".encode()).decode()

    def until(self, end: float) -> "WebdavCarrier":
        """
        Args:
            end: by time.monotonic, when also a call that is under way ends
        """
        limited = copy(self)
        limited._end = end
        return limited

    def patient(self) -> "WebdavCarrier":
        """
        Returns:
            the same carrier, which lets the server be silent for as long as a large
            answer may take
        """
        waiting = copy(self)
        waiting._patient = True
        return waiting

    def _left(self) -> float:
        left = self._end - monotonic()
        if left <= 0:
            raise CarrierDown("its time is over")
        return left

    def ask(self, call: Call, most: int) -> tuple[int, bytes]:
        """
        Args:
            most: how long the answer may be; one byte more is handed back at most
        """
        kind = HTTPSConnection if self._parts.scheme == "https" else HTTPConnection
        connection = kind(self._parts.netloc, timeout=SECONDS)
        connection.response_class = ShortHead
        large = most != MOST_LISTING and max(len(call.body), most) > MOST_BYTES
        try:
            connect(connection, self._left())
            seconds = PARCEL_SECONDS if large else SECONDS
            if self._patient:
                connection.sock.settimeout(seconds)
            limit = Timer(min(seconds, self._left()), cut, [connection.sock])
            end = monotonic() + limit.interval
            limit.start()
            try:
                answer = self._answer(connection, call)
                self.clock = time_in(answer)
                data = read_most(answer, most)
            finally:
                limit.cancel()
        except (HTTPException, OSError, ValueError) as error:
            raise CarrierDown(f"no answer: {type(error).__name__}") from None
        finally:
            connection.close()
        if monotonic() >= end:
            raise CarrierDown("it is too slow")
        if len(data) <= most:
            check_whole(answer, call)
        return answer.status, data

    def _answer(self, connection: HTTPConnection, call: Call) -> HTTPResponse:
        path = f"{self._parts.path.rstrip('/')}/{call.place}"
        headers = {**OWN, "Authorization": self._login, **call.headers}
        connection.request(call.method, path, call.body, headers)
        return connection.getresponse()

    def put(self, box: str, name: str, data: bytes) -> None:
        target = f"{self._parts.geturl().rstrip('/')}/{box}/{name}"
        unfinished = f"{box}/{name}.tmp"
        demand((200, 201, 204), self.ask(Call("PUT", unfinished, data, {}), MOST_BYTES))
        headers = {"Destination": target, "Overwrite": "T"}
        demand((201, 204), self.ask(Call("MOVE", unfinished, b"", headers), MOST_BYTES))

    def places(self, folder: str, most: int) -> list[str]:
        """
        Args:
            folder: below the address, with a slash at its end, or nothing
            most: how long the listing may be
        Returns:
            the path of the folder and of all in it, folders with a slash at the end
        """
        question = ElementTree.Element("{DAV:}propfind")
        ElementTree.SubElement(
            ElementTree.SubElement(question, "{DAV:}prop"), "{DAV:}resourcetype"
        )
        headers = {"Depth": "1", "Content-Type": "application/xml"}
        body = ElementTree.tostring(question)
        try:
            answer = self.ask(Call("PROPFIND", folder, body, headers), most)
        except NotGiven as reason:
            raise CarrierDown(str(reason)) from None
        data = demand((207,), answer)
        if len(data) > most:
            raise CarrierDown(f"the listing is over {most >> 20} MiB")
        hrefs = HREF.findall(data)
        if not hrefs:
            raise CarrierDown("the listing does not read")
        texts = (href.strip().decode(errors="replace") for href in hrefs)
        try:
            return [unquote(unescape(text)) for text in texts]
        except ValueError:
            raise CarrierDown("the listing does not read") from None

    def list(self, box: str, start: str, before: str) -> list[str]:
        places = self.places(f"{box}/", MOST_LISTING)
        names = (place.rsplit("/", 1)[-1] for place in places)
        return last_names(names, start, before)

    def fetch(self, box: str, name: str) -> bytes:
        return self.take(f"{box}/{name}", MOST_BYTES)

    def search(self, box: str, name: str, opens: Callable[[bytes], Any]) -> Any:
        return opens(self.take(f"{box}/{name}", most_in(name)))

    def take(self, place: str, most: int) -> bytes:
        status, data = self.ask(Call("GET", place, b"", {}), most)
        if status != 200:
            kind = Refused if status in NO_FILE else NotGiven
            raise kind(f"the server answered {status}")
        return check_size(data, most)

    def remove(self, box: str, name: str) -> None:
        demand(GONE, self.delete(f"{box}/{name}"))

    def delete(self, place: str) -> tuple[int, bytes]:
        return self.ask(Call("DELETE", place, b"", {}), MOST_BYTES)
