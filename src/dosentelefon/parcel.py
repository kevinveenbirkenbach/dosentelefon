import re
from hashlib import sha256

from nacl.bindings import crypto_box_SEALBYTES
from nacl.exceptions import CryptoError
from nacl.public import SealedBox
from nacl.signing import SigningKey, VerifyKey

from dosentelefon.errors import Refused, Spoiled

KIND = "parcel"
START = "parcel--"
MOST_PARCEL = 64 * 1024 * 1024
MOST_SEALED = MOST_PARCEL + crypto_box_SEALBYTES
HEAD = re.compile(r"([0-9a-f]{64}) (0|[1-9][0-9]{0,8})")


def join_parcel(text: str, data: bytes) -> str:
    """
    Returns: the text of a message of the kind parcel, which names what is in it
    """
    if len(data) > MOST_PARCEL:
        raise Refused("the parcel is over 64 MiB")
    return f"{sha256(data).hexdigest()} {len(data)}\n{text}"


def split_parcel(text: str) -> tuple[str, int, str]:
    """
    Returns: the sha256 and the size of the parcel, and the text that came with it
    """
    head, line_break, rest = text.partition("\n")
    found = HEAD.fullmatch(head)
    if not found or not line_break or int(found[2]) > MOST_PARCEL:
        raise Refused("the message does not name its parcel")
    return found[1], int(found[2]), rest


def parcel_name(name: str) -> str:
    """
    Args:
        name: the file name of the message the parcel belongs to
    """
    return START + name


def seal_parcel(data: bytes, recipient_key: VerifyKey) -> bytes:
    return SealedBox(recipient_key.to_curve25519_public_key()).encrypt(data)


def unseal_parcel(sealed: bytes, text: str, recipient_key: SigningKey) -> bytes:
    """
    Args:
        text: of the signed message, whose sha256 proves who the parcel is from
    """
    digest, size, _ = split_parcel(text)
    if len(sealed) != size + crypto_box_SEALBYTES:
        raise Spoiled("the parcel has another size than its message says")
    try:
        data = SealedBox(recipient_key.to_curve25519_private_key()).decrypt(sealed)
    except CryptoError:
        raise Spoiled("the parcel does not open with the key of this role") from None
    if sha256(data).hexdigest() != digest:
        raise Spoiled("the parcel is not the one its message names")
    return data
