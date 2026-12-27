import traceback
from dataclasses import astuple, fields, replace
from functools import partial

import pytest
from nacl.public import SealedBox
from nacl.signing import SigningKey

from dosentelefon.envelope import (
    MOST_BYTES,
    Message,
    check_time,
    decode,
    encode,
    join_question,
    seal,
    signed_start,
    split_question,
    unseal,
)
from dosentelefon.errors import Refused
from tests.samples import DAY, NOW

OTHER_VALUES = {
    "version": 2,
    "id": "cd" * 16,
    "sender": "hermes",
    "recipient": "walle",
    "kind": "handover",
    "number": 2,
    "time": NOW + 1,
    "expiry": NOW + DAY + 1,
    "text": "the soup is off",
}


def raw_form(parts):
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def raw_parts(message):
    return [str(value).encode() for value in astuple(message)]


def test_a_sealed_message_opens_to_the_same_message(keys, message):
    sealed = seal(message, keys["walle"], keys["robots"].verify_key)
    assert unseal(sealed, keys["walle"].verify_key, keys["robots"]) == message
    assert message.text.encode() not in sealed


@pytest.mark.parametrize("name", [one.name for one in fields(Message)])
def test_the_signature_covers_every_field(name, keys, message):
    start = signed_start(keys["robots"].verify_key)
    signed = keys["walle"].sign(start + encode(message))
    changed = raw_parts(replace(message, **{name: OTHER_VALUES[name]}))
    box = SealedBox(keys["robots"].verify_key.to_curve25519_public_key())
    sealed = box.encrypt(signed.signature + start + raw_form(changed))
    with pytest.raises(Refused, match="signature"):
        unseal(sealed, keys["walle"].verify_key, keys["robots"])


def test_a_change_of_any_byte_is_refused(keys, message):
    sealed = seal(message, keys["walle"], keys["robots"].verify_key)
    for place in range(len(sealed)):
        changed = bytearray(sealed)
        changed[place] ^= 1
        with pytest.raises(Refused):
            unseal(bytes(changed), keys["walle"].verify_key, keys["robots"])


@pytest.mark.parametrize("length", [0, 1, 47, 48, 60, 111])
def test_a_cut_message_is_refused(length, keys, message):
    sealed = seal(message, keys["walle"], keys["robots"].verify_key)
    with pytest.raises(Refused):
        unseal(sealed[:length], keys["walle"].verify_key, keys["robots"])


def test_a_message_sealed_for_another_role_does_not_open(keys, message):
    sealed = seal(message, keys["walle"], keys["hermes"].verify_key)
    with pytest.raises(Refused, match="seal"):
        unseal(sealed, keys["walle"].verify_key, keys["robots"])


def test_a_message_opened_and_sealed_again_for_another_key_is_refused(keys, message):
    old, new = keys["robots"], SigningKey.generate()
    sealed = seal(message, keys["walle"], old.verify_key)
    signed = SealedBox(old.to_curve25519_private_key()).decrypt(sealed)
    again = SealedBox(new.verify_key.to_curve25519_public_key()).encrypt(signed)
    with pytest.raises(Refused, match="signed for another key"):
        unseal(again, keys["walle"].verify_key, new)


def test_a_signature_made_for_another_purpose_is_refused(keys, message):
    robots = keys["robots"]
    box = SealedBox(robots.verify_key.to_curve25519_public_key())
    start = b"something else" + bytes(robots.verify_key)
    with pytest.raises(Refused, match="signed for another"):
        unseal(
            box.encrypt(keys["walle"].sign(start + encode(message))),
            keys["walle"].verify_key,
            robots,
        )


def test_two_different_messages_never_share_their_bytes(message):
    split_elsewhere = [
        replace(message, sender="walle1", recipient="robots"),
        replace(message, sender="walle", recipient="1robots"),
        replace(message, number=11, time=NOW),
        replace(message, number=1, time=int(f"1{NOW}"), expiry=int(f"1{NOW}") + DAY),
        replace(message, text="1"),
        replace(message, text=""),
        *(
            replace(message, **{name: OTHER_VALUES[name]})
            for name in OTHER_VALUES
            if name != "version"
        ),
        message,
    ]
    assert len({encode(one) for one in split_elsewhere}) == len(set(split_elsewhere))


@pytest.mark.parametrize(
    "place, part", [(5, b"01"), (5, b"+1"), (5, b" 1"), (6, b"1_800_000_000")]
)
def test_a_number_written_another_way_is_refused(place, part, message):
    parts = raw_parts(message)
    parts[place] = part
    with pytest.raises(Refused, match="fixed byte form"):
        decode(raw_form(parts))


def test_bytes_that_are_no_message_are_refused(message):
    data = encode(message)
    for wrong in (data + b"x", data[:-1], data[:-20], b"", b"x" + data[1:]):
        with pytest.raises(Refused):
            decode(wrong)
    with pytest.raises(Refused, match="fixed byte form"):
        decode(raw_form([*raw_parts(message), b"more"]))
    with pytest.raises(Refused, match="fixed byte form"):
        decode(raw_form([*raw_parts(message)[:-1], b"\xff"]))


