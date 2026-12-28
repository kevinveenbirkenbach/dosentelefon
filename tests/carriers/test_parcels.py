import os
from dataclasses import replace

import pytest

from dosentelefon import parcel
from dosentelefon.errors import CarrierDown, Refused
from dosentelefon.inbox import confirm, open_parcel, read
from dosentelefon.outbox import deliver, send, send_parcel
from tests.samples import BOX, DAY, NOW

DATA = os.urandom(300_000)


def write_parcel(device, data):
    message = send_parcel(device, "robots", ("the plan", data), NOW, NOW + DAY)
    deliver(device, NOW)
    return message


def waiting(device):
    return sorted(path.name for path in (device.folder / "waiting").iterdir())


def test_a_parcel_arrives_whole_and_goes_when_it_is_confirmed(walle, robots, carriers):
    sent = write_parcel(walle, DATA)
    assert read(robots, NOW)[0] == [sent]
    assert open_parcel(robots, sent, NOW) == DATA
    assert parcel.split_parcel(sent.text)[2] == "the plan"
    assert waiting(walle) == []
    confirm(robots, sent, NOW)
    assert carriers["first"].files == {}


def test_the_carrier_never_sees_what_is_in_a_parcel(walle, carriers):
    write_parcel(walle, DATA)
    assert not any(DATA[:64] in data for data in carriers["first"].files.values())


@pytest.mark.parametrize("change", ["cut", "swapped", "another"])
def test_a_parcel_that_was_changed_on_the_way_is_refused(
    change, walle, robots, carriers
):
    sent = write_parcel(walle, DATA)
    files = carriers["first"].files
    [place] = [one for one in files if one[1].startswith(parcel.START)]
    files[place] = {
        "cut": files[place][:-1],
        "swapped": files[place][:-1] + bytes([files[place][-1] ^ 1]),
        "another": parcel.seal_parcel(b"x" * len(DATA), robots.key.verify_key),
    }[change]
    with pytest.raises(Refused, match="no carrier gave the file parcel--"):
        open_parcel(robots, sent, NOW)


def test_a_message_stays_until_its_parcel_is_gone(walle, robots, carriers, monkeypatch):
    files, remove = carriers["first"].files, carriers["first"].remove

    def fail_for_parcels(box, name):
        if name.startswith(parcel.START):
            raise CarrierDown("the disk is slow")
        remove(box, name)

    sent = write_parcel(walle, DATA)
    with monkeypatch.context() as slow:
        slow.setattr(carriers["first"], "remove", fail_for_parcels)
        confirm(robots, sent, NOW)
        assert read(robots, NOW)[0] == []
        assert len(files) == 2
    assert read(robots, NOW)[0] == []
    assert files == {}


def test_a_message_never_arrives_before_its_parcel(walle, robots, carriers):
    put = carriers["first"].put

    def fail_for_messages(box, name, data):
        if not name.startswith(parcel.START):
            raise CarrierDown("switched off")
        put(box, name, data)

    carriers["first"].put, carriers["second"].down = fail_for_messages, True
    sent = write_parcel(walle, DATA)
    assert [name for _, name in carriers["first"].files] == [
        parcel.parcel_name(name) for name in waiting(walle) if "." not in name
    ]
    assert read(robots, NOW)[0] == []
    carriers["first"].put = put
    deliver(walle, NOW)
    assert open_parcel(robots, sent, NOW) == DATA
    assert waiting(walle) == []


def test_a_parcel_over_the_limit_is_refused_and_leaves_nothing(walle, monkeypatch):
    monkeypatch.setattr(parcel, "MOST_PARCEL", 10)
    with pytest.raises(Refused, match="64 MiB"):
        write_parcel(walle, DATA)
    assert waiting(walle) == []


def test_a_parcel_for_nobody_on_the_list_does_not_stay_on_the_disk(walle):
    with pytest.raises(Refused):
        send_parcel(walle, "nobody", ("", DATA), NOW, NOW + DAY)
    deliver(walle, NOW)
    assert waiting(walle) == []


def test_a_message_of_the_kind_parcel_has_to_name_one(walle):
    with pytest.raises(Refused, match="does not name its parcel"):
        send(walle, "robots", "parcel", "hello", NOW, NOW + DAY)


def test_a_file_that_opens_with_no_key_goes_only_where_the_reader_owns_the_folder(
    robots, carriers, caplog
):
    name = f"robots-{bytes(robots.key.verify_key).hex()[:16]}-junk"
    carriers["first"].files[BOX, name] = b"junk"
    read(robots, NOW)
    assert (BOX, name) in carriers["first"].files
    carriers["first"].clears = True
    read(replace(robots, carriers=carriers), NOW)
    assert carriers["first"].files == {}
    assert "the seal does not open" in caplog.text
