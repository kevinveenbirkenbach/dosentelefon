from functools import partial
from pathlib import Path

import pytest

from tests.carriers._host import admit_when_asked
from tests.command._home import SCRIPT, call, finish

PROGRAMS = Path(__file__).with_name("programs")
WORKER, TAKER = PROGRAMS / "_work.py", PROGRAMS / "_take.py"
METHODS = ("PUT", "GET", "DELETE", "PROPFIND")


class Side:
    """The host or a guest, who lets a program handle what comes in."""

    def __init__(self, settings, saved, program):
        self.settings, self.saved, self.program = settings, saved, program
        saved.mkdir()

    def run(self, name, *words, text=""):
        return call(name, "--settings", self.settings, *words, text=text)

    def handle(self, monkeypatch):
        monkeypatch.setenv("TAKE", f"{SCRIPT}\n{self.settings}\n{self.saved}")
        return self.run("handle", "--seconds", 60, self.program)

    def packages(self):
        return sorted(path.read_bytes() for path in self.saved.iterdir())


@pytest.fixture
def outage(link_server):
    def during(step):
        link_server.broken.update(METHODS)
        done = step()
        link_server.broken.clear()
        return done.code

    return during


def let_in(host, *names):
    """
    Returns: the role and the side of each guest, after all joined at the same time
    """
    invited = {name: host.invite(f"{name}.json") for name in names}
    waiting = [host.join(path, name, 60) for name, (path, _) in invited.items()]
    admit_when_asked(host, len(names))
    for guest in waiting:
        ended = finish(guest)
        assert ended.code == 0, ended.err
    return {
        facts["role"]: Side(
            host.folder / name / "settings.toml", host.folder / f"{name}-work", WORKER
        )
        for name, (_, facts) in invited.items()
    }


def send_orders(host, desk, outage, orders):
    for role, data in orders.items():
        path = host.folder / f"{role}.zip"
        path.write_bytes(data)
        words = ("--kind", "parcel", "--lives", "1d", "--parcel", path)
        assert desk.run("send", role, *words, text="your order").code == 0
    assert outage(partial(desk.run, "deliver")) == 5
    assert desk.run("deliver").code == 0


def handle_all(side, outage, monkeypatch):
    assert outage(partial(side.handle, monkeypatch)) == 5
    done = side.handle(monkeypatch)
    assert done.code == 0, done.err
    assert side.handle(monkeypatch).code == 4


def names_in(host):
    return {path.name for path in host.root.iterdir()}


def assert_sealed(host, secrets):
    for data in [path.read_bytes() for path in host.root.iterdir()]:
        assert not [one for one in secrets if one in data or one.upper() in data]


def test_two_guests_get_orders_and_hand_in_work_although_the_server_fails(
    host, outage, monkeypatch
):
    desk = Side(host.settings, host.folder / "desk", TAKER)
    guests = let_in(host, "one", "two")
    orders = {role: f"order of {role} ".encode() * 50_000 for role in guests}
    send_orders(host, desk, outage, orders)
    for role, guest in guests.items():
        handle_all(guest, outage, monkeypatch)
        assert guest.packages() == sorted([orders[role], orders[role].upper()])
        assert outage(partial(guest.run, "deliver")) == 5
        assert guest.run("deliver").code == 0
    assert_sealed(
        host, [b"your order", b"my work", *(data[:20] for data in orders.values())]
    )

    assert desk.run("read").out.count("here is my work") == len(guests)
    handle_all(desk, outage, monkeypatch)
    assert desk.packages() == sorted(data.upper() for data in orders.values())

    left = names_in(host)
    assert not [name for name in left if name.split("-")[1:2] == ["host"]]
    (host.root / "junk.txt").write_text("junk")
    assert desk.run("clean").code == 0
    assert names_in(host) == left
