import json
from collections.abc import Iterator
from time import monotonic

from dosentelefon.carrier import Carrier
from dosentelefon.device import (
    LOG,
    Device,
    box_of,
    carriers_of,
    file_name,
    name_start,
    own_role,
)
from dosentelefon.envelope import KEPT_AFTER_EXPIRY, Message, check_time, unseal
from dosentelefon.errors import CarrierDown, Refused
from dosentelefon.files import write_whole
from dosentelefon.roles import check_right, find_role, key_name

SECONDS = 60
MOST_TEXT = 4 * 1024 * 1024


def open_message(device: Device, sender: str, sealed: bytes, now: int) -> Message:
    """
    Args:
        sender: the role whose box held the message
    """
    message = unseal(sealed, find_role(device.role_list, sender, now).key, device.key)
    if message.sender != sender:
        raise Refused("the message names another sender")
    if message.recipient != device.role:
        raise Refused("the message is for another recipient")
    check_right(device.role_list, sender, device.role, now)
    return message


def known_from(seen: dict, device: Device, sender: str) -> dict:
    """
    Returns: what is known of this pair of keys; a new key starts from nothing
    """
    sender_key = device.role_list.roles[sender].key
    pair = f"{sender}-{key_name(sender_key)}-{key_name(device.key.verify_key)}"
    return seen.setdefault(pair, {"counted_to": 0, "clock": 0, "ids": {}})


def forget_expired(known: dict, clock: int) -> None:
    """
    Args:
        clock: a time the sender has signed, so a wrong clock here forgets nothing
    """
    known["clock"] = max(known["clock"], clock)
    for name, (number, expiry) in list(known["ids"].items()):
        if expiry <= known["clock"]:
            known["counted_to"] = max(known["counted_to"], number)
            del known["ids"][name]


def find_gaps(known: dict) -> list[tuple[int, int]]:
    gaps, last = [], known["counted_to"]
    for number in sorted(number for number, _ in known["ids"].values()):
        if number > last + 1:
            gaps.append((last + 1, number - 1))
        last = max(last, number)
    return gaps


def drop(carrier: Carrier, box: str, name: str) -> None:
    try:
        carrier.remove(box, name)
    except CarrierDown as reason:
        LOG.warning("%s stays in %s: %s", name, box, reason)


def read_box(
    device: Device, carrier: Carrier, sender: str, seen: dict, now: int
) -> Iterator[Message]:
    box = box_of(sender, device.role)
    start = name_start(device.role, device.key.verify_key)
    clock = known_from(seen, device, sender)["clock"]
    own = [known for pair, known in seen.items() if pair.startswith(f"{sender}-")]
    confirmed = {one for known in own for one in known["ids"]}
    end, name = monotonic() + SECONDS, f"{start}~"
    while names := carrier.list(box, start, name):
        for name in names:
            if monotonic() > end:
                raise CarrierDown("it is too slow")
            try:
                message = open_message(device, sender, carrier.fetch(box, name), now)
                repeated = message.id in confirmed
                if repeated or message.expiry + KEPT_AFTER_EXPIRY <= now:
                    drop(carrier, box, name)
                if repeated:
                    raise Refused("the id was seen before")
                check_time(message, now)
                if message.expiry <= clock:
                    raise Refused("the message has expired")
            except Refused as reason:
                LOG.warning("refused: %s in %s: %s", name, box, reason)
            else:
                yield message


def read(
    device: Device, now: int
) -> tuple[list[Message], dict[str, list[tuple[int, int]]]]:
    """
    Returns: the messages by sender and number, each again until confirm is called for
        it, and per sender the first and the last number of each missing stretch
    """
    me = own_role(device, now)
    seen = json.loads((device.folder / "seen").read_bytes())
    known_of = {
        name: known_from(seen, device, name)
        for name, role in device.role_list.roles.items()
        if device.role in role.may_write_to or name in me.may_write_to
    }
    found = {}
    for carrier_name, carrier in carriers_of(device, me):
        for sender in known_of:
            size = 0
            try:
                for message in read_box(device, carrier, sender, seen, now):
                    found.setdefault((sender, message.id), message)
                    size += len(message.text)
                    if size > MOST_TEXT:
                        break
            except CarrierDown as reason:
                LOG.warning(
                    "the carrier %s stopped at %s: %s", carrier_name, sender, reason
                )
    messages = sorted(
        found.values(), key=lambda message: (message.sender, message.number)
    )
    for message in messages:
        ids = known_of[message.sender]["ids"]
        ids[message.id] = [message.number, message.expiry]
    gaps = {sender: find_gaps(known) for sender, known in known_of.items()}
    return messages, {sender: missing for sender, missing in gaps.items() if missing}


def confirm(device: Device, message: Message, now: int) -> None:
    """
    Args:
        device: the one, with the same list, that read was called with
        message: one that read returned and that has been dealt with
    """
    me = own_role(device, now)
    seen = json.loads((device.folder / "seen").read_bytes())
    known = known_from(seen, device, message.sender)
    known["ids"][message.id] = [message.number, message.expiry]
    forget_expired(known, message.time)
    write_whole(device.folder / "seen", json.dumps(seen).encode())
    box = box_of(message.sender, message.recipient)
    for _, carrier in carriers_of(device, me):
        drop(carrier, box, file_name(message, me.key))
