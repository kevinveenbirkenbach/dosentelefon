# dosentelefon

Dosentelefon is a small Python library and a command with which roles, such as an agent on a laptop
and one on a small computer at home, write each other messages that are signed and sealed. The messages travel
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

## Your first message with the command

This way needs no Python. Copy the blocks one after the other into one terminal. Both roles live on
your computer here again, and a plain folder is the carrier.

Start in the folder that holds `venv`. Make the keys of the owner of the list, which is you, and of
both roles. Each call writes a private key into a new file and prints the public key. To start
again later, delete the folder `first`.

```bash
source venv/bin/activate
mkdir first
cd first
owner=$(dosentelefon keys new owner.key)
anna=$(dosentelefon keys new anna.key)
ben=$(dosentelefon keys new ben.key)
```

Write the list of roles and sign it. From the day `ends` on, a role counts no more.

```bash
cat > roles.toml <<END
number = 1

[roles.anna]
key = "$anna"
carriers = ["desk"]
may_write_to = ["ben"]
ends = 2030-12-31

[roles.ben]
key = "$ben"
carriers = ["desk"]
may_write_to = ["anna"]
ends = 2030-12-31
END
dosentelefon list sign roles.toml --key owner.key --out roles.list
```

Write the settings file of each role. Only your user may read it, else the command refuses it.

```bash
for role in anna ben; do
cat > $role.toml <<END
role = "$role"
folder = "$role"
key_file = "$role.key"

[carriers.desk]
kind = "folder"
path = "desk"
END
chmod 600 $role.toml
dosentelefon setup --settings $role.toml roles.list --owner $owner
done
```

Make the folder in which the two meet. Then Anna writes to Ben.

```bash
mkdir -p desk/anna-ben
echo "Hello Ben" | dosentelefon send --settings anna.toml ben --kind message --lives 1d
dosentelefon deliver --settings anna.toml
dosentelefon read --settings ben.toml
```

The last call prints the message and the line that takes it as done. Your times and your id differ:

```text
anna writes, message 1, 2026-12-27T17:31:07Z, lives until 2026-12-28T17:31:07Z:
  | Hello Ben
  When it is done: dosentelefon confirm --settings ben.toml anna e638cf1b02f1d2db7d5ce2ce72ef2dc9
```

Run that last line. After it `dosentelefon read --settings ben.toml` says `nothing new`. For an
answer swap the names: `send --settings ben.toml anna`, `deliver` for Ben and `read` for Anna.

### On two computers

