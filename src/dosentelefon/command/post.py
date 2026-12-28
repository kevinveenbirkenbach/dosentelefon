import json
import shlex
import shutil
import sys
import time
from argparse import Namespace
from dataclasses import asdict, dataclass
from pathlib import Path

from dosentelefon import inbox, outbox
from dosentelefon.carrier import FILE_NAME
from dosentelefon.command.opened import check_carriers, open_device
from dosentelefon.command.outcome import Code, WrongUse
from dosentelefon.command.private import write_new
from dosentelefon.command.settings import Settings, load_settings
from dosentelefon.command.terminal import drop_output, harmless, in_width, moment, say
from dosentelefon.device import Device
from dosentelefon.envelope import KEPT_AFTER_EXPIRY, MOST_BYTES, Message
from dosentelefon.errors import Refused
from dosentelefon.files import write_whole
from dosentelefon.parcel import KIND, MOST_PARCEL
from dosentelefon.roles import key_name


@dataclass(frozen=True)
class Found:
    """
    Args:
        gaps: per sender the first and the last number of each missing stretch
        complete: whether every carrier was read to its end
    """

    messages: list[Message]
    gaps: dict[str, list[tuple[int, int]]]
    complete: bool


def seconds_now() -> int:
    return int(time.time())


def waiting_in(folder: Path) -> list[Path]:
    paths = (folder / "waiting").iterdir()
    return sorted(path for path in paths if FILE_NAME.fullmatch(path.name))


def read_parcel(path: Path) -> bytes:
    """
    Returns: what the file holds, one byte more than a parcel may have at most
    """
    with path.open("rb") as file:
        return file.read(MOST_PARCEL + 1)


def send(arguments: Namespace) -> Code:
    settings = load_settings(arguments.settings)
    if sys.stdin is None:
        raise WrongUse("standard input is closed; give the text there")
    data = sys.stdin.buffer.read(MOST_BYTES + 1)
    if len(data) > MOST_BYTES:
        raise Refused("the text is over 64 KiB; send it in parts")
    try:
        text = data.decode()
    except UnicodeDecodeError:
        raise WrongUse("the text is not in UTF-8; convert it first") from None
    parcel = None if arguments.parcel is None else read_parcel(arguments.parcel)
    if (parcel is None) == (arguments.kind == KIND):
        raise WrongUse(f"--kind {KIND} and --parcel FILE belong together")
    with open_device(settings) as device:
        now = seconds_now()
        end = now + arguments.lives
        message = (
            outbox.send(device, arguments.role, arguments.kind, text, now, end)
            if parcel is None
            else outbox.send_parcel(device, arguments.role, (text, parcel), now, end)
        )
    try:
        print(message.id, flush=True)
    except OSError:
        drop_output(sys.stdout)
        say(f"message {message.id} waits, only its id could not be printed")
    return Code.DONE


def deliver(arguments: Namespace) -> Code:
    settings = load_settings(arguments.settings)
    with open_device(settings) as device:
        waiting = len(waiting_in(device.folder))
        outbox.deliver(device, seconds_now())
    carriers = settings.carriers.values()
    taken = sum(carrier.taken for carrier in carriers)
    print(f"handed over: {taken}, not handed over: {waiting - taken}")
    if taken == waiting:
        return Code.DONE
    down = any(carrier.down for carrier in carriers)
    return Code.CARRIER_DOWN if down else Code.REFUSED


def mark_of(device: Device, sender: str, id: str) -> str:
    """
    Returns: the name of a shown message, another one after a new key of either role
    """
    role = device.role_list.roles.get(sender)
    if role is None:
        raise Refused(f"the list has no role {sender}")
    pair = f"{key_name(role.key)}-{key_name(device.key.verify_key)}"
    return f"{sender}-{pair}-{id}"


def remember(device: Device, messages: list[Message], now: int) -> None:
    path = device.folder / "shown"
    shown = json.loads(path.read_bytes())
    for message in messages:
        facts = asdict(message)
        del facts["text"]
        shown[mark_of(device, message.sender, message.id)] = facts
    kept = {
        mark: facts
        for mark, facts in shown.items()
        if facts["expiry"] + KEPT_AFTER_EXPIRY > now
    }
    write_whole(path, json.dumps(kept).encode())


def look(settings: Settings) -> Found:
    with open_device(settings) as device:
        now = seconds_now()
        check_carriers(device, now)
        messages, gaps = inbox.read(device, now)
        if messages:
            remember(device, messages, now)
    carriers = settings.carriers.values()
    complete = not any(carrier.unread or carrier.missed for carrier in carriers)
    return Found(messages, gaps, complete)


def code_of(found: Found) -> Code:
    if found.messages:
        return Code.DONE
    return Code.NOTHING_NEW if found.complete else Code.CARRIER_DOWN


def as_json(message: Message) -> str:
    return json.dumps({"type": "message", **asdict(message)})


def as_text(message: Message, settings_file: Path) -> str:
    head = (
        f"{message.sender} writes, {message.kind} {message.number}, "
        f"{moment(message.time)}, lives until {moment(message.expiry)}:"
    )
    width = max(20, shutil.get_terminal_size().columns) - 4
    lines = [
        piece
        for line in message.text.removesuffix("\n").split("\n")
        for piece in in_width(harmless(line), width)
    ]
    command = ["dosentelefon", "confirm", "--settings", str(settings_file)]
    done = shlex.join([*command, message.sender, message.id])
    return "\n".join(
        [
            head,
            *(f"  | {line}" for line in lines),
            f"  When it is done: {harmless(done)}",
        ]
    )


def show_gap(sender: str, stretch: tuple[int, int], as_object: bool) -> str:
    first, last = stretch
    if as_object:
        return json.dumps(
            {"type": "gap", "sender": sender, "first": first, "last": last}
        )
    return f"Gap: the messages {first} to {last} of {sender} are missing."


def read(arguments: Namespace) -> Code:
    found = look(load_settings(arguments.settings))
    for message in found.messages:
        if arguments.json:
            print(as_json(message))
        else:
            print(as_text(message, arguments.settings))
    for sender, stretches in found.gaps.items():
        for stretch in stretches:
            print(show_gap(sender, stretch, arguments.json))
    code = code_of(found)
    if code is Code.NOTHING_NEW:
        say("nothing new")
    return code


def shown_facts(device: Device, sender: str, id: str) -> dict:
    shown = json.loads((device.folder / "shown").read_bytes())
    facts = shown.get(mark_of(device, sender, id))
    if facts is None:
        raise Refused(f"{sender} has no message {id} here; run read first")
    return facts


def take_as_done(settings: Settings, sender: str, id: str) -> None:
    with open_device(settings) as device:
        facts = shown_facts(device, sender, id)
        inbox.confirm(device, Message(**facts, text=""), seconds_now())


def take(arguments: Namespace) -> Code:
    settings = load_settings(arguments.settings)
    with open_device(settings) as device:
        now = seconds_now()
        found = [
            one
            for one in inbox.read(device, now)[0]
            if (one.sender, one.id, one.kind) == (arguments.sender, arguments.id, KIND)
        ]
        if not found:
            raise Refused(f"{arguments.sender} has no parcel {arguments.id} here")
        write_new(arguments.file, inbox.open_parcel(device, found[0], now))
    return Code.DONE


def confirm(arguments: Namespace) -> Code:
    take_as_done(load_settings(arguments.settings), arguments.sender, arguments.id)
    return Code.DONE
