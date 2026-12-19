"""Unit tests for v0.4 art compare/regression gates, wear/parts hooks, and fail-closed Blender CPU smoke."""
from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

import compare as art_compare
import lab
import parts as art_parts
import wear as art_wear

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "art"


def _save_rgba(path: Path, size: tuple[int, int], fill=(0, 0, 0, 0), rects: list[tuple] | None = None) -> Path:
    im = Image.new("RGBA", size, fill)
    px = im.load()
    for x0, y0, x1, y1, color in (rects or []):
        for y in range(y0, y1):
            for x in range(x0, x1):
                px[x, y] = color
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return path


def test_compare_transparent_normalization_and_empty_masks(tmp_path):
    # Transparent pixels with different RGB normalize to identical (max_diff == 0)
    a = _save_rgba(tmp_path / "a.png", (16, 16), fill=(255, 10, 20, 0))
    b = _save_rgba(tmp_path / "b.png", (16, 16), fill=(0, 200, 128, 0))
    res = art_compare.compare_images(str(a), str(b))
    assert res.status == "identical"
    assert res.max_diff == 0
    assert res.rmse == 0.0
    assert res.changed_pixel_pct == 0.0
    assert res.alpha_iou == 1.0
    assert res.bbox_shift == (0, 0)

    # One empty, one non-empty -> alpha_iou == 0.0, bbox_shift is None
    c = _save_rgba(tmp_path / "c.png", (16, 16), rects=[(4, 4, 12, 12, (100, 100, 100, 255))])
    res2 = art_compare.compare_images(str(a), str(c))
    assert res2.status == "changed"
    assert res2.alpha_iou == 0.0
    assert res2.bbox_shift is None


def test_compare_1_level_rgb_diff_and_gate_semantics(tmp_path, capsys):
    # Exact 1-level RGB difference: status == "changed", max_diff == 1, rmse > 0,
    # changed_pixel_pct == 0.0 at default pixel_tolerance=2!
    a = _save_rgba(tmp_path / "a.png", (16, 16), rects=[(4, 4, 12, 12, (100, 100, 100, 255))])
    b = _save_rgba(tmp_path / "b.png", (16, 16), rects=[(4, 4, 12, 12, (101, 100, 100, 255))])
    diff_png = tmp_path / "diff.png"

    res = art_compare.compare_images(str(a), str(b), diff_out=str(diff_png), tile_grid=True)
    assert res.status == "changed"
    assert res.max_diff == 1
    assert res.rmse is not None and res.rmse > 0.0
    assert res.changed_pixel_pct == 0.0
    assert res.alpha_iou == 1.0
    assert res.bbox_shift == (0, 0)
    assert diff_png.is_file()

    # --fail-on-diff exits 1 on 1-level diff
    assert lab.main(["mod", "art", "diff", str(a), str(b), "--fail-on-diff", "--json"]) == 1
    d1 = json.loads(capsys.readouterr().out)
    assert d1["ok"] is False

    # --max-changed-pct 0.0 exits 0 (tolerance=2 -> changed_pixel_pct == 0.0)
    assert lab.main(["mod", "art-compare", str(a), str(b), "--max-changed-pct", "0.0", "--json"]) == 0
    d2 = json.loads(capsys.readouterr().out)
    assert d2["ok"] is True


