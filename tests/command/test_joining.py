import json
import threading
import time
from types import SimpleNamespace

import pytest

from dosentelefon.carriers.postbox import PostboxCarrier
from dosentelefon.command import joining
from dosentelefon.command.settings import WatchedCarrier
from dosentelefon.errors import CarrierDown, Refused
from tests.carriers._link_server import LinkHandler
from tests.command._home import admit_when_asked, finish


def test_the_word_counts_once_and_only_for_its_role(host):
    path, facts = host.invite("one.json")
    _, other = host.invite("two.json")
    wrong = host.folder / "wrong.json"
    wrong.write_text(json.dumps(facts | {"word": other["word"]}))
    assert finish(host.join(wrong, "thief", 1)).code == 3
    done = host.admit()
    assert done.code == 4
    assert "the one-time word is wrong" in done.err
    assert not list(host.root.glob("*.list"))
    assert not list(host.root.glob("*.join"))
    guest = host.join(path, "guest", 60)
    admit_when_asked(host, 1)
    assert finish(guest).code == 0
    late = host.join(path, "late", 1)
    assert finish(late).code == 3
    assert host.admit().code == 4
    assert host.run("clean").code == 0


def test_when_two_answer_an_invitation_nobody_joins(host):
    path, facts = host.invite("one.json")
    for name in ("guest", "finder"):
        assert finish(host.join(path, name, 1)).code == 3
    done = host.admit()
    assert done.code == 4
    assert f"several answered for {facts['role']}" in done.err
    assert not list(host.root.glob("*.list"))
    assert not list((host.folder / "host" / "invited").iterdir())


def test_a_copy_of_an_answer_counts_once_and_goes(host):
    path, _ = host.invite("one.json")
    assert finish(host.join(path, "guest", 1)).code == 3
    [answer] = host.root.glob("*.join")
    parts = answer.name.split("-")
    copy = "-".join([*parts[:-1], f"{'0' * 16}.join"])
    answer.with_name(copy).write_bytes(answer.read_bytes())
    done = host.admit()
    assert done.code == 0, done.err
    assert "several" not in done.err
    assert not list(host.root.glob("*.join"))


def test_a_guest_that_was_let_in_late_goes_on(host):
    path, _ = host.invite("one.json")
    (host.folder / "guest").mkdir(mode=0o700)
    assert finish(host.join(path, "guest", 1)).code == 3
    assert host.admit().code == 0
    assert finish(host.join(path, "guest", 1)).code == 0
    again = finish(host.join(path, "guest", 1))
    assert again.code == 3
    assert "is there already" in again.err


def test_an_invitation_lets_nobody_else_in_once_its_role_is_on_the_list(host):
    path, _ = host.invite("one.json")
    [left] = (host.folder / "host" / "invited").iterdir()
    kept = left.read_bytes()
    assert finish(host.join(path, "guest", 1)).code == 3
    assert host.admit().code == 0
    left.write_bytes(kept)
    assert finish(host.join(path, "finder", 1)).code == 3
    assert host.admit().code == 0
    assert not left.exists()
    assert finish(host.join(path, "finder", 1)).code == 3
    assert finish(host.join(path, "guest", 1)).code == 0


def test_a_guest_whose_list_could_not_be_handed_over_gets_it_later(host, link_server):
    path, facts = host.invite("one.json")
    assert finish(host.join(path, "guest", 1)).code == 3
    link_server.broken.add("PUT")
    done = host.admit()
    assert (done.code, done.out) == (5, "")
    link_server.broken.clear()
    [left] = (host.folder / "host" / "invited").iterdir()
    assert json.loads(left.read_bytes())["word"] != facts["word"]
    assert finish(host.join(path, "finder", 1)).code == 3
    done = host.admit()
    assert (done.code, done.out) == (0, f"{facts['role']} joined\n")
    assert not list(host.root.glob("*.join"))
    assert finish(host.join(path, "finder", 1)).code == 3
    assert finish(host.join(path, "guest", 1)).code == 0


