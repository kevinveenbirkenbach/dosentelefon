import json
import shlex
import shutil
import sys
import time
from argparse import Namespace
from dataclasses import asdict, dataclass, field
from pathlib import Path

from dosentelefon import inbox, outbox
from dosentelefon.carrier import FILE_NAME
from dosentelefon.command.opened import check_carriers, open_device
from dosentelefon.command.outcome import Code, WrongUse
from dosentelefon.command.private import write_new
from dosentelefon.command.settings import Settings, load_settings
from dosentelefon.command.terminal import drop_output, harmless, in_width, moment, say
from dosentelefon.device import Device
from dosentelefon.envelope import KEPT_AFTER_EXPIRY, MOST_BYTES, Message, digest_of
from dosentelefon.errors import Refused
from dosentelefon.files import write_whole
from dosentelefon.parcel import KIND, MOST_PARCEL
from dosentelefon.roles import key_name

TAKEN = "taken"
DIGEST = "sha256"


@dataclass(frozen=True)
class Found:
    """
    Args:
        gaps: per sender the first and the last number of each missing stretch
        complete: whether every carrier was read to its end
        unread: per sender the same as gaps of each stretch that was not read yet
    """

    messages: list[Message]
    gaps: dict[str, inbox.Stretches]
    complete: bool
    unread: dict[str, inbox.Stretches] = field(default_factory=dict)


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


def without_text(message: Message) -> dict:
    """
    Returns: what is kept of a shown message, with the sha256 in place of its text
    """
    facts = asdict(message)
    return facts | {DIGEST: digest_of(facts.pop("text"))}


def remember(device: Device, messages: list[Message], now: int) -> None:
    path = device.folder / "shown"
    shown = json.loads(path.read_bytes())
    for message in messages:
        facts = without_text(message)
        mark = mark_of(device, message.sender, message.id)
        if shown.get(mark) != facts | {TAKEN: True}:
            shown[mark] = facts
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
        carriers = settings.carriers.values()
        for carrier in carriers:
            carrier.begin_look()
        found = inbox.scan(device, now)
        if found.messages:
            remember(device, found.messages, now)
    complete = not any(carrier.unread or carrier.missed for carrier in carriers)
    return Found(found.messages, found.gaps, complete, found.unread)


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


def show_stretch(kind: str, sender: str, stretch: tuple[int, int]) -> str:
    """
    Args:
        kind: gap for what is missing, unread for what was not read yet
    """
    first, last = stretch
    why = "missing."
    if kind == "unread":
        why = "not read yet. Confirm the newer ones, then read again."
    return f"Gap: the messages {first} to {last} of {sender} are {why}"


def read(arguments: Namespace) -> Code:
    found = look(load_settings(arguments.settings))
    for message in found.messages:
        if arguments.json:
            print(as_json(message))
        else:
            print(as_text(message, arguments.settings))
    for kind, stretches_of in (("gap", found.gaps), ("unread", found.unread)):
        for sender, stretches in stretches_of.items():
            for first, last in stretches:
                facts = {"type": kind, "sender": sender, "first": first, "last": last}
                told = show_stretch(kind, sender, (first, last))
                print(json.dumps(facts) if arguments.json else told)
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


def message_of(facts: dict) -> Message:
    """
    Returns: the message that was shown, without its text
    """
    known = {name: fact for name, fact in facts.items() if name not in (TAKEN, DIGEST)}
    return Message(**known, text="")


def facts_of(device: Device, message: Message) -> dict:
    """
    Raises: Refused when another message was shown under this id since
    """
    facts = shown_facts(device, message.sender, message.id)
    if facts | {TAKEN: True} != without_text(message) | {TAKEN: True}:
        raise Refused(f"{message.sender} used the id {message.id} again")
    return facts


def take_as_done(settings: Settings, message: Message) -> None:
    with open_device(settings) as device:
        facts = facts_of(device, message)
        inbox.confirm(device, message, seconds_now(), facts[DIGEST])


def was_taken(settings: Settings, message: Message) -> bool:
    """
    Returns: whether the parcel of the message was saved here
    """
    with open_device(settings) as device:
        return TAKEN in facts_of(device, message)


def note_taken(device: Device, sender: str, id: str) -> None:
    path = device.folder / "shown"
    shown = json.loads(path.read_bytes())
    shown[mark_of(device, sender, id)][TAKEN] = True
    write_whole(path, json.dumps(shown).encode())


def save(path: Path, data: bytes) -> None:
    """
    Raises: FileExistsError for a file that holds anything but this data
    """
    same_size = path.is_file() and path.stat().st_size == len(data)
    if not same_size or path.read_bytes() != data:
        write_new(path, data)


def take(arguments: Namespace) -> Code:
    sender, id = arguments.sender, arguments.id
    with open_device(load_settings(arguments.settings)) as device:
        now = seconds_now()
        facts = shown_facts(device, sender, id)
        known = message_of(facts)
        if known.kind != KIND:
            raise Refused(f"message {id} of {sender} brought no parcel")
        message = inbox.read_again(device, known, now, facts.get(DIGEST))
        save(arguments.file, inbox.open_parcel(device, message, now))
        remember(device, [message], now)
        note_taken(device, sender, id)
    return Code.DONE


def confirm(arguments: Namespace) -> Code:
    with open_device(load_settings(arguments.settings)) as device:
        facts = shown_facts(device, arguments.sender, arguments.id)
        known, digest = message_of(facts), facts.get(DIGEST)
        inbox.confirm(device, known, seconds_now(), digest)
    return Code.DONE
