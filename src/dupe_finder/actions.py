"""Acting on duplicate groups: move, hard link or delete.

Every action re-checks right before it touches a file that the copy still
has the same bytes as the file being kept, in case something changed
between the scan and now. Nothing is done unless confirm=True; without it
the functions only describe what they would do.
"""

from __future__ import annotations

import csv
import filecmp
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .scan import DupeGroup, FileEntry, order_for_keep

MANIFEST = "dupe-finder-moves.csv"


@dataclass
class Step:
    action: str        # move, link, delete
    path: Path
    keep: Path
    target: Path | None = None
    size: int = 0
    done: bool = False
    error: str | None = None


def _same_bytes(a: Path, b: Path) -> bool:
    try:
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _unchanged(entry: FileEntry) -> bool:
    try:
        st = entry.path.lstat()
    except OSError:
        return False
    return st.st_size == entry.size and st.st_mtime == entry.mtime and st.st_ino == entry.ino


def plan(groups: list[DupeGroup], action: str, keep_rule: str = "first",
         roots: list[Path] | None = None, dest: Path | None = None) -> list[Step]:
    steps: list[Step] = []
    for g in groups:
        ordered = order_for_keep(g, keep_rule)
        keep = ordered[0].first
        for ident in ordered[1:]:
            # space is only freed once every hard link of this copy is gone,
            # so all of its paths get the same treatment
            for i, e in enumerate(ident.paths):
                target = None
                if action == "move":
                    target = _move_target(e, roots or [], dest)
                steps.append(Step(action, e.path, keep.path, target, g.size if i == 0 else 0))
    return steps


def _move_target(e: FileEntry, roots: list[Path], dest: Path | None) -> Path:
    if dest is None:
        raise ValueError("move needs a destination folder")
    root = Path(roots[e.root_index]) if e.root_index < len(roots) else e.path.parent
    root = root.resolve()
    try:
        rel = e.path.resolve().relative_to(root if root.is_dir() else root.parent)
    except ValueError:
        rel = Path(e.path.name)
    # keep the roots apart in case two of them have the same relative paths
    label = f"{e.root_index + 1}-{root.name or 'root'}"
    return dest / label / rel


def _free_name(p: Path) -> Path:
    if not p.exists():
        return p
    for i in range(1, 10000):
        cand = p.with_name(f"{p.stem} ({i}){p.suffix}")
        if not cand.exists():
            return cand
    raise FileExistsError(p)


def execute(steps: list[Step], groups: list[DupeGroup], confirm: bool, dest: Path | None = None) -> list[Step]:
    if not confirm:
        return steps
    entries = {e.path: e for g in groups for e in g.all_paths()}
    manifest_rows = []
    for s in steps:
        entry = entries.get(s.path)
        keep_entry = entries.get(s.keep)
        if entry is None or keep_entry is None or not _unchanged(entry) or not _unchanged(keep_entry):
            s.error = "changed since the scan, skipped"
            continue
        if not _same_bytes(s.path, s.keep):
            s.error = "content differs from the kept file now, skipped"
            continue
        try:
            if s.action == "delete":
                s.path.unlink()
            elif s.action == "link":
                _replace_with_link(s.path, s.keep)
            elif s.action == "move":
                s.target = _free_name(s.target)
                s.target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(s.path), str(s.target))
                manifest_rows.append([str(s.path.resolve()), str(s.target.resolve()), str(s.keep.resolve()),
                                      time.strftime("%Y-%m-%d %H:%M:%S")])
            else:
                raise ValueError(f"unknown action {s.action}")
            s.done = True
        except OSError as e:
            s.error = e.strerror or str(e)
    if manifest_rows and dest is not None:
        mpath = dest / MANIFEST
        new = not mpath.exists()
        with mpath.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["original", "moved_to", "kept", "when"])
            w.writerows(manifest_rows)
    return steps


def _replace_with_link(path: Path, keep: Path) -> None:
    if path.stat().st_dev != keep.stat().st_dev:
        raise OSError(0, "on a different drive or filesystem, can't hard link")
    tmp = path.with_name(f".{path.name}.dupe-finder-tmp")
    if tmp.exists():
        tmp.unlink()
    os.link(keep, tmp)
    try:
        os.replace(tmp, path)  # atomic: the path is never missing
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def undo(manifest: Path, confirm: bool) -> list[tuple[Path, Path, str | None]]:
    """Move files back to where a previous --move-to took them from."""
    results = []
    with manifest.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        src, orig = Path(r["moved_to"]), Path(r["original"])
        err = None
        if not src.exists():
            err = "not in the destination any more"
        elif orig.exists():
            err = "something is already at the original path"
        elif confirm:
            try:
                orig.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(orig))
            except OSError as e:
                err = e.strerror or str(e)
        results.append((src, orig, err))
    if confirm and all(err is None for _, _, err in results):
        manifest.rename(manifest.with_suffix(".undone.csv"))
    return results
