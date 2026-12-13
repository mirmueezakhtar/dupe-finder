# dupe-finder

[![tests](https://github.com/mirmueezakhtar/dupe-finder/actions/workflows/tests.yml/badge.svg)](https://github.com/mirmueezakhtar/dupe-finder/actions/workflows/tests.yml)

Finds duplicate files by content and helps you clean them up without losing anything by accident. Useful for the Downloads folder where the same lecture PDF has been saved five times, or for two backup drives that drifted apart.

- Compares **content**, not names: size first, then a hash of the first and last 16 KB, then a full hash only for files that are still candidates.
- Knows about **hard links**: two names for the same data on disk are shown, but not counted as wasted space.
- **Never changes anything without `--confirm`.** Without it, `--move-to`, `--hardlink` and `--delete` only print the plan.
- Re-checks byte for byte, right before each change, that the copy still matches the file being kept.
- Moves can be **undone** from a manifest.
- Optional: finds **similar images** (same photo resized or re-saved) with a perceptual hash.
- JSON and CSV reports.

Pure Python standard library. Pillow is only needed for `--similar-images`.

## Install

```bash
pip install git+https://github.com/mirmueezakhtar/dupe-finder
# with similar-image support:
pip install "dupe-finder[images] @ git+https://github.com/mirmueezakhtar/dupe-finder"
```

Python 3.10 or newer, Windows, macOS or Linux.

## Usage

Find duplicates across a few folders:

```
$ dupe-finder Downloads Documents Backup Pictures --similar-images
[1] 3 copies of 2.9 MB, 5.7 MB wasted
  keep  Downloads/lecture-week3.pdf
        Documents/uni/PDC-lecture3.pdf
        Backup/2025/lecture-week3.pdf
[2] 2 copies of 878.9 KB, 878.9 KB wasted
  keep  Downloads/setup.exe
      = Backup/setup-hardlink.exe   (hard link, same data)
        Downloads/setup (1).exe
[3] 2 copies of 6 B, 6 B wasted
  keep  Documents/uni/todo.txt
        Backup/2025/todo.txt

Similar images (1 group, not byte-identical):
  differ by up to 1 of 64 bits
    Pictures/trip.jpg  (67.9 KB)
    Pictures/trip-small.jpg  (19.1 KB)
    Pictures/trip.png  (11.1 KB)

Scanned 15 files (14.5 MB) in 0.1s, read 10.9 MB to compare them.
Found 3 groups of duplicates: 4 extra copies, 6.6 MB could be freed.
1 path is a hard link to data already counted, not counted as waste.
```

`keep` marks the copy that would stay if you act on the group. `=` lines are hard links: deleting just that name frees nothing, so the actions treat all names of one copy together.

### Cleaning up

Pick what to keep with `--keep`:

| Rule | Keeps |
|---|---|
| `first` (default) | the copy in the folder you listed first, then the shallowest path |
| `oldest` / `newest` | by modified time |
| `shortest` / `longest` | by path depth |

Within a tie, names that look like copies (`report (1).pdf`, `report - Copy.pdf`, `Copy of report.pdf`) lose to the original name.

Then choose an action. First run it without `--confirm` to see the plan:

```
$ dupe-finder Downloads Documents Backup --keep oldest --move-to /tmp/dd-dupes
...
Plan (4 files, frees 6.6 MB). Keeping 'oldest' copy. Nothing changed yet.

  move: Documents/uni/PDC-lecture3.pdf -> /tmp/dd-dupes/2-Documents/uni/PDC-lecture3.pdf
        keeps: Downloads/lecture-week3.pdf
  move: Backup/2025/lecture-week3.pdf -> /tmp/dd-dupes/3-Backup/2025/lecture-week3.pdf
        keeps: Downloads/lecture-week3.pdf
  move: Downloads/setup (1).exe -> /tmp/dd-dupes/1-Downloads/setup (1).exe
        keeps: Downloads/setup.exe
  move: Backup/2025/todo.txt -> /tmp/dd-dupes/3-Backup/2025/todo.txt
        keeps: Documents/uni/todo.txt

Run again with --confirm to do it.
```

- `--move-to DIR` moves the extra copies into DIR, keeping their folder structure under a numbered folder per scanned path. It writes `dupe-finder-moves.csv` there, and `dupe-finder undo DIR/dupe-finder-moves.csv --confirm` puts everything back. This is the safest option: check the folder, then delete it yourself.
- `--hardlink` replaces each extra copy with a hard link to the kept file. All paths still work and the space is freed. Only on the same drive, and remember that editing one name now edits all of them.
- `--delete` deletes the extra copies.

Before each step it checks that both files still have the size, modified time and inode from the scan, then compares them byte for byte. Anything that changed is skipped and listed. Hard links are swapped in atomically (`os.replace`), so the path never goes missing. Moves never overwrite: a name clash gets ` (1)` added.

### Other options

```
--min-size 100K / --max-size 2G     size limits (empty files are skipped by default)
-i '*.jpg' -x '*.tmp' -x 'cache/'   include and exclude globs, repeatable
--hidden                            include dot files and folders (.git, node_modules and similar are always skipped)
--one-filesystem                    don't cross into other mounted drives
--follow-links                      follow symlinks (off by default, so a link is never mistaken for a copy)
--hash sha256                       another hash than the default BLAKE2b
--json / --csv / -o FILE            reports
--threshold 6                       how many of 64 bits may differ for --similar-images
```

## How fast, and does it agree with fdupes

I ran it against [fdupes](https://github.com/adrianlopezroche/fdupes) 2.3.0 on `/usr/share` of an Ubuntu system: 44,597 files, 1.1 GB, warm disk cache.

| | Time | Duplicate groups (non-empty files) |
|---|---|---|
| fdupes `-r` | 0.43 s | 1403 |
| dupe-finder | 0.96 s | 1403, the same groups |

Both found exactly the same 1403 groups. fdupes reports one more group, made of empty files, which dupe-finder skips unless you pass `--min-size 0`. dupe-finder read 127 MB of the 1.1 GB to decide, because most files are ruled out by size or the partial hash.

fdupes is written in C and is faster. dupe-finder runs anywhere Python does (fdupes isn't really a Windows tool), and it has the undo-able move, the keep rules and the plan-first behaviour.

That comparison also caught a real bug: in an early version, files between 16 and 32 KB were only hashed over their first 16 KB, and two `changelog.Debian.gz` files that differ at byte 21,867 were reported as duplicates. It's fixed, and there's a test for every size boundary now.

## Compared to other tools

- **fdupes / jdupes**: fast and proven, see above. jdupes is faster still. Both delete in place (with prompts) and have no undo.
- **rmlint**: very fast and has many options. It writes a shell script for you to review and run, which is a similar idea to the plan here. Linux and macOS only.
- **dupeGuru**: a GUI with good fuzzy matching for music and pictures. Heavier to install, and not scriptable.

## Limitations

- Similar-image search compares every pair of images, so it's fine for a few thousand photos and slow for a hundred thousand. It also can't tell a crop or a rotation by a few degrees from a different photo.
- The hash is only used to group candidates. Nothing is deleted on a hash match alone, because the byte-for-byte check happens before every action. The report itself, though, relies on the hash (BLAKE2b, 160 bits).
- On Windows, hard links need NTFS, and moving across drives copies then deletes.
- No cache between runs, so the second scan of a big drive is as slow as the first (apart from the OS file cache).
- Undo restores moves only. Hard links and deletions can't be undone.

## Project layout

```
src/dupe_finder/
  scan.py      walking, size/partial/full hash pipeline, hard links, keep rules
  actions.py   plan, move, hard link, delete, undo
  images.py    dHash similar images (Pillow)
  cli.py       command line and reports
tests/
```

## Tests

```bash
pip install -e ".[test]"
pytest
```

53 tests on temporary folder trees: exact vs edge-only matches, differences near the end at every size around the 16 KB and 32 KB boundaries, size and glob filters, folder excludes, hidden and VCS folders, overlapping roots, hard links, symlinks, keep rules and copy-name tie-breaks, dry runs, delete, move with name clashes, undo (including refusing to overwrite), hard link replacement, files changed or missing between the scan and the action, similar images, and the CLI. CI runs them on Linux, Windows and macOS, and once without Pillow.

## Things I want to add

- A hash cache keyed by path, size and mtime, so rescans only read new files
- Reference folders: "anything that also exists in `Backup/` can go"
- Audio fingerprints for the same song in different formats
- An HTML report with thumbnails for the similar-image groups

## License

MIT
