from dataclasses import replace
from types import SimpleNamespace

import pytest
from nacl.signing import SigningKey

from dosentelefon.carriers.postbox import FLAT, MARKER, PostboxCarrier, mark_of
from dosentelefon.carriers.webdav import Call, WebdavCarrier
from dosentelefon.command.settings import WatchedCarrier
from dosentelefon.device import file_name, name_start
from dosentelefon.envelope import seal
from dosentelefon.errors import CarrierDown, Refused, TooMany
from dosentelefon.inbox import Scan, confirm, open_parcel, read, read_again, scan
from dosentelefon.outbox import deliver, send, send_parcel
from dosentelefon.roles import key_name
from tests.carriers._link_server import names_in
from tests.carriers.webdav_server import Handler
from tests.samples import DAY

DATA = bytes(range(256)) * 4096


def with_new_key(device):
    """
    Returns: the device with a new key, and the list that names this key
    """
    key, roles = SigningKey.generate(), device.role_list.roles
    entry = replace(roles[device.role], key=key.verify_key)
    changed = replace(device.role_list, roles=roles | {device.role: entry})
    return replace(device, key=key, role_list=changed), changed


def test_a_guest_and_the_owner_talk_and_the_owner_clears(pair, link_server, now):
    owner, guest = pair
    order = send_parcel(owner, "walle", ("your order", DATA), now, now + DAY)
    deliver(owner, now)
    assert read(guest, now)[0] == [order]
    assert open_parcel(guest, order, now) == DATA
    confirm(guest, order, now)
    assert read(guest, now)[0] == []
    assert len(names_in(link_server)) == 2
    answer = send_parcel(guest, "robots", ("my package", DATA[::-1]), now, now + DAY)
    deliver(guest, now)
    assert read(owner, now)[0] == [answer]
    assert open_parcel(owner, answer, now) == DATA[::-1]
    confirm(owner, answer, now)
    assert len(names_in(link_server)) == 2


def test_a_name_tells_time_recipient_sender_and_a_hash_only(pair, link_server, now):
    owner, _ = pair
    send_parcel(owner, "walle", ("your order", DATA), now, now + DAY)
    deliver(owner, now)
    found = [FLAT.fullmatch(name) for name in names_in(link_server)]
    assert all(found)
    assert {one.group(2, 3) for one in found} == {("walle", "robots")}
    assert sorted(one.group(7) for one in found) == ["msg", "zip"]
    assert all(abs(int(one.group(1)) - now) < 60 for one in found)


@pytest.mark.parametrize("method", ["PUT", "GET", "DELETE", "PROPFIND", "MOVE"])
def test_the_links_of_the_test_server_allow_no_more_than_nextcloud(method, ends):
    _, guest = ends
    good = (200, 201, 207, 404)
    call = Call(method, "x", b"", {"Destination": "/dav/y"})
    adds = guest._adds.ask(call, 10)[0]
    reads = guest._reads.ask(call, 10)[0]
    assert (adds in good) == (method == "PUT")
    assert (reads in good) == (method in ("GET", "PROPFIND"))


def test_a_message_that_was_uploaded_twice_counts_once(pair, link_server, now):
    owner, guest = pair
    sent = send(guest, "robots", "message", "once", now, now + DAY)
    deliver(guest, now)
    [path] = link_server.root.iterdir()
    later = path.name.replace(path.name[:10], str(int(path.name[:10]) + 1), 1)
    path.with_name(later).write_bytes(path.read_bytes())
    owner.carriers["first"]._until = 0
    assert read(owner, now)[0] == [sent]
    confirm(owner, sent, now)
    assert names_in(link_server) == []


def lay(server, name, moments):
    """
    Args:
        name: of a message as the library says it
        moments: the times of the uploads its file then has, one copy for each
    """
    [path] = server.root.glob(f"*-{mark_of(name)}-*")
    data = path.read_bytes()
    path.unlink()
    for moment in moments:
        path.with_name(f"{moment}{path.name[10:]}").write_bytes(data)


@pytest.mark.parametrize("copied", [(0, 0, 0), (0, 1, 2)])
def test_copies_of_old_messages_make_no_message_missing(
    pair, link_server, now, monkeypatch, copied
):
    owner, guest = pair
    sent = [send(guest, "robots", "message", "text", now, now + DAY) for _ in range(6)]
    deliver(guest, now)
    for number, message in enumerate(sent):
        copies = [now + 41 + place for place, one in enumerate(copied) if one == number]
        name = file_name(message, owner.key.verify_key)
        lay(link_server, name, [now + 10 * number, *copies])
    with monkeypatch.context() as short:
        short.setattr("dosentelefon.inbox.MOST_TEXT", 3 * len("text") - 1)
        first = scan(owner, now)
    assert sent[5] in first.messages
    assert first.gaps == {}
    assert first.unread
    for message in first.messages:
        confirm(owner, message, now)
    rest = [message for message in sent if message not in first.messages]
    assert scan(owner, now) == Scan(rest, {}, {})


