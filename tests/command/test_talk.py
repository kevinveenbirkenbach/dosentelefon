import json
import shlex
import shutil
import subprocess
import time
from argparse import Namespace
from configparser import ConfigParser
from pathlib import Path
from threading import Thread

import pytest

from dosentelefon import inbox
from dosentelefon.command import post
from dosentelefon.command.handle import Handler
from dosentelefon.command.settings import load_settings
from tests.command._home import SCRIPT, finish, start, write_table

PROGRAM = Path(__file__).with_name("programs") / "_busy.py"
UNITS = Path(__file__).parents[2] / "systemd"
EXAMPLE = Path(__file__).parents[2] / "examples" / "on-message"
STEPS = ("ExecStartPre", "ExecStart")


def test_two_roles_talk_until_each_message_is_confirmed(any_home):
    id = any_home.write("anna", "Hello Ben\n")
    assert any_home.run("ben", "read").code == 4
    assert any_home.run("anna", "deliver").code == 0
    first, again = any_home.read("ben"), any_home.read("ben")
    assert first == again
    assert [(one["id"], one["sender"], one["text"]) for one in first] == [
        (id, "anna", "Hello Ben\n")
    ]
    assert any_home.run("ben", "confirm", "anna", id).code == 0
    assert any_home.run("ben", "read").code == 4
    assert list(any_home.box.iterdir()) == []

    any_home.write("ben", "Hello Anna")
    any_home.run("ben", "deliver")
    assert [one["text"] for one in any_home.read("anna")] == ["Hello Anna"]


def test_a_message_waits_while_the_carrier_is_down(any_home):
    any_home.write("anna", "Hello Ben")
    any_home.stop()
    assert any_home.run("anna", "deliver").code == 5
    assert any_home.run("anna", "status").code == 5
    assert any_home.run("ben", "read").code == 5
    any_home.start()
    assert any_home.run("anna", "status").code == 0
    assert any_home.run("anna", "deliver").code == 0
    assert [one["text"] for one in any_home.read("ben")] == ["Hello Ben"]


def test_a_message_that_was_read_is_confirmed_while_the_carrier_is_down(any_home):
    id = any_home.write("anna", "Hello Ben")
    any_home.run("anna", "deliver")
    any_home.read("ben")
    any_home.stop()
    assert any_home.run("ben", "confirm", "anna", id).code == 0
    any_home.start()
    assert any_home.run("ben", "read").code == 4


def test_calls_at_the_same_time_lose_and_double_nothing(any_home):
    texts = [f"text {number}" for number in range(8)]
    words = any_home.words("anna", "send", "ben", "--kind", "message", "--lives", "1d")
    sends = [start(*words) for _ in texts]
    assert {finish(one, text).code for one, text in zip(sends, texts, strict=True)} == {
        0
    }

    delivers = [start(*any_home.words("anna", "deliver")) for _ in range(3)]
    assert {finish(one).code for one in delivers} == {0}
    found = any_home.read("ben")
    assert sorted(one["text"] for one in found) == texts
    assert [one["number"] for one in found] == list(range(1, 9))

    confirms = [
        start(*any_home.words("ben", "confirm", "anna", one["id"])) for one in found
    ]
    assert {finish(one).code for one in confirms} == {0}
    assert any_home.run("ben", "read").code == 4


def test_a_missing_message_is_shown_as_a_gap(home):
    for text in ("one", "two", "three"):
        home.write("anna", text)
    home.run("anna", "deliver")
    for file in sorted(home.box.iterdir())[:2]:
        file.unlink()
    *_, gap = home.read("ben")
    assert gap == {"type": "gap", "sender": "anna", "first": 1, "last": 2}
    assert "1 to 2 of anna" in home.run("ben", "read").out


def test_messages_behind_the_newest_text_are_shown_as_not_read_yet(
    home, monkeypatch, capsys
):
    for text in ("one", "two", "three"):
        home.write("anna", text)
    home.run("anna", "deliver")
    monkeypatch.setattr(inbox, "MOST_TEXT", 1)
    asked = Namespace(settings=home.folder / "ben.toml", json=True)
    assert post.read(asked) == 0
    [newest, unread] = map(json.loads, capsys.readouterr().out.splitlines())
    assert newest["text"] == "three"
    assert unread == {"type": "unread", "sender": "anna", "first": 1, "last": 2}
    asked.json = False
    post.read(asked)
    told = capsys.readouterr().out
    assert "the messages 1 to 2 of anna are not read yet" in told
    assert "missing" not in told


def test_messages_behind_those_that_fail_are_told_as_not_read_yet(
    home, monkeypatch, capsys
):
    for text in ("one", "two", "three"):
        home.write("anna", text)
    home.run("anna", "deliver")
    monkeypatch.setattr(inbox, "MOST_TEXT", 1)
    settings = load_settings(home.folder / "ben.toml")
    assert Handler(settings, shutil.which("false"), 60).run() == 3
    told = capsys.readouterr().err
    assert told.count("2 messages of anna are not read yet") == 1
    assert "missing" not in told


