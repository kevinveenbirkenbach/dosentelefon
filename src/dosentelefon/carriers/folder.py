import os
import stat
from errno import ELOOP, ENXIO
from pathlib import Path

from dosentelefon.carrier import last_names
from dosentelefon.envelope import MOST_BYTES
from dosentelefon.errors import CarrierDown, NotGiven, Refused
from dosentelefon.files import write_as


def open_in_place(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)


class FolderCarrier:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def put(self, box: str, name: str, data: bytes) -> None:
        try:
            write_as(self.folder / box / name, data, 0o666)
        except OSError as error:
            raise CarrierDown(
                f"the folder does not take it: {type(error).__name__}"
            ) from None

    def list(self, box: str, start: str, before: str) -> list[str]:
        try:
            with os.scandir(self.folder / box) as entries:
                return last_names((entry.name for entry in entries), start, before)
        except OSError as error:
            raise CarrierDown(
                f"the folder does not open: {type(error).__name__}"
            ) from None

    def fetch(self, box: str, name: str) -> bytes:
        try:
            with open(self.folder / box / name, "rb", opener=open_in_place) as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise Refused("this is no plain file")
                data = file.read(MOST_BYTES + 1)
        except (FileNotFoundError, IsADirectoryError):
            raise Refused("there is no such file") from None
        except OSError as error:
            kind = Refused if error.errno in (ELOOP, ENXIO) else NotGiven
            raise kind(f"the file does not open: {type(error).__name__}") from None
        if len(data) > MOST_BYTES:
            raise Refused("the file is over 64 KiB")
        return data

    def remove(self, box: str, name: str) -> None:
        try:
            (self.folder / box / name).unlink(missing_ok=True)
        except OSError as error:
            raise CarrierDown(
                f"the file does not go away: {type(error).__name__}"
            ) from None
