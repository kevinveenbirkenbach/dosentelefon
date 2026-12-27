import json
from dataclasses import replace

import pytest
from nacl.signing import SigningKey

from dosentelefon.envelope import MOST_BYTES
from dosentelefon.errors import Refused
from dosentelefon.roles import (
    PURPOSE,
    RoleList,
    check_right,
    encode_list,
    find_role,
    open_list,
    sign_list,
)
from tests.samples import DAY, NOW


def signed_json(operator, body):
    return bytes(
        operator.sign(PURPOSE + json.dumps(body, sort_keys=True, indent=1).encode())
    )


def test_a_signed_list_opens_to_the_same_list(operator, role_list):
    assert open_list(sign_list(role_list, operator), operator.verify_key) == role_list


def test_a_list_signed_by_another_key_is_refused(operator, role_list):
    with pytest.raises(Refused, match="operator"):
        open_list(sign_list(role_list, SigningKey.generate()), operator.verify_key)


def test_a_list_with_a_changed_byte_is_refused(operator, role_list):
    signed = sign_list(role_list, operator)
    for place in range(0, len(signed), 7):
        changed = bytearray(signed)
        changed[place] ^= 1
        with pytest.raises(Refused, match="operator"):
            open_list(bytes(changed), operator.verify_key)


def test_a_signature_for_something_else_is_no_list(operator, role_list):
    body = encode_list(role_list).removeprefix(PURPOSE)
    with pytest.raises(Refused, match="fixed form"):
        open_list(bytes(operator.sign(body)), operator.verify_key)


def test_a_list_over_the_limit_is_refused(operator):
    with pytest.raises(Refused, match="64 KiB"):
        open_list(
            bytes(operator.sign(PURPOSE + b" " * MOST_BYTES)), operator.verify_key
        )


@pytest.mark.parametrize(
    "change",
    [
        {"key": "00" * 32},
        {"key": "00"},
        {"key": 5},
        {"carriers": "first"},
        {"may_write_to": "robots"},
        {"expiry": "never"},
        {"expiry": True},
        {"extra": 1},
    ],
)
def test_a_role_in_the_wrong_form_is_refused(change, operator, role_list):
    body = json.loads(encode_list(role_list).removeprefix(PURPOSE))
    body["roles"]["walle"].update(change)
    with pytest.raises(Refused, match="fixed form"):
        open_list(signed_json(operator, body), operator.verify_key)


@pytest.mark.parametrize("body", [[], {}, {"number": 1}, {"number": 1.5, "roles": {}}])
def test_a_body_in_the_wrong_form_is_refused(body, operator):
    with pytest.raises(Refused, match="fixed form"):
        open_list(signed_json(operator, body), operator.verify_key)


def test_a_name_that_is_no_role_name_is_refused(operator, role_list):
    odd = RoleList(1, {"walle-robots": role_list.roles["walle"]})
    with pytest.raises(Refused, match="role name"):
        open_list(sign_list(odd, operator), operator.verify_key)


def test_an_unknown_and_an_expired_role_are_refused(role_list):
    with pytest.raises(Refused, match="not on the list"):
        find_role(role_list, "mallory", NOW)
    with pytest.raises(Refused, match="has expired"):
        find_role(role_list, "walle", NOW + 90 * DAY)
    assert find_role(role_list, "walle", NOW + 90 * DAY - 1) == role_list.roles["walle"]


def test_walle_may_write_to_robots_only(role_list):
    check_right(role_list, "walle", "robots", NOW)
    for other in ("hermes", "walle"):
        with pytest.raises(Refused, match=f"walle may not write to {other}"):
            check_right(role_list, "walle", other, NOW)


def test_a_role_without_rights_writes_to_nobody(role_list):
    mute = replace(role_list.roles["walle"], may_write_to=())
    with pytest.raises(Refused, match="may not write"):
        check_right(
            RoleList(8, role_list.roles | {"walle": mute}), "walle", "robots", NOW
        )
