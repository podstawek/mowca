"""The hot cache's sync (deploy/hotcache/sync.py): what it copies, and above all what it
must not do — empty the cache, or serve half a download."""

import importlib.util
import os
import shutil
import struct
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "hotcache_sync", Path(__file__).parent.parent / "deploy/hotcache/sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

needs_rsync = pytest.mark.skipif(not shutil.which("rsync"), reason="no rsync here")


@pytest.fixture(autouse=True)
def no_margin(monkeypatch):
    monkeypatch.setattr(sync, "FREE_MARGIN", 0)       # /tmp here is small


def zim(path: Path, body: int = 200, cut: int = 0, mtime: int = 1_700_000_000) -> Path:
    """A file with a ZIM's header: `cut` bytes short of what the header promises."""
    head = bytearray(sync.CHECKSUM_POS + 8)
    head[:4] = b"ZIM\x04"
    size = len(head) + body
    struct.pack_into("<Q", head, sync.CHECKSUM_POS, size - 16)
    path.write_bytes(bytes(head) + b"x" * (body - cut))
    os.utime(path, (mtime, mtime))
    return path


def test_a_whole_zim_and_a_part_of_one(tmp_path):
    assert sync.complete(zim(tmp_path / "a.zim"))
    assert not sync.complete(zim(tmp_path / "b.zim", cut=1))
    assert not sync.complete(tmp_path / "missing.zim")
    (tmp_path / "c.zim").write_bytes(b"not a zim at all, and quite long enough" * 9)
    assert not sync.complete(tmp_path / "c.zim")


def test_a_source_that_is_not_there_never_reaches_the_copy(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    cache.mkdir()
    (cache / "kept.mp3").write_text("x")
    with pytest.raises(sync.Trouble, match="not mounted"):
        sync.sync_music(source, cache, mount=tmp_path)    # a plain folder is no mount
    with pytest.raises(sync.Trouble, match="empty"):
        sync.sync_music(source, cache, mount=Path("/"))
    assert (cache / "kept.mp3").exists()


@needs_rsync
def test_music_copies_only_mp3s_and_follows_the_source(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    (source / "Album").mkdir(parents=True)
    (source / "Pictures").mkdir()
    (source / "Album/01 - A - one.mp3").write_text("x")
    (source / "Album/02 - A - two.MP3").write_text("x")
    (source / "Album/cover.jpg").write_text("x")
    (source / "Pictures/a.png").write_text("x")
    assert sync.sync_music(source, cache, mount=Path("/"), dry_run=True) == (
        "music: 2 copied, 0 removed")
    assert not cache.exists()
    assert sync.sync_music(source, cache, mount=Path("/")) == "music: 2 copied, 0 removed"
    assert sorted(p.name for p in cache.rglob("*") if p.is_file()) == [
        "01 - A - one.mp3", "02 - A - two.MP3"]
    assert not (cache / "Pictures").exists()
    (source / "Album/02 - A - two.MP3").unlink()
    assert sync.sync_music(source, cache, mount=Path("/")) == "music: 0 copied, 1 removed"
    assert sync.sync_music(source, cache, mount=Path("/")) == "music: 0 copied, 0 removed"


@needs_rsync
def test_too_much_gone_at_once_stops_the_clearing(tmp_path, monkeypatch):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    for n in range(3):
        (source / f"{n}.mp3").write_text("x")
    sync.sync_music(source, cache, mount=Path("/"))
    (source / "0.mp3").unlink()
    (source / "1.mp3").unlink()
    monkeypatch.setattr(sync, "MAX_DELETE", 1)
    with pytest.raises(sync.Trouble, match="rsync exit 25"):
        sync.sync_music(source, cache, mount=Path("/"))


class Kiwix:
    def __init__(self, folder="", files=()):
        self.folder, self.files, self.started = folder, set(files), []

    def serving(self):
        return self.folder, self.files

    def start(self, target):
        self.started.append(sorted(p.name for p in target.iterdir()))
        self.folder, self.files = str(target), {
            z[-1].name for z in sync.books(target).values()}


def wiki(source, cache, kiwix, busy=False):
    return sync.sync_wikipedia(source, cache, mount=Path("/"), busy=lambda: busy,
                               now_serving=kiwix.serving, start=kiwix.start)


EN, EN2 = "wikipedia_en_all_maxi_2026-08.zim", "wikipedia_en_all_maxi_2026-09.zim"
PL = "wikipedia_pl_all_maxi_2026-08.zim"


@needs_rsync
def test_the_newest_whole_zims_are_copied_and_kiwix_moved_to_them(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    zim(source / EN)
    zim(source / PL)
    (source / "enwiki-pages.xml.bz2").write_text("not for the cache")
    kiwix = Kiwix(str(source), {EN, PL})
    assert wiki(source, cache, kiwix) == "wikipedia: 2 copied, 0 removed, Kiwix restarted"
    assert sorted(p.name for p in cache.iterdir()) == [EN, PL]
    # nothing new: no copy, no restart
    assert wiki(source, cache, kiwix) == "wikipedia: 0 copied, 0 removed"
    assert len(kiwix.started) == 1


@needs_rsync
def test_a_month_in_mid_download_is_not_copied_and_the_old_stays(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    zim(source / EN)
    kiwix = Kiwix()
    wiki(source, cache, kiwix)
    zim(source / EN2, cut=50)                         # wget -c, at the final name
    assert wiki(source, cache, kiwix) == "wikipedia: 0 copied, 0 removed"
    assert [p.name for p in cache.iterdir()] == [EN]


@needs_rsync
def test_a_new_month_replaces_the_old_only_after_kiwix_has_moved(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    zim(source / EN)
    kiwix = Kiwix()
    wiki(source, cache, kiwix)
    zim(source / EN2)
    assert wiki(source, cache, kiwix) == "wikipedia: 1 copied, 1 removed, Kiwix restarted"
    assert kiwix.started[-1] == [EN, EN2]             # both there as it restarted
    assert [p.name for p in cache.iterdir()] == [EN2]


@needs_rsync
def test_kiwix_failing_to_start_leaves_the_old_month(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    zim(source / EN)
    kiwix = Kiwix()
    wiki(source, cache, kiwix)
    zim(source / EN2)

    def no(target):
        raise sync.Trouble("kiwix did not start")

    with pytest.raises(sync.Trouble):
        sync.sync_wikipedia(source, cache, mount=Path("/"), busy=lambda: False,
                            now_serving=kiwix.serving, start=no)
    assert sorted(p.name for p in cache.iterdir()) == [EN, EN2]


def test_a_running_download_waits_for_another_night(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    zim(source / EN)
    assert "left for another night" in wiki(source, cache, Kiwix(), busy=True)
    assert not cache.exists()


@needs_rsync
def test_what_a_killed_copy_left_behind_goes(tmp_path):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    cache.mkdir()
    zim(source / EN)
    (cache / f".{EN}.Ab12Cd").write_text("half")
    wiki(source, cache, Kiwix())
    assert [p.name for p in cache.iterdir()] == [EN]


def test_no_room_for_a_zim_copies_nothing(tmp_path, monkeypatch):
    source, cache = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    zim(source / EN)
    monkeypatch.setattr(sync, "FREE_MARGIN", 1 << 62)
    with pytest.raises(sync.Trouble, match="no room"):
        wiki(source, cache, Kiwix())
    assert list(cache.iterdir()) == []
