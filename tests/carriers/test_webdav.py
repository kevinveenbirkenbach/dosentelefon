import socket
import ssl
import struct
import threading
import time
from math import inf
from types import SimpleNamespace

import pytest

from dosentelefon.carriers import webdav
from dosentelefon.carriers.webdav import WebdavCarrier, read_most
from dosentelefon.envelope import MOST_BYTES
from dosentelefon.errors import CarrierDown, NotGiven, Refused
from tests.carriers.webdav_server import PASSWORD, USER

HEAD = b"HTTP/1.1 %s\r\n"
CHUNKED = b"Transfer-Encoding: chunked\r\n\r\n"


@pytest.fixture
def hostile():
    listener = socket.create_server(("127.0.0.1", 0))

    def carrier_for(pieces, pause):
        def serve():
            peer, _ = listener.accept()
            with peer:
                try:
                    for piece in pieces:
                        peer.sendall(piece)
                        time.sleep(pause)
                    peer.shutdown(socket.SHUT_WR)
                    while peer.recv(65536):
                        pass
                except OSError:
                    pass

        threading.Thread(target=serve, daemon=True).start()
        port = listener.getsockname()[1]
        return WebdavCarrier(f"http://127.0.0.1:{port}/dav", USER, PASSWORD)

    yield carrier_for
    listener.close()


@pytest.mark.parametrize(
    "address", ["http://cloud.example/dav", "ftp://127.0.0.1/dav", "cloud.example/dav"]
)
def test_a_password_never_goes_out_without_https(address):
    with pytest.raises(ValueError, match="https"):
        WebdavCarrier(address, USER, PASSWORD)


@pytest.mark.parametrize("server", ["@cloud.example", ""])
def test_an_address_with_a_password_is_refused_without_showing_it(server):
    with pytest.raises(ValueError) as caught:
        WebdavCarrier(f"https://{USER}:{PASSWORD}{server}/dav", USER, PASSWORD)
    assert PASSWORD not in str(caught.value)


def test_a_wrong_password_counts_as_down_and_is_not_shown(webdav_place):
    address = f"http://{webdav_place.carrier._parts.netloc}/dav"
    carrier = WebdavCarrier(address, USER, "a-wrong-one")
    with pytest.raises(CarrierDown, match="401") as caught:
        carrier.list("robots-walle", "robots-", "robots-~")
    assert "a-wrong-one" not in str(caught.value) + repr(carrier)


@pytest.mark.parametrize("lookup", [0, 5])
def test_a_slow_lookup_and_many_silent_addresses_end_in_time(monkeypatch, lookup):
    def look_up(*_, **__):
        time.sleep(lookup)
        return [address] * 4

    with socket.create_server(("127.0.0.1", 0), backlog=0) as listener:
        place = listener.getsockname()
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", place)
        carrier = WebdavCarrier(f"http://127.0.0.1:{place[1]}/dav", USER, PASSWORD)
        full = [socket.socket() for _ in range(3)]
        for one in full:
            one.setblocking(False)
            one.connect_ex(place)
        monkeypatch.setattr(socket, "getaddrinfo", look_up)
        begin = time.monotonic()
        with pytest.raises(CarrierDown):
            carrier.until(begin + 2).list("robots-walle", "robots-", "robots-~")
        assert 1 < time.monotonic() - begin < 4
        for one in full:
            one.close()


def test_a_server_is_not_asked_once_the_time_is_over(webdav_place):
    late = webdav_place.carrier.until(time.monotonic())
    with pytest.raises(CarrierDown, match="time is over"):
        late.put("robots-walle", "robots-1", b"one")
    assert not list((webdav_place.root).iterdir())


@pytest.mark.parametrize("end", [inf, time.monotonic() + 3600])
def test_a_switched_off_server_counts_as_down(end):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    carrier = WebdavCarrier(f"http://127.0.0.1:{port}/dav", USER, PASSWORD)
    with pytest.raises(CarrierDown, match="ConnectionRefusedError"):
        carrier.until(end).put("robots-walle", "robots-1", b"one")