def test_mail_for_a_new_key_is_left_alone_by_a_device_with_the_old_one(
    pair, link_server, now
):
    old, guest = pair
    new, changed = with_new_key(old)
    guest = replace(guest, role_list=changed)
    sent = send_parcel(guest, "robots", ("the work", DATA), now, now + DAY)
    deliver(guest, now)
    assert read(old, now)[0] == []
    assert len(names_in(link_server)) == 2
    assert read(new, now)[0] == [sent]
    assert open_parcel(new, sent, now) == DATA


def test_a_copy_of_another_message_under_this_name_is_not_taken_for_it(
    pair, link_server, now, monkeypatch
):
    copy_first = SimpleNamespace(sample=lambda files, _: sorted(files, key=str))
    monkeypatch.setattr("secrets.SystemRandom", lambda: copy_first)
    owner, guest = pair
    sent = {
        data: send_parcel(guest, "robots", ("the work", data), now, now + DAY)
        for data in (b"one", b"two")
    }
    deliver(guest, now)
    start = name_start(owner.role, owner.key.verify_key)
    marks = {
        data: mark_of(f"{start}{message.number:016d}-{message.id}")
        for data, message in sent.items()
    }
    [other] = link_server.root.glob(f"*-{marks[b'two']}-*.msg")
    name = other.name.replace(marks[b"two"], marks[b"one"])
    other.with_name(f"{name[:-20]}{'0' * 16}.msg").write_bytes(other.read_bytes())
    wanted = sent[b"one"]
    assert read_again(owner, replace(wanted, text=""), now) == wanted


def test_junk_that_cannot_be_removed_does_not_hide_the_work(
    pair, link_server, now, monkeypatch
):
    def silent(*_):
        raise CarrierDown("no answer")

    owner, guest = pair
    sent = send_parcel(guest, "robots", ("the work", DATA), now, now + DAY)
    deliver(guest, now)
    [path] = link_server.root.glob("*.zip")
    for number in range(20):
        junk = path.name.replace(path.name[:10], f"{number:010d}", 1)
        path.with_name(junk).write_bytes(b"junk")
    monkeypatch.setattr(owner.carriers["first"]._reads, "delete", silent)
    assert open_parcel(owner, sent, now) == DATA


def test_what_nobody_on_the_list_signed_is_removed_by_the_owner_only(
    pair, link_server, now
):
    owner, guest = pair
    key = key_name(owner.key.verify_key)[:16]
    name = f"{now}-robots-walle-{key}-{'ab' * 8}-{'cd' * 8}.msg"
    (link_server.root / name).write_bytes(b"junk")
    read(guest, now)
    assert names_in(link_server) == [name]
    assert read(owner, now)[0] == []
    assert names_in(link_server) == []


def test_the_newest_mail_with_a_newer_key_waits_for_the_new_list(
    pair, link_server, now, monkeypatch
):
    owner, guest = pair
    guest, changed = with_new_key(guest)
    sent = [
        send(guest, "robots", "message", text, now, now + DAY)
        for text in ("one", "two")
    ]
    deliver(guest, now)
    assert read(owner, now)[0] == []
    assert read(replace(owner, role_list=changed), now)[0] == sent
    monkeypatch.setattr("dosentelefon.carrier.MOST_NAMES", 1)
    assert read(owner, now)[0] == []
    assert len(names_in(link_server)) == 1


def test_a_search_leaves_mail_with_a_newer_key_for_the_new_list(pair, now):
    owner, guest = pair
    guest, changed = with_new_key(guest)
    sent = send(guest, "robots", "message", "one", now, now + DAY)
    deliver(guest, now)
    with pytest.raises(Refused):
        read_again(owner, sent, now)
    assert read(replace(owner, role_list=changed), now)[0] == [sent]


