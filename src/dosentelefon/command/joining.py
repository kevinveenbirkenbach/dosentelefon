import json
import secrets
import time
from argparse import Namespace
from collections.abc import Iterator
from dataclasses import replace
from errno import EEXIST
from pathlib import Path

from nacl.signing import SigningKey, VerifyKey

from dosentelefon.carrier import Carrier
from dosentelefon.carriers import joining
from dosentelefon.command.lists import public_key
from dosentelefon.command.opened import open_device, owner_of, set_up_device
from dosentelefon.command.outcome import Code, WrongUse
from dosentelefon.command.post import seconds_now
from dosentelefon.command.private import load_key, write_key, write_new
from dosentelefon.command.settings import Settings, WatchedCarrier, load_settings
from dosentelefon.command.terminal import harmless, say
from dosentelefon.device import Device, box_of, own_role, replace_list
from dosentelefon.envelope import ROLE_NAME
from dosentelefon.errors import CarrierDown, NotGiven, Refused, Spoiled
from dosentelefon.files import write_whole
from dosentelefon.inbox import drop
from dosentelefon.roles import Role, RoleList, key_name, sign_list

DAY = 24 * 3600
PAUSE = 10
NAMES = 150
TURN = 60
INVITED = "invited"
TEXTS = ("role", "word", "host", "host_key", "owner_key", "carrier", "adds", "reads")
SETTINGS = """role = {role}
folder = "device"
key_file = "role.key"

[carriers.{carrier}]
kind = "postbox"
adds = {adds}
reads = {reads}
"""


def owned_postbox(settings: Settings) -> tuple[str, WatchedCarrier]:
    owned = [(name, one) for name, one in settings.carriers.items() if one.clears]
    if len(owned) != 1:
        raise WrongUse(
            "the settings need exactly one carrier of the kind postbox with an "
            "address, a user and a password_file"
        )
    return owned[0]


def invite(arguments: Namespace) -> Code:
    settings = load_settings(arguments.settings)
    carrier, postbox = owned_postbox(settings)
    if not ROLE_NAME.fullmatch(carrier):
        raise WrongUse(f"join takes no carrier named {carrier}; use a-z, 0-9 and _")
    role, word = f"r{secrets.token_hex(8)}", secrets.token_hex(32)
    with open_device(settings) as device:
        now = seconds_now()
        if carrier not in own_role(device, now).carriers:
            raise WrongUse(
                f"the list does not give {device.role} the carrier {carrier}"
            )
        postbox.found()
        folder = device.folder / INVITED
        folder.mkdir(mode=0o700, exist_ok=True)
        keep_invitation(folder / role, word, now + arguments.lives)
        texts = (
            role,
            word,
            device.role,
            key_name(device.key.verify_key),
            key_name(owner_of(device.folder)),
            carrier,
            arguments.adds,
            arguments.reads,
        )
    print(json.dumps(dict(zip(TEXTS, texts, strict=True))))
    return Code.DONE


def keep_invitation(path: Path, word: str, expiry: int) -> None:
    write_whole(path, json.dumps({"word": word, "expiry": expiry}).encode())


def invited(device: Device, now: int) -> Iterator[tuple[str, str, int]]:
    """
    Returns:
        the role, the word and the expiry of each invitation that counts, also
        of a role on the list that did not get its list yet; the others go
    """
    folder = device.folder / INVITED
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if not ROLE_NAME.fullmatch(path.name):
            continue
        facts = json.loads(path.read_bytes())
        if facts["expiry"] <= now:
            path.unlink()
        else:
            yield path.name, facts["word"], facts["expiry"]


def in_turn(device: Device, listed: bool) -> list[tuple[str, str, int]]:
    """
    Args:
        listed: whether to return those on the list of the device or the others
    Returns:
        what invited does, in a random order, so that no guest always comes last
        behind others that stall
    """
    roles = device.role_list.roles
    found = [
        one for one in invited(device, seconds_now()) if (one[0] in roles) == listed
    ]
    return secrets.SystemRandom().sample(found, len(found))


def gives_names(carrier: WatchedCarrier) -> bool:
    """
    Returns: whether the names of all files came before other calls give up waiting
    """
    try:
        carrier.list_all(time.monotonic() + NAMES)
    except CarrierDown as reason:
        say(f"the carrier does not answer: {reason}")
        return False
    return True


