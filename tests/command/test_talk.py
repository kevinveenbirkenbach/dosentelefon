from tests.command._home import finish, start


def test_two_roles_talk_until_each_message_is_confirmed(any_home):
    id = any_home.write("anna", "Hello Ben\n")
    assert any_home.run("ben", "read").code == 4
    assert any_home.run("anna", "deliver").code == 0
    first, again = any_home.read("ben"), any_home.read("ben")
    assert first == again
    assert [(one["id"], one["sender"], one["text"]) for one in first] == [
        (id, "anna", "Hello Ben\n")
    ]
    assert any_home.run("ben", "confirm", "anna", id).code == 0
    assert any_home.run("ben", "read").code == 4
    assert list(any_home.box.iterdir()) == []

    any_home.write("ben", "Hello Anna")
    any_home.run("ben", "deliver")
    assert [one["text"] for one in any_home.read("anna")] == ["Hello Anna"]


def test_a_message_waits_while_the_carrier_is_down(any_home):
    any_home.write("anna", "Hello Ben")
    any_home.stop()
    assert any_home.run("anna", "deliver").code == 5
    assert any_home.run("anna", "status").code == 5
    assert any_home.run("ben", "read").code == 5
    any_home.start()
    assert any_home.run("anna", "status").code == 0
    assert any_home.run("anna", "deliver").code == 0
    assert [one["text"] for one in any_home.read("ben")] == ["Hello Ben"]


def test_a_message_that_was_read_is_confirmed_while_the_carrier_is_down(any_home):
    id = any_home.write("anna", "Hello Ben")
    any_home.run("anna", "deliver")
    any_home.read("ben")
    any_home.stop()
    assert any_home.run("ben", "confirm", "anna", id).code == 0
    any_home.start()
    assert any_home.run("ben", "read").code == 4


def test_calls_at_the_same_time_lose_and_double_nothing(any_home):
    texts = [f"text {number}" for number in range(8)]
    words = any_home.words("anna", "send", "ben", "--kind", "message", "--lives", "1d")
    sends = [start(*words) for _ in texts]
    assert {finish(one, text).code for one, text in zip(sends, texts, strict=True)} == {
        0
    }

    delivers = [start(*any_home.words("anna", "deliver")) for _ in range(3)]
    assert {finish(one).code for one in delivers} == {0}
    found = any_home.read("ben")
    assert sorted(one["text"] for one in found) == texts
    assert [one["number"] for one in found] == list(range(1, 9))

    confirms = [
        start(*any_home.words("ben", "confirm", "anna", one["id"])) for one in found
    ]
    assert {finish(one).code for one in confirms} == {0}
    assert any_home.run("ben", "read").code == 4


def test_a_missing_message_is_shown_as_a_gap(home):
    for text in ("one", "two", "three"):
        home.write("anna", text)
    home.run("anna", "deliver")
    for file in sorted(home.box.iterdir())[:2]:
        file.unlink()
    *_, gap = home.read("ben")
    assert gap == {"type": "gap", "sender": "anna", "first": 1, "last": 2}
    assert "1 to 2 of anna" in home.run("ben", "read").out
