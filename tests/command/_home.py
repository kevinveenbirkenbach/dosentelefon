import json
import os
import shutil
import subprocess
import sysconfig
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(sysconfig.get_path("scripts")) / "dosentelefon"
LATER = "2090-01-01"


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


class Home:
    def __init__(self, folder, carrier, keys):
        self.folder = folder
        self.public = keys.public
        for path in keys.folder.iterdir():
            shutil.copy2(path, folder)
        for role in ("anna", "ben"):
            own = {"role": role, "folder": role, "key_file": f"{role}.key"}
            quoted = {name: json.dumps(value) for name, value in own.items()}
            write_table(folder / f"{role}.toml", {"": quoted, "carriers.desk": carrier})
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
