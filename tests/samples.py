from dosentelefon.device import name_start
from dosentelefon.outbox import deliver, send

NOW = 1_800_000_000
DAY = 24 * 3600
BOX = "robots-walle"
TEXT = "the soup is on"


def write(device, recipient, text, now):
    message = send(device, recipient, "message", text, now, now + DAY)
    deliver(device, now)
    return message


def junk_name(device, number):
    return f"{name_start(device.role, device.key.verify_key)}{number:03d}"