def is_over(end: float) -> bool:
    """
    Args:
        end: by time.monotonic, when no other guest has a turn
    """
    over = time.monotonic() > end
    if over:
        say("admit took too long; call it again for the other guests")
    return over


def with_guest(role_list: RoleList, host: str, name: str, guest: Role) -> RoleList:
    """
    Returns: the next list, in which the guest and the host write to each other
    """
    own = role_list.roles[host]
    own = replace(own, may_write_to=(*own.may_write_to, name))
    return RoleList(role_list.number + 1, {**role_list.roles, host: own, name: guest})


def without_old(role_list: RoleList, now: int) -> RoleList:
    """
    Returns: the list without the roles that ended over a day ago
    """
    kept = {
        name: role for name, role in role_list.roles.items() if role.expiry + DAY > now
    }
    return RoleList(
        role_list.number,
        {
            name: replace(
                role,
                may_write_to=tuple(one for one in role.may_write_to if one in kept),
            )
            for name, role in kept.items()
        },
    )


def answered(device: Device, carrier: Carrier, name: str, word: str) -> set[VerifyKey]:
    """
    Returns: the key of each one who answered with the word
    """
    keys = set()

    def collect(sealed: bytes) -> None:
        try:
            key = joining.answer_of(sealed, device.key, name, word)
        except Spoiled as reason:
            say(f"somebody else answered for {name}: {reason}")
            raise
        if key in keys:
            raise Spoiled("this answer is a copy")
        keys.add(key)
        raise Refused("the next answer counts too")

    try:
        carrier.search(
            box_of(device.role, name), joining.join_name(device.role, name), collect
        )
    except NotGiven as reason:
        say(f"an answer for {name} does not open yet: {reason}")
        return set()
    except Refused:
        return keys


def take_in(device: Device, name: str, guest: Role, owner_key: SigningKey) -> Device:
    """
    Returns:
        the device with the next list, which counts before the guest gets it;
        the word of the invitation is used up
    """
    old = without_old(device.role_list, seconds_now())
    signed = sign_list(with_guest(old, device.role, name, guest), owner_key)
    used = replace_list(device.folder, signed, owner_key.verify_key)
    path = device.folder / INVITED / name
    keep_invitation(path, secrets.token_hex(32), guest.expiry)
    return replace(device, role_list=used)


def take_in_all(
    device: Device, carrier_name: str, owner_key: SigningKey
) -> tuple[Device, set[Code]]:
    """
    Returns:
        the device with each one on its list that answered alone, and why
        others are not
    """
    carrier, guests = device.carriers[carrier_name], in_turn(device, listed=False)
    if guests and not gives_names(carrier):
        return device, {Code.CARRIER_DOWN}
    end, troubles = time.monotonic() + TURN, set()
    carrier = carrier.until(end)
    for name, word, expiry in guests:
        if is_over(end):
            troubles.add(Code.CARRIER_DOWN)
            break
        asked = carrier.rested()
        try:
            keys = answered(device, asked, name, word)
            if len(keys) > 1:
                (device.folder / INVITED / name).unlink()
                say(f"several answered for {name}, so nobody joins; invite anew")
            elif keys:
                guest = Role(keys.pop(), (carrier_name,), (device.role,), expiry)
                device = take_in(device, name, guest, owner_key)
        except CarrierDown as reason:
            tell_down(name, reason)
            troubles.add(Code.CARRIER_DOWN)
        except Refused as reason:
            say(f"{name} cannot join: {reason}")
            troubles.add(Code.REFUSED)
        if asked.missed:
            troubles.add(Code.CARRIER_DOWN)
    return device, troubles


def hand_list(
    device: Device, carrier: Carrier, name: str, owner_key: SigningKey
) -> None:
    host, roles = device.role, device.role_list.roles
    own = replace(roles[host], may_write_to=(name,))
    small = RoleList(device.role_list.number, {name: roles[name], host: own})
    signed = sign_list(small, owner_key)
    joining.give_list(carrier, host, name, roles[name].key, signed)
    (device.folder / INVITED / name).unlink()
    drop(carrier, box_of(host, name), joining.join_name(host, name))


