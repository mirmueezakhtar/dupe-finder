import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

from dupe_finder.images import dhash, distance, similar_images  # noqa: E402


def picture(seed: int) -> Image.Image:
    im = Image.new("RGB", (400, 300), "white")
    d = ImageDraw.Draw(im)
    for i in range(0, 400, 40):
        d.rectangle([i, (i * seed) % 150, i + 30, 300 - (i * seed) % 100], fill=((i * seed) % 255, 90, 160))
    d.ellipse([120 + seed * 5, 60, 280, 240], fill=(220, 80, 40))
    return im


def test_resized_and_recompressed_match(tmp_path):
    im = picture(3)
    im.save(tmp_path / "a.jpg", quality=95)
    im.resize((200, 150)).save(tmp_path / "a-small.jpg", quality=60)
    im.save(tmp_path / "a.png")
    picture(11).save(tmp_path / "other.jpg")
    files = [(p, p.stat().st_size) for p in sorted(tmp_path.iterdir())]
    groups = similar_images(files, threshold=6)
    assert len(groups) == 1
    assert sorted(p.name for p in groups[0].paths) == ["a-small.jpg", "a.jpg", "a.png"]
    assert groups[0].paths[0].stat().st_size == max(groups[0].sizes), "biggest first"


def test_different_pictures_are_far_apart(tmp_path):
    picture(3).save(tmp_path / "a.png")
    picture(11).save(tmp_path / "b.png")
    assert distance(dhash(tmp_path / "a.png"), dhash(tmp_path / "b.png")) > 10


def test_broken_image_is_reported(tmp_path):
    (tmp_path / "broken.jpg").write_bytes(b"not an image")
    (tmp_path / "notes.txt").write_text("ignored")
    errors = []
    files = [(p, p.stat().st_size) for p in tmp_path.iterdir()]
    assert similar_images(files, errors=errors) == []
    assert len(errors) == 1 and "broken.jpg" in errors[0]
