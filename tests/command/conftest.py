from types import SimpleNamespace

import pytest

from tests.carriers.webdav_server import PASSWORD, USER
from tests.command._home import Home, Host, call, quoted


@pytest.fixture
def folder_place(tmp_path):
    root, away = tmp_path / "desk", tmp_path / "away"
    root.mkdir()
    return SimpleNamespace(
        root=root,
        table=quoted(kind="folder", path="desk"),
        stop=lambda: root.rename(away),
        start=lambda: away.rename(root),
    )


@pytest.fixture
def webdav_place(tmp_path, server):
    password_file = tmp_path / "password"
    password_file.touch(mode=0o600)
    password_file.write_text(f"{PASSWORD}\n")
    return SimpleNamespace(
        root=server.root,
        table=quoted(
            kind="webdav",
            address=f"http://127.0.0.1:{server.server_port}/dav",
            user=USER,
            password_file="password",
        ),
        stop=lambda: server.broken.update(("PUT", "GET", "PROPFIND", "DELETE")),
        start=server.broken.clear,
        server=server,
    )


@pytest.fixture(scope="session")
def key_files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("keys")
    names = ("owner", "anna", "ben")
    made = {name: call("keys", "new", folder / f"{name}.key") for name in names}
    public = {name: done.out.strip() for name, done in made.items()}
    return SimpleNamespace(folder=folder, public=public)


def home_on(place, folder, keys):
    box = place.root / "anna-ben"
    box.mkdir()
    home = Home(folder, place.table, keys)
    home.box, home.stop, home.start = box, place.stop, place.start
    return home


@pytest.fixture
def home(tmp_path, folder_place, key_files):
    return home_on(folder_place, tmp_path, key_files)


@pytest.fixture
def cloud_home(tmp_path, webdav_place, key_files):
    home = home_on(webdav_place, tmp_path, key_files)
    home.server = webdav_place.server
    return home


@pytest.fixture(params=["home", "cloud_home"])
def any_home(request):
    return request.getfixturevalue(request.param)


@pytest.fixture
def diary(tmp_path, monkeypatch):
    path = tmp_path / "diary"
    path.touch()
    monkeypatch.setenv("DIARY", str(path))
    return path


@pytest.fixture
def host(tmp_path, link_server):
    return Host(tmp_path, link_server)
