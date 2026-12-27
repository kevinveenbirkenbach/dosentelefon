from argparse import Namespace

from dosentelefon.command.lists import public_key
from dosentelefon.command.opened import open_device, set_up_device
from dosentelefon.command.outcome import Code
from dosentelefon.command.post import seconds_now, waiting_in
from dosentelefon.command.settings import load_settings
from dosentelefon.command.terminal import harmless, moment, say
from dosentelefon.device import Device, box_of, name_start, own_role
from dosentelefon.envelope import decode
from dosentelefon.errors import CarrierDown, Refused


def setup(arguments: Namespace) -> Code:
    settings = load_settings(arguments.settings)
    owner = public_key(arguments.owner, "--owner")
    now = seconds_now()
    device = set_up_device(settings, arguments.file.read_bytes(), owner, now)
    print(harmless(f"the folder {settings.folder} is ready"))
    tell_role(device, now)
    return Code.DONE


def tell_role(device: Device, now: int) -> bool:
    """
    Returns: whether the role of this device may be used now
    """
    print(f"list {device.role_list.number} is in use")
    role = device.role_list.roles.get(device.role)
    if role:
        word = "ends" if role.expiry > now else "has ended"
        print(f"the role {device.role} {word} at {moment(role.expiry)}")
    try:
        own_role(device, now)
    except Refused as reason:
        say(f"{reason}; ask the owner for a new list")
        return False
    return True


def tell_waiting(device: Device, now: int) -> None:
    paths = waiting_in(device.folder)
    print(f"waiting: {len(paths)}")
    for path in paths:
        message = decode(path.read_bytes())
        word = "lives until" if message.expiry > now else "expired at"
        print(
            f"  {message.kind} {message.number} to {message.recipient}, "
            f"{word} {moment(message.expiry)}"
        )


def places_of(device: Device) -> list[tuple[str, str]]:
    """
    Returns: the name of a carrier and a box on it, each this role reads or fills
    """
    roles = device.role_list.roles
    pairs = [
        (sender, recipient)
        for sender, role in roles.items()
        for recipient in role.may_write_to
        if device.role in (sender, recipient) and recipient in roles
    ]
    return sorted(
        {
            (carrier, box_of(sender, recipient))
            for sender, recipient in pairs
            for carrier in roles[recipient].carriers
        }
    )


def tell_carriers(device: Device) -> bool:
    """
    Returns: whether every carrier that is set up here answers
    """
    start = name_start(device.role, device.key.verify_key)
    good = True
    for name, box in places_of(device):
        if name not in device.carriers:
            word = "is not set up on this device"
        else:
            try:
                device.carriers[name].list(box, start, start)
                word = "answers"
            except CarrierDown as reason:
                word, good = f"does not answer: {reason}", False
        print(harmless(f"carrier {name}, folder {box}: {word}"))
    return good


def status(arguments: Namespace) -> Code:
    with open_device(load_settings(arguments.settings)) as device:
        now = seconds_now()
        may_be_used = tell_role(device, now)
        tell_waiting(device, now)
    answers = tell_carriers(device)
    if not may_be_used:
        return Code.REFUSED
    return Code.DONE if answers else Code.CARRIER_DOWN
