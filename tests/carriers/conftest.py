import errno
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.carriers.webdav import WebdavCarrier
from tests.carriers.webdav_server import PASSWORD, USER, make_server


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "served"
    root.mkdir()
    server = make_server(root)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def folder_place(tmp_path, monkeypatch):
    def fail(*_):
        raise OSError(errno.EIO, "the disk is gone")

    root = tmp_path / "plain"
    root.mkdir()
    return SimpleNamespace(
        root=root,
        carrier=FolderCarrier(root),
        stop_renames=lambda: monkeypatch.setattr(Path, "replace", fail),
        allow_renames=monkeypatch.undo,
    )


@pytest.fixture
def webdav_place(server):
    address = f"http://127.0.0.1:{server.server_port}/dav"
    return SimpleNamespace(
        root=server.root,
        carrier=WebdavCarrier(address, USER, PASSWORD),
        stop_renames=lambda: server.broken.add("MOVE"),
        allow_renames=server.broken.clear,
    )


@pytest.fixture(params=["folder_place", "webdav_place"])
def place(request):
    place = request.getfixturevalue(request.param)
    (place.root / "robots-walle").mkdir()
    return place