def test_a_guest_the_list_has_no_room_for_keeps_no_other_one_waiting(
    host, monkeypatch, capsys
):
    names = ("one", "two")
    paths = {name: host.invite(f"{name}.json") for name in names}
    for name, (path, _) in paths.items():
        assert finish(host.join(path, name, 1)).code == 3
    full, sign = [], joining.sign_list

    def has_room_for_one(role_list, key):
        if len(role_list.roles) > 2:
            full.append(role_list)
            raise Refused("the list is over 64 KiB")
        return sign(role_list, key)

    monkeypatch.setattr(joining, "sign_list", has_room_for_one)
    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    assert joining.admit(asked) == 3
    told = capsys.readouterr()
    assert (len(full), told.out.count(" joined")) == (1, 1)
    assert "cannot join: the list is over 64 KiB" in told.err
    assert len(list(host.root.glob("*.list"))) == 1


def test_an_answer_that_stalls_keeps_no_list_from_another_guest(
    host, link_server, monkeypatch, capsys
):
    first, _ = host.invite("one.json")
    assert finish(host.join(first, "one", 1)).code == 3
    link_server.broken.add("PUT")
    assert host.admit().code == 5
    second, _ = host.invite("two.json")
    link_server.broken.clear()
    assert finish(host.join(second, "two", 1)).code == 3
    link_server.broken.add("GET")
    monkeypatch.setattr("dosentelefon.command.settings.PATIENCE", 0)
    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    assert joining.admit(asked) == 5
    assert capsys.readouterr().out.count(" joined") == 1
    link_server.broken.clear()
    assert finish(host.join(first, "one", 1)).code == 0


@pytest.mark.parametrize("step", ["search", "put"])
def test_a_guest_that_stalls_the_server_keeps_no_other_one_waiting(
    host, monkeypatch, capsys, step
):
    for name in ("one", "two"):
        path, _ = host.invite(f"{name}.json")
        assert finish(host.join(path, name, 1)).code == 3
    real, turns = getattr(PostboxCarrier, step), []

    def stalls_once(*words):
        turns.append(words)
        if len(turns) == 1:
            raise CarrierDown("no answer")
        return real(*words)

    monkeypatch.setattr("dosentelefon.command.settings.PATIENCE", 0)
    monkeypatch.setattr(PostboxCarrier, step, stalls_once)
    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    assert joining.admit(asked) == 5
    assert capsys.readouterr().out.count(" joined") == 1


def test_admit_ends_in_time_and_goes_on_the_next_time(host, monkeypatch):
    path, _ = host.invite("one.json")
    assert finish(host.join(path, "one", 1)).code == 3
    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    with monkeypatch.context() as short:
        short.setattr(joining, "TURN", -1)
        assert joining.admit(asked) == 5
    assert joining.admit(asked) == 0


def test_admit_that_gave_one_list_only_in_time_says_so(host, monkeypatch, capsys):
    for name in ("one", "two"):
        path, _ = host.invite(f"{name}.json")
        assert finish(host.join(path, name, 1)).code == 3

    def give_until_the_end(*words):
        real(*words)
        clock[0] += joining.TURN + 1

    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    real, clock = joining.joining.give_list, [0]
    with monkeypatch.context() as slow:
        slow.setattr(joining.joining, "give_list", give_until_the_end)
        late = SimpleNamespace(monotonic=lambda: time.monotonic() + clock[0])
        slow.setattr(joining, "time", late)
        assert joining.admit(asked) == 5
        told = capsys.readouterr()
        assert told.out.count(" joined") == 1
        assert "call it again" in told.err
    assert joining.admit(asked) == 0


