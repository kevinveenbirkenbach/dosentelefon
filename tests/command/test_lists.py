import json
import time

import pytest

from dosentelefon.command import opened
from dosentelefon.command.lists import public_key
from dosentelefon.command.settings import load_settings
from tests.command._home import call


def test_an_older_list_is_refused_and_a_newer_one_is_taken(home):
    old = home.sign()
    new = home.sign()
    assert home.run("anna", "list", "replace", new).code == 0
    assert home.run("anna", "list", "replace", old).code == 3
    assert "list 3 is in use" in home.run("anna", "status").out


def test_a_role_that_has_ended_neither_writes_nor_reads(home):
    home.run("ben", "list", "replace", home.sign(ben={"ends": "2020-01-01"}))
    words = ("send", "anna", "--kind", "message", "--lives", "1d")
    assert home.run("ben", *words, text="Hello").code == 3
    assert home.run("ben", "read").code == 3
    done = home.run("ben", "status")
    assert done.code == 3
    assert "has ended at 2020-01-01T00:00:00Z" in done.out


def test_a_waiting_message_to_a_role_that_has_ended_is_told_as_refused(home):
    home.write("anna", "Hello Ben")
    home.run("anna", "list", "replace", home.sign(ben={"ends": "2020-01-01"}))
    assert home.run("anna", "deliver").code == 3


def show_and_sign_again(home, signed):
    shown = call("list", "show", signed, "--owner", home.public["owner"])
    path = home.folder / "again.toml"
    path.write_text(shown.out)
    out = home.folder / "again.list"
    key = home.folder / "owner.key"
    done = call("list", "sign", path, "--key", key, "--out", out)
    assert done.code == 0, done.err
    assert out.read_bytes() == signed.read_bytes()
    return shown.out


def test_a_shown_list_can_be_signed_again(home):
    signed = home.sign(anna={"ends": "2091-02-03T04:05:06+01:00"})
    assert "2091-02-03T03:05:06Z" in show_and_sign_again(home, signed)


def test_a_shown_list_keeps_every_character_of_a_name(home):
    names = r'["\U0001f4ec", "K\u00fcche", "a\"b\\c\n", "\u007f\u009b"]'
    shown = show_and_sign_again(home, home.sign(anna={"carriers": names}))
    assert shown.isascii()
    assert "\x7f" not in shown


def test_a_shown_list_without_roles_can_be_signed_again(home):
    path, signed = home.folder / "empty.toml", home.folder / "empty.list"
    path.write_text("number = 1\nroles = {}\n")
    call("list", "sign", path, "--key", home.folder / "owner.key", "--out", signed)
    show_and_sign_again(home, signed)


def test_a_list_of_another_owner_is_refused(home):
    signed = home.sign()
    assert call("list", "show", signed, "--owner", home.public["anna"]).code == 3
    data = bytearray(signed.read_bytes())
    data[-1] ^= 1
    signed.write_bytes(data)
    assert call("list", "show", signed, "--owner", home.public["owner"]).code == 3
    assert home.run("anna", "list", "replace", signed).code == 3


@pytest.mark.parametrize(
    "change",
    [
        {"may_write_to": '["bean"]'},
        {"ends": "2090-01-01T00:00:00"},
        {"ends": '"soon"'},
        {"key": '"dosentelefon private key"'},
        {"key": json.dumps("0" * 63)},
        {"carriers": "[1]"},
        {"note": '"a colleague"'},
    ],
)
def test_a_role_with_a_wrong_entry_is_not_signed(home, change):
    path = home.write_roles(anna=change)
    out = home.folder / "wrong.list"
    done = call("list", "sign", path, "--key", home.folder / "owner.key", "--out", out)
    assert (done.code, out.exists()) == (2, False)
    assert "roles.anna" in done.err


@pytest.mark.parametrize("name", ["table", "place"])
def test_a_role_may_have_any_valid_name(home, name):
    path = home.write_roles()
    text = path.read_text().replace("roles.ben", f"roles.{name}")
    path.write_text(text.replace('["ben"]', f'["{name}"]'))
    out = home.folder / "named.list"
    done = call("list", "sign", path, "--key", home.folder / "owner.key", "--out", out)
    assert done.code == 0, done.err


def test_a_device_is_not_set_up_with_the_key_of_another_role(home):
    settings = home.folder / "anna.toml"
    text = settings.read_text().replace('"anna.key"', '"ben.key"')
    settings.write_text(text.replace('folder = "anna"', 'folder = "new"'))
    signed = home.folder / "roles-1.list"
    done = home.run("anna", "setup", signed, "--owner", home.public["owner"])
    assert (done.code, (home.folder / "new").exists()) == (3, False)


def test_a_carrier_the_list_does_not_name_is_told(home):
    settings = home.folder / "ben.toml"
    settings.write_text(settings.read_text().replace("carriers.desk", "carriers.dsek"))
    done = home.run("ben", "read")
    assert (done.code, "desk" in done.err) == (2, True)


def test_a_home_folder_that_is_not_there_is_wrong_use(home):
    settings = home.folder / "ben.toml"
    text = settings.read_text()
    settings.write_text(text.replace('folder = "ben"', 'folder = "~no-such-user/ben"'))
    done = home.run("ben", "read")
    assert (done.code, "~no-such-user" in done.err) == (2, True)


def test_a_setup_that_stops_halfway_can_be_run_again(home, monkeypatch):
    def fail(*_):
        raise OSError("the disk is full")

    path = home.folder / "anna.toml"
    path.write_text(path.read_text().replace('folder = "anna"', 'folder = "new"'))
    before = sorted(home.folder.iterdir())
    words = (
        load_settings(path),
        (home.folder / "roles-1.list").read_bytes(),
        public_key(home.public["owner"], "--owner"),
        int(time.time()),
    )
    with monkeypatch.context() as patch, pytest.raises(OSError, match="full"):
        patch.setattr(opened, "write_new", fail)
        opened.set_up_device(*words)
    assert sorted(home.folder.iterdir()) == before
    opened.set_up_device(*words)
    assert home.run("anna", "status").code == 0
