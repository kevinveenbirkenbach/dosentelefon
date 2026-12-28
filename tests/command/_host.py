import json

from tests.carriers.webdav_server import PASSWORD, USER
from tests.command._home import LATER, call, start, write_table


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