def hand_lists(
    device: Device, carrier: WatchedCarrier, owner_key: SigningKey
) -> tuple[int, bool]:
    """
    Returns:
        how many got the list they waited for, and whether the carrier did not
        answer or the time was over
    """
    end, joined, down = time.monotonic() + TURN, 0, False
    carrier = carrier.until(end)
    for name, _, _ in in_turn(device, listed=True):
        if is_over(end):
            return joined, True
        try:
            hand_list(device, carrier.rested(), name, owner_key)
        except CarrierDown as reason:
            tell_down(name, reason)
            down = True
            continue
        print(f"{name} joined")
        joined += 1
    return joined, down


def tell_down(name: str, reason: CarrierDown) -> None:
    say(f"the carrier does not answer for {name}: {reason}")


def admit(arguments: Namespace) -> Code:
    settings, owner_key = load_settings(arguments.settings), load_key(arguments.key)
    carrier_name, carrier = owned_postbox(settings)
    with open_device(settings) as device:
        if owner_key.verify_key != owner_of(device.folder):
            raise WrongUse(f"{arguments.key} is not the key of the owner of the list")
        own_role(device, seconds_now())
        device, troubles = take_in_all(device, carrier_name, owner_key)
        joined, down = hand_lists(device, carrier, owner_key)
    if down or Code.CARRIER_DOWN in troubles:
        return Code.CARRIER_DOWN
    if troubles:
        return Code.REFUSED
    return Code.DONE if joined else Code.NOTHING_NEW


def is_invitation(facts: object) -> bool:
    return (
        isinstance(facts, dict)
        and set(facts) == set(TEXTS)
        and all(type(text) is str for text in facts.values())
        and all(ROLE_NAME.fullmatch(facts[one]) for one in ("role", "host", "carrier"))
    )


def read_invitation(path: Path) -> dict[str, str]:
    try:
        facts = json.loads(path.read_bytes())
    except ValueError:
        facts = None
    if not is_invitation(facts):
        raise WrongUse(
            f"{path} is no invitation; save the whole line that invite printed"
        )
    return facts


def is_new(folder: Path) -> bool:
    return not folder.exists() or (folder.is_dir() and not any(folder.iterdir()))


def guest_settings(folder: Path, facts: dict[str, str]) -> Settings:
    """
    Args:
        folder: a new one, or the one of a join that did not come to its end
    """
    path = folder / "settings.toml"
    if is_new(folder):
        folder.mkdir(mode=0o700, exist_ok=True)
        write_key(folder / "role.key")
    if not path.exists() and (folder / "role.key").is_file():
        table = {name: json.dumps(facts[name]) for name in ("role", "adds", "reads")}
        write_new(path, SETTINGS.format(**table, carrier=facts["carrier"]).encode())
    settings = load_settings(path) if path.is_file() else None
    if not settings or settings.role != facts["role"] or settings.folder.exists():
        raise FileExistsError(EEXIST, "it is there already", str(folder))
    return settings


def wait_for_list(
    settings: Settings, facts: dict[str, str], owner: VerifyKey, seconds: int
) -> bytes:
    carrier, end = settings.carriers[facts["carrier"]], time.monotonic() + seconds
    while True:
        try:
            return joining.take_list(
                carrier.rested(), facts["host"], facts["role"], settings.key, owner
            )
        except (CarrierDown, Refused):
            if time.monotonic() >= end:
                raise Refused(
                    "the owner did not answer in time; call join once more to go on"
                ) from None
        time.sleep(PAUSE)


def join(arguments: Namespace) -> Code:
    facts = read_invitation(arguments.file)
    host_key = public_key(facts["host_key"], "host_key")
    owner = public_key(facts["owner_key"], "owner_key")
    folder = arguments.folder
    settings = guest_settings(folder, facts)
    carrier = settings.carriers[facts["carrier"]]
    invitation = joining.Invitation(
        facts["host"], host_key, facts["role"], facts["word"]
    )
    joining.ask_to_join(carrier, invitation, settings.key)
    signed = wait_for_list(settings, facts, owner, arguments.seconds)
    set_up_device(settings, signed, owner, seconds_now())
    print(harmless(f"joined; use --settings {folder / 'settings.toml'}"))
    return Code.DONE


def clean(arguments: Namespace) -> Code:
    _, carrier = owned_postbox(load_settings(arguments.settings))
    all_went = carrier.clean(
        seconds_now(), lambda name, why: print(harmless(f"{name}: {why}"))
    )
    return Code.DONE if all_went else Code.CARRIER_DOWN
