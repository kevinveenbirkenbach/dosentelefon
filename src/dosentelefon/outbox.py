import json
import secrets

from dosentelefon.carrier import FILE_NAME
from dosentelefon.device import LOG, Device, box_of, carriers_of, file_name, own_role
from dosentelefon.envelope import (
    KEPT_AFTER_EXPIRY,
    VERSION,
    Message,
    check_fields,
    check_time,
    decode,
    encode,
    seal,
)
from dosentelefon.errors import CarrierDown, Refused
from dosentelefon.files import write_whole
from dosentelefon.roles import check_right, find_role


def seal_for(device: Device, message: Message, now: int) -> bytes:
    check_fields(message)
    check_time(message, now)
    own_role(device, now)
    recipient = find_role(device.role_list, message.recipient, now)
    check_right(device.role_list, message.sender, message.recipient, now)
    return seal(message, device.key, recipient.key)


def send(
    device: Device, recipient: str, kind: str, text: str, now: int, expiry: int
) -> Message:
    """
    Returns: the message, which waits on disk until deliver hands it to a carrier
    """
    numbers = json.loads((device.folder / "numbers").read_bytes())
    number = numbers[recipient] + 1 if recipient in numbers else 1
    message = Message(
        VERSION,
        secrets.token_hex(16),
        device.role,
        recipient,
        kind,
        number,
        now,
        expiry,
        text,
    )
    seal_for(device, message, now)
    numbers[recipient] = number
    write_whole(device.folder / "numbers", json.dumps(numbers).encode())
    recipient_key = find_role(device.role_list, recipient, now).key
    name = file_name(message, recipient_key)
    write_whole(device.folder / "waiting" / name, encode(message))
    return message


def deliver(device: Device, now: int) -> None:
    silent = set()
    waiting = (device.folder / "waiting").iterdir()
    for path in sorted(path for path in waiting if FILE_NAME.fullmatch(path.name)):
        try:
            message = decode(path.read_bytes())
            if message.expiry + KEPT_AFTER_EXPIRY <= now:
                path.unlink()
            sealed = seal_for(device, message, now)
        except Refused as reason:
            LOG.warning("not delivered: %s: %s", path.name, reason)
            continue
        recipient = find_role(device.role_list, message.recipient, now)
        box = box_of(message.sender, message.recipient)
        for name, carrier in carriers_of(device, recipient):
            if (name, box) in silent:
                continue
            try:
                carrier.put(box, file_name(message, recipient.key), sealed)
            except CarrierDown as reason:
                LOG.warning("the carrier %s took nothing for %s: %s", name, box, reason)
                silent.add((name, box))
                continue
            path.unlink()
            break
