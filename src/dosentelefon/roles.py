import json
from dataclasses import dataclass

from nacl.exceptions import CryptoError
from nacl.signing import SigningKey, VerifyKey

from dosentelefon.envelope import MOST_BYTES, ROLE_NAME
from dosentelefon.errors import Refused

PURPOSE = b"dosentelefon list\n"


@dataclass(frozen=True)
class Role:
    key: VerifyKey
    carriers: tuple[str, ...]
    may_write_to: tuple[str, ...]
    expiry: int


@dataclass(frozen=True)
class RoleList:
    number: int
    roles: dict[str, Role]


def key_name(key: VerifyKey) -> str:
    return bytes(key).hex()


def encode_list(role_list: RoleList) -> bytes:
    """
    Returns: the one byte form that is signed
    """
    roles = {
        name: {
            "key": key_name(role.key),
            "carriers": role.carriers,
            "may_write_to": role.may_write_to,
            "expiry": role.expiry,
        }
        for name, role in role_list.roles.items()
    }
    body = {"number": role_list.number, "roles": roles}
    return PURPOSE + json.dumps(body, sort_keys=True, indent=1).encode()


def sign_list(role_list: RoleList, operator_key: SigningKey) -> bytes:
    return bytes(operator_key.sign(encode_list(role_list)))


def decode_list(data: bytes) -> RoleList:
    """
    Args:
        data: bytes whose signature has been checked
    """
    try:
        body = json.loads(data.removeprefix(PURPOSE))
        roles = {
            name: Role(
                VerifyKey(bytes.fromhex(entry["key"])),
                tuple(entry["carriers"]),
                tuple(entry["may_write_to"]),
                entry["expiry"],
            )
            for name, entry in body["roles"].items()
        }
        for role in roles.values():
            role.key.to_curve25519_public_key()
        role_list = RoleList(body["number"], roles)
    except (AttributeError, CryptoError, KeyError, TypeError, ValueError):
        raise Refused("the list is not in the fixed form") from None
    numbers = [role_list.number, *(role.expiry for role in roles.values())]
    if (
        any(type(number) is not int for number in numbers)
        or encode_list(role_list) != data
    ):
        raise Refused("the list is not in the fixed form")
    return role_list


def open_list(signed: bytes, operator_key: VerifyKey) -> RoleList:
    if len(signed) > MOST_BYTES:
        raise Refused("the list is over 64 KiB")
    try:
        data = operator_key.verify(signed)
    except CryptoError:
        raise Refused(
            "the signature of the list is not the one of the operator"
        ) from None
    role_list = decode_list(data)
    if not all(ROLE_NAME.fullmatch(name) for name in role_list.roles):
        raise Refused("the list has a name that is no role name")
    return role_list


def find_role(role_list: RoleList, name: str, now: int) -> Role:
    role = role_list.roles.get(name)
    if role is None:
        raise Refused("the role is not on the list")
    if role.expiry <= now:
        raise Refused(f"the role {name} has expired")
    return role


def check_right(role_list: RoleList, sender: str, recipient: str, now: int) -> None:
    if recipient not in find_role(role_list, sender, now).may_write_to:
        raise Refused(f"the role {sender} may not write to {recipient}")
