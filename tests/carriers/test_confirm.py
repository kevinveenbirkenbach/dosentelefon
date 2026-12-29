from dataclasses import replace

from dosentelefon.carriers.webdav import WebdavCarrier
from dosentelefon.command.settings import WatchedCarrier
from dosentelefon.device import file_name
from dosentelefon.envelope import seal
from dosentelefon.inbox import confirm, read
from dosentelefon.outbox import deliver, send
from tests.carriers._link_server import names_in
from tests.samples import DAY


def test_a_message_nobody_saw_does_not_go_with_the_one_of_the_same_name(
    pair, link_server, now, caplog
):
    owner, guest = pair
    first = send(guest, "robots", "message", "one", now, now + DAY)
    deliver(guest, now)
    assert read(owner, now)[0] == [first]
    key, second = owner.key.verify_key, replace(first, text="two")
    sealed = seal(second, guest.key, key)
    guest.carriers["first"].put("robots-walle", file_name(second, key), sealed)
    owner.carriers["first"]._until = 0
    confirm(owner, first, now)
    assert len(names_in(link_server)) == 2
    assert read(owner, now)[0] == []
    assert "the id was seen before" in caplog.text
    assert names_in(link_server) == []


def test_a_file_that_comes_after_the_look_of_confirm_stays(
    pair, link_server, now, monkeypatch
):
    owner, guest = pair
    first = send(guest, "robots", "message", "one", now, now + DAY)
    deliver(guest, now)
    carrier, key = owner.carriers["first"], owner.key.verify_key
    search, second = carrier.search, replace(first, text="two")

    def search_first(*words):
        try:
            return search(*words)
        finally:
            sealed = seal(second, guest.key, key)
            guest.carriers["first"].put("robots-walle", file_name(second, key), sealed)

    monkeypatch.setattr("dosentelefon.carriers.postbox.FRESH", 0)
    monkeypatch.setattr(carrier, "search", search_first)
    [before] = names_in(link_server)
    confirm(owner, first, now)
    [after] = names_in(link_server)
    assert after != before


def test_a_guest_who_can_remove_nothing_confirms_without_the_server(
    pair, now, monkeypatch
):
    owner, guest = pair
    sent = send(owner, "walle", "message", "one", now, now + DAY)
    deliver(owner, now)
    assert read(guest, now)[0] == [sent]
    asked = []
    monkeypatch.setattr(WebdavCarrier, "ask", lambda *words: asked.append(words))
    guest = replace(guest, carriers={"first": WatchedCarrier(guest.carriers["first"])})
    confirm(guest, sent, now)
    assert asked == []
