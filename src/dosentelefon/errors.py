class Refused(Exception):
    pass


class NotGiven(Refused):
    pass


class Spoiled(Refused):
    pass


class Unsigned(Spoiled):
    pass


class CarrierDown(Exception):
    pass


class TooMany(CarrierDown):
    pass