def test_the_login_does_not_follow_a_redirect(hostile):
    with socket.create_server(("127.0.0.1", 0)) as other:
        other.settimeout(0.2)
        target = b"Location: http://127.0.0.1:%d/\r\n" % other.getsockname()[1]
        head = HEAD % b"302 Found" + target + b"Content-Length: 0\r\n\r\n"
        with pytest.raises(Refused, match="302"):
            hostile([head], 0).fetch("robots-walle", "robots-1")
        with pytest.raises(TimeoutError):
            other.accept()


@pytest.mark.parametrize("length", [b"Content-Length: 9\r\n", b""])
def test_an_answer_that_was_cut_off_is_no_message(length, hostile):
    carrier = hostile([HEAD % b"200 OK" + length + b"\r\nhalf"], 0)
    with pytest.raises(NotGiven, match="cut off"):
        carrier.fetch("robots-walle", "robots-1")


def test_an_answer_over_the_limit_is_not_asked_for_nothing():
    asked = []

    def readinto(piece):
        asked.append(len(piece))
        return len(piece)

    assert len(read_most(SimpleNamespace(readinto=readinto), 10)) == 11
    assert asked == [11]


def test_an_answer_in_pieces_is_read_whole(hostile):
    pieces = [HEAD % b"200 OK" + b"Content-Length: 6\r\n\r\n", b"one", b"two"]
    assert hostile(pieces, 0.05).fetch("robots-walle", "robots-1") == b"onetwo"
    pieces = [HEAD % b"200 OK" + CHUNKED, b"3\r\none\r\n", b"3\r\ntwo\r\n0\r\n\r\n"]
    assert hostile(pieces, 0.05).fetch("robots-walle", "robots-1") == b"onetwo"


@pytest.mark.parametrize("size", [b"-1", b"fffffff"])
def test_an_endless_answer_is_not_read_to_its_end(size, hostile):
    sent = []

    def pieces():
        yield HEAD % b"200 OK" + CHUNKED + size + b"\r\n"
        for _ in range(500):
            sent.append(1)
            yield b"x" * MOST_BYTES

    with pytest.raises((Refused, CarrierDown)):
        hostile(pieces(), 0).fetch("robots-walle", "robots-1")
    assert len(sent) < 250


@pytest.mark.parametrize(
    "head",
    [
        b"Content-Type: message/rfc822\r\r" * 1050,
        (b"X: " + b"x" * 60_000 + b"\r\n") * 90,
    ],
)
def test_a_hostile_head_counts_as_down(head, hostile):
    carrier = hostile([HEAD % b"200 OK" + head + b"Content-Length: 0\r\n\r\n"], 0)
    with pytest.raises(CarrierDown):
        carrier.fetch("robots-walle", "robots-1")


def test_an_answer_that_is_no_http_names_its_reason(hostile):
    with pytest.raises(CarrierDown, match="BadStatusLine"):
        hostile([b"nonsense\r\n\r\n"], 0).fetch("robots-walle", "robots-1")


def test_an_answer_with_a_long_head_is_read(hostile):
    head = HEAD % b"200 OK" + b"X: " + b"x" * 20_000 + b"\r\n"
    carrier = hostile([head + b"Content-Length: 3\r\n\r\none"], 0)
    assert carrier.fetch("robots-walle", "robots-1") == b"one"


@pytest.mark.parametrize("early", [b"102 Processing", b"103 Early Hints"])
def test_an_answer_that_is_not_the_last_one_is_read_over(hostile, early):
    first = HEAD % early + b"Link: </a>; rel=preload\r\nContent-Length: 9\r\n\r\n"
    last = HEAD % b"200 OK" + b"Content-Length: 3\r\n\r\none"
    carrier = hostile([HEAD % b"100 Continue" + b"\r\n", first, first, last], 0.01)
    assert carrier.fetch("robots-walle", "robots-1") == b"one"


def test_answers_that_never_become_the_last_one_are_left_at_the_limit(hostile):
    pieces = [HEAD % b"103 Early Hints" + b"X: " + b"x" * 8000 + b"\r\n\r\n"] * 5
    last = HEAD % b"200 OK" + b"Content-Length: 3\r\n\r\none"
    with pytest.raises(CarrierDown, match="LineTooLong"):
        hostile([*pieces, last], 0).fetch("robots-walle", "robots-1")


