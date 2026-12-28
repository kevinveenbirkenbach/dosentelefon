import os
import re
from errno import EISDIR, ENOSYS, EOPNOTSUPP, EPERM
from pathlib import Path

from nacl.signing import SigningKey

from dosentelefon.command.outcome import WrongUse
from dosentelefon.errors import Refused
from dosentelefon.files import write_by
from dosentelefon.roles import key_name

KEY_FILE = re.compile(r"dosentelefon private key ([0-9a-f]{64})\n?")
PUBLIC_KEY = re.compile(r"[0-9a-f]{64}")
NO_LINKS = {ENOSYS, EOPNOTSUPP, EPERM}


def open_private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def give_name(unfinished: Path, path: Path) -> None:
    try:
        os.link(unfinished, path)
    except OSError as error:
        if error.errno not in NO_LINKS:
            raise
        open(path, "xb", opener=open_private).close()
        try:
            unfinished.replace(path)
        except BaseException:
            path.unlink()
            raise


def write_new(path: Path, data: bytes) -> None:
    if not path.name:
        raise IsADirectoryError(EISDIR, "it is a folder", str(path))
    try:
        write_by(path, data, 0o600, give_name)
    except (FileExistsError, FileNotFoundError) as error:
        raise type(error)(error.errno, error.strerror, str(path)) from None


def read_private(path: Path) -> str:
    with path.open("rb") as file:
        facts = os.fstat(file.fileno())
        if facts.st_uid not in (0, os.geteuid()) or facts.st_mode & 0o077:
            raise Refused(
                f"others can read {path}; own it and let nobody else in: "
                f"chmod 600 {path}"
            )
        data = file.read()
    try:
        return data.decode()
    except UnicodeDecodeError:
        raise WrongUse(f"{path} is no text; write it again in UTF-8") from None


def write_key(path: Path) -> str:
    """
    Returns: the public key of the new pair
    """
    key = SigningKey.generate()
    write_new(path, f"dosentelefon private key {bytes(key).hex()}\n".encode())
    return key_name(key.verify_key)


def load_key(path: Path) -> SigningKey:
    found = KEY_FILE.fullmatch(read_private(path))
    if not found:
        raise WrongUse(
            f"{path} holds no private key; make one with: dosentelefon keys new"
        )
    return SigningKey(bytes.fromhex(found[1]))