def test_compare_dirs_structural_changes_fail_under_any_gate(tmp_path, capsys):
    before = tmp_path / "before"
    after = tmp_path / "after"
    _save_rgba(before / "same.png", (16, 16), rects=[(2, 2, 10, 10, (50, 60, 70, 255))])
    _save_rgba(after / "same.png", (16, 16), rects=[(2, 2, 10, 10, (50, 60, 70, 255))])
    _save_rgba(before / "removed.png", (16, 16))
    _save_rgba(after / "added.png", (16, 16))
    _save_rgba(before / "resized.png", (16, 16))
    _save_rgba(after / "resized.png", (32, 16))

    # Report mode (no gates) exits 0
    assert lab.main(["mod", "art", "diff", str(before), str(after), "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is True
    statuses = {r["path"]: r["status"] for r in rep["results"]}
    assert statuses == {
        "same.png": "identical",
        "removed.png": "removed",
        "added.png": "added",
        "resized.png": "size-mismatch",
    }

    # Any gate (even generous --max-rmse 999) MUST fail structural changes!
    assert lab.main(["mod", "art", "diff", str(before), str(after), "--max-rmse", "999", "--json"]) == 1
    gated = json.loads(capsys.readouterr().out)
    assert gated["ok"] is False
    assert len(gated["failures"]) == 3


def test_compare_rejects_output_alias_empty_dirs_and_invalid_thresholds(tmp_path, capsys):
    before = tmp_path / "before"
    after = tmp_path / "after"
    a = _save_rgba(before / "s.png", (16, 16), rects=[(2, 2, 10, 10, (50, 60, 70, 255))])
    b = _save_rgba(after / "s.png", (16, 16), rects=[(2, 2, 10, 10, (90, 60, 70, 255))])
    orig_a = a.read_bytes()
    orig_b = b.read_bytes()

    # File alias (direct, symlink, and hard link) rejected without modifying source bytes
    alias_link = tmp_path / "link-to-a.png"
    os.symlink(str(a), str(alias_link))
    hard_link = tmp_path / "hard-to-a.png"
    os.link(str(a), str(hard_link))
    assert lab.main(["mod", "art", "diff", str(a), str(b), "--out", str(a), "--json"]) == 2
    capsys.readouterr()
    assert lab.main(["mod", "art", "diff", str(a), str(b), "--out", str(alias_link), "--json"]) == 2
    capsys.readouterr()
    assert lab.main(["mod", "art", "diff", str(a), str(b), "--out", str(hard_link), "--json"]) == 2
    capsys.readouterr()

    # Nested output directory symlink redirecting into before_dir rejected without modifying source bytes
    sneaky_out = tmp_path / "sneaky-out"
    sneaky_out.mkdir()
    os.symlink(str(a), str(sneaky_out / "s.png"))
    assert lab.main(["mod", "art", "diff", str(before), str(after), "--out", str(sneaky_out), "--json"]) == 2
    capsys.readouterr()

    # Directory overlap rejected without modifying source bytes
    assert lab.main(["mod", "art", "diff", str(before), str(after), "--out", str(before), "--json"]) == 2
    capsys.readouterr()
    assert lab.main(["mod", "art", "diff", str(before), str(after), "--out", str(after / "nested"), "--json"]) == 2
    capsys.readouterr()
    assert a.read_bytes() == orig_a
    assert b.read_bytes() == orig_b

    # Empty directories fail under active regression gate
    e1, e2 = tmp_path / "e1", tmp_path / "e2"
    e1.mkdir()
    e2.mkdir()
    assert lab.main(["mod", "art", "diff", str(e1), str(e2), "--fail-on-diff", "--json"]) == 1
    assert "no PNG files found" in json.loads(capsys.readouterr().out)["failures"][0]

    # Non-finite and out-of-range thresholds rejected with exit 2
    for bad_args in (
        ["--max-rmse", "nan"],
        ["--max-rmse", "inf"],
        ["--max-rmse", "-0.1"],
        ["--max-changed-pct", "101"],
        ["--min-alpha-iou", "1.5"],
        ["--pixel-tolerance", "256"],
    ):
        assert lab.main(["mod", "art", "diff", str(a), str(b), *bad_args, "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["ok"] is False


def test_wear_profile_and_parts_pure_python():
    wp = art_wear.WearProfile(edge_wear=0.3, grime=0.2, scratch_scale=20.0, roughness_var=0.1, seed=5)
    assert wp.edge_wear == 0.3
    with pytest.raises(ValueError):
        art_wear.WearProfile(edge_wear=1.5)
    with pytest.raises(ValueError):
        art_wear.WearProfile(grime=-0.1)

    loc_n, rot_n = art_parts.pipe_stub_transform("north", footprint=(3.0, 3.0), offset=0.5, z=0.4, inset=0.1)
    assert loc_n == (0.5, 1.4, 0.4)
    assert math.isclose(rot_n[0], math.pi / 2.0)

    loc_w, rot_w = art_parts.pipe_stub_transform("west", footprint=(4.0, 2.0), inset=0.0)
    assert loc_w == (-2.0, 0.0, 0.35)
    assert math.isclose(rot_w[1], math.pi / 2.0)

    with pytest.raises(ValueError):
        art_parts.pipe_stub_transform("diagonal")


@pytest.mark.blender
def test_blender_headless_smoke(tmp_path, monkeypatch, capsys):
    require_blender = os.environ.get("LAB_REQUIRE_BLENDER") == "1"
    blender_bin = os.environ.get("BLENDER_BIN") or shutil.which("blender")
    if not blender_bin or not os.path.isfile(blender_bin):
        if require_blender:
            pytest.fail("LAB_REQUIRE_BLENDER=1 is set, but Blender binary was not found")
        pytest.skip("Blender not installed (set LAB_REQUIRE_BLENDER=1 in CI to fail closed)")

    monkeypatch.setenv("LAB_CYCLES_DEVICE", "CPU")
    mod_dir = tmp_path / "smoke-mod"
    assert lab.main(["mod", "new", str(mod_dir), "--json"]) == 0
    capsys.readouterr()

    art_dir = mod_dir / "art"
    art_dir.mkdir(exist_ok=True)
    shutil.copy2(FIXTURES / "smoke_cube.py", art_dir / "smoke_cube.py")

    rc = lab.main([
        "mod", "render", str(mod_dir), "art/smoke_cube.py",
        "--name", "smoke-box",
        "--footprint", "1x1",
        "--quick",
        "--validate",
        "--emit-lua",
        "--blender", blender_bin,
        "--json",
    ])
    out = capsys.readouterr().out
    assert rc == 0, out
    render_doc = json.loads(out)
    assert render_doc["ok"] is True
    assert render_doc["device"] == "CPU"
    assert "lua_snippet" in render_doc

    gfx_dir = mod_dir / "graphics"
    for suffix in ("idle.png", "working.png", "shadow.png", "icon.png"):
        assert (gfx_dir / f"smoke-box-{suffix}").is_file()

    # Validate packed sprites
    assert lab.main(["mod", "art", "validate", str(gfx_dir), "smoke-box", "--json"]) == 0
    val_doc = json.loads(capsys.readouterr().out)
    assert val_doc["ok"] is True and val_doc["errors"] == []

    # Compare identical copy -> exit 0 under --fail-on-diff
    idle_png = gfx_dir / "smoke-box-idle.png"
    same_copy = tmp_path / "same.png"
    shutil.copy2(idle_png, same_copy)
    assert lab.main(["mod", "art", "diff", str(idle_png), str(same_copy), "--fail-on-diff", "--json"]) == 0
    same_doc = json.loads(capsys.readouterr().out)
    assert same_doc["results"][0]["status"] == "identical"
    assert same_doc["results"][0]["rmse"] == 0.0
    assert same_doc["results"][0]["alpha_iou"] == 1.0

    # Compare shifted/recolored copy -> exit 1 under --max-rmse 0.01
    shifted_png = tmp_path / "shifted.png"
    with Image.open(idle_png) as im:
        shifted = Image.new("RGBA", im.size, (0, 0, 0, 0))
        shifted.paste(im, (4, 0))
        shifted.save(shifted_png)
    assert lab.main(["mod", "art", "diff", str(idle_png), str(shifted_png), "--max-rmse", "0.01", "--json"]) == 1
    shift_doc = json.loads(capsys.readouterr().out)
    r0 = shift_doc["results"][0]
    assert r0["status"] == "changed"
    assert r0["rmse"] > 0.01
    assert r0["bbox_shift"][0] >= 3