def test_a_search_keeps_only_the_newest_files_with_a_foreign_signature(
    pair, link_server, now, monkeypatch
):
    owner, guest = pair
    stranger, _ = with_new_key(guest)
    sent = send(stranger, "robots", "message", "one", now, now + DAY)
    deliver(stranger, now)
    [name] = names_in(link_server)
    sealed = (link_server.root / name).read_bytes()
    for second in range(3):
        older = f"{1000000000 + second}{name[10:]}"
        (link_server.root / older).write_bytes(sealed)
    owner.carriers["first"]._until = 0
    monkeypatch.setattr("dosentelefon.carriers.postbox.MOST_NAMES", 1)
    with pytest.raises(Refused):
        read_again(owner, sent, now)
    assert names_in(link_server) == [name]


def test_a_search_leaves_a_message_with_another_text_for_the_next_read(pair, now):
    owner, guest = pair
    first = send(guest, "robots", "message", "one", now, now + DAY)
    second = replace(first, text="two")
    key = owner.key.verify_key
    sealed = seal(second, guest.key, key)
    guest.carriers["first"].put("robots-walle", file_name(second, key), sealed)
    with pytest.raises(Refused):
        read_again(owner, first, now)
    assert read(owner, now)[0] == [second]


def shadow(server, ending):
    """
    Returns: the name of junk that claims to be an earlier upload of the only such file
    """
    [path] = server.root.glob(f"*.{ending}")
    junk = path.with_name(path.name.replace(path.name[:10], "1000000000", 1))
    junk.write_bytes(b"junk")
    return junk.name


@pytest.mark.parametrize("sender", [0, 1])
def test_junk_under_the_name_of_a_message_takes_nothing_away(
    pair, link_server, now, sender
):
    one, other = pair[sender], pair[1 - sender]
    sent = send_parcel(one, other.role, ("the work", DATA), now, now + DAY)
    deliver(one, now)
    shadow(link_server, "msg")
    shadow(link_server, "zip")
    assert read(other, now)[0] == [sent]
    assert open_parcel(other, sent, now) == DATA
    assert read(other, now)[0] == [sent]
    confirm(other, sent, now)
    assert read(other, now)[0] == []


def test_a_parcel_goes_with_its_message_that_nobody_read_in_time(
    pair, link_server, now
):
    owner, guest = pair
    send_parcel(guest, "robots", ("too late", DATA), now, now + 60)
    deliver(guest, now)
    assert read(owner, now + 3 * DAY)[0] == []
    assert names_in(link_server) == []


def test_clean_goes_on_after_a_file_that_stays(ends, link_server, now):
    owner = ends[0]
    owner.found()
    locked = ["a.txt", "b.txt", "c.txt", "d.txt"]
    for name in (*locked, "e.txt"):
        (link_server.root / name).touch()
    link_server.locked.update(locked)
    told = {}
    assert not owner.clean(now, told.__setitem__)
    assert names_in(link_server) == [*locked, MARKER]
    assert "423" in told["a.txt"]


def test_clean_stops_once_the_server_went_silent(ends, link_server, now, monkeypatch):
    def silent(*_):
        raise CarrierDown("no answer")

    owner = ends[0]
    owner.found()
    for number in range(9):
        (link_server.root / f"{number}.txt").touch()
    monkeypatch.setattr(owner._reads, "delete", silent)
    told = {}
    with pytest.raises(CarrierDown):
        owner.clean(now, told.__setitem__)
    assert len(told) == 2


def test_an_answer_that_refuses_is_not_silence(ends, link_server, now, monkeypatch):
    owner = ends[0]
    owner.found()
    for number in range(6):
        (link_server.root / f"{number}.txt").touch()
    turns = iter([None, None, (423, b""), None, None, (204, b"")])

    def answer(*_):
        turn = next(turns)
        if turn is None:
            raise CarrierDown("no answer")
        return turn

    monkeypatch.setattr(owner._reads, "delete", answer)
    told = {}
    assert not owner.clean(now, told.__setitem__)
    assert len(told) == 6


def test_clean_ends_in_time_and_goes_on_the_next_time(
    ends, link_server, now, monkeypatch
):
    owner = ends[0]
    owner.found()
    (link_server.root / "a.txt").touch()
    with monkeypatch.context() as short:
        short.setattr("dosentelefon.carriers.postbox.PARCEL_SECONDS", -1)
        with pytest.raises(CarrierDown, match="too slow"):
            owner.clean(now, print)
    assert owner.clean(now, lambda *_: None)
    assert names_in(link_server) == [MARKER]


