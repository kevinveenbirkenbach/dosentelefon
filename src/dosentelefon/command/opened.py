import fcntl
import secrets
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from errno import EEXIST
from pathlib import Path
from typing import BinaryIO

from nacl.signing import VerifyKey

from dosentelefon.command.outcome import WrongUse
from dosentelefon.command.private import open_private, write_new
from dosentelefon.command.settings import Settings
from dosentelefon.device import Device, load_list, own_role, set_up
from dosentelefon.errors import Refused
from dosentelefon.roles import RoleList, key_name, open_list

SECONDS = 300
PAUSE = 0.05


def take_lock(file: BinaryIO) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def locked(folder: Path, name: str, seconds: float) -> Iterator[None]:
    """
    Args:
        folder: one that set_up_device has made
        name: the lock file in it; calls with another name do not wait for this one
        seconds: how long to wait for another call
    """
    if not (folder / "owner").is_file():
        raise WrongUse(f"{folder} is no folder of a device; run: dosentelefon setup")
    end = time.monotonic() + seconds
    with open(folder / name, "ab", opener=open_private) as file:
        while not take_lock(file):
            if time.monotonic() >= end:
                raise Refused(f"another call works in {folder}; try again later")
            time.sleep(PAUSE)
        yield


def owner_of(folder: Path) -> VerifyKey:
    return VerifyKey(bytes.fromhex((folder / "owner").read_text()))


@contextmanager
def open_device(settings: Settings) -> Iterator[Device]:
    with locked(settings.folder, "lock", SECONDS):
        role_list = load_list(settings.folder, owner_of(settings.folder))
        yield device_of(settings, role_list)


def device_of(settings: Settings, role_list: RoleList) -> Device:
    return Device(
        settings.folder, settings.role, settings.key, role_list, settings.carriers
    )


def check_carriers(device: Device, now: int) -> None:
    named = own_role(device, now).carriers
    if named and not device.carriers.keys() & set(named):
        raise WrongUse(
            f"the list gives {device.role} the carriers {', '.join(named)}, but the "
            "settings hold none of them; add one there"
        )


def set_up_device(
    settings: Settings, signed: bytes, owner: VerifyKey, now: int
) -> Device:
    device = device_of(settings, open_list(signed, owner))
    check_carriers(device, now)
    folder = settings.folder
    if folder.exists():
        raise FileExistsError(EEXIST, "it is there already", str(folder))
    unfinished = folder.with_name(f"{folder.name}.{secrets.token_hex(8)}.tmp")
    try:
        set_up(unfinished, signed, owner)
        write_new(unfinished / "shown", b"{}")
        write_new(unfinished / "owner", key_name(owner).encode())
        unfinished.rename(folder)
    finally:
        shutil.rmtree(unfinished, ignore_errors=True)
    return device
