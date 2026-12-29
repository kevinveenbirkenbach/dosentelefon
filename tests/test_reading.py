import time
from dataclasses import replace

from dosentelefon import inbox
from dosentelefon.carrier import MOST_NAMES
from dosentelefon.device import file_name
from dosentelefon.envelope import seal
from dosentelefon.inbox import Scan, confirm, read, scan
from dosentelefon.outbox import deliver, send
from tests.samples import BOX, DAY, NOW, TEXT, junk_name, write


def test_files_that_never_count_do_not_hide_the_mail_behind_them(
    walle, robots, carriers
):
    message = send(walle, "robots", "message", TEXT, NOW, NOW + DAY)
    late = replace(message, time=NOW + 30 * DAY, expiry=NOW + 31 * DAY)
    sealed = seal(late, walle.key, robots.key.verify_key)
    files = carriers["first"].files
    files.update({(BOX, junk_name(robots, n)): sealed for n in range(MOST_NAMES + 50)})
    deliver(walle, NOW)
    assert read(robots, NOW)[0] == [message]


def test_the_newest_mail_comes_before_the_time_is_up(
    walle, robots, carriers, monkeypatch
):
    for _ in range(40):
        write(walle, "robots", TEXT, NOW - DAY)
    urgent = write(walle, "robots", TEXT, NOW)
    carriers["first"].pause = 0.02
    monkeypatch.setattr(inbox, "SECONDS", 0.1)
    assert read(robots, NOW)[0] == [urgent]


def test_one_read_holds_a_limited_amount_of_text(walle, robots, monkeypatch):
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT))
    sent = [write(walle, "robots", TEXT, NOW) for _ in range(5)]
    assert read(robots, NOW)[0] == sent[2:]
    for message in sent[2:]:
        confirm(robots, message, NOW)
    assert read(robots, NOW) == (sent[:2], {})


def test_the_clock_of_a_sender_does_not_run_away(walle, robots):
    for step in range(1, 12):
        message = write(walle, "robots", TEXT, NOW + 300 * step)
        if message in read(robots, NOW)[0]:
            confirm(robots, message, NOW)
    honest = send(walle, "robots", "message", TEXT, NOW, NOW + 1800)
    deliver(walle, NOW)
    assert honest in read(robots, NOW)[0]


def test_a_clock_that_runs_ahead_for_a_while_deletes_nothing(walle, robots):
    sent = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW + DAY)[0] == []
    assert read(robots, NOW)[0] == [sent]


def test_mail_comes_in_the_order_of_its_numbers(walle, robots, carriers):
    carriers["first"].down = True
    early = write(walle, "robots", TEXT, NOW)
    carriers["first"].down = False
    late = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW)[0] == [early, late]


def test_a_role_that_gets_no_answer_is_read_too(walle, robots, role_list):
    mute = replace(role_list.roles["robots"], may_write_to=())
    changed = replace(role_list, roles=role_list.roles | {"robots": mute})
    sent = write(walle, "robots", TEXT, NOW)
    assert read(replace(robots, role_list=changed), NOW)[0] == [sent]


def test_dead_files_are_removed_and_the_others_stay(walle, robots, carriers, caplog):
    write(walle, "robots", TEXT, NOW - 2 * DAY)
    seen = write(walle, "robots", TEXT, NOW)
    stored = dict(carriers["first"].files)
    confirm(robots, seen, NOW)
    fresh = write(walle, "robots", TEXT, NOW)
    carriers["first"].files.update(stored)
    carriers["first"].files[BOX, junk_name(robots, 0)] = b"junk"
    assert read(robots, NOW)[0] == [fresh]
    assert set(carriers["first"].files) == {
        (BOX, file_name(fresh, robots.key.verify_key)),
        (BOX, junk_name(robots, 0)),
    }
    assert "expired" in caplog.text


def test_a_carrier_that_keeps_dead_files_does_not_stop_the_reader(
    walle, robots, carriers
):
    first = write(walle, "robots", TEXT, NOW)
    confirm(replace(robots, carriers={}), first, NOW)
    second = write(walle, "robots", TEXT, NOW)
    carriers["first"].keeps_files = True
    assert read(robots, NOW)[0] == [second]


def test_a_slow_carrier_does_not_keep_the_next_one_waiting(
    walle, robots, carriers, monkeypatch
):
    monkeypatch.setattr(inbox, "SECONDS", 0.05)
    sent = write(
        replace(walle, carriers={"second": carriers["second"]}), "robots", TEXT, NOW
    )
    carriers["first"].files = {
        (BOX, junk_name(robots, number)): b"junk" for number in range(500)
    }
    carriers["first"].pause = 0.02
    begin = time.monotonic()
    assert read(robots, NOW)[0] == [sent]
    assert time.monotonic() - begin < 2


def test_a_sender_with_much_text_has_unread_messages_and_no_missing_ones(
    walle, robots, monkeypatch
):
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT))
    sent = [write(walle, "robots", TEXT, NOW) for _ in range(5)]
    found = scan(robots, NOW)
    assert found == Scan(sent[2:], {}, {"walle": [(1, 2)]})
    assert read(robots, NOW) == (sent[2:], {"walle": [(1, 2)]})


