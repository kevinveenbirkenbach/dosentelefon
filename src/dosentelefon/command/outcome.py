from enum import IntEnum


class Code(IntEnum):
    DONE = 0
    WRONG_USE = 2
    REFUSED = 3
    NOTHING_NEW = 4
    CARRIER_DOWN = 5


class WrongUse(Exception):
    pass
