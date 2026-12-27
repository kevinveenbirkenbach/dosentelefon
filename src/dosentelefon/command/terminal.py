import logging
import os
import sys
from datetime import UTC, datetime
from textwrap import wrap
from typing import TextIO
from unicodedata import east_asian_width


def harmless(text: object) -> str:
    """
    Returns: the text in one line, each character a terminal could obey written out
    """
    return "".join(
        char if char.isprintable() else ascii(char)[1:-1] for char in str(text)
    )


def say(text: object) -> None:
    try:
        print(f"dosentelefon: {harmless(text)}", file=sys.stderr, flush=True)
    except OSError:
        drop_output(sys.stderr)


def moment(seconds: int) -> str:
    try:
        return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        return f"{seconds} seconds after 1970"


def in_width(text: str, width: int) -> list[str]:
    """
    Returns: the text in pieces that need no more than width columns each
    """
    if not text:
        return [text]
    if any(east_asian_width(char) in "WF" for char in text):
        width //= 2
    return wrap(text, width, drop_whitespace=False, break_on_hyphens=False)


class Say(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        say(record.getMessage())


def prepare_output() -> None:
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            nowhere = os.open(os.devnull, os.O_WRONLY)
            setattr(sys, name, os.fdopen(nowhere, "w"))
    sys.stdout.reconfigure(errors="backslashreplace")
    logging.getLogger("dosentelefon").addHandler(Say())


def drop_output(stream: TextIO) -> None:
    """
    Args:
        stream: one that takes nothing more; what it still holds goes nowhere
    """
    nowhere = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, stream.fileno())
    os.close(nowhere)
