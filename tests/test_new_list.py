from dataclasses import replace

import pytest
from nacl.signing import SigningKey

from dosentelefon.carrier import MOST_NAMES
from dosentelefon.device import file_name, load_list, replace_list
from dosentelefon.envelope import seal
from dosentelefon.errors import Refused
from dosentelefon.inbox import confirm, read
from dosentelefon.outbox import deliver
from dosentelefon.roles import RoleList, sign_list
from tests.samples import BOX, NOW, TEXT, write


def test_numbers_of_a_thief_hide_no_gap_after_a_new_key(
    walle, robots, carriers, keys, role_list
):
    honest = write(walle, "robots", TEXT, NOW)
    stolen = replace(honest, id="cd" * 16, number=10**15)
    carriers["first"].files[BOX, file_name(stolen, robots.key.verify_key)] = seal(
        stolen, keys["walle"], robots.key.verify_key
    )
    for message in read(robots, NOW)[0]:
        confirm(robots, message, NOW)
    fresh = SigningKey.generate()
    changed = replace(role_list.roles["walle"], key=fresh.verify_key)
    newer = RoleList(8, role_list.roles | {"walle": changed})
    walle, robots = (
        replace(walle, key=fresh, role_list=newer),
        replace(robots, role_list=newer),
    )
    sent = [write(walle, "robots", TEXT, NOW) for _ in range(3)]
    assert [message.number for message in sent] == [2, 3, 4]
    del carriers["first"].files[BOX, file_name(sent[1], robots.key.verify_key)]
    assert read(robots, NOW) == ([sent[0], sent[2]], {"walle": [(1, 1), (3, 3)]})


def with_new_key(device, others):
    fresh = SigningKey.generate()
    roles = device.role_list.roles
    changed = replace(roles[device.role], key=fresh.verify_key)
    newer = RoleList(device.role_list.number + 1, roles | {device.role: changed})
    return replace(device, key=fresh, role_list=newer), replace(others, role_list=newer)


def test_a_new_key_of_the_reader_hides_no_gap(walle, robots, carriers):
    for _ in range(3):
        confirm(robots, write(walle, "robots", TEXT, NOW), NOW)
    robots, walle = with_new_key(robots, walle)
    lost, last = (write(walle, "robots", TEXT, NOW) for _ in range(2))
    del carriers["first"].files[BOX, file_name(lost, robots.key.verify_key)]
    assert read(robots, NOW) == ([last], {"walle": [(1, 4)]})


def test_a_repeat_after_a_new_key_is_refused(walle, robots, carriers):
    carriers["first"].lose_answers = carriers["second"].down = True
    sent = write(walle, "robots", TEXT, NOW)
    confirm(robots, sent, NOW)
    robots, walle = with_new_key(robots, walle)
    carriers["first"].lose_answers = False
    deliver(walle, NOW)
    assert read(robots, NOW)[0] == []


def test_mail_for_an_old_key_does_not_block_the_box(walle, robots, caplog):
    for _ in range(MOST_NAMES + 5):
        write(walle, "robots", TEXT, NOW)
    robots, walle = with_new_key(robots, walle)
    fresh = write(walle, "robots", TEXT, NOW)
    assert read(robots, NOW)[0] == [fresh]
    assert "refused" not in caplog.text


def test_a_role_taken_from_the_list_neither_sends_nor_reads(
    walle, robots, operator, role_list
):
    write(robots, "walle", TEXT, NOW)
    write(walle, "robots", TEXT, NOW)
    roles = {name: role for name, role in role_list.roles.items() if name != "walle"}
    signed = sign_list(RoleList(8, roles), operator)
    robots, walle = (
        replace(one, role_list=replace_list(one.folder, signed, operator.verify_key))
        for one in (robots, walle)
    )
    assert read(robots, NOW)[0] == []
    with pytest.raises(Refused, match="not on the list"):
        write(robots, "walle", TEXT, NOW)
    with pytest.raises(Refused, match="not on the list"):
        write(walle, "robots", TEXT, NOW)
    with pytest.raises(Refused, match="not on the list"):
        read(walle, NOW)


def test_a_waiting_message_is_sealed_for_the_key_of_the_newest_list(
    walle, robots, carriers, role_list
):
    carriers["first"].down = carriers["second"].down = True
    sent = write(walle, "robots", TEXT, NOW)
    carriers["first"].down = False
    fresh = SigningKey.generate()
    changed = replace(role_list.roles["robots"], key=fresh.verify_key)
    newer = RoleList(8, role_list.roles | {"robots": changed})
    deliver(replace(walle, role_list=newer), NOW)
    assert read(replace(robots, key=fresh, role_list=newer), NOW)[0] == [sent]
    with pytest.raises(Refused, match="key of this device"):
        read(replace(robots, role_list=newer), NOW)


def test_a_waiting_message_to_a_role_taken_from_the_list_stays_here(
    walle, carriers, role_list
):
    carriers["first"].down = carriers["second"].down = True
    write(walle, "robots", TEXT, NOW)
    carriers["first"].down = False
    deliver(
        replace(walle, role_list=RoleList(8, {"walle": role_list.roles["walle"]})), NOW
    )
    assert carriers["first"].files == {}


def test_a_list_with_a_lower_number_is_refused(walle, operator, role_list):
    key = operator.verify_key
    with pytest.raises(Refused, match="has the number 6, in use is 7"):
        replace_list(
            walle.folder, sign_list(RoleList(6, role_list.roles), operator), key
        )
    with pytest.raises(Refused, match="has the number 7, in use is 7"):
        replace_list(walle.folder, sign_list(RoleList(7, {}), operator), key)
    with pytest.raises(Refused, match="operator"):
        replace_list(
            walle.folder, sign_list(RoleList(8, {}), SigningKey.generate()), key
        )
    assert load_list(walle.folder, key) == role_list
    replace_list(walle.folder, sign_list(RoleList(8, {}), operator), key)
    assert load_list(walle.folder, key).number == 8
