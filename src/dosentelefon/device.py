import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from nacl.signing import SigningKey, VerifyKey

from dosentelefon.carrier import Carrier
from dosentelefon.envelope import Message
from dosentelefon.errors import Refused
from dosentelefon.files import write_whole
from dosentelefon.roles import Role, RoleList, find_role, key_name, open_list

LOG = logging.getLogger("dosentelefon")


@dataclass(frozen=True)
class Device:
    """
    Args:
        folder: made by set_up, used by one program at a time
        role: the role this device writes and reads as
        carriers: by the names the list of roles uses
    """

    folder: Path
    role: str
    key: SigningKey
    role_list: RoleList
    carriers: dict[str, Carrier]


def set_up(folder: Path, signed_list: bytes, operator_key: VerifyKey) -> RoleList:
    """
    Args:
        folder: must not exist yet; it will hold waiting messages in the clear
    """
    role_list = open_list(signed_list, operator_key)
    folder.mkdir(mode=0o700)
    (folder / "waiting").mkdir()
    write_whole(folder / "numbers", b"{}")
    write_whole(folder / "seen", b"{}")
    write_whole(folder / "list", signed_list)
    return role_list


def load_list(folder: Path, operator_key: VerifyKey) -> RoleList:
    return open_list((folder / "list").read_bytes(), operator_key)


def replace_list(folder: Path, signed_list: bytes, operator_key: VerifyKey) -> RoleList:
    new, used = open_list(signed_list, operator_key), load_list(folder, operator_key)
    if new.number <= used.number and new != used:
        raise Refused(f"the list has the number {new.number}, in use is {used.number}")
    write_whole(folder / "list", signed_list)
    return new


def own_role(device: Device, now: int) -> Role:
    role = find_role(device.role_list, device.role, now)
    if role.key != device.key.verify_key:
        raise Refused(
            f"the key of this device is not the one of {device.role} on the list"
        )
    return role


def carriers_of(device: Device, role: Role) -> Iterator[tuple[str, Carrier]]:
    for name in role.carriers:
        if name in device.carriers:
            yield name, device.carriers[name]
        else:
            LOG.warning("the carrier %s is not set up on this device", name)


def box_of(one: str, other: str) -> str:
    return "-".join(sorted((one, other)))


def name_start(role: str, key: VerifyKey) -> str:
    """
    Returns: how the file names of all messages to this role and key begin
    """
    return f"{role}-{key_name(key)[:16]}-"


def file_name(message: Message, recipient_key: VerifyKey) -> str:
    start = name_start(message.recipient, recipient_key)
    return f"{start}{message.number:016d}-{message.id}"
