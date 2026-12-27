import os
import secrets
from pathlib import Path


def write_whole(path: Path, data: bytes) -> None:
    write_as(path, data, 0o600)


def write_as(path: Path, data: bytes, mode: int) -> None:
    """
    Args:
        mode: the rights the file is made with, less those the umask takes away
    """
    unfinished = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        number = os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with open(number, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        unfinished.replace(path)
    finally:
        unfinished.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
