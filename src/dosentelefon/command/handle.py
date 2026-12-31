import json
import os
import shutil
import signal
import subprocess
import sys
from argparse import Namespace
from collections import defaultdict
from contextlib import suppress
from threading import Thread
from time import monotonic
from typing import BinaryIO

from dosentelefon.command.opened import locked, open_device
from dosentelefon.command.outcome import Code, WrongUse
from dosentelefon.command.post import (
    Found,
    as_json,
    code_of,
    look,
    seconds_now,
    shown_facts,
    take_as_done,
    was_taken,
)
from dosentelefon.command.settings import Settings, load_settings
from dosentelefon.command.terminal import say
from dosentelefon.device import own_role
from dosentelefon.envelope import Message
from dosentelefon.errors import Refused
from dosentelefon.inbox import Stretches, confirmed_from
from dosentelefon.parcel import KIND
from dosentelefon.roles import check_right

AGAIN = 60
LOOK = 60
OTHERS = 10
PAUSE = 0.2
SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM)
CONFIRMED = "is confirmed already"


class Stop:
    """
    Args:
        number: the signal that wants an end, 0 without one; while busy it is kept
            here only, else it ends this process at once
    """

    def __init__(self) -> None:
        self.busy = False
        self.number = 0

    def __call__(self, number: int, _: object) -> None:
        self.number = number
        self.obey()

    def obey(self) -> None:
        if self.number and not self.busy:
            sys.exit(128 + self.number)


def next_round(messages: list[Message], due: dict[str, float]) -> list[Message]:
    """
    Returns: one message of each sender, the one that has been due for the longest
    """
    first = {}
    for message in sorted(messages, key=lambda one: due[name_of(one)]):
        first.setdefault(message.sender, message)
    return list(first.values())


def name_of(message: Message) -> str:
    return f"message {message.id} of {message.sender}"


def feed(pipe: BinaryIO, data: bytes) -> None:
    with suppress(BrokenPipeError), pipe:
        pipe.write(data)


def wait_for(process: subprocess.Popen, data: bytes, seconds: int, stop: Stop) -> str:
    """
    Returns: why the wait was given up, or nothing when the process has ended
    """
    end = monotonic() + seconds
    feeder = Thread(target=feed, args=[process.stdin, data], daemon=True)
    feeder.start()
    while monotonic() < end:
        if stop.number:
            return "was stopped"
        feeder.join(PAUSE)
        with suppress(subprocess.TimeoutExpired):
            if not feeder.is_alive():
                process.wait(PAUSE)
                return ""
    return f"took over {seconds} seconds"


def run_program(program: str, data: bytes, seconds: int, stop: Stop) -> str:
    """
    Returns: why the program did not take the data, or nothing when it did
    """
    try:
        process = subprocess.Popen(
            [program], stdin=subprocess.PIPE, start_new_session=True
        )
    except OSError as error:
        return f"did not start: {error.strerror}"
    if reason := wait_for(process, data, seconds, stop):
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return reason
    return f"ended with {process.returncode}" if process.returncode else ""


def why_over(settings: Settings, message: Message) -> str:
    """
    Returns: why nobody needs the message any more, or nothing
    """
    with open_device(settings) as device:
        now = seconds_now()
        seen = json.loads((device.folder / "seen").read_bytes())
        confirmed = message.id in confirmed_from(seen, message.sender)
        if message.expiry <= now:
            return CONFIRMED if confirmed else "has expired before its turn came"
        own_role(device, now)
        check_right(device.role_list, message.sender, device.role, now)
        shown_facts(device, message.sender, message.id)
    return CONFIRMED if confirmed else ""


def what_becomes_of(settings: Settings, message: Message) -> str:
    """
    Args:
        message: one that the program had in hand; nothing here waits for another call
    Returns:
        the words for it: it is confirmed, has expired or comes again, and that it may
        come again while the file seen does not read
    """
    seen, comes = {}, "may come again"
    with suppress(OSError, ValueError):
        seen = json.loads((settings.folder / "seen").read_bytes())
        comes = "comes again"
    if message.id in confirmed_from(seen, message.sender):
        return CONFIRMED
    return "has expired" if message.expiry <= seconds_now() else comes


def has_left(settings: Settings, message: Message) -> bool:
    """
    Returns: whether the message brought a parcel that was neither taken nor confirmed
    """
    return (
        message.kind == KIND
        and not was_taken(settings, message)
        and why_over(settings, message) != CONFIRMED
    )


