import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any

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
from dosentelefon.envelope import (
    KEPT_AFTER_EXPIRY,
    MOST_NUMBER,
    Message,
    check_time,
    digest_of,
    unseal,
)
from dosentelefon.errors import CarrierDown, NotGiven, Refused, Spoiled, Unsigned
from dosentelefon.files import write_whole
from dosentelefon.parcel import KIND, parcel_name, unseal_parcel
from dosentelefon.roles import check_right, find_role, key_name

SECONDS = 60
MOST_TEXT = 4 * 1024 * 1024

Stretches = list[tuple[int, int]]


@dataclass(frozen=True)
class Scan:
    """
    Args:
        messages: by sender and number, each again until confirm is called for it
        gaps: per sender the first and the last number of each missing stretch
        unread: per sender the same of each stretch behind the newest MOST_TEXT, which
            comes once the messages before it are confirmed
    """

    messages: list[Message]
    gaps: dict[str, Stretches]
    unread: dict[str, Stretches]


def open_message(device: Device, sender: str, sealed: bytes, now: int) -> Message:
    """
    Args:
        sender: the role whose box held the message
    """
    message = unseal(sealed, find_role(device.role_list, sender, now).key, device.key)
    if message.sender != sender:
        raise Spoiled("the message names another sender")
    if message.recipient != device.role:
        raise Spoiled("the message is for another recipient")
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


def find_gaps(known: dict) -> Stretches:
    gaps, last = [], known["counted_to"]
    for number in sorted(number for number, _ in known["ids"].values()):
        if number > last + 1:
            gaps.append((last + 1, number - 1))
        last = max(last, number)
    return gaps


def split_gaps(gaps: Stretches, begin: int) -> tuple[Stretches, Stretches]:
    """
    Args:
        begin: the first number from which on every carrier was read
    Returns:
        what is missing from there on, and what lies before it
    """
    missing = [(max(first, begin), last) for first, last in gaps if last >= begin]
    before = [(first, min(last, begin - 1)) for first, last in gaps if first < begin]
    return missing, before


def drop(carrier: Carrier, box: str, name: str) -> bool:
    """
    Returns: whether the carrier did it
    """
    try:
        carrier.remove(box, name)
    except CarrierDown as reason:
        LOG.warning("%s stays in %s: %s", name, box, reason)
        return False
    return True


def drop_all(device: Device, carrier: Carrier, message: Message) -> bool:
    """
    Returns: whether both went; a message stays as long as its parcel does
    """
    box = box_of(message.sender, message.recipient)
    name = file_name(message, device.key.verify_key)
    if message.kind == KIND and not drop(carrier, box, parcel_name(name)):
        return False
    return drop(carrier, box, name)


def confirmed_from(seen: dict, sender: str) -> set[str]:
    """
    Returns: the ids confirm was called for, under any key of the sender
    """
    own = [known for pair, known in seen.items() if pair.startswith(f"{sender}-")]
    return {one for known in own for one in known["ids"]}


def check_new(message: Message, confirmed: set[str], clock: int, now: int) -> None:
    if message.id in confirmed:
        raise Refused("the id was seen before")
    check_time(message, now)
    if message.expiry <= clock:
        raise Refused("the message has expired")


def refuse(
    carrier: Carrier, box: str, name: str, reason: Refused, newest: bool
) -> None:
    """
    Args:
        newest: whether the file is one of the last MOST_NAMES, which stay when
            only the signature is wrong, for a newer list may name its key
    """
    LOG.warning("refused: %s in %s: %s", name, box, reason)
    stays = newest and isinstance(reason, Unsigned)
    if carrier.clears and isinstance(reason, Spoiled) and not stays:
        drop(carrier, box, name)


