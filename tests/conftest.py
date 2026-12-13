import os
from pathlib import Path

import pytest


@pytest.fixture
def tree(tmp_path):
    """A small folder tree with known duplicates.

    a/report.pdf == b/report.pdf == b/old/report copy.pdf   (40 KB)
    a/song.mp3 == a/song (1).mp3                            (5 KB)
    a/head.bin and b/head.bin: same size, same first and last 16 KB, different middle
    a/unique.txt
    a/empty1, b/empty2: empty files
    """
    a = tmp_path / "a"
    b = tmp_path / "b"
    (b / "old").mkdir(parents=True)
    a.mkdir()
    report = os.urandom(40_000)
    for p in (a / "report.pdf", b / "report.pdf", b / "old" / "report copy.pdf"):
        p.write_bytes(report)
    song = os.urandom(5_000)
    (a / "song.mp3").write_bytes(song)
    (a / "song (1).mp3").write_bytes(song)
    head = bytearray(os.urandom(100_000))
    (a / "head.bin").write_bytes(bytes(head))
    head[50_000] ^= 0xFF
    (b / "head.bin").write_bytes(bytes(head))
    (a / "unique.txt").write_text("only one of me")
    (a / "empty1").write_bytes(b"")
    (b / "empty2").write_bytes(b"")
    return tmp_path


def names(group):
    return sorted(str(e.path.relative_to(e.path.parents[len(e.path.parts) - 1])) for e in group.all_paths())


def rel(root: Path, group):
    return sorted(e.path.relative_to(root).as_posix() for e in group.all_paths())
