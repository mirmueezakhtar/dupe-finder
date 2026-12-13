# Changelog

## 1.0.0 (2026-12-13)

First release.

- Duplicate search by size, then a hash of the first and last 16 KB, then a full hash
- Hard links recognised and not counted as waste
- Keep rules: first, oldest, newest, shortest, longest, with copy-looking names losing ties
- Actions: move to a folder (with undo), replace with hard links, delete; all only with `--confirm`
- Byte-for-byte recheck before every change; changed or missing files are skipped
- Similar images with a 64-bit difference hash (optional, needs Pillow)
- Text, JSON and CSV reports, size limits, include and exclude globs, hidden files, one-filesystem mode
- 53 tests, CI on Linux, Windows and macOS
