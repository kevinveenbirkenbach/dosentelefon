import json
import os
import shutil
import signal
import subprocess
import time
from argparse import ArgumentTypeError, Namespace
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from dosentelefon import inbox
from dosentelefon.command import handle as command_handle
from dosentelefon.command import post
from dosentelefon.command.handle import Handler, Stop, name_of, next_round, run_program
from dosentelefon.command.main import time_limit
from dosentelefon.command.post import Found
from dosentelefon.command.settings import load_settings
from dosentelefon.envelope import Message
from dosentelefon.errors import CarrierDown, Refused
from tests.command._home import SCRIPT, finish, start, words_of

PROGRAMS = Path(__file__).with_name("programs")
UNITS = Path(__file__).parents[2] / "systemd"


@pytest.fixture
def diary(tmp_path, monkeypatch):
    path = tmp_path / "diary"
    path.touch()
    monkeypatch.setenv("DIARY", str(path))
    return path


def written(diary):
    return [json.loads(line) for line in diary.read_text().splitlines()]


def texts_in(diary):
    return [entry["message"]["text"] for entry in written(diary)]


def send_all(home, *texts):
    for text in texts:
        home.write("anna", text)
    home.run("anna", "deliver")


def words(home, seconds, program):
    return home.words("ben", "handle", "--seconds", seconds, PROGRAMS / program)


def handle(home):
    return handle_with(home, 60, "_diary.py")


def handle_with(home, seconds, program):
    return finish(start(*words(home, seconds, program)))


def test_a_message_that_failed_comes_again_and_blocks_no_other(any_home, diary):
    send_all(any_home, "fail once", "next")
    assert handle(any_home).code == 3
    assert texts_in(diary) == ["fail once", "next"]
    assert handle(any_home).code == 0
    assert texts_in(diary) == ["fail once", "next", "fail once"]
    assert handle(any_home).code == 4
    any_home.stop()
    assert handle(any_home).code == 5


def test_a_program_takes_the_parcel_of_its_message(home, diary, tmp_path, monkeypatch):
    work, saved = tmp_path / "work.zip", tmp_path / "saved"
    work.write_bytes(b"the work" * 1000)
    saved.mkdir()
    monkeypatch.setenv("TAKE", f"{SCRIPT}\n{home.folder / 'ben.toml'}\n{saved}")
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", work)
    assert home.run("anna", "send", "ben", *words, text="done").code == 0
    assert home.run("anna", "deliver").code == 0
    for _ in range(2):
        left = handle_with(home, 60, "_diary.py")
        assert left.code == 3
        assert "did not take the parcel" in left.err
    done = handle_with(home, 60, "_take.py")
    assert done.code == 0, done.err
    assert [path.read_bytes() for path in saved.iterdir()] == [work.read_bytes()]
    assert handle_with(home, 60, "_take.py").code == 4


def test_a_parcel_that_expires_in_the_hand_is_not_called_done(
    home, tmp_path, monkeypatch, capsys
):
    work = tmp_path / "work.zip"
    work.write_bytes(b"the work")
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", work)
    home.run("anna", "send", "ben", *words, text="done")
    home.run("anna", "deliver")
    settings = load_settings(home.folder / "ben.toml")
    [message] = post.look(settings).messages
    monkeypatch.setattr(command_handle, "run_program", lambda *_: "")
    monkeypatch.setattr(command_handle, "seconds_now", lambda: message.expiry)
    assert Handler(settings, "true", 60)._hand_over(message)
    told = capsys.readouterr().err
    assert "its parcel was not taken" in told
    assert "is done" not in told


def stopped(*_):
    raise KeyboardInterrupt


def test_an_old_parcel_is_taken_and_a_carrier_that_is_down_is_named(
    any_home, tmp_path, monkeypatch
):
    work, saved = tmp_path / "work.zip", tmp_path / "saved"
    work.write_bytes(b"the work")
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", work)
    id = any_home.run("anna", "send", "ben", *words, text="done").out.strip()
    any_home.run("anna", "deliver")
    assert [one["id"] for one in any_home.read("ben")] == [id]
    send_all(any_home, "a newer one")
    monkeypatch.setattr(inbox, "MOST_TEXT", 0)
    settings = any_home.folder / "ben.toml"
    asked = Namespace(settings=settings, sender="anna", id=id, file=saved)
    any_home.stop()
    with pytest.raises(CarrierDown):
        post.take(asked)
    any_home.start()
    monkeypatch.setattr(post, "note_taken", stopped)
    with pytest.raises(KeyboardInterrupt):
        post.take(asked)
    monkeypatch.undo()
    assert saved.read_bytes() == b"the work"
    with monkeypatch.context() as full:
        full.setattr(post, "write_new", stopped)
        assert post.take(asked) == 0
    saved.write_bytes(b"own work")
    with pytest.raises(FileExistsError):
        post.take(asked)
    assert saved.read_bytes() == b"own work"
    assert any_home.run("ben", "confirm", "anna", id).code == 0


