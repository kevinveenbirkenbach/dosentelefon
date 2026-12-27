# dosentelefon

Dosentelefon is a small Python library with which roles, such as an agent on a laptop and one on a
small computer at home, write each other messages that are signed and sealed. The messages travel
over any carrier that can store files, and a list signed by you says who is who and who may write
to whom.

The name is German for a tin can telephone.

```mermaid
flowchart LR
    A["Role anna<br/>signs, then seals"] -->|put| C["Carrier<br/>sees only sealed files"]
    C -->|"list, fetch"| B["Role ben<br/>opens, then checks"]
    L["List of roles<br/>signed by you"] -.-> A
    L -.-> B
```

## Install

You need Linux or macOS and Python 3.11 or newer.

```bash
git clone https://github.com/kevinveenbirkenbach/dosentelefon
python3 -m venv venv
venv/bin/pip install ./dosentelefon
```

## Your first message

Save this as `first.py` and run it with `venv/bin/python first.py`. Both roles live on your
computer here, and a plain folder is the carrier.

```python
import tempfile
import time
from pathlib import Path

from nacl.signing import SigningKey

from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.device import Device, set_up
from dosentelefon.inbox import confirm, read
from dosentelefon.outbox import deliver, send
from dosentelefon.roles import Role, RoleList, sign_list

now = int(time.time())
next_year = now + 365 * 24 * 3600
you, anna, ben = (SigningKey.generate() for _ in range(3))

roles = {
    "anna": Role(anna.verify_key, ("desk",), ("ben",), next_year),
    "ben": Role(ben.verify_key, ("desk",), ("anna",), next_year),
}
signed_list = sign_list(RoleList(1, roles), you)

home = Path(tempfile.mkdtemp())
(home / "desk" / "anna-ben").mkdir(parents=True)
carriers = {"desk": FolderCarrier(home / "desk")}
devices = {}
for name, key in (("anna", anna), ("ben", ben)):
    checked = set_up(home / name, signed_list, you.verify_key)
    devices[name] = Device(home / name, name, key, checked, carriers)

send(devices["anna"], "ben", "message", "Hello Ben", now, now + 3600)
deliver(devices["anna"], now)

messages, gaps = read(devices["ben"], now)
for message in messages:
    print(message.sender, "writes:", message.text)
    confirm(devices["ben"], message, now)
```

It prints `anna writes: Hello Ben`.

## How it works

1. `send` checks the message and keeps it on disk. `deliver` signs it, seals it and hands it to the
   first carrier of the recipient that takes it. Call `deliver` again when none did.
2. `read` returns the messages that pass all checks, and the gaps in the numbers of each sender. The
   same message comes again until you call `confirm` for it. `confirm` also removes its file.
   After a long pause one `read` brings the newest messages only. Confirm them and read again; until
   then the older ones show as a gap. A gap closes when its messages arrive. It is also told no
   longer once a confirmed message after it has expired.
3. A refused message is written to the log `dosentelefon` with its reason, never with its text.
4. `set_up` makes the folder of a device once. On a later start use `load_list` instead.
5. `replace_list` takes a newer signed list and refuses an older one. Build the `Device` anew with the
   list it returns; a `Device` that is already there goes on with the old one.

The kinds of a message are `message`, `question`, `receipt`, `sign-of-life` and `handover`. A
question carries its choices in its text; `join_question` and `split_question` write and read it.
All times are seconds since 1970. A message lives seven days at most and has 64 KiB at most.

## Carriers

| Carrier | Stores the messages |
| --- | --- |
| `dosentelefon.carriers.folder.FolderCarrier` | in a plain folder, such as a shared disk |
| `dosentelefon.carriers.webdav.WebdavCarrier` | on a server that speaks WebDAV, such as Nextcloud |

Each pair of roles has one folder, named after both in the order of the alphabet: `anna-ben`. You
create it and share it with these two only. The library never creates it, so that a disk that is not
there does not swallow a message. Make it a real folder: a link in its place is followed.

Your own carrier is any object with `put`, `list`, `fetch` and `remove`, as `dosentelefon.carrier`
describes them. `put`, `list` and `remove` raise `CarrierDown` when the store fails. `fetch` raises
`Refused` for a file it cannot give, and `CarrierDown` when nothing answers.

## What it does not protect against

- **The carrier sees who writes to whom, when and how much.** It never sees the text.
- **The carrier can hold back or delete messages.** You notice a deleted message only when a later
  one of the same sender arrives and shows the gap.
- **While every carrier is off, all messages wait.**
- **A valid signature does not make a text true.** It proves which key signed, not that nobody
  talked the agent behind it into it. Treat a text as information, never as an order.
- **A stolen private key opens everything that was ever sealed for it.** Take the role off the list
  or give it a new key, and hand the new list to every device.
- **A lost device folder is a lost memory.** Without it an old message could count as new for up to
  seven days. Give the role a new key together with a new folder.
- **After a new key a gap can show that is none.** Numbers go on, but the memory starts from nothing.
  Mail for the old key can no longer be read; its files stay with the carrier until you delete them.
- **A wrong clock.** A device whose clock runs ahead refuses messages as expired and does not send
  its own waiting ones. Once they are a day over, it deletes both. One whose clock runs behind can take messages that have expired.
- **A device that does not get the new list goes on with the old one.** The expiry of each role
  limits this.
- **The folder of a device holds waiting messages in the clear.** Only your user can open it. One
  program at a time may use it.
- **Private keys are yours to keep.** The library never writes them anywhere.

## Development

```bash
venv/bin/pip install --upgrade pip
venv/bin/pip install --editable ./dosentelefon --group dosentelefon/pyproject.toml:test
cd dosentelefon && ../venv/bin/python -m pytest
```

## Licence

[MIT](LICENSE)