class Timers:
    """
    Args:
        user_home: what systemd writes for %h
    """

    def __init__(self, user_home):
        self._home = user_home
        self._running = {}

    def _run(self, service):
        unit = ConfigParser(interpolation=None)
        unit.optionxform = str
        unit.read(UNITS / f"{service}.service")
        for step in STEPS:
            line = unit["Service"].get(step, "").removeprefix("-")
            words = shlex.split(line.replace("%h", str(self._home)))
            if words:
                subprocess.run(words, capture_output=True, check=False, timeout=60)

    def ring(self):
        """
        Returns: the services at work; one that still runs is not started again
        """
        for timer in UNITS.glob("*.timer"):
            if timer.stem not in self._running:
                thread = Thread(target=self._run, args=[timer.stem], daemon=True)
                self._running[timer.stem] = thread
                thread.start()
        self._running = {
            name: thread for name, thread in self._running.items() if thread.is_alive()
        }
        return self._running.values()


def ring_until(timers, done):
    end = time.monotonic() + 20
    while not done() and time.monotonic() < end:
        timers.ring()
        time.sleep(0.1)
    assert done()


@pytest.fixture
def timers(home, tmp_path):
    user_home = tmp_path / "user"
    places = (user_home / "venv" / "bin", user_home / ".config" / "dosentelefon")
    for place in places:
        place.mkdir(parents=True)
    (places[0] / "dosentelefon").symlink_to(SCRIPT)
    (user_home / "on-message").symlink_to(PROGRAM)
    folder = home.folder
    own = {"role": "ben", "folder": folder / "ben", "key_file": folder / "ben.key"}
    carrier = {"kind": "folder", "path": folder / "desk"}
    tables = {
        name: {key: json.dumps(str(value)) for key, value in table.items()}
        for name, table in (("", own), ("carriers.desk", carrier))
    }
    write_table(places[1] / "settings.toml", tables)
    return Timers(user_home)


def test_the_first_program_ends_each_parcel_and_writes_it_down_once(
    home, timers, tmp_path, monkeypatch
):
    user_home, work = tmp_path / "user", tmp_path / "work.zip"
    monkeypatch.setenv("HOME", str(user_home))
    (user_home / "on-message").unlink()
    (user_home / "on-message").symlink_to(EXAMPLE)
    work.write_bytes(b"the work")
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", work)
    id = home.run("anna", "send", "ben", *words, text="done").out.strip()
    home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    ring_until(timers, lambda: home.run("ben", "read").code == 4)
    diary = user_home / "messages.jsonl"
    told = [json.loads(line) for line in diary.read_text().splitlines()]
    assert [one["id"] for one in told][:1] == [id]
    assert [one["text"] for one in told][1:] == ["Hello Ben"]
    [saved] = (user_home / "parcels").iterdir()
    assert (saved.name, saved.read_bytes()) == (f"anna-{id}", b"the work")
    assert not (diary.stat().st_mode | saved.parent.stat().st_mode) & 0o077


@pytest.mark.usefixtures("timers")
def test_the_first_program_writes_nothing_down_while_the_parcel_is_not_there(
    home, tmp_path, monkeypatch
):
    user_home, work = tmp_path / "user", tmp_path / "work.zip"
    monkeypatch.setenv("HOME", str(user_home))
    work.write_bytes(b"the work")
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", work)
    home.run("anna", "send", "ben", *words, text="done")
    home.run("anna", "deliver")
    [parcel] = home.box.glob("parcel--*")
    away = parcel.rename(tmp_path / "away")
    call = home.words("ben", "handle", "--seconds", 60, EXAMPLE)
    assert finish(start(*call)).code == 3
    assert not (user_home / "messages.jsonl").exists()
    away.rename(parcel)
    assert finish(start(*call)).code == 0
    assert len((user_home / "messages.jsonl").read_text().splitlines()) == 1


def test_an_answer_leaves_while_a_program_still_works(
    home, timers, tmp_path, monkeypatch
):
    diary, leave = tmp_path / "diary", tmp_path / "leave"
    monkeypatch.setenv("DIARY", str(diary))
    monkeypatch.setenv("LEAVE", str(leave))
    home.write("anna", "Hello Ben")
    home.run("anna", "deliver")
    ring_until(timers, diary.exists)
    home.write("ben", "Hello Anna")
    ring_until(timers, lambda: home.read("anna"))
    at_work = list(timers.ring())
    assert [one["text"] for one in home.read("ben")] == ["Hello Ben"]
    leave.touch()
    for thread in at_work:
        thread.join(20)
    assert home.run("ben", "read").code == 4
