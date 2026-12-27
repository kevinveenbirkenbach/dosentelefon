from pathlib import Path

import pytest

from dosentelefon.files import write_whole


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