def test_many_files_of_one_name_do_not_close_the_postbox(ends, monkeypatch):
    guest = ends[1]
    for data in (b"one", b"two"):
        guest.put("robots-walle", "robots-1", data)
    monkeypatch.setattr("dosentelefon.carriers.postbox.SECONDS", -1)
    monkeypatch.setattr("dosentelefon.command.settings.PATIENCE", 0)
    watched = WatchedCarrier(guest)
    with pytest.raises(TooMany):
        watched.search("robots-walle", "robots-1", bytes)
    assert watched.list("robots-walle", "robots-", "robots-~")


def test_two_uploads_of_one_name_in_one_second_are_two_files(ends, link_server):
    guest = ends[1]
    for data in (b"one", b"two"):
        guest.put("robots-walle", "robots-1", data)
    names = names_in(link_server)
    assert len(names) == 2
    assert all(map(FLAT.fullmatch, names))


def test_a_folder_with_other_files_is_no_postbox_and_is_never_cleaned(
    ends, link_server, now
):
    owner = ends[0]
    (link_server.root / "photo.jpg").touch()
    with pytest.raises(Refused, match="no postbox"):
        owner.clean(now, print)
    with pytest.raises(Refused, match="other files"):
        owner.found()
    assert names_in(link_server) == ["photo.jpg"]


def test_clean_removes_old_foreign_and_misnamed_files_only(
    ends, link_server, now, caplog
):
    owner = ends[0]
    owner.found()
    mark = f"{'ab' * 8}-{'cd' * 8}-{'ef' * 8}"
    kept = [
        f"{now - 13 * DAY}-robots-walle-{mark}.zip",
        f"{now}-walle-robots-{mark}.msg",
        f"{now}-robots-unknown-{mark}.list",
    ]
    away = {
        f"{now - 14 * DAY}-robots-walle-{mark}.zip": "14 days",
        f"{now + DAY}-robots-walle-{mark}.msg": "future",
        "hello.txt": "its name",
        " blank & more ": "its name",
        f"{now}-robots-walle-{mark} (2).msg": "its name",
    }
    for name in (*kept, *away):
        (link_server.root / name).write_bytes(b"x")
    told = {}
    assert owner.clean(now, told.__setitem__)
    assert names_in(link_server) == sorted([*kept, MARKER])
    assert set(told) == set(away)
    assert caplog.text == ""
    assert all(reason in told[name] for name, reason in away.items())


@pytest.mark.parametrize("ahead", [-DAY, -600, 600, 30 * DAY])
def test_clean_keeps_current_mail_when_the_clock_of_the_host_is_wrong(
    ends, link_server, now, caplog, ahead
):
    owner = ends[0]
    owner.found()
    mark = f"{'ab' * 8}-{'cd' * 8}-{'ef' * 8}"
    current = f"{now}-robots-walle-{mark}.msg"
    old = f"{now - 60 * DAY}-robots-walle-{mark}.msg"
    late = f"{now + 60 * DAY}-robots-walle-{mark}.msg"
    for name in (current, old, late):
        (link_server.root / name).write_bytes(b"x")
    assert owner.clean(now + ahead, lambda *_: None)
    assert names_in(link_server) == [current, MARKER]
    assert "seconds apart" in caplog.text


NO_TIMES = [
    "",
    "soon",
    "Tue, 29 Dec 2026 08:00:00 CET",
    "Tue, 29 Dec 99999999999999999999 08:00:00 GMT",
]


@pytest.fixture(params=NO_TIMES)
def no_time(request, monkeypatch):
    monkeypatch.setattr(Handler, "date_time_string", lambda _: request.param)


@pytest.mark.usefixtures("no_time")
def test_clean_keeps_what_lies_in_the_future_when_the_server_names_no_time(
    ends, link_server, now, caplog
):
    owner = ends[0]
    owner.found()
    mark = f"{'ab' * 8}-{'cd' * 8}-{'ef' * 8}"
    names = [f"{now + days * DAY}-robots-walle-{mark}.msg" for days in (-60, 0, 60)]
    for name in names:
        (link_server.root / name).write_bytes(b"x")
    assert owner.clean(now, lambda *_: None)
    assert names_in(link_server) == [*names[1:], MARKER]
    assert "names no time" in caplog.text


def test_a_link_that_ended_counts_as_a_carrier_that_is_down(link_server):
    base = f"http://127.0.0.1:{link_server.server_port}/gone"
    gone = WebdavCarrier(base, "anonymous", "")
    with pytest.raises(CarrierDown):
        PostboxCarrier(gone, gone, False).put("robots-walle", "robots-1", b"x")
    with pytest.raises(CarrierDown):
        PostboxCarrier(gone, gone, False).list("robots-walle", "robots-", "robots-~")
