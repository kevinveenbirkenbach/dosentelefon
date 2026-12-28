import secrets
from base64 import b64encode
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

USER, PASSWORD = "device", secrets.token_hex()
LOGIN = "Basic " + b64encode(f"{USER}:{PASSWORD}".encode()).decode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def path_of(self, address):
        return self.server.root / unquote(urlsplit(address).path).removeprefix("/dav/")

    def answer(self, status, data=b""):
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(data)))
        with suppress(ConnectionError):
            self.end_headers()
            self.wfile.write(data)

    def handle_method(self):
        length = self.headers["Content-Length"]
        body = self.rfile.read(int(length)) if length else b""
        path = self.path_of(self.path)
        if self.headers.get("Authorization") != LOGIN:
            self.answer(401)
        elif self.command in self.server.broken:
            self.answer(500)
        elif self.command == "PUT" and path.parent.is_dir():
            path.write_bytes(body)
            self.answer(201)
        elif not path.exists():
            self.answer(404)
        else:
            getattr(self, f"on_{self.command.lower()}")(path)

    do_PUT = do_GET = do_DELETE = do_MOVE = do_PROPFIND = handle_method

    def on_get(self, path):
        self.answer(200, path.read_bytes())

    def on_delete(self, path):
        if path.name in self.server.locked:
            self.answer(423)
            return
        path.unlink()
        self.answer(204)

    def on_move(self, path):
        path.replace(self.path_of(self.headers["Destination"]))
        self.answer(201)

    def on_propfind(self, path):
        found = ElementTree.Element("{DAV:}multistatus")
        for one in [path, *path.iterdir()]:
            name = (
                ""
                if one == self.server.root
                else str(one.relative_to(self.server.root))
            )
            place = f"/dav/{name}" + "/" * (one.is_dir() and name != "")
            response = ElementTree.SubElement(found, "{DAV:}response")
            ElementTree.SubElement(response, "{DAV:}href").text = quote(place)
        self.answer(207, ElementTree.tostring(found))


def make_server(root):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.root, server.broken, server.locked = root, set(), set()
    return server
