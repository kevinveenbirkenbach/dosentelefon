import re
from base64 import b64encode
from http.client import (
    HTTPConnection,
    HTTPException,
    HTTPResponse,
    HTTPSConnection,
    LineTooLong,
)
from socket import SHUT_RDWR
from threading import Timer
from time import monotonic
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from dosentelefon.carrier import last_names
from dosentelefon.envelope import MOST_BYTES
from dosentelefon.errors import CarrierDown, NotGiven, Refused

SECONDS = 30
MOST_LISTING = 8 * 1024 * 1024
MOST_HEAD = 32 * 1024
NO_FILE = (404, 405, 501)
LOOPBACK = ("127.0.0.1", "::1", "localhost")
WANTED = re.compile(rb"(?:content-length|transfer-encoding):", re.IGNORECASE)
HREF = re.compile(rb"<(?:[\w.-]+:)?href(?:\s[^<>]*)?>([^<]*)<")


def demand(good: tuple[int, ...], answer: tuple[int, bytes]) -> bytes:
    status, data = answer
    if status not in good:
        raise CarrierDown(f"the server answered {status}")
    return data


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
                if is_status or not text or WANTED.match(text):
                    is_status = not text
                    return line

        self.fp = SimpleNamespace(readline=readline, close=file.close)
        try:
            super().begin()
        finally:
            if self.fp is not None:
                self.fp = file


class WebdavCarrier:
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
        self._login = "Basic " + b64encode(f"{user}:{password}".encode()).decode()

    def _ask(
        self, method: str, place: str, body: bytes, headers: dict[str, str]
    ) -> tuple[int, bytes]:
        most = MOST_LISTING if method == "PROPFIND" else MOST_BYTES
        kind = HTTPSConnection if self._parts.scheme == "https" else HTTPConnection
        path = f"{self._parts.path.rstrip('/')}/{place}"
        buffer = bytearray(most + 1)
        connection = kind(self._parts.netloc, timeout=SECONDS)
        connection.response_class = ShortHead
        try:
            connection.connect()
            limit = Timer(SECONDS, connection.sock.shutdown, [SHUT_RDWR])
            end = monotonic() + SECONDS
            limit.start()
            try:
                connection.request(
                    method, path, body, {"Authorization": self._login, **headers}
                )
                answer = connection.getresponse()
                size = answer.readinto(buffer)
            finally:
                limit.cancel()
        except (HTTPException, OSError, ValueError) as error:
            raise CarrierDown(f"no answer: {type(error).__name__}") from None
        finally:
            connection.close()
        if monotonic() >= end:
            raise CarrierDown("it is too slow")
        if size <= most and answer.length:
            raise CarrierDown("the answer was cut off")
        return answer.status, bytes(buffer[:size])

    def put(self, box: str, name: str, data: bytes) -> None:
        target = f"{self._parts.geturl().rstrip('/')}/{box}/{name}"
        unfinished = f"{box}/{name}.tmp"
        demand((200, 201, 204), self._ask("PUT", unfinished, data, {}))
        headers = {"Destination": target, "Overwrite": "T"}
        demand((201, 204), self._ask("MOVE", unfinished, b"", headers))

    def list(self, box: str, start: str, before: str) -> list[str]:
        question = ElementTree.Element("{DAV:}propfind")
        ElementTree.SubElement(
            ElementTree.SubElement(question, "{DAV:}prop"), "{DAV:}resourcetype"
        )
        headers = {"Depth": "1", "Content-Type": "application/xml"}
        body = ElementTree.tostring(question)
        data = demand((207,), self._ask("PROPFIND", f"{box}/", body, headers))
        if len(data) > MOST_LISTING:
            raise CarrierDown("the listing is over 8 MiB")
        hrefs = HREF.findall(data)
        if not hrefs:
            raise CarrierDown("the listing does not read")
        names = (unquote(href).strip().rsplit("/", 1)[-1] for href in hrefs)
        return last_names(names, start, before)

    def fetch(self, box: str, name: str) -> bytes:
        status, data = self._ask("GET", f"{box}/{name}", b"", {})
        if status != 200:
            kind = Refused if status in NO_FILE else NotGiven
            raise kind(f"the server answered {status}")
        if len(data) > MOST_BYTES:
            raise Refused("the file is over 64 KiB")
        return data

    def remove(self, box: str, name: str) -> None:
        demand((200, 204, 404), self._ask("DELETE", f"{box}/{name}", b"", {}))
