import json
import os
import stat

import pytest

from dosentelefon.command.private import read_private, write_key
from dosentelefon.errors import Refused
from dosentelefon.files import write_whole
from tests.carriers.webdav_server import PASSWORD
from tests.command._home import call


@pytest.mark.parametrize("rights", [0o640, 0o604, 0o660])
@pytest.mark.parametrize("file", ["ben.key", "ben.toml", "password"])
def test_a_file_others_can_read_is_refused(cloud_home, file, rights):
    path = cloud_home.folder / file
    path.chmod(rights)
    done = cloud_home.run("ben", "read")
    assert (done.code, str(path) in done.err) == (3, True)
    path.chmod(0o600)
    assert cloud_home.run("ben", "read").code == 4


def test_every_new_file_is_for_its_user_only(home):
    id = home.write("ben", "Hello Anna")
    home.write("anna", "Hello Ben")
    home.run("ben", "deliver")
    home.read("anna")
    home.run("anna", "confirm", "ben", id)
    call("keys", "new", home.folder / "new.key")
    made = [home.folder / "new.key", home.folder / "roles-1.list"]
    made += [path for path in (home.folder / "anna").rglob("*") if path.is_file()]
    assert {path.name: stat.S_IMODE(path.stat().st_mode) for path in made} == {
        path.name: 0o600 for path in made
    }
    assert stat.S_IMODE((home.folder / "anna").stat().st_mode) == 0o700


def test_a_key_file_is_never_written_over(tmp_path):
    path = tmp_path / "anna.key"
    call("keys", "new", path)
    before = path.read_bytes()
    done = call("keys", "new", path)
    assert (done.code, "another name" in done.err) == (3, True)
    assert path.read_bytes() == before


def test_a_file_that_is_no_key_is_not_taken_as_one(home):
    path = home.folder / "ben.key"
    path.write_text(home.public["ben"])
    assert home.run("ben", "status").code == 2


def test_a_password_in_the_settings_is_refused_and_not_shown(cloud_home):
    path = cloud_home.folder / "ben.toml"
    before = path.read_text()
    path.write_text(f'{before}\npassword = "{PASSWORD}"')
    done = cloud_home.run("ben", "read")
    assert done.code == 2
    assert PASSWORD not in done.out + done.err
    address = f"https://ben:{PASSWORD}@cloud.example/dav"
    path.write_text(before.replace("http://", f"{address}?"))
    done = cloud_home.run("ben", "read")
    assert done.code == 2
    assert PASSWORD not in done.out + done.err


def test_no_output_holds_a_private_key_or_a_password(cloud_home):
    cloud_home.write("anna", "Hello Ben")
    done = [cloud_home.run("anna", "status"), cloud_home.run("anna", "deliver")]
    cloud_home.stop()
    done += [cloud_home.run("ben", "read"), cloud_home.run("ben", "status")]
    (cloud_home.folder / "ben" / "seen").write_text("broken")
    done += [cloud_home.run("ben", "read")]
    assert done[-1].code == 1
    assert "Traceback" in done[-1].err
    said = json.dumps([one.out + one.err for one in done])
    keys = [path.read_text() for path in cloud_home.folder.glob("*.key")]
    assert len(keys) == 3
    for secret in (PASSWORD, *(key.split()[-1] for key in keys)):
        assert secret not in said


def test_a_file_of_another_user_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "anna.key"
    write_key(path)
    facts = list(path.stat())
    facts[stat.ST_UID] = os.geteuid() + 1
    monkeypatch.setattr(os, "fstat", lambda _: os.stat_result(facts))
    with pytest.raises(Refused, match="chmod 600"):
        read_private(path)


def test_a_new_file_is_private_before_anything_is_in_it(tmp_path, monkeypatch):
    rights, real = [], os.open

    def watched(*arguments):
        number = real(*arguments)
        rights.append(stat.S_IMODE(os.fstat(number).st_mode))
        return number

    monkeypatch.setattr(os, "open", watched)
    before = os.umask(0)
    write_key(tmp_path / "anna.key")
    write_whole(tmp_path / "waiting", b"in the clear")
    os.umask(before)
    assert rights[:2] == [0o600, 0o600]


@pytest.mark.parametrize(
    "address",
    [
        "https://ben:SECRET/dav",
        "https://cloud.example:/a b",
        "https:///dav",
        "ftp://cloud.example/dav",
    ],
)
def test_an_address_that_cannot_work_is_wrong_use(cloud_home, address):
    path = cloud_home.folder / "ben.toml"
    own = f"http://127.0.0.1:{cloud_home.server.server_port}/dav"
    path.write_text(path.read_text().replace(own, address.replace("SECRET", PASSWORD)))
    done = cloud_home.run("ben", "read")
    assert (done.code, PASSWORD in done.err) == (2, False)
