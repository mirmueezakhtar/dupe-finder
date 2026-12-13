import csv
import os

import pytest

from dupe_finder.actions import MANIFEST, execute, plan, undo
from dupe_finder.scan import find_duplicates


def test_plan_without_confirm_changes_nothing(tree):
    groups, _ = find_duplicates([tree])
    steps = plan(groups, "delete")
    before = sorted(p for p in tree.rglob("*"))
    execute(steps, groups, confirm=False)
    assert sorted(p for p in tree.rglob("*")) == before
    assert all(not s.done for s in steps)
    assert sum(s.size for s in steps) == 85_000


def test_delete_keeps_one_copy(tree):
    groups, _ = find_duplicates([tree])
    steps = execute(plan(groups, "delete", "first"), groups, confirm=True)
    assert all(s.done for s in steps)
    assert (tree / "a" / "report.pdf").exists()
    assert not (tree / "b" / "report.pdf").exists()
    assert (tree / "a" / "song.mp3").exists()
    assert not (tree / "a" / "song (1).mp3").exists()
    assert find_duplicates([tree])[0] == []


def test_move_and_undo(tree, tmp_path_factory):
    dest = tmp_path_factory.mktemp("dupes")
    roots = [tree / "a", tree / "b"]
    groups, _ = find_duplicates(roots)
    steps = execute(plan(groups, "move", "first", roots, dest), groups, True, dest)
    assert all(s.done for s in steps)
    moved = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert moved == ["1-a/song (1).mp3", "2-b/old/report copy.pdf", "2-b/report.pdf", MANIFEST]
    rows = list(csv.DictReader((dest / MANIFEST).open(encoding="utf-8")))
    assert len(rows) == 3

    # dry run first
    results = undo(dest / MANIFEST, confirm=False)
    assert all(err is None for _, _, err in results)
    assert not (tree / "b" / "report.pdf").exists()

    undo(dest / MANIFEST, confirm=True)
    assert (tree / "b" / "report.pdf").exists()
    assert (tree / "b" / "old" / "report copy.pdf").exists()
    assert (dest / "dupe-finder-moves.undone.csv").exists()


def test_move_does_not_overwrite(tree, tmp_path_factory):
    dest = tmp_path_factory.mktemp("dupes")
    roots = [tree]
    groups, _ = find_duplicates(roots)
    steps = plan(groups, "move", "first", roots, dest)
    for s in steps:
        s.target.parent.mkdir(parents=True, exist_ok=True)
        s.target.write_text("already here")
    execute(steps, groups, True, dest)
    assert all(s.done for s in steps)
    assert all(s.target.name.endswith(")" + s.target.suffix) for s in steps)


def test_undo_refuses_to_overwrite(tree, tmp_path_factory):
    dest = tmp_path_factory.mktemp("dupes")
    groups, _ = find_duplicates([tree])
    execute(plan(groups, "move", "first", [tree], dest), groups, True, dest)
    (tree / "b" / "report.pdf").write_text("new file in the old place")
    results = undo(dest / MANIFEST, confirm=True)
    errs = [err for _, orig, err in results if orig.name == "report.pdf"]
    assert errs == ["something is already at the original path"]
    assert (dest / MANIFEST).exists(), "manifest kept when not everything went back"


@pytest.mark.skipif(not hasattr(os, "link"), reason="no hard links")
def test_hardlink_replaces_copies(tree):
    groups, _ = find_duplicates([tree])
    steps = execute(plan(groups, "link"), groups, True)
    assert all(s.done for s in steps), [s.error for s in steps]
    a = (tree / "a" / "report.pdf").stat()
    b = (tree / "b" / "report.pdf").stat()
    assert a.st_ino == b.st_ino
    assert a.st_nlink == 3
    assert (tree / "b" / "report.pdf").read_bytes() == (tree / "a" / "report.pdf").read_bytes()
    groups2, stats = find_duplicates([tree])
    assert groups2 == [] and stats.hardlinked == 3
    assert not list(tree.rglob("*.dupe-finder-tmp"))


def test_changed_file_is_skipped(tree):
    groups, _ = find_duplicates([tree])
    steps = plan(groups, "delete")
    with open(tree / "b" / "report.pdf", "ab") as f:
        f.write(b"edited after the scan")
    execute(steps, groups, True)
    skipped = [s for s in steps if s.path.name == "report.pdf"]
    assert skipped[0].error and not skipped[0].done
    assert (tree / "b" / "report.pdf").exists()


def test_missing_file_is_skipped(tree):
    groups, _ = find_duplicates([tree])
    steps = plan(groups, "delete")
    (tree / "a" / "report.pdf").unlink()  # the one being kept
    execute(steps, groups, True)
    report_steps = [s for s in steps if s.keep.name == "report.pdf"]
    assert all(s.error for s in report_steps)
    assert (tree / "b" / "report.pdf").exists(), "never delete when the kept copy is gone"


def test_move_needs_destination(tree):
    groups, _ = find_duplicates([tree])
    with pytest.raises(ValueError):
        plan(groups, "move", "first", [tree], None)