class Handler:
    """
    Args:
        seconds: how long the program may take for one message
    """

    def __init__(self, settings: Settings, program: str, seconds: int) -> None:
        self._settings = settings
        self._program = program
        self._seconds = seconds
        self._due = defaultdict(float)
        self._failed = set()
        self._told = ({}, {})
        self._complete = False
        self.stop = Stop()

    def _hand_over(self, message: Message) -> bool:
        """
        Returns: whether the message needs no other try
        """
        name = name_of(message)
        data = f"{as_json(message)}\n".encode()
        reason = run_program(self._program, data, self._seconds, self.stop)
        if reason:
            then = what_becomes_of(self._settings, message)
            say(f"{self._program} {reason}; {name} {then}")
            return False
        try:
            left = has_left(self._settings, message)
            if left and message.expiry <= seconds_now():
                say(f"{name} has expired and its parcel was not taken")
                return True
            if left:
                say(f"{self._program} did not take the parcel, so {name} comes again")
                return False
            take_as_done(self._settings, message)
        except (OSError, ValueError, Refused) as error:
            confirmed = what_becomes_of(self._settings, message) == CONFIRMED
            then = CONFIRMED if confirmed else "was not confirmed and may come again"
            say(f"{name} was taken and {then}: {error}")
            return confirmed
        say(f"{name} is done")
        return True

    def _give(self, message: Message) -> bool:
        """
        Returns: whether the message needs no other try
        """
        try:
            over = why_over(self._settings, message)
        except (OSError, ValueError, Refused) as error:
            say(f"{name_of(message)} is not given: {error}")
            return False
        if over:
            say(f"{name_of(message)} {over}")
            return True
        self.stop.busy = True
        good = self._hand_over(message)
        self.stop.busy = False
        self.stop.obey()
        return good

    def _give_round(self, messages: list[Message]) -> list[Message]:
        """
        Returns: the messages that are left
        """
        due = [one for one in messages if self._due[name_of(one)] <= monotonic()]
        for message in next_round(due, self._due):
            name, begin = name_of(message), monotonic()
            if self._give(message):
                messages = [one for one in messages if one is not message]
                self._failed.discard(name)
            else:
                self._failed.add(name)
            end = monotonic()
            self._due[name] = end + max(AGAIN, OTHERS * (end - begin))
        return messages

    def _look(self) -> Found:
        found = look(self._settings)
        self._complete = found.complete
        if found.messages and (found.gaps, found.unread) != self._told:
            self._told = (found.gaps, found.unread)
            tell_stretches("missing", found.gaps)
            tell_stretches("not read yet", found.unread)
        return found

    def _look_again(self, messages: list[Message]) -> list[Message]:
        """
        Args:
            messages: those in hand; they stay when a carrier does not answer now, or
                when a file of this device does not read before each had its turn
        """
        try:
            found = self._look()
        except (OSError, ValueError) as error:
            if not self._has_new(messages):
                raise
            say(f"the look for newer messages did not work: {error}")
            return messages
        if found.complete:
            return found.messages
        both = [*messages, *found.messages]
        return list({name_of(one): one for one in both}.values())

    def _has_new(self, messages: list[Message]) -> bool:
        return any(self._due[name_of(one)] == 0 for one in messages)

    def run(self) -> Code:
        first, looked = self._look(), monotonic()
        messages = first.messages
        while self._has_new(messages):
            messages = self._give_round(messages)
            if monotonic() - looked >= LOOK or not self._has_new(messages):
                messages, looked = self._look_again(messages), monotonic()
        if self._failed:
            return Code.REFUSED
        return code_of(first) if self._complete else Code.CARRIER_DOWN


def tell_stretches(what: str, stretches_of: dict[str, Stretches]) -> None:
    """
    Args:
        what: what the messages with these numbers are
    """
    for sender, stretches in stretches_of.items():
        count = sum(last - first + 1 for first, last in stretches)
        say(
            f"Gap: {count} messages of {sender} are {what}, the first is "
            f"{stretches[0][0]}, the last {stretches[-1][1]}"
        )


def handle(arguments: Namespace) -> Code:
    settings = load_settings(arguments.settings)
    program = shutil.which(arguments.program)
    if program is None:
        raise WrongUse(
            f"there is no program {arguments.program}; correct its name or let it run: "
            f"chmod u+x {arguments.program}"
        )
    handler = Handler(settings, program, arguments.seconds)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    for number in SIGNALS:
        signal.signal(number, handler.stop)
    with locked(settings.folder, "handler.lock", 0):
        return handler.run()
