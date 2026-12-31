import json
import os
import shlex
import shutil
import subprocess
import time
from argparse import Namespace
from configparser import ConfigParser
from hashlib import sha256
from itertools import product
from pathlib import Path
from resource import RLIMIT_FSIZE, setrlimit
from threading import Thread

import pytest

from dosentelefon import inbox
from dosentelefon.carriers import webdav
from dosentelefon.command import handle as command_handle
from dosentelefon.command import opened, post
from dosentelefon.command.handle import Handler
from dosentelefon.command.settings import load_settings
from tests.command._home import (
    PROGRAMS,
    SCRIPT,
    finish,
    send_all,
    start,
    texts_in,
    write_table,
)
from tests.command.test_parcel import SECOND, send_and_show, swap

PROGRAM = PROGRAMS / "_busy.py"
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


def unit_of(service):
    unit = ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read(UNITS / f"{service}.service")
    return unit["Service"]


def saved_as(id, data):
    return f"anna-{id}-{sha256(data).hexdigest()}"


class Timers:
    """
    Args:
        user_home: what systemd writes for %h
    """

    def __init__(self, user_home):
        self._home = user_home
        self._running = {}

    def _run(self, service):
        unit = unit_of(service)
        for step in STEPS:
            line = unit.get(step, "").removeprefix("-")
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
    assert (saved.name, saved.read_bytes()) == (saved_as(id, b"the work"), b"the work")
    assert not (diary.stat().st_mode | saved.parent.stat().st_mode) & 0o077


@pytest.mark.usefixtures("timers")
def test_the_first_program_takes_another_parcel_under_an_id_it_saved_one_for(
    home, tmp_path, monkeypatch
):
    user_home = tmp_path / "user"
    monkeypatch.setenv("HOME", str(user_home))
    ben, first = send_and_show(home)
    line = f"{post.as_json(first)}\n".encode()
    subprocess.run([EXAMPLE], input=line, check=True)
    swap(home, ben, first, text=SECOND)
    done = home.run("ben", "handle", "--seconds", 60, EXAMPLE)
    assert done.code == 0, done.err
    saved = {path.name: path.read_bytes() for path in (user_home / "parcels").iterdir()}
    assert saved == {saved_as(first.id, data): data for data in (b"one", b"two")}
    diary = (user_home / "messages.jsonl").read_text().splitlines()
    assert [json.loads(one)["text"] for one in diary] == [first.text, SECOND]


def tell_example(user_home, text, **options):
    """
    Returns: whether examples/on-message wrote a message with this text down
    """
    line = json.dumps({"kind": "message", "text": text}) + "\n"
    env = {"HOME": str(user_home), "PATH": os.environ["PATH"]}
    done = subprocess.run(
        [EXAMPLE],
        input=line.encode(),
        env=env,
        stderr=subprocess.PIPE,
        check=False,
        **options,
    )
    return done.returncode == 0


def test_a_line_that_a_full_disk_cut_off_does_not_spoil_the_next_one(tmp_path):
    def fill_the_disk():
        most = diary.stat().st_size + 20
        setrlimit(RLIMIT_FSIZE, (most, most))

    diary = tmp_path / "messages.jsonl"
    assert tell_example(tmp_path, "one")
    assert not tell_example(tmp_path, "two", preexec_fn=fill_the_disk)
    assert not diary.read_text().endswith("\n")
    assert tell_example(tmp_path, "three")
    assert tell_example(tmp_path, "two")
    first, piece, *others = diary.read_text().splitlines()
    assert len(piece) == 20
    told = [json.loads(line)["text"] for line in (first, *others)]
    assert told == ["one", "three", "two"]


def test_the_service_gives_a_program_the_time_that_take_may_need():
    words = shlex.split(unit_of("dosentelefon-handle")["ExecStart"])
    seconds = int(words[words.index("--seconds") + 1])
    assert seconds > opened.SECONDS + webdav.SECONDS + webdav.PARCEL_SECONDS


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


@pytest.mark.parametrize(
    "case",
    list(
        product(
            [Path.mkdir, lambda path: path.write_text("{")],
            [0, 60],
            [("one", "two"), ("fail once", "two")],
        )
    ),
)
def test_a_seen_that_does_not_read_ends_no_round_and_no_message_counts_as_done(
    home, diary, monkeypatch, capsys, case
):
    def spoil_and_run(*arguments):
        monkeypatch.setattr(command_handle, "run_program", real_run)
        seen.rename(away)
        spoil(seen)
        return real_run(*arguments)

    def repair_and_ask(*arguments):
        if away.exists():
            seen.rename(home.folder / "spoiled")
            away.rename(seen)
        return real_ask(*arguments)

    spoil, look, texts = case
    send_all(home, *texts)
    seen, away = home.folder / "ben" / "seen", home.folder / "away"
    real_run, real_ask = command_handle.run_program, command_handle.why_over
    monkeypatch.setattr(command_handle, "LOOK", look)
    monkeypatch.setattr(command_handle, "run_program", spoil_and_run)
    monkeypatch.setattr(command_handle, "why_over", repair_and_ask)
    settings = load_settings(home.folder / "ben.toml")
    assert Handler(settings, PROGRAMS / "_diary.py", 60).run() == 3
    assert texts_in(diary) == list(texts)
    assert "may come again" in capsys.readouterr().err
    assert [one["text"] for one in home.read("ben")] == [texts[0]]


def test_a_seen_that_never_reads_again_ends_the_call_without_a_message_done(
    home, diary, monkeypatch, capsys
):
    def spoil_and_run(*arguments):
        monkeypatch.setattr(command_handle, "run_program", real)
        seen.rename(away)
        seen.mkdir()
        return real(*arguments)

    send_all(home, "one", "two")
    seen, away = home.folder / "ben" / "seen", home.folder / "away"
    real = command_handle.run_program
    monkeypatch.setattr(command_handle, "run_program", spoil_and_run)
    settings = load_settings(home.folder / "ben.toml")
    with pytest.raises(IsADirectoryError):
        Handler(settings, PROGRAMS / "_diary.py", 60).run()
    told = capsys.readouterr().err
    assert (texts_in(diary), told.count("is not given")) == (["one"], 1)
    seen.rmdir()
    away.rename(seen)
    assert [one["text"] for one in home.read("ben")] == ["one", "two"]
