"""Command line interface."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from pathlib import Path

from . import __version__
from .actions import execute, plan, undo
from .scan import KEEP_RULES, Options, find_duplicates, human, order_for_keep


def parse_size(text: str) -> int:
    t = text.strip().upper().replace(" ", "")
    units = {"K": 1024, "KB": 1024, "M": 1024**2, "MB": 1024**2, "G": 1024**3, "GB": 1024**3, "B": 1}
    for suffix in sorted(units, key=len, reverse=True):
        if t.endswith(suffix):
            num = t[: -len(suffix)]
            break
    else:
        suffix, num = "B", t
    try:
        return int(float(num) * units[suffix])
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a size: {text!r} (examples: 100, 10K, 5MB, 1G)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="dupe-finder",
        description="Find duplicate files by content and clean them up safely. "
                    "Nothing is changed unless you add --confirm.",
        epilog="examples:\n"
               "  dupe-finder ~/Downloads ~/Documents\n"
               "  dupe-finder ~/Pictures --min-size 100K --json > dupes.json\n"
               "  dupe-finder D:/Backup --move-to D:/dupes --keep oldest           (shows the plan)\n"
               "  dupe-finder D:/Backup --move-to D:/dupes --keep oldest --confirm (does it)\n"
               "  dupe-finder undo D:/dupes/dupe-finder-moves.csv --confirm\n"
               "  dupe-finder ~/Pictures --similar-images",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("paths", nargs="+", help="folders or files to scan")
    sel = ap.add_argument_group("what to scan")
    sel.add_argument("--min-size", type=parse_size, default=1, metavar="SIZE",
                     help="skip files smaller than this (default 1 byte, so empty files are skipped)")
    sel.add_argument("--max-size", type=parse_size, metavar="SIZE", help="skip files bigger than this")
    sel.add_argument("-i", "--include", action="append", default=[], metavar="GLOB",
                     help="only files matching, e.g. '*.jpg' (repeatable)")
    sel.add_argument("-x", "--exclude", action="append", default=[], metavar="GLOB",
                     help="skip files or folders matching, e.g. '*.tmp' or 'cache/' (repeatable)")
    sel.add_argument("--hidden", action="store_true", help="include dot files and dot folders")
    sel.add_argument("--follow-links", action="store_true", help="follow symlinks (off by default)")
    sel.add_argument("--one-filesystem", action="store_true", help="don't cross into other mounted drives")
    sel.add_argument("--hash", default="blake2b", metavar="ALGO",
                     help="hash for comparing (default blake2b; sha256, md5, ... also work)")

    act = ap.add_argument_group("what to do (all need --confirm to actually change files)")
    act.add_argument("--keep", choices=KEEP_RULES, default="first",
                     help="which copy to keep: first (order of the paths you gave, then shallowest), "
                          "oldest, newest, shortest path, longest path. Default first")
    mx = act.add_mutually_exclusive_group()
    mx.add_argument("--move-to", type=Path, metavar="DIR", help="move the extra copies into DIR (can be undone)")
    mx.add_argument("--hardlink", action="store_true", help="replace extra copies with hard links to the kept one")
    mx.add_argument("--delete", action="store_true", help="delete the extra copies")
    act.add_argument("--confirm", action="store_true", help="really do it")

    out = ap.add_argument_group("output")
    out.add_argument("--json", action="store_true", help="JSON report")
    out.add_argument("--csv", action="store_true", help="CSV report, one row per file")
    out.add_argument("-o", "--output", type=Path, help="write the report to a file")
    out.add_argument("--similar-images", action="store_true",
                     help="also list images that look alike but differ in bytes (needs Pillow)")
    out.add_argument("--threshold", type=int, default=6, metavar="N",
                     help="bits of 64 that may differ for --similar-images (default 6)")
    out.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return ap


def build_undo_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dupe-finder undo",
                                 description="Move files back using the manifest that --move-to wrote.")
    ap.add_argument("manifest", type=Path, help="the dupe-finder-moves.csv in the destination folder")
    ap.add_argument("--confirm", action="store_true", help="really move them back")
    return ap


def _report_dict(groups, stats, roots, image_groups, elapsed):
    return {
        "version": __version__,
        "roots": [str(r) for r in roots],
        "summary": {
            "files_scanned": stats.files,
            "bytes_scanned": stats.bytes,
            "duplicate_groups": len(groups),
            "duplicate_files": sum(g.copies - 1 for g in groups),
            "wasted_bytes": sum(g.wasted for g in groups),
            "hardlinked_paths": stats.hardlinked,
            "bytes_read": stats.bytes_read,
            "seconds": round(elapsed, 2),
            "errors": len(stats.errors),
        },
        "groups": [
            {
                "size": g.size,
                "hash": g.digest,
                "copies": g.copies,
                "wasted_bytes": g.wasted,
                "files": [[str(e.path) for e in ident.paths] for ident in g.identities],
            }
            for g in groups
        ],
        "similar_images": [
            {"max_distance": ig.max_distance, "files": [str(p) for p in ig.paths], "sizes": ig.sizes}
            for ig in image_groups
        ],
        "errors": stats.errors,
    }


def _csv(groups) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["group", "size", "hash", "copy", "path", "hardlink_of_previous"])
    for gi, g in enumerate(groups, 1):
        for ci, ident in enumerate(g.identities, 1):
            for li, e in enumerate(ident.paths):
                w.writerow([gi, g.size, g.digest, ci, str(e.path), "yes" if li else "no"])
    return buf.getvalue()


def _text(groups, stats, image_groups, elapsed, keep="first", limit=50) -> str:
    lines = []
    for gi, g in enumerate(groups[:limit], 1):
        lines.append(f"[{gi}] {g.copies} copies of {human(g.size)}, {human(g.wasted)} wasted")
        for ii, ident in enumerate(order_for_keep(g, keep)):
            for li, e in enumerate(ident.paths):
                if li:
                    lines.append(f"      = {e.path}   (hard link, same data)")
                else:
                    lines.append(f"  {'keep' if ii == 0 else '    '}  {e.path}")
    if len(groups) > limit:
        lines.append(f"... and {len(groups) - limit} more groups (use --json or --csv for all)")
    if image_groups:
        lines.append("")
        lines.append(f"Similar images ({len(image_groups)} group{'s' if len(image_groups) != 1 else ''}, not byte-identical):")
        for ig in image_groups:
            lines.append(f"  differ by up to {ig.max_distance} of 64 bits")
            for p, size in zip(ig.paths, ig.sizes):
                lines.append(f"    {p}  ({human(size)})")
    dup_files = sum(g.copies - 1 for g in groups)
    wasted = sum(g.wasted for g in groups)
    lines.append("")
    lines.append(f"Scanned {stats.files} files ({human(stats.bytes)}) in {elapsed:.1f}s, "
                 f"read {human(stats.bytes_read)} to compare them.")
    if groups:
        lines.append(f"Found {len(groups)} group{'s' if len(groups) != 1 else ''} of duplicates: "
                     f"{dup_files} extra cop{'ies' if dup_files != 1 else 'y'}, {human(wasted)} could be freed.")
    else:
        lines.append("No duplicates found.")
    if stats.hardlinked:
        lines.append(f"{stats.hardlinked} path{'s are' if stats.hardlinked != 1 else ' is a'} "
                     f"hard link{'s' if stats.hardlinked != 1 else ''} to data already counted, not counted as waste.")
    if stats.errors:
        lines.append(f"{len(stats.errors)} file{'s' if len(stats.errors) != 1 else ''} could not be read "
                     f"(see --json for the list).")
    return "\n".join(lines)


def _run_actions(args, groups, roots) -> int:
    action = "move" if args.move_to else "link" if args.hardlink else "delete"
    dest = args.move_to.resolve() if args.move_to else None
    steps = plan(groups, action, args.keep, roots, dest)
    if not steps:
        print("Nothing to do.")
        return 0
    freed = sum(s.size for s in steps)
    verb = {"move": "move", "link": "replace with a hard link", "delete": "delete"}[action]
    if not args.confirm:
        print(f"Plan ({len(steps)} files, frees {human(freed)}). Keeping '{args.keep}' copy. Nothing changed yet.\n")
        for s in steps[:100]:
            extra = f" -> {s.target}" if s.target else ""
            print(f"  {verb}: {s.path}{extra}\n        keeps: {s.keep}")
        if len(steps) > 100:
            print(f"  ... and {len(steps) - 100} more")
        print("\nRun again with --confirm to do it.")
        return 0
    execute(steps, groups, True, dest)
    ok = [s for s in steps if s.done]
    bad = [s for s in steps if s.error]
    for s in bad:
        print(f"  skipped {s.path}: {s.error}", file=sys.stderr)
    print(f"Done: {len(ok)} of {len(steps)} files ({verb}), freed {human(sum(s.size for s in ok))}.")
    if dest is not None and ok:
        print(f"To undo: dupe-finder undo {dest / 'dupe-finder-moves.csv'} --confirm")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "undo":
        args = build_undo_parser().parse_args(argv[1:])
        if not args.manifest.is_file():
            print(f"dupe-finder: no manifest at {args.manifest}", file=sys.stderr)
            return 2
        results = undo(args.manifest, args.confirm)
        for src, orig, err in results:
            status = f"skip ({err})" if err else ("moved back" if args.confirm else "would move back")
            print(f"  {status}: {src} -> {orig}")
        if not args.confirm:
            print("\nRun again with --confirm to do it.")
        return 1 if any(err for _, _, err in results) else 0

    args = build_parser().parse_args(argv)
    if args.confirm and not (args.move_to or args.hardlink or args.delete):
        print("dupe-finder: --confirm only makes sense with --move-to, --hardlink or --delete", file=sys.stderr)
        return 2
    roots = [Path(p) for p in args.paths]
    missing = [str(r) for r in roots if not r.exists()]
    if missing:
        print(f"dupe-finder: not found: {', '.join(missing)}", file=sys.stderr)
        return 2
    if args.move_to:
        dest = args.move_to.resolve()
        for r in roots:
            rr = r.resolve()
            if dest == rr or rr in dest.parents:
                print("dupe-finder: --move-to must be outside the folders being scanned", file=sys.stderr)
                return 2
    if args.similar_images:
        from .images import have_pillow
        if not have_pillow():
            print("dupe-finder: --similar-images needs Pillow: pip install 'dupe-finder[images]'", file=sys.stderr)
            return 2

    progress = None
    if not args.quiet and sys.stderr.isatty():
        def progress(msg):
            print(f"\r{msg[:70]:<70}", end="", file=sys.stderr, flush=True)

    opts = Options(min_size=args.min_size, max_size=args.max_size, include=args.include, exclude=args.exclude,
                   hidden=args.hidden, algorithm=args.hash, follow_links=args.follow_links,
                   one_filesystem=args.one_filesystem)
    t0 = time.perf_counter()
    try:
        groups, stats = find_duplicates(roots, opts, progress)
    except ValueError as e:
        print(f"dupe-finder: {e}", file=sys.stderr)
        return 2
    image_groups = []
    if args.similar_images:
        from .images import similar_images
        from .scan import walk, ScanStats
        img_opts = Options(min_size=args.min_size, max_size=args.max_size, include=args.include,
                           exclude=args.exclude, hidden=args.hidden, follow_links=args.follow_links,
                           one_filesystem=args.one_filesystem)
        exact = {e.path for g in groups for e in g.all_paths()}
        # one representative per exact group, so an image isn't listed twice
        reps = {g.identities[0].first.path for g in groups}
        files = [(e.path, e.size) for e in walk(roots, img_opts, ScanStats())
                 if e.path not in exact or e.path in reps]
        image_groups = similar_images(files, args.threshold, stats.errors)
    elapsed = time.perf_counter() - t0
    if progress:
        print("\r" + " " * 70 + "\r", end="", file=sys.stderr)

    if args.json:
        report = json.dumps(_report_dict(groups, stats, roots, image_groups, elapsed), indent=2)
    elif args.csv:
        report = _csv(groups)
    else:
        report = _text(groups, stats, image_groups, elapsed, args.keep)

    acting = args.move_to or args.hardlink or args.delete
    if args.output:
        args.output.write_text(report + ("" if report.endswith("\n") else "\n"), encoding="utf-8")
        if not acting:
            print(f"wrote {args.output}")
    elif not acting or not (args.json or args.csv):
        print(report)
    if acting:
        print()
        return _run_actions(args, groups, roots)
    return 0


def run() -> None:
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
    except BrokenPipeError:
        sys.stderr.close()
        sys.exit(0)
