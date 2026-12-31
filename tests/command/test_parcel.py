import json
import signal
import time
from dataclasses import replace

import pytest

from dosentelefon.command import handle as command_handle
from dosentelefon.command import post
from dosentelefon.command.handle import Handler
from dosentelefon.command.opened import locked
from dosentelefon.command.settings import load_settings
from dosentelefon.device import file_name
from dosentelefon.envelope import seal
from dosentelefon.parcel import join_parcel, parcel_name, seal_parcel

SECOND = join_parcel("done", b"two")


def send_parcel(home, data):
    path = home.folder / f"{data.decode()}.zip"
    path.write_bytes(data)
    words = ("--kind", "parcel", "--lives", "1d", "--parcel", path)
    assert home.run("anna", "send", "ben", *words, text="done").code == 0
    assert home.run("anna", "deliver").code == 0


def hand_over_late(home, monkeypatch, program):
    """
    Args:
        program: gets the message with a parcel, which has expired once it ends; what
            it returns is why it failed
    Returns:
        whether the message needs no other try
    """
    send_parcel(home, b"one")
    settings = load_settings(home.folder / "ben.toml")
    [message] = post.look(settings).messages
    monkeypatch.setattr(command_handle, "run_program", lambda *_: program(message))
    monkeypatch.setattr(command_handle, "seconds_now", lambda: message.expiry)
    return Handler(settings, "true", 60)._hand_over(message)


def test_a_parcel_that_expires_in_the_hand_is_not_called_done(
    home, monkeypatch, capsys
):
    assert hand_over_late(home, monkeypatch, lambda _: "")
    told = capsys.readouterr().err
    assert "its parcel was not taken" in told
    assert "is done" not in told


def test_a_parcel_that_the_program_confirmed_is_done_also_when_it_expired(
    home, monkeypatch, capsys
):
    def program(message):
        done = home.run("ben", "confirm", "anna", message.id)
        return f"ended with {done.code}" if done.code else ""

    assert hand_over_late(home, monkeypatch, program)
    told = capsys.readouterr().err
    assert "is done" in told
    assert "not taken" not in told


@pytest.mark.parametrize("expired", [False, True])
def test_a_program_that_confirmed_and_then_failed_gets_no_message_again(
    home, monkeypatch, capsys, expired
):
    def program(message):
        assert home.run("ben", "confirm", "anna", message.id).code == 0
        if not expired:
            monkeypatch.setattr(command_handle, "seconds_now", post.seconds_now)
        return "ended with 1"

    assert not hand_over_late(home, monkeypatch, program)
    told = capsys.readouterr().err
    assert "ended with 1" in told
    assert "is confirmed already" in told
    assert "comes again" not in told


def test_a_message_that_expired_when_the_program_failed_does_not_come_again(
    home, monkeypatch, capsys
):
    assert not hand_over_late(home, monkeypatch, lambda _: "ended with 1")
    told = capsys.readouterr().err
    assert "ended with 1" in told
    assert "has expired" in told
    assert "comes again" not in told


@pytest.mark.parametrize("changes", [{"number": 2}, {"text": "two"}])
def test_a_parcel_counts_as_taken_for_its_own_message_only(home, changes):
    send_parcel(home, b"one")
    settings = load_settings(home.folder / "ben.toml")
    [message] = post.look(settings).messages
    other, now = replace(message, **changes), post.seconds_now()
    with post.open_device(settings) as device:
        post.note_taken(device, message.sender, message.id)
        post.remember(device, [message], now)
    assert post.was_taken(settings, message)
    with post.open_device(settings) as device:
        post.remember(device, [other], now)
    assert not post.was_taken(settings, other)


def send_and_show(home):
    """
    Returns: the settings of ben and a message with a parcel that he has seen
    """
    send_parcel(home, b"one")
    ben = load_settings(home.folder / "ben.toml")
    [first] = post.look(ben).messages
    return ben, first


def swap(home, ben, first, **changes):
    """
    Args:
        first: a message in whose place a second one comes
        changes: what the second one has other than the first one
    """
    second = replace(first, **changes)
    key, name = ben.key.verify_key, file_name(first, ben.key.verify_key)
    anna = load_settings(home.folder / "anna.toml").key
    (home.box / name).write_bytes(seal(second, anna, key))
    (home.box / parcel_name(name)).write_bytes(seal_parcel(b"two", key))


def test_a_parcel_that_came_while_the_program_worked_is_not_done_with_the_first_one(
    home, monkeypatch, capsys
):
    def program(*_):
        swap(home, ben, first, text=SECOND)
        assert home.read("ben")[0]["text"] != first.text
        done = home.run("ben", "take", "anna", first.id, home.folder / "saved")
        return f"ended with {done.code}" if done.code else ""

    ben, first = send_and_show(home)
    monkeypatch.setattr(command_handle, "run_program", program)
    assert not Handler(ben, "true", 60)._hand_over(first)
    assert "used the id" in capsys.readouterr().err
    assert len(home.read("ben")) == 1