@pytest.mark.parametrize("method", ["GET", "PUT", "PROPFIND"])
def test_admit_ends_in_time_while_the_server_is_silent(host, monkeypatch, method):
    def silent(handler, *words):
        if handler.command == method:
            leave.wait(60)
        real(handler, *words)

    path, _ = host.invite("one.json")
    assert finish(host.join(path, "one", 1)).code == 3
    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    leave, real, begin = threading.Event(), LinkHandler.answer, time.monotonic()
    with monkeypatch.context() as short:
        short.setattr(joining, "TURN", 2)
        short.setattr(joining, "NAMES", 2)
        short.setattr(LinkHandler, "answer", silent)
        assert joining.admit(asked) == 5
        assert time.monotonic() - begin < 12
        leave.set()
    assert joining.admit(asked) == 0


def test_admit_gets_to_every_guest_when_one_listing_takes_longer_than_its_turn(
    host, monkeypatch
):
    def slow(handler, *words):
        if handler.command == "PROPFIND":
            time.sleep(1.5)
        real(handler, *words)

    for name in ("one", "two"):
        path, _ = host.invite(f"{name}.json")
        assert finish(host.join(path, name, 1)).code == 3
    asked = SimpleNamespace(settings=host.settings, key=host.owner)
    real = LinkHandler.answer
    monkeypatch.setattr(LinkHandler, "answer", slow)
    monkeypatch.setattr(joining, "TURN", 1)
    monkeypatch.setattr("dosentelefon.carriers.webdav.SECONDS", 1)
    monkeypatch.setattr("dosentelefon.carriers.postbox.FRESH", 0)
    for _ in range(6):
        joining.admit(asked)
    assert len(list(host.root.glob("*.list"))) == 2


def test_a_postbox_that_stalled_once_is_asked_again(monkeypatch):
    class Slow:
        clears = False
        removes = True
        turns = iter([CarrierDown("no answer"), None])

        def search(self, *_):
            if trouble := next(self.turns):
                raise trouble
            return b"the list"

    monkeypatch.setattr("dosentelefon.command.settings.PATIENCE", 0)
    monkeypatch.setattr(joining, "PAUSE", 0)
    settings = SimpleNamespace(carriers={"cloud": WatchedCarrier(Slow())}, key=None)
    facts = {"carrier": "cloud", "host": "host", "role": "guest"}
    assert joining.wait_for_list(settings, facts, None, 9) == b"the list"


def test_a_postbox_that_is_down_is_named(host, link_server):
    path, _ = host.invite("one.json")
    link_server.shutdown()
    link_server.server_close()
    for done in (finish(host.join(path, "guest", 1)), host.admit(), host.run("clean")):
        assert done.code == 5
        assert "does not answer" in done.err


def test_an_answer_that_cannot_be_read_now_is_taken_in_later(host, link_server):
    path, _ = host.invite("one.json")
    assert finish(host.join(path, "guest", 1)).code == 3
    link_server.broken.add("GET")
    assert host.admit().code == 5
    link_server.broken.clear()
    assert host.admit().code == 0


def test_no_private_key_stands_in_an_invitation_or_goes_to_the_postbox(host):
    path, facts = host.invite("one.json")
    guest = host.join(path, "guest", 60)
    admit_when_asked(host, 1)
    assert finish(guest).code == 0
    key = (host.folder / "guest" / "role.key").read_text().split()[-1]
    own = (host.folder / "host.key").read_text().split()[-1]
    assert not {key, own} & set(facts.values())
    for path in host.root.iterdir():
        data = path.read_bytes()
        for one in (key, own, facts["word"]):
            assert one.encode() not in data
            assert bytes.fromhex(one) not in data


def test_an_invitation_that_was_not_answered_in_time_ends(host):
    host.invite("one.json")
    [path] = (host.folder / "host" / "invited").iterdir()
    path.write_text(json.dumps(json.loads(path.read_text()) | {"expiry": 1}))
    assert host.admit().code == 4
    assert not path.exists()


def test_a_file_that_is_no_invitation_is_named(host):
    path = host.folder / "bad.json"
    path.write_text("[]")
    done = finish(host.join(path, "guest", 1))
    assert done.code == 2
    assert "is no invitation" in done.err
    assert not (host.folder / "guest").exists()