def test_a_parcel_without_an_end_is_refused(home):
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", "/dev/zero")
    done = home.run("anna", "send", "ben", *words, text="done")
    assert done.code != 0
    assert "64 MiB" in done.err


def test_the_program_gets_a_text_only_on_standard_input(home, diary, tmp_path):
    text = f"$(touch {tmp_path}/ran); `touch {tmp_path}/ran`\n--help"
    send_all(home, text)
    (expected,) = home.read("ben")
    assert handle(home).code == 0
    assert written(diary) == [{"arguments": [], "message": expected}]
    assert expected["text"] == text
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("reader", ["PROGRAM", "WORKER"])
def test_a_long_message_reaches_a_late_reader(home, diary, monkeypatch, reader):
    text = "\u00e4" * 20_000
    send_all(home, text)
    monkeypatch.setenv(reader, "1")
    assert handle_with(home, 5, "_late.py").code == 0
    wait_for(diary, "}\n")
    assert json.loads(diary.read_text())["text"] == text


def test_a_message_that_another_call_confirms_meanwhile_is_not_given(home, diary):
    send_all(home, "sleep")
    second = home.write("anna", "next")
    home.run("anna", "deliver")
    process = start(*words(home, 60, "_diary.py"))
    wait_for(diary, "sleep")
    assert home.run("ben", "confirm", "anna", second).code == 0
    assert finish(process).code == 0
    assert texts_in(diary) == ["sleep"]


def test_an_id_used_again_takes_no_other_message_away(home):
    send_all(home, "one")
    settings = load_settings(home.folder / "ben.toml")
    [message] = post.look(settings).messages
    other = replace(message, number=message.number + 1, kind="parcel")
    with pytest.raises(Refused, match="again"):
        post.take_as_done(settings, other)
    with pytest.raises(Refused, match="again"):
        post.was_taken(settings, other)
    post.take_as_done(settings, message)
    assert home.read("ben") == []


def test_a_parcel_counts_as_taken_for_its_own_message_only(home):
    send_all(home, "one")
    settings = load_settings(home.folder / "ben.toml")
    [message] = post.look(settings).messages
    other, now = replace(message, number=message.number + 1), post.seconds_now()
    with post.open_device(settings) as device:
        post.note_taken(device, message.sender, message.id)
        post.remember(device, [message], now)
    assert post.was_taken(settings, message)
    with post.open_device(settings) as device:
        post.remember(device, [other], now)
    assert not post.was_taken(settings, other)


def test_a_message_whose_sender_loses_the_right_meanwhile_is_not_given(home, diary):
    send_all(home, "sleep", "next")
    signed = home.sign(anna={"may_write_to": "[]"})
    process = start(*words(home, 60, "_diary.py"))
    wait_for(diary, "sleep")
    assert home.run("ben", "list", "replace", signed).code == 0
    done = finish(process)
    assert (done.code, texts_in(diary)) == (3, ["sleep"])
    assert "the role anna may not write to ben" in done.err


def test_a_carrier_that_goes_down_takes_no_message_out_of_the_hand(
    home, diary, monkeypatch
):
    monkeypatch.setattr(command_handle, "LOOK", 0)
    send_all(home, "one", "two", "three")
    settings = load_settings(home.folder / "ben.toml")
    handler = Handler(settings, PROGRAMS / "_diary.py", 60)
    real = command_handle.run_program

    def stop_and_run(*arguments):
        monkeypatch.setattr(command_handle, "run_program", real)
        home.stop()
        return real(*arguments)

    monkeypatch.setattr(command_handle, "run_program", stop_and_run)
    assert handler.run() == 0
    assert texts_in(diary) == ["one", "two", "three"]


def test_a_program_that_hangs_is_stopped_and_blocks_no_other(home, diary):
    send_all(home, "sleep", "next")
    assert handle_with(home, 1, "_diary.py").code == 3
    assert texts_in(diary) == ["sleep", "next"]
    assert [one["text"] for one in home.read("ben")] == ["sleep"]


def test_a_message_that_expires_while_it_waits_is_not_handed_out(home, diary):
    home.write("anna", "sleep")
    home.write_for("anna", "too late", "3s")
    home.run("anna", "deliver")
    handle(home)
    assert texts_in(diary) == ["sleep"]


