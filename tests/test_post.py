import logging
from dataclasses import replace

import pytest
from nacl.signing import SigningKey

from dosentelefon import outbox
from dosentelefon.device import file_name, load_list
from dosentelefon.envelope import MOST_BYTES, seal
from dosentelefon.errors import CarrierDown, Refused
from dosentelefon.inbox import confirm, open_message, read
from dosentelefon.outbox import deliver, send
from tests.samples import BOX, DAY, NOW, TEXT, junk_name, write


def state_of(device):
    return (device.folder / "seen").read_bytes()


def test_a_message_comes_again_until_it_is_confirmed(walle, robots, carriers):
    sent = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW)[0] == read(robots, NOW)[0] == [sent]
    confirm(robots, sent, NOW)
    assert read(robots, NOW) == ([], {})
    assert carriers["first"].files == {}


def test_a_carrier_without_removes_fails_before_anything_is_confirmed(
    walle, robots, carriers
):
    sent = write(walle, "robots", TEXT, NOW)
    del carriers["first"].removes
    with pytest.raises(AttributeError):
        confirm(robots, sent, NOW)
    assert read(robots, NOW)[0] == [sent]


def test_a_message_seen_before_is_refused(walle, robots, carriers, caplog):
    sent = write(walle, "robots", TEXT, NOW)
    stored = dict(carriers["first"].files)
    confirm(robots, sent, NOW)
    carriers["first"].files.update(stored)
    assert read(robots, NOW)[0] == []
    assert "the id was seen before" in caplog.text


def test_a_copy_of_another_message_in_its_place_goes_with_a_message(
    walle, robots, carriers
):
    first, other = (write(walle, "robots", text, NOW) for text in ("one", "two"))
    files, key = carriers["first"].files, robots.key.verify_key
    names = [(BOX, file_name(one, key)) for one in (first, other)]
    files[names[0]] = files[names[1]]
    confirm(robots, first, NOW)
    assert list(files) == names[1:]


def test_an_id_another_sender_used_takes_no_message_away(
    devices, walle, robots, carriers
):
    hermes = replace(devices["hermes"], carriers=carriers)
    sent = write(walle, "robots", TEXT, NOW)
    copied = replace(sent, sender="hermes", text="mine")
    robots_key = robots.key.verify_key
    carriers["first"].files["hermes-robots", file_name(copied, robots_key)] = seal(
        copied, hermes.key, robots_key
    )
    assert read(robots, NOW)[0] == [copied, sent]
    confirm(robots, copied, NOW)
    assert read(robots, NOW)[0] == [sent]


def test_a_waiting_message_survives_a_clock_that_runs_ahead_for_a_while(
    walle, robots, carriers
):
    carriers["first"].down = carriers["second"].down = True
    sent = write(walle, "robots", TEXT, NOW)
    carriers["first"].down = False
    deliver(walle, NOW + DAY)
    assert carriers["first"].files == {}
    deliver(walle, NOW)
    assert read(robots, NOW)[0] == [sent]


def test_the_id_in_the_file_name_counts_for_nothing(walle, robots, carriers):
    sent = write(walle, "robots", TEXT, NOW)
    [stored] = carriers["first"].files.values()
    carriers["first"].files[BOX, junk_name(robots, 9)] = stored
    assert read(robots, NOW)[0] == [sent]


def test_a_repeat_after_the_clock_was_set_back_is_refused(walle, robots, carriers):
    first = write(walle, "robots", TEXT, NOW)
    stored = dict(carriers["first"].files)
    confirm(robots, first, NOW)
    confirm(robots, write(walle, "robots", TEXT, NOW + 2 * DAY), NOW + 2 * DAY)
    carriers["first"].files.update(stored)
    assert read(robots, NOW)[0] == []


def test_a_confirm_with_a_clock_that_runs_ahead_blocks_no_later_message(walle, robots):
    confirm(robots, write(walle, "robots", TEXT, NOW), NOW + 30 * DAY)
    later = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW)[0] == [later]


def test_a_removed_message_is_reported_as_a_gap(walle, robots, carriers):
    sent = [write(walle, "robots", str(count), NOW) for count in range(1, 7)]
    for lost in (sent[0], sent[2], sent[3]):
        del carriers["first"].files[BOX, file_name(lost, robots.key.verify_key)]
    messages, gaps = read(robots, NOW)
    assert [message.number for message in messages] == [2, 5, 6]
    assert gaps == {"walle": [(1, 1), (3, 4)]}
    for message in messages:
        confirm(robots, message, NOW)
    assert read(robots, NOW)[1] == {"walle": [(1, 1), (3, 4)]}


