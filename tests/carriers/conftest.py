import errno
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.carriers.postbox import PostboxCarrier
from dosentelefon.carriers.webdav import WebdavCarrier
from tests.carriers.webdav_server import PASSWORD, USER
from tests.samples import DAY

NOBODY = ("anonymous", "")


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


@pytest.fixture
def now():
    return int(time.time())


@pytest.fixture
def ends(link_server):
    """The postbox as its owner, who clears it, and as a guest with both links."""
    base = f"http://127.0.0.1:{link_server.server_port}"
    own = WebdavCarrier(f"{base}/dav", USER, PASSWORD)
    adds, reads = (
        WebdavCarrier(f"{base}/{link}", *NOBODY) for link in ("adds", "reads")
    )
    return PostboxCarrier(own, own, True), PostboxCarrier(adds, reads, False)


@pytest.fixture
def pair(ends, devices, role_list):
    late = {
        name: replace(role, expiry=role.expiry + 10_000 * DAY)
        for name, role in role_list.roles.items()
    }
    late_list = replace(role_list, roles=late)
    return tuple(
        replace(devices[name], carriers={"first": end}, role_list=late_list)
        for name, end in (("robots", ends[0]), ("walle", ends[1]))
    )
