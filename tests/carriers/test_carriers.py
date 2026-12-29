from dataclasses import replace

import pytest

from dosentelefon.carrier import MOST_NAMES
from dosentelefon.envelope import MOST_BYTES
from dosentelefon.errors import CarrierDown, Refused, Spoiled
from dosentelefon.inbox import confirm, read
from dosentelefon.outbox import deliver, send
from dosentelefon.parcel import START
from tests.samples import NOW

BOX = "robots-walle"


def test_what_is_put_can_be_listed_fetched_and_removed(place):
    place.carrier.put(BOX, "robots-2", b"\x00two\r\n")
    place.carrier.put(BOX, "robots-1", b"one")
    assert place.carrier.list(BOX, "robots-", "robots-~") == ["robots-2", "robots-1"]
    assert place.carrier.fetch(BOX, "robots-2") == b"\x00two\r\n"
    place.carrier.remove(BOX, "robots-2")
    assert place.carrier.list(BOX, "robots-", "robots-~") == ["robots-1"]


def test_a_second_put_and_a_second_remove_do_no_harm(place):
    place.carrier.put(BOX, "robots-1", b"one")
    place.carrier.put(BOX, "robots-1", b"one again")
    assert place.carrier.fetch(BOX, "robots-1") == b"one again"
    place.carrier.remove(BOX, "robots-1")
    place.carrier.remove(BOX, "robots-1")


def test_only_message_names_with_the_wanted_start_are_listed(place):
    names = [
        "robots-1",
        "walle-1",
        "robots-1.tmp",
        "robots-a b",
        "Robots-1",
        "robots-ä",
    ]
    for name in [*names, "robots-" + "x" * 100]:
        (place.root / BOX / name).write_bytes(b"x")
    assert place.carrier.list(BOX, "robots-", "robots-~") == ["robots-1"]


def test_a_full_box_hands_back_the_last_names_only(place):
    for number in range(MOST_NAMES + 5):
        (place.root / BOX / f"robots-{number:05d}").touch()
    names = place.carrier.list(BOX, "robots-", "robots-~")
    assert names == [f"robots-{number:05d}" for number in range(MOST_NAMES + 4, 4, -1)]
    rest = place.carrier.list(BOX, "robots-", names[-1])
    assert rest == [f"robots-{number:05d}" for number in range(4, -1, -1)]


def test_a_file_over_the_limit_is_not_handed_back(place):
    (place.root / BOX / "robots-1").write_bytes(b"x" * MOST_BYTES)
    (place.root / BOX / "robots-2").write_bytes(b"x" * (2 * MOST_BYTES))
    assert len(place.carrier.fetch(BOX, "robots-1")) == MOST_BYTES
    with pytest.raises(Refused, match="64 KiB"):
        place.carrier.fetch(BOX, "robots-2")


def test_only_a_parcel_may_be_as_large_as_one(place):
    data = b"x" * (MOST_BYTES + 1)
    for name in ("robots-1", f"{START}robots-1"):
        (place.root / BOX / name).write_bytes(data)
    assert place.carrier.search(BOX, f"{START}robots-1", bytes) == data
    with pytest.raises(Spoiled, match="64 KiB"):
        place.carrier.search(BOX, "robots-1", bytes)


def test_a_missing_file_is_refused(place):
    with pytest.raises(Refused):
        place.carrier.fetch(BOX, "robots-1")


def test_a_missing_box_counts_as_a_carrier_that_is_down(place):
    with pytest.raises(CarrierDown):
        place.carrier.put("robots-hermes", "robots-1", b"one")
    with pytest.raises(CarrierDown):
        place.carrier.list("robots-hermes", "robots-", "robots-~")


def test_a_half_written_file_is_never_listed(place):
    place.stop_renames()
    with pytest.raises(CarrierDown):
        place.carrier.put(BOX, "robots-1", b"one")
    place.allow_renames()
    assert place.carrier.list(BOX, "robots-", "robots-~") == []
    place.carrier.put(BOX, "robots-1", b"one")
    assert place.carrier.list(BOX, "robots-", "robots-~") == ["robots-1"]


def test_a_message_travels_from_walle_to_robots(place, devices):
    walle, robots = (
        replace(devices[name], carriers={"first": place.carrier})
        for name in ("walle", "robots")
    )
    sent = send(walle, "robots", "message", "the soup is on", NOW, NOW + 60)
    deliver(walle, NOW)
    assert read(robots, NOW)[0] == [sent]
    confirm(robots, sent, NOW)
    assert read(robots, NOW)[0] == []
    assert list((place.root / BOX).iterdir()) == []