def test_a_late_message_closes_its_gap(walle, robots, carriers):
    early = write(walle, "robots", TEXT, NOW)
    carriers["first"].down = True
    late = write(walle, "robots", TEXT, NOW)
    carriers["first"].down, carriers["second"].down = False, True
    last = write(walle, "robots", TEXT, NOW)
    messages, gaps = read(robots, NOW)
    assert (messages, gaps) == ([early, last], {"walle": [(2, 2)]})
    for message in messages:
        confirm(robots, message, NOW)
    carriers["second"].down = False
    assert read(robots, NOW) == ([late], {})


def test_a_crash_while_sending_uses_no_number_twice(walle, robots, monkeypatch):
    write_whole = outbox.write_whole

    def fail_after_the_first(path, data):
        write_whole(path, data)
        raise OSError("the power is gone")

    monkeypatch.setattr(outbox, "write_whole", fail_after_the_first)
    with pytest.raises(OSError, match="power"):
        write(walle, "robots", TEXT, NOW)
    monkeypatch.undo()
    sent = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW) == ([sent], {"walle": [(1, 1)]})


def test_a_gap_shows_also_when_the_message_after_it_expires_soon(
    walle, robots, carriers
):
    lost = write(walle, "robots", TEXT, NOW)
    del carriers["first"].files[BOX, file_name(lost, robots.key.verify_key)]
    short = send(walle, "robots", "message", TEXT, NOW, NOW + 60)
    deliver(walle, NOW)
    last = write(walle, "robots", TEXT, NOW + 100)
    assert read(robots, NOW) == ([short, last], {"walle": [(1, 1)]})


def test_a_device_with_another_key_sends_nothing(walle):
    with pytest.raises(Refused, match="key of this device"):
        write(replace(walle, key=SigningKey.generate()), "robots", TEXT, NOW)


def test_a_silent_carrier_is_asked_once(walle, carriers, monkeypatch):
    asked = []

    def fail(*place):
        asked.append(place)
        raise CarrierDown("switched off")

    for text in ("one", "two"):
        send(walle, "robots", "message", text, NOW, NOW + DAY)
    monkeypatch.setattr(carriers["first"], "put", fail)
    deliver(walle, NOW)
    assert len(asked) == 1


def test_only_the_user_opens_the_folder_of_a_device(walle):
    assert walle.folder.stat().st_mode & 0o077 == 0


def test_a_gap_is_told_no_longer_than_the_messages_after_it_live(
    walle, robots, carriers
):
    lost = write(walle, "robots", TEXT, NOW)
    del carriers["first"].files[BOX, file_name(lost, robots.key.verify_key)]
    confirm(robots, write(walle, "robots", TEXT, NOW), NOW)
    assert read(robots, NOW)[1] == {"walle": [(1, 1)]}
    later = write(walle, "robots", TEXT, NOW + DAY)
    confirm(robots, later, NOW + DAY)
    assert read(robots, NOW + DAY)[1] == {}


def forgeries(walle, keys):
    good = send(walle, "robots", "message", TEXT, NOW, NOW + DAY)
    robots_key = keys["robots"].verify_key
    yield "seal", seal(good, keys["walle"], keys["hermes"].verify_key)
    yield "signature", seal(good, SigningKey.generate(), robots_key)
    yield "signature", seal(replace(good, sender="hermes"), keys["hermes"], robots_key)
    yield (
        "names another sender",
        seal(replace(good, sender="hermes"), keys["walle"], robots_key),
    )
    yield (
        "another recipient",
        seal(replace(good, recipient="hermes"), keys["walle"], robots_key),
    )
    yield (
        "expired",
        seal(replace(good, time=NOW - DAY, expiry=NOW), keys["walle"], robots_key),
    )
    late = replace(good, time=NOW + DAY, expiry=NOW + 2 * DAY)
    yield "future", seal(late, keys["walle"], robots_key)
    yield "64 KiB", b"x" * (MOST_BYTES + 1)


def test_a_refused_message_changes_nothing_and_its_reason_is_logged(
    walle, robots, carriers, keys, caplog
):
    before = state_of(robots)
    for reason, sealed in forgeries(walle, keys):
        caplog.clear()
        carriers["first"].files = {(BOX, junk_name(robots, 1)): sealed}
        assert read(robots, NOW) == ([], {})
        [record] = caplog.records
        assert reason in record.getMessage()
        assert TEXT not in record.getMessage()
    assert state_of(robots) == before
    carriers["first"].files = {}
    deliver(walle, NOW)
    [good] = read(robots, NOW)[0]
    assert (good.number, good.text) == (1, TEXT)