@pytest.mark.parametrize("kind", ["message", "receipt", "sign-of-life", "handover"])
def test_the_kinds_without_choices_travel(kind, message):
    assert decode(encode(replace(message, kind=kind))).kind == kind


def test_a_question_travels_with_its_choices(message):
    text = join_question("Tea?\nOr coffee?", ["tea", "coffee"])
    arrived = decode(encode(replace(message, kind="question", text=text)))
    assert split_question(arrived.text) == ("Tea?\nOr coffee?", ["tea", "coffee"])


@pytest.mark.parametrize(
    "question, choices",
    [("Tea?", ["tea\nand cake", "none"]), ("- Tea?", ["yes", "no"])],
)
def test_a_question_that_would_read_differently_is_refused(question, choices):
    with pytest.raises(Refused, match="line break"):
        join_question(question, choices)


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"version": 2}, "version"),
        ({"version": True}, "type"),
        ({"id": "AB" * 16}, "id"),
        ({"id": "ab"}, "id"),
        ({"sender": "../walle"}, "role name"),
        ({"recipient": "robots\n"}, "role name"),
        ({"kind": "order"}, "kind"),
        ({"kind": "question"}, "choices"),
        ({"number": 0}, "number"),
        ({"number": 10**16}, "number"),
        ({"number": "1"}, "type"),
        ({"expiry": NOW}, "expiry"),
        ({"expiry": NOW + 7 * DAY + 1}, "expiry"),
        ({"text": "\ud800"}, "Unicode"),
        ({"text": b"bytes"}, "type"),
        ({"text": "x" * (MOST_BYTES + 1)}, "64 KiB"),
    ],
)
def test_a_field_out_of_bounds_is_refused(change, reason, message):
    with pytest.raises(Refused, match=reason):
        encode(replace(message, **change))


def test_the_limit_counts_the_whole_sealed_message(keys, message):
    frame = len(
        seal(replace(message, text=""), keys["walle"], keys["robots"].verify_key)
    )
    fits = replace(message, text="x" * (MOST_BYTES - frame))
    sealed = seal(fits, keys["walle"], keys["robots"].verify_key)
    assert len(sealed) == MOST_BYTES
    assert unseal(sealed, keys["walle"].verify_key, keys["robots"]) == fits
    with pytest.raises(Refused, match="64 KiB"):
        seal(
            replace(fits, text=fits.text + "x"),
            keys["walle"],
            keys["robots"].verify_key,
        )


def test_too_much_data_is_refused_before_it_is_opened(keys):
    box = SealedBox(keys["robots"].verify_key.to_curve25519_public_key())
    sealed = box.encrypt(keys["walle"].sign(b"x" * MOST_BYTES))
    with pytest.raises(Refused, match="64 KiB"):
        unseal(sealed, keys["walle"].verify_key, keys["robots"])


def test_the_time_of_a_message_is_checked(message):
    check_time(message, NOW)
    check_time(message, message.expiry - 1)
    check_time(message, NOW - 300)
    with pytest.raises(Refused, match="expired"):
        check_time(message, message.expiry)
    with pytest.raises(Refused, match="future"):
        check_time(message, NOW - 301)


def refusals(message, keys):
    stranger = SigningKey.generate()
    robots, walle = keys["robots"], keys["walle"]
    good = seal(message, walle, robots.verify_key)
    box = SealedBox(robots.verify_key.to_curve25519_public_key())
    yield partial(unseal, good, stranger.verify_key, robots)
    yield partial(unseal, good, walle.verify_key, stranger)
    yield partial(unseal, good + b"x", walle.verify_key, robots)
    yield partial(unseal, b"x" * (MOST_BYTES + 1), walle.verify_key, robots)
    for part in (b"\xff" + message.text.encode(), message.text.encode() * MOST_BYTES):
        yield partial(decode, raw_form([*raw_parts(message)[:-1], part]))
    for place in (0, 5):
        parts = raw_parts(message)
        parts[place] = message.text.encode()
        sealed = box.encrypt(
            walle.sign(signed_start(robots.verify_key) + raw_form(parts))
        )
        yield partial(unseal, sealed, walle.verify_key, robots)
    for change in (
        {"kind": message.text},
        {"text": message.text + "\ud800"},
        {"kind": "question"},
    ):
        yield partial(seal, replace(message, **change), walle, robots.verify_key)
    yield partial(join_question, message.text, [message.text + "\n", "b"])


def test_no_refusal_shows_the_text_or_a_private_key(message, keys):
    shown = [repr(message), *map(repr, keys.values())]
    for refuse in refusals(message, keys):
        with pytest.raises(Refused) as caught:
            refuse()
        error = caught.value
        chain = [error, error.__cause__, error.__context__]
        shown += [str(vars(one)) + str(one) + repr(one) for one in chain if one]
        shown += traceback.TracebackException.from_exception(error).format()
    everything = "\n".join(shown)
    assert message.text not in everything
    for key in keys.values():
        assert bytes(key).hex() not in everything
        assert repr(bytes(key))[2:-1] not in everything
