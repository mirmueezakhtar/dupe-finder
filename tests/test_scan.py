import os
import sys
from pathlib import Path

import pytest

from conftest import rel
from dupe_finder.scan import EDGE, Options, find_duplicates, human, looks_like_copy, order_for_keep


def test_finds_exact_duplicates_only(tree):
    groups, stats = find_duplicates([tree])
    found = [rel(tree, g) for g in groups]
    assert found == [
        ["a/report.pdf", "b/old/report copy.pdf", "b/report.pdf"],
        ["a/song (1).mp3", "a/song.mp3"],
    ]
    assert groups[0].wasted == 80_000
    assert groups[1].wasted == 5_000


def test_same_edges_different_middle_is_not_a_dupe(tree):
    groups, stats = find_duplicates([tree])
    assert not any("a/head.bin" in rel(tree, g) for g in groups)
    # the head.bin pair passed the partial hash and needed full hashing
    assert stats.full_hashed >= 2


def test_size_filter_skips_partial_hash_for_unique_sizes(tree):
    _, stats = find_duplicates([tree])
    # unique.txt has a unique size and is never opened
    assert stats.files == 8  # empty files skipped by min_size=1
    assert stats.partial_hashed == 7


def test_empty_files_when_asked(tree):
    groups, _ = find_duplicates([tree], Options(min_size=0))
    assert ["a/empty1", "b/empty2"] in [rel(tree, g) for g in groups]


def test_min_max_size_and_globs(tree):
    groups, _ = find_duplicates([tree], Options(min_size=10_000))
    assert [rel(tree, g) for g in groups] == [["a/report.pdf", "b/old/report copy.pdf", "b/report.pdf"]]
    groups, _ = find_duplicates([tree], Options(max_size=10_000))
    assert [rel(tree, g) for g in groups] == [["a/song (1).mp3", "a/song.mp3"]]
    groups, _ = find_duplicates([tree], Options(include=["*.mp3"]))
    assert len(groups) == 1
    groups, _ = find_duplicates([tree], Options(exclude=["old/"]))
    assert rel(tree, groups[0]) == ["a/report.pdf", "b/report.pdf"]


def test_hidden_and_vcs_folders(tree):
    (tree / ".cache").mkdir()
    (tree / ".cache" / "x.mp3").write_bytes((tree / "a" / "song.mp3").read_bytes())
    (tree / ".git").mkdir()
    (tree / ".git" / "y.mp3").write_bytes((tree / "a" / "song.mp3").read_bytes())
    groups, _ = find_duplicates([tree])
    assert len(groups[1].all_paths()) == 2
    groups, _ = find_duplicates([tree], Options(hidden=True))
    assert len(groups[1].all_paths()) == 3, ".git is skipped even with hidden"


def test_overlapping_roots_count_files_once(tree):
    groups, stats = find_duplicates([tree, tree / "a", tree / "a" / "song.mp3"])
    assert stats.files == 8
    assert len(groups) == 2


@pytest.mark.skipif(not hasattr(os, "link"), reason="no hard links")
def test_hard_links_are_not_waste(tree):
    os.link(tree / "a" / "unique.txt", tree / "b" / "unique-link.txt")
    os.link(tree / "a" / "song.mp3", tree / "b" / "song-link.mp3")
    groups, stats = find_duplicates([tree])
    assert not any("a/unique.txt" in rel(tree, g) for g in groups)
    song = [g for g in groups if "a/song.mp3" in rel(tree, g)][0]
    assert song.copies == 2  # song.mp3 + its link are one copy, song (1).mp3 the other
    assert len(song.all_paths()) == 3
    assert song.wasted == 5_000
    assert stats.hardlinked == 2


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin on Windows")
def test_symlinks_skipped_unless_followed(tree):
    (tree / "link.pdf").symlink_to(tree / "a" / "report.pdf")
    groups, _ = find_duplicates([tree])
    assert "link.pdf" not in rel(tree, groups[0])