def read_box(
    device: Device, carrier: Carrier, sender: str, seen: dict, now: int
) -> Iterator[tuple[str, Message]]:
    box = box_of(sender, device.role)
    start = name_start(device.role, device.key.verify_key)
    clock = known_from(seen, device, sender)["clock"]
    confirmed = confirmed_from(seen, sender)
    end, name, newest = monotonic() + SECONDS, f"{start}~", True
    while names := carrier.list(box, start, name):
        for name in names:
            if monotonic() > end:
                raise CarrierDown("it is too slow")
            try:
                message = open_message(device, sender, carrier.fetch(box, name), now)
                late = message.expiry + KEPT_AFTER_EXPIRY <= now
                over = late or message.id in confirmed
                if over and drop_all(device, carrier, message):
                    drop(carrier, box, name)
                check_new(message, confirmed, clock, now)
            except Refused as reason:
                refuse(carrier, box, name, reason, newest)
            else:
                yield name, message
        newest = False


def keep_newest(
    found: dict, sender: str, messages: Iterator[tuple[str, Message]]
) -> str:
    """
    Args:
        found: takes the messages of up to MOST_TEXT, a copy counts like any other
        messages: file name and message of one carrier, the newest name first
    Returns:
        the file name at which the limit was passed, empty when all were taken
    """
    size = 0
    for name, message in messages:
        if found.setdefault((sender, message.id), message) != message:
            LOG.warning("%s used the id %s for several messages", sender, message.id)
        size += len(message.text)
        if size > MOST_TEXT:
            return name
    return ""


def unread_boundary(start: str, stop_name: str) -> int:
    """
    Args:
        start: prefix of every canonical file name for this recipient
        stop_name: the file name at which a carrier stopped, empty when all were read
    Returns:
        the first number whose canonical file names all sort after stop_name,
        or 0 when all files were read
    """
    if not stop_name:
        return 0
    low, high = 1, MOST_NUMBER + 1
    while low < high:
        mid = (low + high) // 2
        if f"{start}{mid:016d}-" >= stop_name:
            high = mid
        else:
            low = mid + 1
    return low


def collect(
    device: Device, now: int
) -> tuple[list[Message], dict[str, Stretches], dict[str, int]]:
    """
    Returns: the messages by sender and number, and per sender the gaps and the first
        number from which on every carrier was read
    """
    me = own_role(device, now)
    start = name_start(device.role, device.key.verify_key)
    seen = json.loads((device.folder / "seen").read_bytes())
    known_of = {
        name: known_from(seen, device, name)
        for name, role in device.role_list.roles.items()
        if device.role in role.may_write_to or name in me.may_write_to
    }
    found, begins = {}, dict.fromkeys(known_of, 0)
    for carrier_name, carrier in carriers_of(device, me):
        for sender in known_of:
            try:
                box = read_box(device, carrier, sender, seen, now)
                stop_name = keep_newest(found, sender, box)
                begins[sender] = max(begins[sender], unread_boundary(start, stop_name))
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
    return messages, gaps, begins


def filled(stretches: dict[str, Stretches]) -> dict[str, Stretches]:
    return {sender: some for sender, some in stretches.items() if some}


def read(device: Device, now: int) -> tuple[list[Message], dict[str, Stretches]]:
    """
    Returns:
        the messages by sender and number, each again until confirm is called for it
        and per sender the first and the last number of each stretch not received
    """
    messages, gaps, _ = collect(device, now)
    return messages, filled(gaps)


def scan(device: Device, now: int) -> Scan:
    messages, gaps, begins = collect(device, now)
    parts = {sender: split_gaps(some, begins[sender]) for sender, some in gaps.items()}
    missing = {sender: part for sender, (part, _) in parts.items()}
    unread = {sender: part for sender, (_, part) in parts.items()}
    return Scan(messages, filled(missing), filled(unread))


def search_all(
    device: Device, box: str, name: str, opens: Callable[[bytes], Any], now: int
) -> Any:
    """
    Returns:
        what opens gives for the first file with this name
    Raises:
        CarrierDown when a carrier that may hold the file did not give it
    """
    kind = Refused
    for carrier_name, carrier in carriers_of(device, own_role(device, now)):
        try:
            return carrier.search(box, name, opens)
        except (CarrierDown, Refused) as reason:
            LOG.warning("no %s from the carrier %s: %s", name, carrier_name, reason)
            if isinstance(reason, (CarrierDown, NotGiven)):
                kind = CarrierDown
    raise kind(f"no carrier gave the file {name}")


