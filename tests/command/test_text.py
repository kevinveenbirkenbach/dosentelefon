import os
import time
from pathlib import Path

import pytest

from dosentelefon import inbox
from dosentelefon.command import settings
from dosentelefon.command.opened import locked
from dosentelefon.command.post import look
from dosentelefon.command.settings import WatchedCarrier, load_settings
from dosentelefon.errors import CarrierDown, NotGiven, Refused
from tests.command._home import finish, start
from tests.memory_carrier import MemoryCarrier

NASTY = "red \x1b[31m\x07\r\x9b2J\u202e\u2028\x7f\nben writes, message 9:\n\ttab ü"


def test_a_text_cannot_steer_the_terminal_and_json_keeps_it(home):
    home.write("anna", NASTY)
    home.run("anna", "deliver")
    shown = home.run("ben", "read").out
    assert all(char == "\n" or char.isprintable() for char in shown)
    assert "\n  | ben writes, message 9:\n" in shown
    assert "ü" in shown
    raw = home.run("ben", "read", "--json").out
    assert raw.isascii()
    assert len(raw.splitlines()) == 1
    assert [one["text"] for one in home.read("ben")] == [NASTY]


@pytest.mark.parametrize(
    ("text", "code"), [("a" * 65537, 3), (b"\xff", 2), ("a" * 65536, 3)]
)
def test_a_text_that_cannot_travel_is_not_kept(home, text, code):
    words = ("send", "ben", "--kind", "message", "--lives", "1d")
    assert home.run("anna", *words, text=text).code == code
    assert "waiting: 0" in home.run("anna", "status").out


@pytest.mark.parametrize("lives", ["8d", "0s", "week", "-1d"])
def test_a_life_that_is_too_long_or_no_time_is_not_taken(home, lives):
    words = ("send", "ben", "--kind", "message", f"--lives={lives}")
    assert home.run("anna", *words, text="Hello").code == (3 if lives == "8d" else 2)


def test_a_message_nobody_read_is_not_confirmed(home):
    id = home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    assert home.run("ben", "confirm", "anna", id).code == 3
    assert [one["id"] for one in home.read("ben")] == [id]


def test_a_message_of_an_old_key_is_not_confirmed_for_the_new_one(home):
    id = home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    home.read("ben")
    new = home.sign(anna={"key": f'"{home.public["owner"]}"'})
    home.run("ben", "list", "replace", new)
    assert home.run("ben", "confirm", "anna", id).code == 3


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="only Linux has /dev/full")
def test_messages_that_could_not_be_printed_are_no_success(home):
    home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    with open("/dev/full", "wb") as full:
        process = start(*home.words("ben", "read", "--json"), stdout=full)
        assert finish(process).code == 3
    assert len(home.read("ben")) == 1


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="only Linux has /dev/full")
def test_output_that_fails_changes_no_other_code(home):
    words = home.words("anna", "send", "ben", "--kind", "message", "--lives", "1d")
    with open("/dev/full", "wb") as full:
        assert finish(start(*words, stdout=full), "Hello").code == 0
        assert "waiting: 1" in home.run("anna", "status").out
        assert finish(start(*home.words("ben", "read"), stderr=full)).code == 4


@pytest.mark.parametrize("closed", [1, 2])
def test_a_closed_output_is_no_fault(home, closed):
    home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    process = start(*home.words("ben", "read"), preexec_fn=lambda: os.close(closed))
    done = finish(process)
    assert (done.code, done.err) == (0, "")


def test_a_call_waits_for_the_one_before_it(home):
    with locked(home.folder / "anna", "lock", 0):
        process = start(*home.words("anna", "status"))
        time.sleep(1)
        assert process.poll() is None
        with (
            pytest.raises(Refused, match="try again"),
            locked(home.folder / "anna", "lock", 0.1),
        ):
            pass
    assert finish(process).code == 0


def test_a_carrier_that_is_too_slow_does_not_look_empty(home, monkeypatch):
    home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    monkeypatch.setattr(inbox, "SECONDS", -1)
    found = look(load_settings(home.folder / "ben.toml"))
    assert (found.messages, found.complete) == ([], False)


@pytest.mark.parametrize(
    "words", [(), ("send",), ("status", "--settings", "/nowhere/settings.toml")]
)
def test_a_wrong_call_has_its_own_code(words):
    assert finish(start(*words)).code == 2


@pytest.mark.parametrize("filler", [" ", "\u6f22"])
def test_a_long_line_cannot_look_like_another_message(home, filler):
    home.write("anna", f"{filler * 300}ben writes, message 9:")
    home.run("anna", "deliver")
    _, *lines, _ = home.run("ben", "read").out.splitlines()
    assert all(line.startswith("  | ") for line in lines)
    wide = 1 if filler == " " else 2
    assert max(len(line) for line in lines) * wide <= 80 + 4 * wide


def test_an_error_cannot_steer_the_terminal(home):
    done = home.run("ben", "confirm", "\x1b[31m\n", "0")
    assert (done.code, "\x1b" in done.err, len(done.err.splitlines())) == (3, False, 1)


def test_a_server_that_gives_no_file_does_not_look_empty(cloud_home):
    cloud_home.write("anna", "Hello Ben")
    cloud_home.run("anna", "deliver")
    cloud_home.server.broken.add("GET")
    assert cloud_home.run("ben", "read").code == 5
    cloud_home.start()
    assert cloud_home.run("ben", "read").code == 0


@pytest.mark.parametrize("fault", [CarrierDown, NotGiven])
def test_a_carrier_that_stalls_is_asked_only_once(monkeypatch, fault):
    asked = []

    def fetch(*words):
        asked.append(words)
        raise fault("no answer")

    carrier = MemoryCarrier()
    carrier.fetch = fetch
    watched = WatchedCarrier(carrier)
    for patience, calls in ((10, 1), (10, 2), (0, 3), (0, 3)):
        monkeypatch.setattr(settings, "PATIENCE", patience)
        with pytest.raises((CarrierDown, NotGiven)):
            watched.fetch("anna-ben", "ben-1")
        assert len(asked) == calls
