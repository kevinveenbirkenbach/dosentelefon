import re
import sys
from argparse import ArgumentParser, ArgumentTypeError, Namespace
from collections.abc import Callable
from pathlib import Path

from dosentelefon.command import handle, lists, post, state
from dosentelefon.command.outcome import Code, WrongUse
from dosentelefon.command.terminal import drop_output, prepare_output, say
from dosentelefon.envelope import KINDS
from dosentelefon.errors import Refused

LIFE = re.compile(r"([1-9][0-9]{0,5})([smhd])")
SECONDS = re.compile(r"0*([1-9][0-9]{0,4})")
DAY = 24 * 3600
UNITS = {"s": 1, "m": 60, "h": 3600, "d": DAY}


def life(text: str) -> int:
    found = LIFE.fullmatch(text)
    if not found:
        raise ArgumentTypeError("write a number and s, m, h or d, such as 90m or 7d")
    return int(found[1]) * UNITS[found[2]]


def time_limit(text: str) -> int:
    found = SECONDS.fullmatch(text)
    if not found or int(found[1]) > DAY:
        raise ArgumentTypeError(f"write a number from 1 to {DAY}")
    return int(found[1])


class Commands:
    def __init__(self, parser: ArgumentParser) -> None:
        self._group = parser.add_subparsers(required=True, metavar="COMMAND")

    def group(self, name: str, text: str) -> "Commands":
        return Commands(self._group.add_parser(name, help=text, description=text))

    def add(
        self, name: str, text: str, run: Callable[[Namespace], Code]
    ) -> ArgumentParser:
        parser = self._group.add_parser(
            name, help=text, description=text, allow_abbrev=False
        )
        parser.set_defaults(run=run)
        return parser

    def add_for_device(
        self, name: str, text: str, run: Callable[[Namespace], Code]
    ) -> ArgumentParser:
        parser = self.add(name, text, run)
        parser.add_argument(
            "--settings",
            type=Path,
            required=True,
            metavar="FILE",
            help="the settings file of this device",
        )
        return parser


def add_owner(parser: ArgumentParser) -> None:
    parser.add_argument("file", type=Path, metavar="LIST", help="the signed list")
    parser.add_argument(
        "--owner", required=True, metavar="KEY", help="the public key of the owner"
    )


def add_list_commands(commands: Commands) -> None:
    keys = commands.group("keys", "make keys")
    new = keys.add("new", "make a key pair and print the public key", lists.make_keys)
    new.add_argument(
        "file", type=Path, metavar="FILE", help="the new file for the private key"
    )
    group = commands.group("list", "sign, show or replace a list of roles")
    sign = group.add("sign", "sign a list of roles as its owner", lists.sign)
    sign.add_argument("file", type=Path, metavar="ROLES", help="the roles as TOML")
    sign.add_argument(
        "--key",
        type=Path,
        required=True,
        metavar="FILE",
        help="the private key file of the owner",
    )
    sign.add_argument(
        "--out",
        type=Path,
        required=True,
        metavar="LIST",
        help="the new file for the signed list",
    )
    add_owner(group.add("show", "check a signed list and print it", lists.show))
    replace = group.add_for_device(
        "replace", "take a newer list on this device", lists.replace
    )
    replace.add_argument("file", type=Path, metavar="LIST", help="the signed list")


def add_message_commands(commands: Commands) -> None:
    send = commands.add_for_device(
        "send",
        "keep a message for a role until deliver; its text comes from standard input",
        post.send,
    )
    send.add_argument("role", metavar="ROLE", help="who gets it")
    send.add_argument("--kind", required=True, choices=KINDS, help="what it is")
    send.add_argument(
        "--lives",
        type=life,
        required=True,
        metavar="TIME",
        help="how long it counts, such as 90m, 12h or 7d; 7d is the most",
    )
    commands.add_for_device("deliver", "hand over all that waits", post.deliver)
    read = commands.add_for_device(
        "read", "print new messages and gaps; confirms nothing", post.read
    )
    read.add_argument(
        "--json", action="store_true", help="one JSON object per line, for programs"
    )
    confirm = commands.add_for_device(
        "confirm", "take one message as done, so that it comes no more", post.confirm
    )
    confirm.add_argument("sender", metavar="SENDER", help="who wrote it")
    confirm.add_argument("id", metavar="ID", help="the id that read printed")


def add_handle_command(commands: Commands) -> None:
    parser = commands.add_for_device(
        "handle",
        "give each new message to a program and confirm it when that ends with 0",
        handle.handle,
    )
    parser.add_argument(
        "--seconds",
        type=time_limit,
        required=True,
        metavar="NUMBER",
        help="how long the program may take for one message",
    )
    parser.add_argument(
        "program",
        metavar="PROGRAM",
        help="gets the JSON line of read --json on standard input",
    )


def make_parser() -> ArgumentParser:
    codes = ", ".join(
        f"{code.value} {code.name.lower().replace('_', ' ')}" for code in Code
    )
    parser = ArgumentParser(
        prog="dosentelefon",
        description="Signed and sealed messages between roles.",
        epilog=f"Exit codes: {codes}.",
        allow_abbrev=False,
    )
    commands = Commands(parser)
    add_list_commands(commands)
    add_owner(
        commands.add_for_device(
            "setup", "make the folder of this device from a signed list", state.setup
        )
    )
    add_message_commands(commands)
    add_handle_command(commands)
    commands.add_for_device(
        "status",
        "show what waits, which carriers answer, when the role ends",
        state.status,
    )
    return parser


def main() -> Code:
    prepare_output()
    arguments = make_parser().parse_args()
    try:
        code = arguments.run(arguments)
        sys.stdout.flush()
    except WrongUse as reason:
        say(reason)
        return Code.WRONG_USE
    except Refused as reason:
        say(reason)
        return Code.REFUSED
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as error:
        say(f"there is no file {error.filename}; make it or correct its name")
        return Code.WRONG_USE
    except FileExistsError as error:
        say(f"{error.filename} is there already; choose another name")
        return Code.REFUSED
    except OSError as error:
        drop_output(sys.stdout)
        say(f"it did not work: {error}")
        return Code.REFUSED
    return code