def test_a_message_that_expires_behind_another_call_is_told(home, monkeypatch, capsys):
    @contextmanager
    def open_late(settings):
        with real(settings) as device:
            clock[0] = late.expiry
            yield device

    late, real = message("anna", 1), command_handle.open_device
    clock = [late.expiry - 1]
    monkeypatch.setattr(command_handle, "open_device", open_late)
    monkeypatch.setattr(command_handle, "seconds_now", lambda: clock[0])
    monkeypatch.setattr(command_handle, "look", lambda _: Found([late], {}, True))
    settings = load_settings(home.folder / "ben.toml")
    assert Handler(settings, "no-program", 1).run() == 0
    assert "has expired before its turn came" in capsys.readouterr().err


def test_two_handlers_at_once_give_no_message_twice(home, diary):
    send_all(home, "sleep")
    both = [start(*words(home, 60, "_diary.py")) for _ in range(2)]
    assert {finish(one).code for one in both} == {0, 3}
    assert texts_in(diary) == ["sleep"]


def test_the_program_may_write_an_answer(home, monkeypatch):
    send_all(home, "Hello Ben")
    monkeypatch.setenv("SEND", json.dumps(words_of(home.words("ben", "send"))))
    assert handle_with(home, 60, "_answer.py").code == 0
    home.run("ben", "deliver")
    (answer,) = home.read("anna")
    assert (answer["kind"], answer["text"]) == ("receipt", "I have it")


