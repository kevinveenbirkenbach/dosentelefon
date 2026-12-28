import json

from tests.command._home import finish
from tests.command._host import admit_when_asked


def test_the_word_counts_once_and_only_for_its_role(host):
    path, facts = host.invite("one.json")
    _, other = host.invite("two.json")
    wrong = host.folder / "wrong.json"
    wrong.write_text(json.dumps(facts | {"word": other["word"]}))
    assert finish(host.join(wrong, "thief", 1)).code == 3
    done = host.admit()
    assert done.code == 4
    assert "the one-time word is wrong" in done.err
    assert not list(host.root.glob("*.list"))
    assert not list(host.root.glob("*.join"))
    guest = host.join(path, "guest", 60)
    admit_when_asked(host, 1)
    assert finish(guest).code == 0
    late = host.join(path, "late", 1)
    assert finish(late).code == 3
    assert host.admit().code == 4
    assert host.run("clean").code == 0


def test_when_two_answer_an_invitation_nobody_joins(host):
    path, facts = host.invite("one.json")
    for name in ("guest", "finder"):
        assert finish(host.join(path, name, 1)).code == 3
    done = host.admit()
    assert done.code == 4
    assert f"several answered for {facts['role']}" in done.err
    assert not list(host.root.glob("*.list"))
    assert not list((host.folder / "host" / "invited").iterdir())


def test_a_copy_of_an_answer_counts_once_and_goes(host):
    path, _ = host.invite("one.json")
    assert finish(host.join(path, "guest", 1)).code == 3
    [answer] = host.root.glob("*.join")
    parts = answer.name.split("-")
    copy = "-".join([*parts[:-1], f"{'0' * 16}.join"])
    answer.with_name(copy).write_bytes(answer.read_bytes())
    done = host.admit()
    assert done.code == 0, done.err
    assert "several" not in done.err
    assert not list(host.root.glob("*.join"))


def test_a_guest_that_was_let_in_late_goes_on(host):
    path, _ = host.invite("one.json")
    (host.folder / "guest").mkdir(mode=0o700)
    assert finish(host.join(path, "guest", 1)).code == 3
    assert host.admit().code == 0
    assert finish(host.join(path, "guest", 1)).code == 0
    again = finish(host.join(path, "guest", 1))
    assert again.code == 3
    assert "is there already" in again.err


def test_an_invitation_of_a_role_that_is_on_the_list_is_used_up(host):
    path, _ = host.invite("one.json")
    [left] = (host.folder / "host" / "invited").iterdir()
    kept = left.read_bytes()
    assert finish(host.join(path, "guest", 1)).code == 3
    assert host.admit().code == 0
    left.write_bytes(kept)
    assert finish(host.join(path, "finder", 1)).code == 3
    assert host.admit().code == 4
    assert not left.exists()


def test_a_postbox_that_is_down_is_named(host, link_server):
    path, _ = host.invite("one.json")
    link_server.shutdown()
    link_server.server_close()
    for done in (finish(host.join(path, "guest", 1)), host.admit(), host.run("clean")):
        assert done.code == 5
        assert "does not answer" in done.err


def test_an_answer_that_cannot_be_read_now_is_taken_in_later(host, link_server):
    path, _ = host.invite("one.json")
    assert finish(host.join(path, "guest", 1)).code == 3
    link_server.broken.add("GET")
    assert host.admit().code == 5
    link_server.broken.clear()
    assert host.admit().code == 0


def test_no_private_key_stands_in_an_invitation_or_goes_to_the_postbox(host):
    path, facts = host.invite("one.json")
    guest = host.join(path, "guest", 60)
    admit_when_asked(host, 1)
    assert finish(guest).code == 0
    key = (host.folder / "guest" / "role.key").read_text().split()[-1]
    own = (host.folder / "host.key").read_text().split()[-1]
    assert not {key, own} & set(facts.values())
    for path in host.root.iterdir():
        data = path.read_bytes()
        for one in (key, own, facts["word"]):
            assert one.encode() not in data
            assert bytes.fromhex(one) not in data


def test_an_invitation_that_was_not_answered_in_time_ends(host):
    host.invite("one.json")
    [path] = (host.folder / "host" / "invited").iterdir()
    path.write_text(json.dumps(json.loads(path.read_text()) | {"expiry": 1}))
    assert host.admit().code == 4
    assert not path.exists()


def test_a_file_that_is_no_invitation_is_named(host):
    path = host.folder / "bad.json"
    path.write_text("[]")
    done = finish(host.join(path, "guest", 1))
    assert done.code == 2
    assert "is no invitation" in done.err
    assert not (host.folder / "guest").exists()
