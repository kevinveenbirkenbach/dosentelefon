import re
from dataclasses import astuple, dataclass, field, fields
from hashlib import sha256

from nacl.exceptions import CryptoError
from nacl.public import SealedBox
from nacl.signing import SigningKey, VerifyKey

from dosentelefon.errors import Refused, Spoiled, Unsigned
from dosentelefon.parcel import KIND, MOST_SEALED, START, split_parcel

VERSION = 1
KINDS = ("message", "question", "receipt", "sign-of-life", "handover", KIND)
MOST_BYTES = 64 * 1024
MOST_NUMBER = 10**16 - 1
LONGEST_LIFE = 7 * 24 * 3600
KEPT_AFTER_EXPIRY = 24 * 3600
CLOCK_SKEW = 300
ROLE_NAME = re.compile(r"[a-z0-9_]{1,32}")
MESSAGE_ID = re.compile(r"[0-9a-f]{32}")
PURPOSE = b"dosentelefon message\n"
SURROGATE = re.compile(r"[\ud800-\udfff]")
CHOICE = "- "


@dataclass(frozen=True)
class Message:
    version: int
    id: str
    sender: str
    recipient: str
    kind: str
    number: int
    time: int
    expiry: int
    text: str = field(repr=False)


def join_question(question: str, choices: list[str]) -> str:
    """
    Args:
        question: text without a line that starts with "- "
        choices: at least two, one line each
    Returns: the text of a message of the kind question
    """
    text = "\n".join([question, *(CHOICE + choice for choice in choices)])
    if split_question(text) != (question, choices):
        raise Refused(
            "the question or a choice has a line break or a dash where none may be"
        )
    return text


def split_question(text: str) -> tuple[str, list[str]]:
    """
    Returns: the question and its choices
    """
    lines = text.split("\n")
    question = "\n".join(line for line in lines if not line.startswith(CHOICE))
    return question, [
        line.removeprefix(CHOICE) for line in lines if line.startswith(CHOICE)
    ]


def most_in(name: str) -> int:
    """
    Returns: how many bytes the file with this name may have
    """
    return MOST_SEALED if name.startswith(START) else MOST_BYTES


def check_size(data: bytes, most: int) -> bytes:
    """
    Args:
        data: what a carrier read of a file, one byte more than most at most
        most: as most_in gives it
    Returns:
        the same data
    Raises:
        Spoiled for more than most
    """
    if len(data) > most:
        size = "64 KiB" if most == MOST_BYTES else "64 MiB"
        raise Spoiled(f"the file is over {size}")
    return data


def digest_of(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def check_text(message: Message) -> None:
    if len(message.text) > MOST_BYTES:
        raise Refused("the message is over 64 KiB")
    if SURROGATE.search(message.text):
        raise Refused("the text is not valid Unicode")
    if message.kind == KIND:
        split_parcel(message.text)
    if message.kind == "question" and len(split_question(message.text)[1]) < 2:
        raise Refused("the question has fewer than two choices")


def check_fields(message: Message) -> None:
    if any(type(getattr(message, one.name)) is not one.type for one in fields(message)):
        raise Refused("a field has the wrong type")
    if message.version != VERSION:
        raise Refused("the version is unknown")
    if not MESSAGE_ID.fullmatch(message.id):
        raise Refused("the id has the wrong form")
    if not ROLE_NAME.fullmatch(message.sender) or not ROLE_NAME.fullmatch(
        message.recipient
    ):
        raise Refused("the sender or the recipient is no role name")
    if message.kind not in KINDS:
        raise Refused("the kind is unknown")
    if not 1 <= message.number <= MOST_NUMBER:
        raise Refused("the number is out of range")
    if not 0 < message.expiry - message.time <= LONGEST_LIFE:
        raise Refused("the expiry is not within seven days after the time")
    check_text(message)


def check_time(message: Message, now: int) -> None:
    """
    Args:
        now: seconds since 1970, as all times here
    """
    if message.expiry <= now:
        raise Refused("the message has expired")
    if message.time > now + CLOCK_SKEW:
        raise Refused("the time of the message lies in the future")


def encode(message: Message) -> bytes:
    """
    Returns: the one byte form of the nine fields, each with its length before it
    """
    check_fields(message)
    parts = [str(value).encode() for value in astuple(message)]
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def decode(data: bytes) -> Message:
    """
    Args:
        data: bytes whose signature has been checked
    """
    parts, place = [], 0
    while place < len(data):
        end = place + 4 + int.from_bytes(data[place : place + 4], "big")
        parts.append(data[place + 4 : end])
        place = end
    message = None
    try:
        pairs = zip(fields(Message), parts, strict=True)
        message = Message(*(one.type(part.decode()) for one, part in pairs))
    except ValueError:
        pass
    if message is None or encode(message) != data:
        raise Spoiled("the message is not in the fixed byte form")
    return message


def signed_start(recipient_key: VerifyKey) -> bytes:
    return PURPOSE + bytes(recipient_key)


def seal(message: Message, sender_key: SigningKey, recipient_key: VerifyKey) -> bytes:
    box = SealedBox(recipient_key.to_curve25519_public_key())
    sealed = box.encrypt(sender_key.sign(signed_start(recipient_key) + encode(message)))
    if len(sealed) > MOST_BYTES:
        raise Refused("the message is over 64 KiB")
    return sealed


def unseal(sealed: bytes, sender_key: VerifyKey, recipient_key: SigningKey) -> Message:
    """
    Args:
        sender_key: key of the role the message is expected from
    """
    if len(sealed) > MOST_BYTES:
        raise Spoiled("the message is over 64 KiB")
    try:
        signed = SealedBox(recipient_key.to_curve25519_private_key()).decrypt(sealed)
    except CryptoError:
        raise Spoiled("the seal does not open with the key of this role") from None
    try:
        data = sender_key.verify(signed)
    except CryptoError:
        raise Unsigned("the signature is not the one of the sender") from None
    start = signed_start(recipient_key.verify_key)
    if not data.startswith(start):
        raise Spoiled(
            "the message was signed for another key than the one of this role"
        )
    return decode(data.removeprefix(start))
