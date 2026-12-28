import json
from dataclasses import dataclass
from secrets import compare_digest

from nacl.exceptions import CryptoError
from nacl.public import SealedBox
from nacl.signing import SigningKey, VerifyKey

from dosentelefon.carrier import Carrier
from dosentelefon.device import box_of
from dosentelefon.errors import Spoiled
from dosentelefon.roles import open_list

PURPOSE = b"dosentelefon join\n"
JOIN = "join--"
LIST = "list--"
KEY_BYTES = 32


def join_name(host: str, role: str) -> str:
    return f"{JOIN}{host}-{role}"


def list_name(role: str, host: str) -> str:
    return f"{LIST}{role}-{host}"


def signed_part(host_key: VerifyKey, role: str, word: str) -> bytes:
    body = json.dumps({"role": role, "word": word}, sort_keys=True).encode()
    return PURPOSE + bytes(host_key) + body


@dataclass(frozen=True)
class Invitation:
    """
    Args:
        host: the role that invited, and host_key its public key
        word: counts one time
    """

    host: str
    host_key: VerifyKey
    role: str
    word: str


def ask_to_join(carrier: Carrier, invitation: Invitation, key: SigningKey) -> None:
    """
    Args:
        key: the new key of this device, whose public half is handed over
    """
    host, role, word = invitation.host, invitation.role, invitation.word
    signed = key.sign(signed_part(invitation.host_key, role, word))
    sealed = SealedBox(invitation.host_key.to_curve25519_public_key()).encrypt(
        bytes(key.verify_key) + signed.signature + word.encode()
    )
    carrier.put(box_of(host, role), join_name(host, role), sealed)


def answer_of(sealed: bytes, host_key: SigningKey, role: str, word: str) -> VerifyKey:
    """
    Returns: the public key that the one who knows the word has made
    """
    try:
        data = SealedBox(host_key.to_curve25519_private_key()).decrypt(sealed)
        key = VerifyKey(data[:KEY_BYTES])
        key.to_curve25519_public_key()
        said = data[KEY_BYTES + 64 :]
        if not compare_digest(said, word.encode()):
            raise Spoiled("the one-time word is wrong")
        key.verify(signed_part(host_key.verify_key, role, word), data[KEY_BYTES:][:64])
    except (CryptoError, ValueError):
        raise Spoiled("this is no answer to an invitation") from None
    return key


def give_list(
    carrier: Carrier, host: str, role: str, key: VerifyKey, signed_list: bytes
) -> None:
    sealed = SealedBox(key.to_curve25519_public_key()).encrypt(signed_list)
    carrier.put(box_of(host, role), list_name(role, host), sealed)


def take_list(
    carrier: Carrier, host: str, role: str, key: SigningKey, owner: VerifyKey
) -> bytes:
    """
    Returns: a list that the owner has signed
    """

    def opens(sealed: bytes) -> bytes:
        try:
            signed = SealedBox(key.to_curve25519_private_key()).decrypt(sealed)
        except CryptoError:
            raise Spoiled("the list does not open with the key of this role") from None
        open_list(signed, owner)
        return signed

    return carrier.search(box_of(host, role), list_name(role, host), opens)