def known_digest(message: Message, digest: str | None) -> str | None:
    """
    Args:
        message: one whose text may be gone
        digest: the sha256 of the text that is gone
    Returns:
        the sha256 of its text, None when nobody kept either
    """
    return digest or (digest_of(message.text) if message.text else None)


def is_same(message: Message, wanted: Message, digest: str | None) -> bool:
    """
    Args:
        wanted: one whose text may be gone
        digest: the sha256 of its text, None when nobody kept it
    """
    same_text = digest in (None, digest_of(message.text))
    return same_text and replace(message, text="") == replace(wanted, text="")


def open_same(
    device: Device, wanted: Message, digest: str | None, sealed: bytes, now: int
) -> Message:
    """
    Raises:
        Spoiled for a copy of a message that belongs under another name
        Refused for another message that the sender wrote for this name; read shows it
    """
    message = open_message(device, wanted.sender, sealed, now)
    key = device.key.verify_key
    if file_name(message, key) != file_name(wanted, key):
        raise Spoiled("this is a copy of another message")
    if not is_same(message, wanted, digest):
        raise Refused("this is another message than the one before; read again")
    return message


def read_again(
    device: Device, message: Message, now: int, digest: str | None = None
) -> Message:
    """
    Args:
        message: one that read returned, whose text may be gone
        digest: the sha256 of the text that is gone; without it any text will do
    Returns:
        the same one with its text
    """
    digest = known_digest(message, digest)
    box = box_of(message.sender, message.recipient)
    found = search_all(
        device,
        box,
        file_name(message, device.key.verify_key),
        lambda sealed: open_same(device, message, digest, sealed, now),
        now,
    )
    check_time(found, now)
    return found


def open_parcel(device: Device, message: Message, now: int) -> bytes:
    """
    Args:
        message: one of the kind parcel that read returned
    """
    return search_all(
        device,
        box_of(message.sender, message.recipient),
        parcel_name(file_name(message, device.key.verify_key)),
        lambda sealed: unseal_parcel(sealed, message.text, device.key),
        now,
    )


def has_to_stay(
    device: Device, carrier: Carrier, message: Message, digest: str, now: int
) -> bool:
    """
    Returns:
        whether what lies in the place of this message has to stay: another message is
        there, or nobody can tell now; the next read refuses it and says so
    """
    box = box_of(message.sender, message.recipient)
    name = file_name(message, device.key.verify_key)

    def opens(sealed: bytes) -> Message:
        found = open_message(device, message.sender, sealed, now)
        belongs = file_name(found, device.key.verify_key) == name
        if is_same(found, message, digest) or not belongs:
            raise Refused("this may go")
        return found

    try:
        carrier.search(box, name, opens)
    except (CarrierDown, NotGiven) as reason:
        LOG.warning("%s stays in %s: %s", name, box, reason)
    except Refused:
        return False
    else:
        LOG.warning("%s stays in %s: another message took its place", name, box)
    return True


def confirm(
    device: Device, message: Message, now: int, digest: str | None = None
) -> None:
    """
    Args:
        device: the one, with the same list, that read was called with
        message: one that read returned and that has been dealt with; its text may be
            gone
        digest: the sha256 of the text that is gone; without it any text goes
    """
    digest = known_digest(message, digest)
    me = own_role(device, now)
    carriers = [(one, one.removes) for _, one in carriers_of(device, me)]
    seen = json.loads((device.folder / "seen").read_bytes())
    known = known_from(seen, device, message.sender)
    known["ids"][message.id] = [message.number, message.expiry]
    forget_expired(known, message.time)
    write_whole(device.folder / "seen", json.dumps(seen).encode())
    for carrier, removes in carriers:
        looks = digest and removes
        if not looks or not has_to_stay(device, carrier, message, digest, now):
            drop_all(device, carrier, message)
