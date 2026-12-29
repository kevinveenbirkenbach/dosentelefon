from base64 import b64encode
from http.server import ThreadingHTTPServer

from tests.carriers.webdav_server import Handler

NOBODY = "Basic " + b64encode(b"anonymous:").decode()
ALLOWED = {"adds": ("PUT", "MKCOL"), "reads": ("GET", "PROPFIND")}


class LinkHandler(Handler):
    """As Nextcloud treats a link that only takes files and one that only reads."""

    def path_of(self, address):
        for link in ALLOWED:
            address = address.replace(f"/{link}", "/dav", 1)
        return super().path_of(address)

    def handle_method(self):
        link = self.path.split("/")[1]
        if link not in ALLOWED:
            super().handle_method()
            return
        length = self.headers["Content-Length"]
        body = self.rfile.read(int(length)) if length else b""
        path = self.path_of(self.path)
        if (
            self.headers.get("Authorization") != NOBODY
            or self.headers.get("X-Requested-With") != "XMLHttpRequest"
        ):
            self.answer(401)
        elif self.command in self.server.broken:
            self.answer(500)
        elif self.command not in ALLOWED[link]:
            self.answer(405)
        elif self.command == "PUT":
            if path.exists():
                path = path.with_name(f"{path.stem} (2){path.suffix}")
            path.write_bytes(body)
            self.answer(201)
        elif not path.exists():
            self.answer(404)
        else:
            getattr(self, f"on_{self.command.lower()}")(path)

    do_PUT = do_GET = do_DELETE = do_MOVE = do_PROPFIND = do_MKCOL = handle_method


def make_link_server(root):
    server = ThreadingHTTPServer(("127.0.0.1", 0), LinkHandler)
    server.root, server.broken, server.locked = root, set(), set()
    return server


def names_in(server):
    return sorted(path.name for path in server.root.iterdir())