def test_another_way_to_speak_is_no_answer(hostile):
    last = HEAD % b"200 OK" + b"Content-Length: 3\r\n\r\none"
    switched = hostile([HEAD % b"101 Switching Protocols" + b"\r\n", last], 0)
    with pytest.raises(NotGiven, match="101"):
        switched.fetch("robots-walle", "robots-1")


def test_a_server_that_drips_is_left_after_the_time_limit(hostile, monkeypatch):
    monkeypatch.setattr(webdav, "SECONDS", 0.3)
    pieces = [HEAD % b"200 OK" + b"Content-Length: 1000\r\n\r\n", *[b"x"] * 100]
    begin = time.monotonic()
    with pytest.raises(CarrierDown):
        hostile(pieces, 0.05).fetch("robots-walle", "robots-1")
    assert time.monotonic() - begin < 2


def test_a_limit_that_meets_an_ended_connection_prints_nothing(monkeypatch):
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        peer, _ = listener.accept()
        peer.recv(65536)
        peer.sendall(HEAD % b"200 OK" + b"Content-Length: 1000\r\n\r\n")
        time.sleep(0.1)
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        peer.close()

    def read_after_the_limit(answer, most):
        time.sleep(0.6)
        return read_most(answer, most)

    told = []
    monkeypatch.setattr(threading, "excepthook", told.append)
    monkeypatch.setattr(webdav, "SECONDS", 0.3)
    monkeypatch.setattr(webdav, "read_most", read_after_the_limit)
    threading.Thread(target=serve, daemon=True).start()
    address = f"http://127.0.0.1:{listener.getsockname()[1]}/dav"
    with listener, pytest.raises(CarrierDown):
        WebdavCarrier(address, USER, PASSWORD).fetch("robots-walle", "robots-1")
    assert told == []


@pytest.mark.parametrize(
    "body",
    [
        b"no listing at all",
        b'<?xml version="1.0" encoding="nonsense"?><a/>',
        b'<?xml version="1.0" encoding="utf-7"?><a/>',
    ],
)
def test_a_listing_that_does_not_read_counts_as_down(body, hostile):
    head = HEAD % b"207 Multi-Status" + b"Content-Length: %d\r\n\r\n" % len(body)
    with pytest.raises(CarrierDown, match="does not read"):
        hostile([head + body], 0).list("robots-walle", "robots-", "robots-~")


def test_a_listing_over_the_limit_counts_as_down(hostile, monkeypatch):
    monkeypatch.setattr(webdav, "MOST_LISTING", 100)
    head = HEAD % b"207 Multi-Status" + b"Content-Length: 101\r\n\r\n"
    with pytest.raises(CarrierDown, match="the listing is over"):
        hostile([head + b"x" * 101], 0).list("robots-walle", "robots-", "robots-~")


def test_a_listing_leads_to_no_place_outside_the_box(hostile):
    hrefs = [
        "/dav/robots-walle/",
        "/x/../../etc/robots-1",
        "/dav/robots-..%2F..%2Fetc",
        "",
    ]
    entries = "".join(
        f"<d:response><d:href>{one}</d:href></d:response>" for one in hrefs
    )
    body = f'<d:multistatus xmlns:d="DAV:">{entries}</d:multistatus>'.encode()
    head = HEAD % b"207 Multi-Status" + b"Content-Length: %d\r\n\r\n" % len(body)
    names = hostile([head + body], 0).list("robots-walle", "robots-", "robots-~")
    assert names == ["robots-1"]


def test_a_listing_with_an_endless_number_counts_as_down(hostile):
    body = b"<href>/dav/&#" + b"1" * 5000 + b";</href>"
    head = HEAD % b"207 Multi-Status" + b"Content-Length: %d\r\n\r\n" % len(body)
    with pytest.raises(CarrierDown, match="does not read"):
        hostile([head + body], 0).list("robots-walle", "robots-", "robots-~")