def test_a_program_that_is_not_there_takes_no_message(home):
    send_all(home, "Hello Ben")
    assert handle_with(home, 60, "nothing.py").code == 2
    assert [one["text"] for one in home.read("ben")] == ["Hello Ben"]


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd")
def test_systemd_accepts_the_units(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    program = tmp_path / "venv" / "bin" / "dosentelefon"
    program.parent.mkdir(parents=True)
    program.symlink_to(words_of([])[0])
    units = [str(path) for path in sorted(UNITS.iterdir())]
    done = subprocess.run(
        ["systemd-analyze", "verify", "--user", "--man=no", *units],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert not any(path in done.stderr for path in units)


def wait_for(diary, text):
    end = time.monotonic() + 20
    while text not in diary.read_text() and time.monotonic() < end:
        time.sleep(0.05)
    assert text in diary.read_text()


@pytest.mark.parametrize("number", [None, signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_program_that_is_stopped_leaves_no_worker_behind(home, diary, number):
    send_all(home, "Hello Ben")
    process = start(*words(home, 60 if number else 1, "_worker.py"))
    wait_for(diary, "begun")
    if number:
        process.send_signal(number)
    assert finish(process).code == (128 + number if number else 3)
    time.sleep(2.2)
    assert diary.read_text() == "begun\n"
    assert len(home.read("ben")) == 1


def test_a_program_that_ends_just_before_it_is_stopped_is_no_fault(monkeypatch):
    def kill_late(*words):
        time.sleep(0.3)
        real(*words)

    real = os.killpg
    monkeypatch.setattr(os, "killpg", kill_late)
    program = shutil.which("true")
    assert run_program(program, b"{}", 0, Stop()) == "took over 0 seconds"


def test_a_failure_counts_when_the_caller_ignores_its_children(home, diary):
    send_all(home, "fail once")
    process = start(
        *words(home, 60, "_diary.py"),
        preexec_fn=lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN),
    )
    assert finish(process).code == 3
    assert texts_in(diary) == ["fail once"]


def test_a_program_that_does_not_start_takes_no_message(home, tmp_path):
    send_all(home, "one", "two")
    path = tmp_path / "broken"
    path.write_bytes(b"\x7f no program")
    path.chmod(0o755)
    done = handle_with(home, 60, path)
    assert (done.code, done.err.count("did not start")) == (3, 2)
    assert len(home.read("ben")) == 2


@pytest.mark.usefixtures("diary")
def test_a_gap_is_told_beside_the_messages(home):
    send_all(home, "one", "two", "three", "four")
    for file in sorted(home.box.iterdir())[1:3]:
        file.unlink()
    done = handle(home)
    assert "2 messages of anna are missing, the first is 2, the last 3" in done.err


@pytest.mark.parametrize("seconds", ["0", "-1", "x", "9" * 20, "86401"])
def test_a_time_limit_that_makes_no_sense_is_wrong_use(home, seconds):
    call = home.words("ben", "handle", f"--seconds={seconds}", PROGRAMS / "_diary.py")
    assert finish(start(*call)).code == 2


def test_a_time_limit_counts_in_full_behind_leading_zeros():
    assert time_limit("0000000010") == 10
    with pytest.raises(ArgumentTypeError):
        time_limit("0000864000")


def message(sender, number):
    end = int(time.time()) + 60
    return Message(1, f"{number}", sender, "ben", "message", number, 0, end, "")


def test_each_sender_has_a_turn_and_what_waits_the_longest_comes_first():
    anna = [message("anna", number) for number in (1, 2, 3)]
    zoe = message("zoe", 1)
    due = defaultdict(float)
    due |= {name_of(anna[0]): 20.0, name_of(anna[1]): 10.0}
    assert next_round([*anna, zoe], due) == [anna[2], zoe]
    assert next_round([*anna[:2], zoe], due) == [zoe, anna[1]]


@pytest.fixture
def no_disk(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(command_handle, "monotonic", lambda: clock[0])
    monkeypatch.setattr(command_handle, "why_over", lambda *_: "")
    monkeypatch.setattr(command_handle, "take_as_done", lambda *_: None)
    return clock


def test_a_sender_that_never_stops_does_not_keep_others_waiting(no_disk, monkeypatch):
    waiting, given = [message("carl", 1)], []

    def look(_):
        anna = [message("anna", len(given) + number) for number in range(3)]
        return Found([*(anna if len(given) < 100 else []), *waiting], {}, True)

    def run_program(_, data, *__):
        given.append(json.loads(data)["sender"])
        no_disk[0] += 1
        if given.count("carl") > 1:
            waiting.clear()
        return "failed" if given[-1] == "carl" and waiting else ""

    monkeypatch.setattr(command_handle, "look", look)
    monkeypatch.setattr(command_handle, "run_program", run_program)
    assert Handler(None, "program", 1).run() == 0
    assert "carl" in given[:2]
    assert given.count("carl") == 2
    assert "carl" in given[60:70]


def test_a_message_that_hangs_leaves_most_of_the_time_to_others(no_disk, monkeypatch):
    given = []

    def look(_):
        zoe = [message("zoe", number) for number in range(given.count("zoe"), 40)]
        return Found([message("anna", 1), *zoe], {}, True)

    def run_program(_, data, *__):
        given.append(json.loads(data)["sender"])
        no_disk[0] += 300 if given[-1] == "anna" else 20
        return "took too long" if given[-1] == "anna" else ""

    monkeypatch.setattr(command_handle, "look", look)
    monkeypatch.setattr(command_handle, "run_program", run_program)
    assert Handler(None, "program", 300).run() == 3
    assert given == ["anna"] + ["zoe"] * 40


@pytest.mark.usefixtures("diary")
@pytest.mark.parametrize("signals", [[signal.SIGTERM], [signal.SIGTERM, signal.SIGHUP]])
def test_a_signal_during_the_start_leaves_no_program_behind(home, monkeypatch, signals):
    send_all(home, "sleep")
    stop, started = Stop(), []
    stop.busy = True

    def start_and_signal(*arguments, **options):
        started.append(real(*arguments, **options))
        for number in signals:
            stop(number, None)
        return started[0]

    real = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", start_and_signal)
    begin = time.monotonic()
    assert run_program(PROGRAMS / "_diary.py", b"{}", 60, stop) == "was stopped"
    assert time.monotonic() - begin < 2
    assert started[0].returncode == -signal.SIGKILL
    stop.busy = False
    with pytest.raises(SystemExit) as caught:
        stop.obey()
    assert caught.value.code == 128 + signals[-1]


def test_one_run_goes_on_until_nothing_new_is_left(home, diary, monkeypatch):
    send_all(home, "one", "two", "three")
    monkeypatch.setattr(inbox, "MOST_TEXT", 1)
    settings = load_settings(home.folder / "ben.toml")
    assert Handler(settings, PROGRAMS / "_diary.py", 60).run() == 0
    assert texts_in(diary) == ["three", "two", "one"]


def test_a_confirm_that_fails_blocks_no_other_message(home, diary, monkeypatch):
    send_all(home, "one", "two")
    real = command_handle.take_as_done

    def fail_once(*_):
        monkeypatch.setattr(command_handle, "take_as_done", real)
        raise Refused("another call works in the folder")

    monkeypatch.setattr(command_handle, "take_as_done", fail_once)
    settings = load_settings(home.folder / "ben.toml")
    assert Handler(settings, PROGRAMS / "_diary.py", 60).run() == 3
    assert texts_in(diary) == ["one", "two"]
    assert [one["text"] for one in home.read("ben")] == ["one"]