def test_a_sender_who_is_not_on_the_list_is_refused(robots, message, keys):
    stranger = SigningKey.generate()
    sealed = seal(
        replace(message, sender="mallory"), stranger, keys["robots"].verify_key
    )
    with pytest.raises(Refused, match="not on the list"):
        open_message(robots, "mallory", sealed, NOW)


def test_a_message_of_walle_to_hermes_is_refused_on_both_sides(
    devices, walle, carriers, message, caplog
):
    with pytest.raises(Refused, match="walle may not write to hermes"):
        write(walle, "hermes", TEXT, NOW)
    hermes = replace(devices["hermes"], carriers=carriers)
    forced = seal(
        replace(message, recipient="hermes"), walle.key, hermes.key.verify_key
    )
    carriers["first"].files["hermes-walle", junk_name(hermes, 1)] = forced
    assert read(hermes, NOW)[0] == []
    assert "walle may not write to hermes" in caplog.text


def test_over_the_second_carrier_a_message_arrives_once(walle, robots, carriers):
    carriers["first"].down = True
    sent = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW)[0] == [sent]
    assert len(carriers["second"].files) == 1


def test_two_copies_on_two_carriers_arrive_once(walle, robots, carriers):
    carriers["first"].lose_answers = True
    sent = write(walle, "robots", TEXT, NOW)
    assert len(carriers["first"].files) == len(carriers["second"].files) == 1
    assert read(robots, NOW)[0] == [sent]
    confirm(robots, sent, NOW)
    assert carriers["first"].files == carriers["second"].files == {}


def test_a_message_waits_while_no_carrier_answers_and_a_restart_loses_none(
    walle, robots, carriers, owner
):
    carriers["first"].down = carriers["second"].down = True
    sent = [write(walle, "robots", text, NOW) for text in ("one", "two")]
    carriers["first"].down = carriers["second"].down = False
    restarted = replace(walle, role_list=load_list(walle.folder, owner.verify_key))
    sent.append(write(restarted, "robots", "three", NOW))
    assert read(robots, NOW) == (sent, {})
    assert [message.number for message in sent] == [1, 2, 3]
    assert list((walle.folder / "waiting").iterdir()) == []


def test_a_waiting_message_that_expired_is_dropped(walle, carriers, caplog):
    carriers["first"].down = carriers["second"].down = True
    write(walle, "robots", TEXT, NOW)
    carriers["first"].down = False
    deliver(walle, NOW + DAY)
    assert "expired" in caplog.text
    assert len(list((walle.folder / "waiting").iterdir())) == 1
    deliver(walle, NOW + 2 * DAY)
    assert carriers["first"].files == {}
    assert list((walle.folder / "waiting").iterdir()) == []


def test_a_carrier_that_is_not_set_up_here_is_named(walle, robots, carriers, caplog):
    sent = write(
        replace(walle, carriers={"second": carriers["second"]}), "robots", TEXT, NOW
    )
    assert read(robots, NOW)[0] == [sent]
    assert "first is not set up" in caplog.text


def test_a_refused_send_uses_no_number(walle):
    with pytest.raises(Refused, match="64 KiB"):
        write(walle, "robots", "x" * MOST_BYTES, NOW)
    with pytest.raises(Refused, match="not on the list"):
        write(walle, "mallory", TEXT, NOW)
    with pytest.raises(Refused) as caught:
        write(walle, TEXT, "robots", NOW)
    assert TEXT not in str(caught.value)
    assert write(walle, "robots", TEXT, NOW).number == 1


def test_a_role_can_leave_a_handover_note_for_itself(robots):
    note = send(robots, "robots", "handover", "read on here", NOW, NOW + DAY)
    deliver(robots, NOW)
    assert read(robots, NOW)[0] == [note]


def test_no_log_line_and_no_repr_shows_a_private_key_or_the_text(
    walle, robots, carriers, keys, caplog
):
    caplog.set_level(logging.DEBUG)
    carriers["first"].down = True
    sent = write(walle, "robots", TEXT, NOW)
    carriers["first"].files[BOX, junk_name(robots, 1)] = b"junk"
    carriers["first"].down = False
    messages = read(robots, NOW)[0]
    confirm(robots, sent, NOW)
    read(robots, NOW)
    shown = "\n".join(
        [caplog.text, repr(walle), repr(robots), str(walle), repr(messages), str(sent)]
    )
    assert "junk" not in shown
    assert TEXT not in shown
    for key in keys.values():
        assert bytes(key).hex() not in shown
        assert repr(bytes(key))[2:-1] not in shown
