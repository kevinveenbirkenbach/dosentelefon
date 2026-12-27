import json
from argparse import Namespace
from datetime import UTC, date, datetime, time
from pathlib import Path

from nacl.exceptions import CryptoError
from nacl.signing import VerifyKey

from dosentelefon.command.entries import entries, read_toml
from dosentelefon.command.opened import SECONDS, locked, owner_of
from dosentelefon.command.outcome import Code, WrongUse
from dosentelefon.command.private import PUBLIC_KEY, load_key, write_key, write_new
from dosentelefon.command.settings import load_settings
from dosentelefon.command.terminal import moment
from dosentelefon.device import replace_list
from dosentelefon.roles import Role, RoleList, key_name, open_list, sign_list


def public_key(text: str, place: str) -> VerifyKey:
    wrong = WrongUse(
        f"{place} is no public key; take the 64 characters that keys new printed"
    )
    if not PUBLIC_KEY.fullmatch(text):
        raise wrong
    try:
        return VerifyKey(bytes.fromhex(text))
    except CryptoError:
        raise wrong from None


def seconds_of(ends: date, place: str) -> int:
    if not isinstance(ends, datetime):
        ends = datetime.combine(ends, time(), UTC)
    if ends.tzinfo is None:
        raise WrongUse(
            f"{place} has no time zone; write a day, such as 2030-12-31, or a time "
            "such as 2030-12-31T18:00:00Z"
        )
    return int(ends.timestamp())


def read_roles(path: Path) -> RoleList:
    text = path.read_bytes().decode(errors="replace")
    number, tables = entries(read_toml(text, path), str(path), number=int, roles=dict)
    entries(tables, f"{path}: roles", **dict.fromkeys(tables, dict))
    roles = {}
    for name, table in tables.items():
        place = f"{path}: roles.{name}"
        key, carriers, may_write_to, ends = entries(
            table, place, key=str, carriers=list, may_write_to=list, ends=date
        )
        if unknown := set(may_write_to) - set(tables):
            raise WrongUse(
                f"{place} may write to {', '.join(sorted(unknown))}, but no role on "
                "this list has that name; add it or correct it"
            )
        roles[name] = Role(
            public_key(key, f"{place}.key"),
            tuple(carriers),
            tuple(may_write_to),
            seconds_of(ends, f"{place}.ends"),
        )
    return RoleList(number, roles)


def make_keys(arguments: Namespace) -> Code:
    print(write_key(arguments.file))
    return Code.DONE


def sign(arguments: Namespace) -> Code:
    key = load_key(arguments.key)
    role_list = read_roles(arguments.file)
    signed = sign_list(role_list, key)
    open_list(signed, key.verify_key)
    write_new(arguments.out, signed)
    print(
        f"list {role_list.number} with {len(role_list.roles)} roles is signed; "
        f"the public key of its owner is {key_name(key.verify_key)}"
    )
    return Code.DONE


def as_toml(names: tuple[str, ...]) -> str:
    """
    Returns: the names as a TOML array in plain ASCII without control characters
    """
    return "".join(
        char if " " <= char <= "~" else f"\\U{ord(char):08x}"
        for char in json.dumps(names, ensure_ascii=False)
    )


def show(arguments: Namespace) -> Code:
    owner = public_key(arguments.owner, "--owner")
    role_list = open_list(arguments.file.read_bytes(), owner)
    print(f"number = {role_list.number}")
    if not role_list.roles:
        print("roles = {}")
    for name, role in role_list.roles.items():
        print(f"\n[roles.{name}]")
        print(f'key = "{key_name(role.key)}"')
        print(f"carriers = {as_toml(role.carriers)}")
        print(f"may_write_to = {as_toml(role.may_write_to)}")
        print(f"ends = {moment(role.expiry)}")
    return Code.DONE


def replace(arguments: Namespace) -> Code:
    folder = load_settings(arguments.settings).folder
    signed = arguments.file.read_bytes()
    with locked(folder, "lock", SECONDS):
        role_list = replace_list(folder, signed, owner_of(folder))
    print(f"list {role_list.number} is in use")
    return Code.DONE