@pytest.mark.parametrize("length", [b"Content-Length: 99\r\n", b""])
def test_a_listing_that_was_cut_off_counts_as_down(length, hostile):
    body = b"\r\n<href>/dav/robots-walle/</href>"
    head = HEAD % b"207 Multi-Status" + length + body
    with pytest.raises(CarrierDown, match="cut off"):
        hostile([head], 0).list("robots-walle", "robots-", "robots-~")


def test_a_listing_is_not_blown_up_by_what_it_declares(hostile):
    href = "<href>/dav/robots-walle/robots-&b;</href>"
    body = f'<!DOCTYPE a [<!ENTITY b "1">]><a>{href}</a>'.encode()
    head = HEAD % b"207 Multi-Status" + b"Content-Length: %d\r\n\r\n" % len(body)
    assert hostile([head + body], 0).list("robots-walle", "robots-", "robots-~") == []


@pytest.mark.parametrize("piece", [b"<href ", b"<a:href>", b"<" + b"a" * 60, b" " * 60])
def test_a_long_hostile_listing_is_read_in_time(piece, hostile):
    body = b"<href>" + piece * (webdav.MOST_LISTING // len(piece) - 1) + b"<"
    head = HEAD % b"207 Multi-Status" + b"Content-Length: %d\r\n\r\n" % len(body)
    begin = time.monotonic()
    hostile([head + body], 0).list("robots-walle", "robots-", "robots-~")
    assert time.monotonic() - begin < 5


def test_an_https_address_is_spoken_to_with_tls():
    first = []
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def answer():
            peer, _ = listener.accept()
            with peer:
                first.append(peer.recv(1))

        thread = threading.Thread(target=answer)
        thread.start()
        address = f"https://127.0.0.1:{listener.getsockname()[1]}/dav"
        with pytest.raises(CarrierDown):
            WebdavCarrier(address, USER, PASSWORD).fetch("robots-walle", "robots-1")
        thread.join()
    assert first == [b"\x16"]


def test_a_head_made_for_the_mail_parser_is_read_like_any_other(hostile):
    head = b"Content-Type: multipart/mixed; boundary*=a; boundary*0=b\r\n"
    head += b"Content-Length: 3\r\n\r\n"
    carrier = hostile([HEAD % b"200 OK" + head + b"one"], 0)
    assert carrier.fetch("robots-walle", "robots-1") == b"one"


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (b"404 Not Found", Refused),
        (b"405 This is a folder", Refused),
        (b"501 This is a folder", Refused),
        (b"503 Busy", NotGiven),
    ],
)
def test_a_server_that_fails_is_told_from_a_file_that_is_gone(status, kind, hostile):
    carrier = hostile([HEAD % status + b"Content-Length: 0\r\n\r\n"], 0)
    with pytest.raises(Refused) as caught:
        carrier.fetch("robots-walle", "robots-1")
    assert caught.type is kind


def test_a_head_that_was_cut_off_is_no_answer(hostile):
    carrier = hostile([HEAD % b"200 OK" + b"Date: x\r\n"], 0)
    with pytest.raises(CarrierDown, match="HTTPException"):
        carrier.fetch("robots-walle", "robots-1")


def test_a_listing_without_a_length_that_stalls_is_not_taken_as_whole(
    hostile, monkeypatch
):
    monkeypatch.setattr(webdav, "SECONDS", 0.3)
    head = HEAD % b"207 Multi-Status" + b"\r\n<href>/dav/robots-walle/</href>"
    with pytest.raises(CarrierDown, match="too slow|no answer"):
        hostile([head, *[b" "] * 40], 0.05).list("robots-walle", "robots-", "robots-~")


def test_a_connection_that_is_cut_never_sends_in_the_clear():
    near, far = socket.socketpair()
    with (
        far,
        ssl.create_default_context().wrap_socket(
            near, do_handshake_on_connect=False, server_hostname="cloud.example.org"
        ) as connection,
    ):
        webdav.cut(connection)
        assert far.recv(1) == b""
        with pytest.raises(OSError):
            connection.unwrap()
