import os
import secrets
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path


def write_whole(path: Path, data: bytes) -> None:
    write_as(path, data, 0o600)


def write_as(path: Path, data: bytes, mode: int) -> None:
    write_by(path, data, mode, Path.replace)


def write_by(
    path: Path, data: bytes, mode: int, publish: Callable[[Path, Path], None]
) -> None:
    """
    Args:
        mode: the rights the file is made with, less those the umask takes away
        publish: gives the finished file, its first argument, the name path
    """
    unfinished = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        number = os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with open(number, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        publish(unfinished, path)
    finally:
        unfinished.unlink(missing_ok=True)
    with suppress(PermissionError):
        sync_folder(path.parent)


def sync_folder(path: Path) -> None:
    folder = os.open(path, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
