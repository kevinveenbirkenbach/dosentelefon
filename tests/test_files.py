import os
import stat
from pathlib import Path

import pytest

from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.files import write_whole


@pytest.fixture
def open_umask():
    before = os.umask(0o022)
    yield
    os.umask(before)


def rights_of(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_a_write_that_stops_halfway_leaves_the_old_file(tmp_path, monkeypatch):
    def fail(*_):
        raise OSError("the disk is gone")

    path = tmp_path / "seen"
    write_whole(path, b"old")
    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="gone"):
        write_whole(path, b"new")
    assert [one.name for one in tmp_path.iterdir()] == ["seen"]
    assert path.read_bytes() == b"old"


@pytest.mark.usefixtures("open_umask")
def test_a_file_of_a_device_is_for_its_user_only_and_one_on_a_carrier_is_shared(
    tmp_path,
):
    write_whole(tmp_path / "waiting", b"in the clear")
    FolderCarrier(tmp_path.parent).put(tmp_path.name, "robots-1", b"sealed")
    assert rights_of(tmp_path / "waiting") == 0o600
    assert rights_of(tmp_path / "robots-1") == 0o644