def test_a_second_parcel_that_the_program_confirmed_does_not_come_again(
    home, monkeypatch, capsys
):
    def program(*_):
        swap(home, ben, first, text=SECOND)
        home.read("ben")
        done = home.run("ben", "confirm", "anna", first.id)
        return f"ended with {done.code}" if done.code else ""

    ben, first = send_and_show(home)
    monkeypatch.setattr(command_handle, "run_program", program)
    assert Handler(ben, "true", 60)._hand_over(first)
    told = capsys.readouterr().err
    assert "is confirmed already" in told
    assert "may come again" not in told


def test_a_stop_does_not_wait_for_another_call(home, monkeypatch):
    def program(*_):
        handler.stop.number = signal.SIGTERM
        return "was stopped"

    ben, first = send_and_show(home)
    handler, begin = Handler(ben, "true", 60), time.monotonic()
    monkeypatch.setattr(command_handle, "run_program", program)
    monkeypatch.setattr("dosentelefon.command.opened.SECONDS", 5)
    with locked(ben.folder, "lock", 0):
        assert not handler._hand_over(first)
    assert time.monotonic() - begin < 4


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("changed", ["text", "expiry"])
def test_a_parcel_that_nobody_saw_does_not_go_without_a_word(home, by_hand, changed):
    ben, first = send_and_show(home)
    others = {"text": SECOND, "expiry": first.expiry + 1}
    swap(home, ben, first, **{changed: others[changed]})
    if by_hand:
        done = home.run("ben", "confirm", "anna", first.id)
        assert (done.code, "another message" in done.err) == (0, True)
    else:
        post.take_as_done(ben, first)
    assert len(list(home.box.iterdir())) == 2
    done = home.run("ben", "read")
    assert (done.code, "the id was seen before" in done.err) == (4, True)
    assert not list(home.box.iterdir())


def test_a_parcel_under_the_id_of_another_one_is_shown_before_it_is_taken(home):
    ben, first = send_and_show(home)
    swap(home, ben, first, text=SECOND)
    saved = home.folder / "saved"
    done = home.run("ben", "take", "anna", first.id, saved)
    assert (done.code, saved.exists()) == (3, False)
    assert "another message" in done.err
    [second] = post.look(ben).messages
    assert second.text != first.text
    assert home.run("ben", "take", "anna", first.id, saved).code == 0
    assert saved.read_bytes() == b"two"


def test_what_the_version_before_has_shown_can_be_taken_and_confirmed(home):
    send_parcel(home, b"one")
    [message] = home.read("ben")
    saved = home.folder / "saved"
    show_as_before(home)
    assert home.run("ben", "take", "anna", message["id"], saved).code == 0
    assert saved.read_bytes() == b"one"
    assert home.run("ben", "confirm", "anna", message["id"]).code == 0
    assert home.run("ben", "read").code == 4


def show_as_before(home):
    """
    Args:
        home: one whose ben has seen one message, which stands there as the version
            before would have kept it
    """
    path = home.folder / "ben" / "shown"
    shown = json.loads(path.read_bytes())
    [facts] = shown.values()
    path.write_text(json.dumps({mark: facts_before(facts) for mark in shown}))


def facts_before(facts):
    names = ("version", "id", "sender", "recipient", "kind", "number", "time", "expiry")
    return {name: facts[name] for name in names}


def test_a_parcel_the_version_before_has_shown_is_handed_out_once_after_take(
    home, monkeypatch
):
    given = []
    ben, first = send_and_show(home)
    show_as_before(home)
    saved = home.folder / "saved"
    assert home.run("ben", "take", "anna", first.id, saved).code == 0
    assert [one["id"] for one in home.read("ben")] == [first.id]
    monkeypatch.setattr(
        command_handle, "run_program", lambda _, data, *__: given.append(data)
    )
    assert Handler(ben, "true", 60).run() == 0
    assert len(given) == 1
    assert home.run("ben", "read").code == 4


def test_a_parcel_the_version_before_has_shown_counts_as_taken_for_its_text_only(home):
    ben, first = send_and_show(home)
    show_as_before(home)
    saved = home.folder / "saved"
    assert home.run("ben", "take", "anna", first.id, saved).code == 0
    swap(home, ben, first, text=SECOND)
    [second] = post.look(ben).messages
    assert not post.was_taken(ben, second)


def test_a_message_that_does_not_open_now_stays_for_the_next_read(cloud_home):
    id = cloud_home.write("anna", "one")
    cloud_home.run("anna", "deliver")
    assert len(cloud_home.read("ben")) == 1
    cloud_home.server.broken.add("GET")
    assert cloud_home.run("ben", "confirm", "anna", id).code == 0
    assert len(list(cloud_home.box.iterdir())) == 1
    cloud_home.start()
    assert cloud_home.run("ben", "read").code == 4
    assert not list(cloud_home.box.iterdir())
