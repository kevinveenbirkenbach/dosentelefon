import json
import os
import shutil
import subprocess
import sysconfig
from pathlib import Path
from types import SimpleNamespace

from tests.carriers.webdav_server import PASSWORD, USER

SCRIPT = Path(sysconfig.get_path("scripts")) / "dosentelefon"
LATER = "2090-01-01"
PROGRAMS = Path(__file__).with_name("programs")


def words_of(words):
    return [str(word) for word in (SCRIPT, *words)]


def start(*words, **options):
    env = {name: value for name, value in os.environ.items() if name != "COLUMNS"}
    env.pop("PYTHONUNBUFFERED", None)
    pipes = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
    return subprocess.Popen(words_of(words), umask=0, env=env, **(pipes | options))


def finish(process, text=""):
    data = text if isinstance(text, bytes) else text.encode()
    out, err = process.communicate(data, timeout=60)
    out, err = ((part or b"").decode() for part in (out, err))
    return SimpleNamespace(code=process.returncode, out=out, err=err)


def call(*words, text=""):
    return finish(start(*words), text)


def write_table(path, tables):
    lines = []
    for name, table in tables.items():
        lines += [f"[{name}]"] if name else []
        lines += [f"{key} = {value}" for key, value in table.items()]
    path.touch(mode=0o600)
    path.write_text("\n".join(lines))


def written(diary):
    return [json.loads(line) for line in diary.read_text().splitlines()]


def texts_in(diary):
    return [entry["message"]["text"] for entry in written(diary)]


def send_all(home, *texts):
    for text in texts:
        home.write("anna", text)
    home.run("anna", "deliver")


class Home:
    def __init__(self, folder, carrier, keys):
        self.folder = folder
        self.public = keys.public
        for path in keys.folder.iterdir():
            shutil.copy2(path, folder)
        for role in ("anna", "ben"):
            own = quoted(role=role, folder=role, key_file=f"{role}.key")
            write_table(folder / f"{role}.toml", {"": own, "carriers.desk": carrier})
        self.lists = 0
        signed = self.sign()
        for role in ("anna", "ben"):
            done = self.run(role, "setup", signed, "--owner", self.public["owner"])
            assert done.code == 0, done.err

    def write_roles(self, **changes):
        self.lists += 1
        tables = {"": {"number": self.lists}}
        for role, other in (("anna", "ben"), ("ben", "anna")):
            tables[f"roles.{role}"] = {
                "key": json.dumps(self.public[role]),
                "carriers": '["desk"]',
                "may_write_to": json.dumps([other]),
                "ends": LATER,
            } | changes.get(role, {})
        path = self.folder / f"roles-{self.lists}.toml"
        write_table(path, tables)
        return path

    def sign(self, **changes):
        path = self.write_roles(**changes)
        out = path.with_suffix(".list")
        done = call(
            "list", "sign", path, "--key", self.folder / "owner.key", "--out", out
        )
        assert done.code == 0, done.err
        return out

    def words(self, role, *words):
        group = 2 if words[0] == "list" else 1
        settings = ("--settings", self.folder / f"{role}.toml")
        return (*words[:group], *settings, *words[group:])

    def run(self, role, *words, text=""):
        return call(*self.words(role, *words), text=text)

    def write(self, role, text):
        return self.write_for(role, text, "1d")

    def write_for(self, role, text, lives):
        other = {"anna": "ben", "ben": "anna"}[role]
        done = self.run(
            role, "send", other, "--kind", "message", "--lives", lives, text=text
        )
        assert done.code == 0, done.err
        return done.out.strip()

    def read(self, role):
        done = self.run(role, "read", "--json")
        return [json.loads(line) for line in done.out.splitlines()]


def quoted(**table):
    return {name: json.dumps(value) for name, value in table.items()}


class Host:
    def __init__(self, folder, server):
        self.folder, self.root = folder, server.root
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.settings = folder / "host.toml"
        self.owner = folder / "owner.key"
        owner = call("keys", "new", self.owner).out.strip()
        host = call("keys", "new", folder / "host.key").out.strip()
        (folder / "password").touch(mode=0o600)
        (folder / "password").write_text(PASSWORD)
        own = quoted(role="host", folder="host", key_file="host.key")
        box = quoted(kind="postbox", address=f"{self.base}/dav", user=USER)
        box |= quoted(password_file="password")
        write_table(self.settings, {"": own, "carriers.cloud": box})
        entry = {"key": json.dumps(host), "carriers": '["cloud"]'}
        entry |= {"may_write_to": "[]", "ends": LATER}
        write_table(folder / "roles.toml", {"": {"number": 1}, "roles.host": entry})
        signed = folder / "roles.list"
        call(
            "list", "sign", folder / "roles.toml", "--key", self.owner, "--out", signed
        )
        assert self.run("setup", signed, "--owner", owner).code == 0

    def run(self, name, *words, text=""):
        return call(name, "--settings", self.settings, *words, text=text)

    def invite(self, name):
        links = ("--adds", f"{self.base}/adds", "--reads", f"{self.base}/reads")
        done = self.run("invite", "--lives", "2d", *links)
        assert done.code == 0, done.err
        path = self.folder / name
        path.write_text(done.out)
        return path, json.loads(done.out)

    def admit(self):
        return self.run("admit", "--key", self.owner)

    def join(self, invitation, name, seconds):
        words = (invitation, "--folder", self.folder / name, "--seconds", seconds)
        return start("join", *words)


def admit_when_asked(host, count):
    for _ in range(200):
        done = host.admit()
        if len(list(host.root.glob("*.list"))) == count:
            return done
    raise AssertionError(done.err)
