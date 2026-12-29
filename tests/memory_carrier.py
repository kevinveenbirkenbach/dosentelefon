import time

from dosentelefon.carrier import last_names
from dosentelefon.errors import CarrierDown, Refused


class MemoryCarrier:
    def __init__(self):
        self.clears = False
        self.removes = True
        self.files = {}
        self.down = False
        self.lose_answers = False
        self.keeps_files = False
        self.pause = 0

    def put(self, box, name, data):
        if self.down:
            raise CarrierDown("switched off")
        self.files[box, name] = data
        if self.lose_answers:
            raise CarrierDown("the answer got lost")

    def list(self, box, start, before):
        if self.down:
            raise CarrierDown("switched off")
        return last_names(
            [name for held, name in self.files if held == box], start, before
        )

    def fetch(self, box, name):
        time.sleep(self.pause)
        if (box, name) not in self.files:
            raise Refused("there is no such file")
        return self.files[box, name]

    def search(self, box, name, opens):
        return opens(self.fetch(box, name))

    def remove(self, box, name):
        if self.down or self.keeps_files:
            raise CarrierDown("nothing is removed")
        self.files.pop((box, name), None)
