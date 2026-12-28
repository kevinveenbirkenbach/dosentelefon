import threading
from dataclasses import replace

import pytest
from nacl.signing import SigningKey

from dosentelefon.device import Device, set_up
from dosentelefon.envelope import Message
from dosentelefon.roles import Role, RoleList, sign_list
from tests.carriers._link_server import make_link_server
from tests.carriers.webdav_server import make_server
from tests.memory_carrier import MemoryCarrier
from tests.samples import DAY, NOW


@pytest.fixture
def operator():
    return SigningKey.generate()


@pytest.fixture
def keys():
    return {name: SigningKey.generate() for name in ("robots", "walle", "hermes")}


@pytest.fixture
def role_list(keys):
    rights = {
        "robots": ("walle", "hermes", "robots"),
        "walle": ("robots",),
        "hermes": ("robots", "walle"),
    }
    return RoleList(
        7,
        {
            name: Role(
                key.verify_key, ("first", "second"), rights[name], NOW + 90 * DAY
            )
            for name, key in keys.items()
        },
    )


@pytest.fixture
def message():
    return Message(
        1, "ab" * 16, "walle", "robots", "message", 1, NOW, NOW + DAY, "the soup is on"
    )


@pytest.fixture
def devices(tmp_path, keys, role_list, operator):
    signed = sign_list(role_list, operator)
    for name in keys:
        set_up(tmp_path / name, signed, operator.verify_key)
    return {
        name: Device(tmp_path / name, name, key, role_list, {})
        for name, key in keys.items()
    }


@pytest.fixture
def carriers():
    return {"first": MemoryCarrier(), "second": MemoryCarrier()}


@pytest.fixture
def walle(devices, carriers):
    return replace(devices["walle"], carriers=carriers)


@pytest.fixture
def robots(devices, carriers):
    return replace(devices["robots"], carriers=carriers)


def served(server):
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "served"
    root.mkdir()
    yield from served(make_server(root))


@pytest.fixture
def link_server(tmp_path):
    root = tmp_path / "postbox"
    root.mkdir()
    yield from served(make_link_server(root))