def test_a_message_that_is_gone_is_missing_as_soon_as_all_before_it_were_read(
    walle, robots, carriers, monkeypatch
):
    sent = [write(walle, "robots", TEXT, NOW) for _ in range(6)]
    for lost in (sent[0], sent[4]):
        del carriers["first"].files[BOX, file_name(lost, robots.key.verify_key)]
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT) - 1)
    found = scan(robots, NOW)
    assert (found.gaps, found.unread) == ({"walle": [(5, 5)]}, {"walle": [(1, 3)]})
    confirm(robots, sent[5], NOW)
    monkeypatch.setattr(inbox, "MOST_TEXT", 3 * len(TEXT))
    found = scan(robots, NOW)
    assert (found.gaps, found.unread) == ({"walle": [(1, 1), (5, 5)]}, {})


def test_copies_of_a_message_bring_no_reader_past_the_limit(
    walle, robots, carriers, monkeypatch
):
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT) - 1)
    old, new = (write(walle, "robots", TEXT, NOW) for _ in range(2))
    files = carriers["first"].files
    sealed = files[BOX, file_name(new, robots.key.verify_key)]
    files.update({(BOX, junk_name(robots, 900 + n)): sealed for n in range(20)})
    asked, fetch = [], carriers["first"].fetch
    monkeypatch.setattr(
        carriers["first"], "fetch", lambda *name: asked.append(name) or fetch(*name)
    )
    assert scan(robots, NOW) == Scan([new], {}, {"walle": [(old.number, old.number)]})
    assert len(asked) == 2


def test_a_second_carrier_with_the_same_messages_brings_no_older_ones(
    walle, robots, carriers, monkeypatch
):
    sent = [write(walle, "robots", TEXT, NOW) for _ in range(5)]
    carriers["second"].files.update(carriers["first"].files)
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT) - 1)
    assert scan(robots, NOW) == Scan(sent[3:], {}, {"walle": [(1, 3)]})


def test_a_message_is_no_copy_of_one_with_another_text_and_is_told(
    walle, robots, carriers, caplog
):
    sent = write(walle, "robots", TEXT, NOW)
    key = robots.key.verify_key
    carriers["second"].files.update(carriers["first"].files)
    assert read(robots, NOW)[0] == [sent]
    assert sent.id not in caplog.text
    sealed = seal(replace(sent, text="the soup is off"), walle.key, key)
    carriers["second"].files[BOX, file_name(sent, key)] = sealed
    assert read(robots, NOW)[0] == [sent]
    assert sent.id in caplog.text
    assert "soup" not in caplog.text


def test_of_two_messages_with_one_id_the_newer_comes_and_the_other_is_told(
    walle, robots, carriers
):
    old, new = (write(walle, "robots", TEXT, NOW) for _ in range(2))
    same = replace(old, id=new.id)
    name = file_name(old, robots.key.verify_key)
    sealed = seal(same, walle.key, robots.key.verify_key)
    carriers["first"].files[BOX, name] = sealed
    assert scan(robots, NOW) == Scan([new], {"walle": [(old.number, old.number)]}, {})


def test_copies_of_an_old_message_leave_numbers_behind_the_limit_unread(
    walle, robots, carriers, monkeypatch
):
    one, two, three = (write(walle, "robots", TEXT, NOW) for _ in range(3))
    files = carriers["first"].files
    files[BOX, junk_name(robots, 901)] = files[
        BOX, file_name(three, robots.key.verify_key)
    ]
    files[BOX, junk_name(robots, 900)] = files[
        BOX, file_name(one, robots.key.verify_key)
    ]
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT) - 1)
    assert scan(robots, NOW) == Scan(
        [one, three], {}, {"walle": [(two.number, two.number)]}
    )
    assert read(robots, NOW) == ([one, three], {"walle": [(two.number, two.number)]})


def test_copy_at_a_higher_file_name_splits_missing_and_unread_by_position(
    walle, robots, carriers, monkeypatch
):
    sent = [write(walle, "robots", TEXT, NOW) for _ in range(5)]
    files = carriers["first"].files
    prefix = file_name(sent[1], robots.key.verify_key).rsplit("-", 1)[0]
    del files[BOX, file_name(sent[3], robots.key.verify_key)]
    files[BOX, f"{prefix}-{'z' * 32}"] = files[
        BOX, file_name(sent[0], robots.key.verify_key)
    ]
    monkeypatch.setattr(inbox, "MOST_TEXT", 3 * len(TEXT) - 1)
    found = scan(robots, NOW)
    assert (found.gaps, found.unread) == ({"walle": [(4, 4)]}, {"walle": [(2, 2)]})

    del files[BOX, f"{prefix}-{'z' * 32}"]
    del files[BOX, file_name(sent[1], robots.key.verify_key)]
    files[BOX, f"{prefix}-"] = files[BOX, file_name(sent[0], robots.key.verify_key)]
    found = scan(robots, NOW)
    assert (found.gaps, found.unread) == ({"walle": [(2, 2), (4, 4)]}, {})


def test_copy_above_all_numbered_file_names_leaves_every_gap_unread(
    walle, robots, carriers, monkeypatch
):
    one, two, three = (write(walle, "robots", TEXT, NOW) for _ in range(3))
    files = carriers["first"].files
    start = file_name(one, robots.key.verify_key).rsplit("-", 2)[0]
    files[BOX, f"{start}-zzz2"] = files[BOX, file_name(three, robots.key.verify_key)]
    files[BOX, f"{start}-zzz1"] = files[BOX, file_name(one, robots.key.verify_key)]
    monkeypatch.setattr(inbox, "MOST_TEXT", 2 * len(TEXT) - 1)
    assert scan(robots, NOW) == Scan(
        [one, three], {}, {"walle": [(two.number, two.number)]}
    )
