import csv
import io
import json

import pytest

from dupe_finder.cli import main, parse_size


def test_text_report(tree, capsys):
    assert main([str(tree), "-q"]) == 0
    out = capsys.readouterr().out
    assert "3 copies of 39.1 KB" in out
    assert "keep" in out
    assert "Found 2 groups of duplicates: 3 extra copies, 83.0 KB could be freed." in out


def test_json_and_csv(tree, capsys):
    main([str(tree), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["duplicate_groups"] == 2
    assert data["summary"]["wasted_bytes"] == 85_000
    main([str(tree), "--csv"])
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert len(rows) == 5
    assert {r["group"] for r in rows} == {"1", "2"}


def test_report_to_file(tree, tmp_path_factory, capsys):
    out = tmp_path_factory.mktemp("o") / "r.json"
    assert main([str(tree), "--json", "-o", str(out)]) == 0
    assert json.loads(out.read_text())["summary"]["files_scanned"] == 8


def test_delete_plan_then_confirm(tree, capsys):
    assert main([str(tree), "--delete"]) == 0
    out = capsys.readouterr().out
    assert "Nothing changed yet" in out and "--confirm" in out
    assert (tree / "b" / "report.pdf").exists()
    assert main([str(tree), "--delete", "--confirm"]) == 0
    assert "Done: 3 of 3 files" in capsys.readouterr().out
    assert not (tree / "b" / "report.pdf").exists()


def test_move_and_undo_from_cli(tree, tmp_path_factory, capsys):
    dest = tmp_path_factory.mktemp("d")
    assert main([str(tree), "--move-to", str(dest), "--confirm"]) == 0
    assert "To undo:" in capsys.readouterr().out
    assert main(["undo", str(dest / "dupe-finder-moves.csv"), "--confirm"]) == 0
    assert (tree / "b" / "report.pdf").exists()


def test_guard_rails(tree, capsys):
    assert main([str(tree), "--confirm"]) == 2
    assert main([str(tree), "--move-to", str(tree / "a" / "dupes")]) == 2
    assert main([str(tree / "nope")]) == 2
    assert main(["undo", str(tree / "nope.csv")]) == 2
    with pytest.raises(SystemExit):
        main([str(tree), "--delete", "--hardlink"])


def test_similar_images_flag(tree, capsys):
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (300, 200), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([20, 20, 140, 180], fill=(200, 40, 40))
    d.ellipse([160, 40, 280, 160], fill=(30, 90, 200))
    im.save(tree / "p.png")
    im.save(tree / "p.jpg", quality=80)
    main([str(tree), "--similar-images"])
    assert "Similar images (1 group" in capsys.readouterr().out


@pytest.mark.parametrize("text,value", [("100", 100), ("10K", 10240), ("1.5MB", 1572864), ("2g", 2 * 1024**3)])
def test_parse_size(text, value):
    assert parse_size(text) == value
