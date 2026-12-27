import time
from dataclasses import replace

from dosentelefon import inbox
from dosentelefon.carrier import MOST_NAMES
from dosentelefon.device import file_name
from dosentelefon.envelope import seal
from dosentelefon.inbox import confirm, read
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
