"""Find duplicate files: group by size, then a partial hash, then a full hash.

Most files are ruled out by size alone, most of the rest by hashing just the
first and last few KB, so only real candidates are read in full.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

CHUNK = 1 << 20          # 1 MiB reads for full hashing
EDGE = 16 * 1024         # bytes from each end for the partial hash

ALWAYS_SKIP_DIRS = {".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv",
                    "$RECYCLE.BIN", "System Volume Information", ".Trash", ".Trashes"}


@dataclass
class FileEntry:
    path: Path
    size: int
    mtime: float
    dev: int
    ino: int
    root_index: int  # which of the given roots it was found under


@dataclass
class Identity:
    """One piece of data on disk. Hard links to it share an identity."""
    paths: list[FileEntry]

    @property
    def first(self) -> FileEntry:
        return self.paths[0]


@dataclass
class DupeGroup:
    size: int
    digest: str
    identities: list[Identity]

    @property
    def copies(self) -> int:
        return len(self.identities)

    @property
    def wasted(self) -> int:
        """Bytes freed if all but one identity were removed or linked."""
        return self.size * (len(self.identities) - 1)

    def all_paths(self) -> list[FileEntry]:
        return [e for ident in self.identities for e in ident.paths]


@dataclass
class ScanStats:
    files: int = 0
    bytes: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    size_candidates: int = 0
    partial_hashed: int = 0
    full_hashed: int = 0
    bytes_read: int = 0
    hardlinked: int = 0  # extra paths that were hard links, not copies


@dataclass
class Options:
    min_size: int = 1
    max_size: int | None = None
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    hidden: bool = False
    algorithm: str = "blake2b"
    follow_links: bool = False
    one_filesystem: bool = False


def _matches(rel: str, name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in patterns)


def _dir_excluded(rel: str, name: str, patterns: list[str]) -> bool:
    """'cache/' or 'cache' skips any folder named cache; 'a/cache/' only that one."""
    for p in patterns:
        bare = p.rstrip("/")
        if not bare:
            continue
        if "/" in bare:
            if fnmatch.fnmatch(rel, bare) or fnmatch.fnmatch(rel, "*/" + bare):
                return True
        elif fnmatch.fnmatch(name, bare):
            return True
    return False


def walk(roots: list[Path], opts: Options, stats: ScanStats) -> Iterable[FileEntry]:
    """Yield regular files under the roots. Uses os.scandir and plain strings,
    since pathlib is several times slower on trees with many small files."""
    seen_paths: set[str] = set()
    for idx, root in enumerate(roots):
        root = Path(root)
        try:
            root_st = root.stat()
        except OSError as e:
            stats.errors.append(f"{root}: {e.strerror or e}")
            continue
        if root.is_file():
            yield from _consider(str(root), root.name, root.name, None, opts, stats, seen_paths, idx)
            continue
        # stack of (absolute dir, path relative to the root with "/" separators)
        stack = [(str(root), "")]
        while stack:
            dirpath, reldir = stack.pop()
            try:
                with os.scandir(dirpath) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError as e:
                stats.errors.append(f"{dirpath}: {e.strerror or e}")
                continue
            subdirs = []
            for entry in entries:
                name = entry.name
                rel = f"{reldir}/{name}" if reldir else name
                try:
                    is_dir = entry.is_dir(follow_symlinks=opts.follow_links)
                except OSError:
                    is_dir = False
                if is_dir:
                    if name in ALWAYS_SKIP_DIRS or (not opts.hidden and name.startswith(".")):
                        continue
                    if opts.exclude and _dir_excluded(rel, name, opts.exclude):
                        continue
                    if opts.one_filesystem:
                        try:
                            if entry.stat(follow_symlinks=opts.follow_links).st_dev != root_st.st_dev:
                                continue
                        except OSError:
                            continue
                    subdirs.append((entry.path, rel))
                else:
                    yield from _consider(entry.path, name, rel, entry, opts, stats, seen_paths, idx)
            # reversed so that folders come out in name order
            stack.extend(reversed(subdirs))


def _consider(path: str, name: str, rel: str, entry, opts: Options, stats: ScanStats,
              seen_paths: set[str], idx: int) -> Iterable[FileEntry]:
    if not opts.hidden and name.startswith("."):
        return
    if opts.include and not _matches(rel, name, opts.include):
        return
    if opts.exclude and _matches(rel, name, opts.exclude):
        return
    try:
        if entry is not None:
            st = entry.stat(follow_symlinks=opts.follow_links)
        else:
            st = os.stat(path) if opts.follow_links else os.lstat(path)
    except OSError as e:
        stats.errors.append(f"{path}: {e.strerror or e}")
        return
    if not stat.S_ISREG(st.st_mode):
        return  # symlinks (when not following), devices, fifos
    if entry is not None and not opts.follow_links and st.st_ino == 0:
        # Windows DirEntry.stat() leaves the inode at 0; ask again for the real one
        try:
            st = os.lstat(path)
        except OSError:
            pass
    key = os.path.normcase(os.path.abspath(path))
    if key in seen_paths:  # overlapping roots
        return
    seen_paths.add(key)
    if st.st_size < opts.min_size or (opts.max_size is not None and st.st_size > opts.max_size):
        stats.skipped += 1
        return
    stats.files += 1
    stats.bytes += st.st_size
    yield FileEntry(Path(path), st.st_size, st.st_mtime, st.st_dev, st.st_ino, idx)


def _hasher(algorithm: str):
    if algorithm == "blake2b":
        return hashlib.blake2b(digest_size=20)
    return hashlib.new(algorithm)


def partial_hash(entry: FileEntry, algorithm: str, stats: ScanStats) -> str | None:
    h = _hasher(algorithm)
    try:
        with open(entry.path, "rb") as f:
            if entry.size <= 2 * EDGE:
                # small enough to read whole, and then this hash is final
                data = f.read()
                h.update(data)
                read = len(data)
            else:
                head = f.read(EDGE)
                f.seek(-EDGE, os.SEEK_END)
                tail = f.read(EDGE)
                h.update(head)
                h.update(tail)
                read = len(head) + len(tail)
    except OSError as e:
        stats.errors.append(f"{entry.path}: {e.strerror or e}")
        return None
    stats.partial_hashed += 1
    stats.bytes_read += read
    return h.hexdigest()


def full_hash(entry: FileEntry, algorithm: str, stats: ScanStats) -> str | None:
    h = _hasher(algorithm)
    try:
        with open(entry.path, "rb") as f:
            while chunk := f.read(CHUNK):
                h.update(chunk)
                stats.bytes_read += len(chunk)
    except OSError as e:
        stats.errors.append(f"{entry.path}: {e.strerror or e}")
        return None
    stats.full_hashed += 1
    return h.hexdigest()


def _identities(entries: list[FileEntry], stats: ScanStats) -> list[Identity]:
    by_inode: dict[tuple[int, int], list[FileEntry]] = {}
    for e in entries:
        # inode 0 means the filesystem doesn't give real inode numbers
        key = (e.dev, e.ino) if e.ino else (e.dev, id(e))
        by_inode.setdefault(key, []).append(e)
    out = []
    for group in by_inode.values():
        stats.hardlinked += len(group) - 1
        out.append(Identity(sorted(group, key=lambda e: (e.root_index, str(e.path)))))
    return out


def _split(idents: list[Identity], key: Callable[[FileEntry], str | None]) -> list[tuple[str, list[Identity]]]:
    buckets: dict[str, list[Identity]] = defaultdict(list)
    for ident in idents:
        k = key(ident.first)
        if k is not None:
            buckets[k].append(ident)
    return [(k, b) for k, b in buckets.items() if len(b) > 1]


def find_duplicates(roots: list[Path], opts: Options | None = None,
                    progress: Callable[[str], None] | None = None) -> tuple[list[DupeGroup], ScanStats]:
    opts = opts or Options()
    if opts.algorithm != "blake2b" and opts.algorithm not in hashlib.algorithms_available:
        raise ValueError(f"unknown hash algorithm {opts.algorithm!r}")
    stats = ScanStats()
    by_size: dict[int, list[FileEntry]] = defaultdict(list)
    for e in walk([Path(r) for r in roots], opts, stats):
        by_size[e.size].append(e)
        if progress and stats.files % 5000 == 0:
            progress(f"scanned {stats.files} files")

    groups: list[DupeGroup] = []
    candidates = []
    for size, entries in by_size.items():
        if len(entries) < 2:
            continue
        idents = _identities(entries, stats)
        if len(idents) > 1:  # otherwise only hard links of one file
            candidates.append((size, idents))
    stats.size_candidates = sum(len(ids) for _, ids in candidates)

    done = 0
    for size, idents in sorted(candidates, key=lambda c: -c[0]):
        for pkey, part in _split(idents, lambda e: partial_hash(e, opts.algorithm, stats)):
            if size <= 2 * EDGE:
                # the partial hash already read the whole file
                groups.append(DupeGroup(size, pkey, part))
                continue
            for fkey, full in _split(part, lambda e: full_hash(e, opts.algorithm, stats)):
                groups.append(DupeGroup(size, fkey, full))
        done += 1
        if progress and done % 500 == 0:
            progress(f"compared {done} of {len(candidates)} size groups")
    groups.sort(key=lambda g: (-g.wasted, str(g.identities[0].first.path)))
    return groups, stats


# ---- choosing which copy to keep -----------------------------------------------

KEEP_RULES = ("first", "oldest", "newest", "shortest", "longest")

# "report (1).pdf", "report - Copy.pdf", "Copy of report.pdf", "report copy 2.pdf"
_COPY_NAME = re.compile(r"(\(\d+\)|[ _-]copy( \d+)?|^copy of )$|^copy of ", re.I)


def looks_like_copy(path: Path) -> bool:
    return bool(_COPY_NAME.search(path.stem.strip()))


def order_for_keep(group: DupeGroup, rule: str = "first") -> list[Identity]:
    """Identities with the one to keep first."""
    def key(ident: Identity):
        e = ident.first
        p = str(e.path)
        copy = looks_like_copy(e.path)  # within a tie, keep the name without "(1)"
        if rule == "oldest":
            return (e.mtime, copy, e.root_index, p)
        if rule == "newest":
            return (-e.mtime, copy, e.root_index, p)
        if rule == "shortest":
            return (len(e.path.parts), copy, len(p), p)
        if rule == "longest":
            return (-len(e.path.parts), copy, -len(p), p)
        return (e.root_index, copy, len(e.path.parts), p)  # "first": order of the roots given
    if rule not in KEEP_RULES:
        raise ValueError(f"unknown keep rule {rule!r}")
    return sorted(group.identities, key=key)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"