def test_other_hash_algorithms(tree):
    g1, _ = find_duplicates([tree], Options(algorithm="sha256"))
    assert len(g1[0].digest) == 64
    with pytest.raises(ValueError):
        find_duplicates([tree], Options(algorithm="nope"))


def test_large_file_hash_is_full_file(tmp_path):
    data = os.urandom(EDGE * 5)
    (tmp_path / "x").write_bytes(data)
    (tmp_path / "y").write_bytes(data)
    groups, stats = find_duplicates([tmp_path])
    import hashlib
    assert groups[0].digest == hashlib.blake2b(data, digest_size=20).hexdigest()


def test_unreadable_root_is_reported(tmp_path):
    _, stats = find_duplicates([tmp_path / "missing"])
    assert stats.errors and "missing" in stats.errors[0]


def test_keep_rules(tree):
    groups, _ = find_duplicates([tree / "b", tree / "a"])
    report = groups[0]
    now = 1_700_000_000
    for i, p in enumerate(["a/report.pdf", "b/report.pdf", "b/old/report copy.pdf"]):
        os.utime(tree / p, (now + i * 100, now + i * 100))
    groups, _ = find_duplicates([tree / "b", tree / "a"])
    report = groups[0]
    first = lambda rule: order_for_keep(report, rule)[0].first.path.relative_to(tree).as_posix()
    assert first("first") == "b/report.pdf"  # first root given, shallowest
    assert first("oldest") == "a/report.pdf"
    assert first("newest") == "b/old/report copy.pdf"
    assert first("shortest") == "a/report.pdf" or first("shortest") == "b/report.pdf"
    assert first("longest") == "b/old/report copy.pdf"
    with pytest.raises(ValueError):
        order_for_keep(report, "random")


def test_copy_names_lose_ties(tree):
    groups, _ = find_duplicates([tree])
    song = [g for g in groups if "a/song.mp3" in rel(tree, g)][0]
    assert order_for_keep(song, "first")[0].first.path.name == "song.mp3"


@pytest.mark.parametrize("name,copy", [
    ("setup (1).exe", True), ("report - Copy.pdf", True), ("Copy of notes.txt", True),
    ("photo copy 2.jpg", True), ("copyright.txt", False), ("IMG_2041.jpg", False),
])
def test_looks_like_copy(name, copy):
    assert looks_like_copy(Path(name)) is copy


def test_human():
    assert human(0) == "0 B"
    assert human(1536) == "1.5 KB"
    assert human(5 * 1024**3) == "5.0 GB"


def test_folder_excludes(tree):
    (tree / "a" / "old").mkdir()
    (tree / "a" / "old" / "r.pdf").write_bytes((tree / "a" / "report.pdf").read_bytes())
    count = lambda ex: len(find_duplicates([tree], Options(exclude=ex))[0][0].all_paths())
    assert count([]) == 4
    assert count(["old/"]) == 2
    assert count(["old"]) == 2
    assert count(["b/old/"]) == 3
    assert count(["o*"]) == 2


@pytest.mark.parametrize("size", [EDGE - 1, EDGE + 1, EDGE + 5000, 2 * EDGE, 2 * EDGE + 1, 3 * EDGE])
def test_difference_near_the_end_is_found_for_every_size(tmp_path, size):
    # regression: files between EDGE and 2*EDGE were only hashed over the first EDGE bytes
    data = bytearray(os.urandom(size))
    (tmp_path / "x").write_bytes(bytes(data))
    data[-20] ^= 0xFF
    (tmp_path / "y").write_bytes(bytes(data))
    assert find_duplicates([tmp_path])[0] == []
    (tmp_path / "z").write_bytes((tmp_path / "x").read_bytes())
    assert len(find_duplicates([tmp_path])[0]) == 1


@pytest.mark.parametrize("size", [EDGE + 1, 3 * EDGE])
def test_difference_in_the_middle_is_found(tmp_path, size):
    data = bytearray(os.urandom(size))
    (tmp_path / "x").write_bytes(bytes(data))
    data[size // 2] ^= 0xFF
    (tmp_path / "y").write_bytes(bytes(data))
    assert find_duplicates([tmp_path])[0] == []
