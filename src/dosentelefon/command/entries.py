import tomllib
from datetime import date
from pathlib import Path

from dosentelefon.command.outcome import WrongUse

WORDS = {
    str: "a text in quotes",
    int: "a number",
    list: "a list of texts",
    dict: "a table",
    date: "a date",
}


def read_toml(text: str, path: Path) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise WrongUse(f"{path} is no valid TOML, correct it: {error}") from None


def entries(table: dict, place: str, /, **kinds: type) -> list:
    """
    Args:
        kinds: the type of each entry; the values come back in this order
    """
    if set(table) != set(kinds) or not all(
        fits(table[name], kind) for name, kind in kinds.items()
    ):
        needed = ", ".join(f"{name} ({WORDS[kind]})" for name, kind in kinds.items())
        raise WrongUse(f"{place} needs these entries and no other: {needed}")
    return [table[name] for name in kinds]


def fits(value: object, kind: type) -> bool:
    if kind is list:
        return type(value) is list and all(type(one) is str for one in value)
    return isinstance(value, kind)
