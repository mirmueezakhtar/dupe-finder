"""Similar images with a difference hash (dHash). Needs Pillow.

Exact duplicates are found by the byte comparison in scan.py. This is for
the same photo saved twice at different sizes or quality, which have
different bytes but look the same.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic"}


def have_pillow() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def dhash(path: Path, size: int = 8) -> int:
    """64-bit hash: is each pixel brighter than the one to its right, on a 9x8 grey thumbnail."""
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)  # phone photos store rotation separately
        im = im.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
        px = im.tobytes()  # one byte per pixel in mode L
    bits = 0
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits = (bits << 1) | (left > right)
    return bits


def distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


@dataclass
class ImageGroup:
    paths: list[Path]
    sizes: list[int]
    max_distance: int


def similar_images(paths: list[tuple[Path, int]], threshold: int = 6,
                   errors: list[str] | None = None) -> list[ImageGroup]:
    """Group images whose hashes differ in at most `threshold` of 64 bits.

    Compares every pair, so it is fine for thousands of photos, slow for
    hundreds of thousands.
    """
    hashes: list[tuple[Path, int, int]] = []
    for p, size in paths:
        if p.suffix.lower() not in IMAGE_EXTS:
            continue
        try:
            hashes.append((p, size, dhash(p)))
        except Exception as e:  # unreadable or unsupported image
            if errors is not None:
                errors.append(f"{p}: {e}")
    parent = list(range(len(hashes)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(hashes)):
        for j in range(i + 1, len(hashes)):
            if distance(hashes[i][2], hashes[j][2]) <= threshold:
                parent[find(i)] = find(j)

    clusters: dict[int, list[int]] = {}
    for i in range(len(hashes)):
        clusters.setdefault(find(i), []).append(i)
    groups = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda i: -hashes[i][1])  # biggest file (usually best quality) first
        worst = max(distance(hashes[a][2], hashes[b][2]) for a in members for b in members if a < b)
        groups.append(ImageGroup([hashes[i][0] for i in members], [hashes[i][1] for i in members], worst))
    groups.sort(key=lambda g: str(g.paths[0]))
    return groups