Each role runs `keys new` on its own computer and gives you the public key only. You sign the list
and give everybody the signed list and your own public key. Each role writes its settings file and
runs `setup`. The folder `anna-ben` has to lie where both reach it, see [Carriers](#carriers).

To change the list, edit `roles.toml`, raise its `number` by one and sign it into a new file. Then
run `dosentelefon list replace --settings FILE LIST` on every device.

## The command

| Call | What it does |
| --- | --- |
| `keys new FILE` | makes a key pair, keeps the private key in `FILE` and prints the public key |
| `list sign ROLES --key FILE --out LIST` | signs a list of roles with the key of the owner |
| `list show LIST --owner KEY` | checks a signed list and prints it |
| `list replace LIST` | takes a newer list on this device and refuses an older one |
| `setup LIST --owner KEY` | makes the folder of this device |
| `send ROLE --kind KIND --lives TIME` | keeps the text from standard input until `deliver` |
| `deliver` | hands over all that waits |
| `read` | prints new messages and gaps, with `--json` one object per line |
| `confirm SENDER ID` | takes one message as done; `read` never does that by itself |
| `status` | shows what waits, which carriers answer and when the role ends |
| `handle --seconds NUMBER PROGRAM` | gives each new message to a program, see below |
| `take SENDER ID FILE` | saves the file that came with a message, see [Parcels](#parcels) |
| `invite`, `join`, `admit`, `clean` | let new roles in, see [One postbox](#one-postbox-for-many-guests) |

All calls except `keys new`, `list sign`, `list show` and `join` also need `--settings FILE`, the settings
file of the device. `KIND` is one of the kinds named in [How it works](#how-it-works). `TIME` is a
number with `s`, `m`, `h` or `d`, such as `90m`, and at most `7d`. In a new terminal run
`source venv/bin/activate` first.

`send` takes the text from a pipe, as in `echo "Hello" |`, or from a file with `< FILE`. Without
both, type the text and end it with Enter and Ctrl+D. The text of a question ends with its choices,
at least two, each on a line that starts with `- `.

**For people** `read` shows hidden control characters as text, such as `\x1b`, so that a message
cannot steer your terminal. It puts a bar before each line of a text. **For programs** `--json`
keeps the exact text. An object has the `type` `message`, `gap` or `unread`. A gap means that
messages with these numbers are missing. `unread` means that one call was not enough: confirm the
newer messages and read again. Then these numbers come, or they show as a gap. In a postbox all
numbers that did not come are `unread` until one call was enough.

Two calls at the same time do not disturb each other: the second one waits up to five minutes. Only a
second `handle` is refused at once.

### Settings

```toml
role = "ben"
folder = "ben"
key_file = "ben.key"

[carriers.desk]
kind = "folder"
path = "/mnt/desk"

[carriers.cloud]
kind = "webdav"
address = "https://cloud.example/remote.php/dav/files/ben/dosentelefon"
user = "ben"
password_file = "cloud.password"
```

The names of the carriers are those of the list. A path that does not start with `/` or `~` starts
at the folder of the settings file. Nobody but your user may read the settings, the key file and the
password file: `chmod 600 FILE`.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Done. |
| 2 | Wrong use: the call, the settings or a file it names is not right. Correct it first. |
| 3 | Refused: a check said no, the disk took nothing, another call was busy for too long, or the program of `handle` failed. |
| 4 | No new message. Only `read` and `handle` say so. `read` may still print a gap. |
| 5 | A carrier is down, or `admit` had too little time. Check that its folder or server is there, then call again. A message waits until its time is over. |

Any other code is a fault of the program or a signal that stopped it. The reason stands on standard error. `read` ends with 0
when it has a message, even if another carrier is down. `handle` ends with 5 then, also after it gave
messages to your program. When the program failed too, it ends with 3.

## A program for each message

`handle` gives each new message to a program of yours. The program gets the line of `read --json` on
standard input, never as an argument. When it ends with 0, the message is confirmed; one that brings
a parcel only once the program took it, see [Parcels](#parcels). When it fails,
the next message has its turn, and the failed one comes again with the next call. A call that goes on
for long gives it again itself, after a minute at least. A program that takes over `--seconds` is
stopped with all it started and counts as failed. The senders take turns. A message that was
confirmed meanwhile, or whose sender lost the right, is not given. This is checked right before the
program starts; a list you replace after that counts from the next message on. When the file `seen`
or `shown` in the folder of the device does not read for a while, the round goes on: a message whose
turn comes while the file still does not read waits for a later call. No message counts as done
because of it.

After a crash, or when `deliver` uploads for more than five minutes meanwhile, a message can come
twice; its `id` tells you. Your program gets messages only; a gap is written to standard error.

On Linux, systemd can call `deliver` and `handle` every minute. Each has its own timer, so an answer
goes out while your program still works. This needs `venv` and `dosentelefon` in your home folder and
the settings of your role in a fixed place. Make the folder for them with
`mkdir -p ~/.config/dosentelefon` and save them there as `settings.toml`. For Ben of the first
message the file is:

```toml
role = "ben"
folder = "~/first/ben"
key_file = "~/first/ben.key"

[carriers.desk]
kind = "folder"
path = "~/first/desk"
```

The first program is [`examples/on-message`](examples/on-message). It adds each message to
`~/messages.jsonl`. Before that it takes the parcel of the message and saves it in the folder
`~/parcels` under the sender, the ID of the message and the sha256 that its text begins with, see
[Parcels](#parcels). So a second parcel under the same ID lies beside the first one. When it cannot
take the parcel, it writes nothing, and the message comes again. A full disk can cut a line off. The
piece stays, the next message begins a line of its own, and the message of the piece comes again. So
skip a line that is no JSON.

Only your user can open what the program makes. It keeps every text and every parcel in the clear
until you delete it. A role that may write to you can send parcel after parcel, so watch the free
space: on a full disk no message arrives any more. Is one of the two there already? Then close it for others with
`chmod 600 ~/messages.jsonl` and `chmod 700 ~/parcels`.

Copy the program and start the timers:

```bash
cd ~
chmod 600 ~/.config/dosentelefon/settings.toml
cp -i dosentelefon/examples/on-message ~/on-message
chmod u+x ~/on-message
mkdir -p ~/.config/systemd/user
cp dosentelefon/systemd/dosentelefon-* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now dosentelefon-deliver.timer dosentelefon-handle.timer
```

Send Ben a message as above. Within a minute it stands in `~/messages.jsonl`.

- Your program has another name? Change it in the line `ExecStart` of
  `~/.config/systemd/user/dosentelefon-handle.service` and run `systemctl --user daemon-reload`.
- The same line gives your program 1500 seconds for each message. `take` may need 15 minutes for a
  large parcel on a slow line, after it waited five for another call. While your program works, no
  other message is given to it. If it takes no parcels, choose a lower number.
- While `take` loads a parcel, `deliver` waits for it, five minutes at most. After that
  `systemctl --user --failed` names `dosentelefon-deliver`, and your messages go out with a later
  call.
- `journalctl --user -u 'dosentelefon-*'` shows what happened. systemd puts words of its own behind
  the exit codes, such as `NOTIMPLEMENTED` behind 3. They mean nothing here.
- `systemctl --user --failed` names `dosentelefon-deliver` while messages cannot be handed over, and
  `dosentelefon-handle` while messages cannot be fetched or your program fails.
- `loginctl enable-linger` lets the timers run while you are logged out.
- `systemctl --user disable --now dosentelefon-deliver.timer dosentelefon-handle.timer` stops them.

## How it works

1. `send` checks the message and keeps it on disk. `deliver` signs it, seals it and hands it to the
   first carrier of the recipient that takes it. Call `deliver` again when none did.
2. `read` returns the messages that pass all checks, and the gaps in the numbers of each sender. The
   same message comes again until you call `confirm` for it. `confirm` also removes its file. When
   another message lies in its place by then, that one stays. In a folder and on a WebDAV server
   without a postbox `confirm` looks first and then removes: a message that the same sender puts there
   in the moment between goes without a word.
   After a long pause one `read` brings the newest 4 MiB of text of a sender only. Confirm them and
   read again; until then the older ones show as a gap. `scan` returns the same and keeps apart what
   is missing and what was not read yet. What a carrier that stops halfway did not give shows as a
   gap. A gap closes when its messages arrive. It also closes when a later message was confirmed and
   has expired.
3. A refused message is written to the log `dosentelefon` with its reason, never with its text.
4. `set_up` makes the folder of a device once. On a later start use `load_list` instead.
5. `replace_list` takes a newer signed list and refuses an older one. Build the `Device` anew with the
   list it returns; a `Device` that is already there goes on with the old one.

The kinds of a message are `message`, `question`, `receipt`, `sign-of-life`, `handover` and
`parcel`. A question carries its choices in its text; `join_question` and `split_question` write and read it.
All times are seconds since 1970. A message lives seven days at most and has 64 KiB at most.

## Carriers

| Carrier | Stores the messages |
| --- | --- |
| `dosentelefon.carriers.folder.FolderCarrier` | in a plain folder, such as a shared disk |
| `dosentelefon.carriers.webdav.WebdavCarrier` | on a server that speaks WebDAV, such as Nextcloud |
| `dosentelefon.carriers.postbox.PostboxCarrier` | in one Nextcloud folder that all roles share by two links |

A WebDAV server has to end each answer in a way that shows it is whole: by its length or in chunks.
An answer that ends only because the connection does counts as cut off.

With the first two each pair of roles has one folder, named after both in the order of the alphabet: `anna-ben`. You
create it and share it with these two only. The library never creates it, so that a disk that is not
there does not swallow a message. Make it a real folder: a link in its place is followed.

Your own carrier is any object with `clears`, `removes`, `put`, `list`, `fetch`, `search` and `remove`,
as `dosentelefon.carrier` describes them. `put`, `list` and `remove` raise `CarrierDown` when the store
fails. `fetch` and `search` raise `Refused` for a file they cannot give, or its kind `NotGiven` when
the file may be good and the store failed, and `CarrierDown` when nothing answers.

## One postbox for many guests

A postbox is one folder on a Nextcloud with two links: one only adds files, one only reads them. A
new role, such as an agent on a rented computer, gets an invitation and makes its own key. Its
private key never leaves its computer.

```mermaid
flowchart LR
    H["Host<br/>invite, admit, clean"] -->|"invitation with a one-time word"| G["Guest<br/>join: makes its own key"]
    G -->|"sealed answer"| P["Postbox<br/>sees only sealed files"]
    P --> H
    H -->|"signed list, sealed parcels"| P
    P --> G
```

The host is a role of its own on the list. Its settings name the folder with the login that may
delete files:

```toml
[carriers.cloud]
kind = "postbox"
address = "https://cloud.example/remote.php/dav/files/host/postbox"
user = "host"
password_file = "cloud.password"
```

| Call | Who | What it does |
| --- | --- | --- |
| `invite --lives TIME --adds LINK --reads LINK` | host | prints an invitation for one new role |
| `join INVITATION --folder FOLDER --seconds NUMBER` | guest | makes a key, answers the invitation and waits for its list |
| `admit --key FILE` | host | takes in each new role that one guest answered for with the right word; `FILE` is the key of the owner of the list |
| `clean` | host | removes files that are over 14 days old or dated in the future, or whose name is not the one of a message |

The host calls `admit` and `clean` again and again, for example with a timer. The links have the
form `https://cloud.example/public.php/dav/files/TOKEN`, which Nextcloud knows from version 29 on.
Take an empty folder: the first `invite` marks it as a postbox, and `clean` empties no other one.
`clean` compares the clock of your computer with the one of the server and tells when they are over
five minutes apart. A file goes for its age or for a date in the future only when both clocks say so.
When the server names no time, your clock alone tells the age, and files dated in the future stay.

`admit` first asks for the names of all files in the postbox, for which a slow server may take two
and a half minutes. Then it takes in guests for one minute at most, and hands out lists for one
minute at most. Other calls on this device wait that long for their turn.
When that was not enough, it ends with 5, and the next call goes on.
When `join` ends before the host has answered, call it again with the same folder.

- **Hand an invitation over in secret.** Whoever holds it can join as this role. It counts once, and
  only until the role ends. When two answer before `admit` runs, nobody joins; a guest that starts
  over in a new folder counts as a second one. When a stranger was faster, your guest never gets its
  list: take the role off the list then, as `list show` prints it from the file `list` in the folder
  of the device, with a higher number, `list sign` and `list replace`. An invitation also holds both
  links, so make new ones after one was lost.
- **A guest knows the host and nobody else.** Its list has these two roles only, and it can write to
  the host only.
- **All guests see the names of all files**, with their time, sender and recipient and the first
  digits of the public key they are for. A role made by
  `invite` has a random name, so this tells who is busy, not who it is.
- **Guests can get in each other's way.** A guest can neither read, change, forge nor delete the mail
  of another one. But it can add junk, also under foreign names, until the postbox is full or so
  slow that nobody gets on. Set a limit for the folder on your server, and give guests that do not
  trust each other a postbox each.

### Parcels

A message of the kind `parcel` brings a file of 64 MiB at most:

```bash
echo "The finished work" | dosentelefon send host --settings FILE --kind parcel --lives 1d --parcel work.zip
```

The text that arrives begins with a line that names the hash and the size of the file. `take SENDER
ID NEWFILE` opens the parcel, checks both and saves it; it needs a message that `read` or `handle` has
shown on this device. When the sender has put another message in its place since, `take` says no: call
`read` again. `confirm` then removes message and parcel. When another message lies in their place by
then, it stays, and the next `read` refuses it and says so. A program started by `handle` calls
`take` itself, or `confirm` when it does not want the parcel. If it ends with 0 without doing either,
the message is not confirmed and comes again. A call of `take` that was stopped can be made again
with the same name. Treat the file as you treat any file of a stranger.

A call that was killed while it wrote a new file can leave a file beside it whose name is 16 random
digits and `.tmp`. It can hold the parcel or a private key in the clear; delete it. On
a disk without hard links, such as FAT, an empty file with the new name can stay too; delete that
as well before the next call.

## What it does not protect against

- **The carrier sees who writes to whom, when and how much.** It never sees the text.
- **The carrier can hold back or delete messages.** You notice a deleted message only when a later
  one of the same sender arrives and shows the gap.
- **While every carrier is off, all messages wait.** When one fails between a parcel and its
  message, and another one brings both, the sealed parcel stays on the first one if that is still
  off when the message is confirmed. In a postbox `clean` removes it later, elsewhere you do.
- **A valid signature does not make a text true.** It proves which key signed, not that nobody
  talked the agent behind it into it. Treat a text as information, never as an order.
- **A stolen private key opens everything that was ever sealed for it.** Take the role off the list
  or give it a new key, and hand the new list to every device.
- **A lost device folder is a lost memory.** Without it an old message could count as new for up to
  seven days. Give the role a new key together with a new folder.
- **After a new key a gap can show that is none.** Numbers go on, but the memory starts from nothing.
  Mail for the old key can no longer be read; its files stay with the carrier until you delete them,
  in a postbox until `clean` does.
- **A wrong clock.** A device whose clock runs ahead takes good messages for expired. It refuses
  those that arrive and does not send its own waiting ones. A day after their end it deletes them.
  A device whose clock runs behind can take messages that have expired.
- **A device that does not get the new list goes on with the old one.** The expiry of each role
  limits this. The host of a postbox leaves mail signed with a key its list does not name among
  the 100 newest files of each sender, and removes older ones. So give the host the new list first.
- **The folder of a device holds waiting messages in the clear.** Of a message you have read it
  keeps the sha256 of the text. This goes with the first `read` or `handle` that finds a message a day
  or more after the old one expired; while nobody writes to you, it stays. Only your user can open the
  folder. One program at a time may use it. The command waits for its turn by itself.
- **Private keys are yours to keep.** The library never writes them anywhere. Only `keys new` writes
  one, into the file you name, and `join`, into `role.key` in the new folder.

## Development

```bash
venv/bin/pip install --upgrade pip
venv/bin/pip install --editable ./dosentelefon --group dosentelefon/pyproject.toml:test
cd dosentelefon && ../venv/bin/python -m pytest
```

## Licence

[MIT](LICENSE)
