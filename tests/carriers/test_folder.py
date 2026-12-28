import os
import stat

import pytest

from dosentelefon.carriers.folder import FolderCarrier
from dosentelefon.errors import CarrierDown, NotGiven, Refused


def test_what_is_no_plain_file_does_not_stop_the_reader(tmp_path):
    box = tmp_path / "robots-walle"
    box.mkdir()
    os.mkfifo(box / "robots-1")
    (box / "robots-2").mkdir()
    os.mknod(box / "robots-3", stat.S_IFSOCK | 0o600)
    for name in ("robots-1", "robots-2", "robots-3"):
        with pytest.raises(Refused) as caught:
            FolderCarrier(tmp_path).fetch("robots-walle", name)
        assert caught.type is Refused


def test_a_link_under_a_message_name_leads_nowhere(tmp_path):
    box = tmp_path / "robots-walle"
    box.mkdir()
    (tmp_path / "private").write_bytes(b"not for you")
    (box / "robots-1").symlink_to(tmp_path / "private")
    with pytest.raises(Refused) as caught:
        FolderCarrier(tmp_path).fetch("robots-walle", "robots-1")
    assert caught.type is Refused


def test_a_disk_that_is_not_there_is_told_from_a_file_that_is_gone(tmp_path):
    carrier = FolderCarrier(tmp_path)
    with pytest.raises(NotGiven):
        carrier.fetch("robots-walle", "robots-1")
    (tmp_path / "robots-walle").mkdir()
    with pytest.raises(Refused) as gone:
        carrier.fetch("robots-walle", "robots-1")
    assert not isinstance(gone.value, NotGiven)


def test_a_disk_that_is_not_there_counts_as_down(tmp_path):
    carrier = FolderCarrier(tmp_path / "not-mounted")
    with pytest.raises(CarrierDown):
        carrier.put("robots-walle", "robots-1", b"one")
    assert not (tmp_path / "not-mounted").exists()


def test_folders_under_message_names_use_up_no_file_handles(tmp_path):
    (tmp_path / "robots-walle" / "robots-1").mkdir(parents=True)
    before = len(os.listdir("/dev/fd"))
    for _ in range(20):
        with pytest.raises(Refused):
            FolderCarrier(tmp_path).fetch("robots-walle", "robots-1")
    assert len(os.listdir("/dev/fd")) == before
