"""Pure-Pillow visual diff and regression comparison for Factorio sprite PNGs and directories.

Zero numpy/scipy dependencies. Importable both as `factorio_agent_lab.art.compare` and standalone `compare`.
"""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo

TERRAIN_BG = (58, 66, 40)
TILE_PX = 64
ALPHA_MASK_THRESHOLD = 16


@dataclass
class CompareResult:
    path: str
    status: Literal["identical", "changed", "size-mismatch", "added", "removed"]
    before_size: tuple[int, int] | None = None
    after_size: tuple[int, int] | None = None
    max_diff: int | None = None
    rmse: float | None = None
    changed_pixel_pct: float | None = None
    alpha_iou: float | None = None
    bbox_shift: tuple[int, int] | None = None
    diff_image: str | None = None

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "status": self.status,
            "before_size": list(self.before_size) if self.before_size is not None else None,
            "after_size": list(self.after_size) if self.after_size is not None else None,
            "max_diff": self.max_diff,
            "rmse": self.rmse,
            "changed_pixel_pct": self.changed_pixel_pct,
            "alpha_iou": self.alpha_iou,
            "bbox_shift": list(self.bbox_shift) if self.bbox_shift is not None else None,
            "diff_image": self.diff_image,
        }


def _composite_over_terrain(im: Image.Image, tile_grid: bool = False) -> Image.Image:
    w, h = im.size
    bg = Image.new("RGBA", (w, h), (*TERRAIN_BG, 255))
    if tile_grid:
        draw = ImageDraw.Draw(bg)
        for x in range(0, w, TILE_PX):
            draw.line([(x, 0), (x, h)], fill=(78, 88, 56, 255), width=1)
        for y in range(0, h, TILE_PX):
            draw.line([(0, y), (w, y)], fill=(78, 88, 56, 255), width=1)
    return Image.alpha_composite(bg, im)


def _paths_overlap(path_a: str, path_b: str) -> bool:
    """Return True if resolved paths are identical or one contains the other."""
    ra = Path(os.path.realpath(path_a))
    rb = Path(os.path.realpath(path_b))
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def _file_aliases(out_path: str, input_path: str) -> bool:
    """Return True if `out_path` and `input_path` resolve to the same path or same inode (hard link)."""
    if os.path.realpath(out_path) == os.path.realpath(input_path):
        return True
    if os.path.exists(out_path) and os.path.exists(input_path):
        try:
            return os.path.samefile(out_path, input_path)
        except OSError:
            return False
    return False


def _validate_diff_output(
    out_path: str,
    before_path: str,
    after_path: str,
    input_roots: tuple[str, ...] = (),
) -> None:
    if _file_aliases(out_path, before_path) or _file_aliases(out_path, after_path):
        raise ValueError(f"diff output path must not overwrite an input file: {out_path}")
    real_out = Path(os.path.realpath(out_path))
    for root in input_roots:
        real_root = Path(os.path.realpath(root))
        if real_out == real_root or real_out.is_relative_to(real_root):
            raise ValueError(f"diff output path escapes into an input directory: {out_path}")
    if os.path.exists(out_path):
        for root in input_roots:
            for existing in _walk_pngs(root).values():
                if _file_aliases(out_path, existing):
                    raise ValueError(f"diff output path aliases an input file via hard link: {out_path}")


def _write_diff_panel(
    before_im: Image.Image,
    after_im: Image.Image,
    heat_bytes: bytes,
    out_path: str,
    tile_grid: bool = False,
) -> str:
    w, h = before_im.size
    pad = 8
    header = 20
    canvas = Image.new("RGBA", (w * 3 + pad * 4, h + header + pad * 2), (28, 32, 26, 255))
    draw = ImageDraw.Draw(canvas)

    b_panel = _composite_over_terrain(before_im, tile_grid=tile_grid)
    a_panel = _composite_over_terrain(after_im, tile_grid=tile_grid)
    heat = Image.frombytes("RGBA", (w, h), heat_bytes)
    h_panel = _composite_over_terrain(heat, tile_grid=tile_grid)

    for idx, (label, panel) in enumerate((("Before", b_panel), ("After", a_panel), ("4x Diff Heatmap", h_panel))):
        x = pad + idx * (w + pad)
        draw.text((x + 2, 4), label, fill=(220, 224, 210, 255))
        canvas.paste(panel, (x, header + pad))

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    # Write to a temp sibling and atomically replace so existing hard links or partial writes cannot corrupt inputs.
    fd, tmp_path = tempfile.mkstemp(prefix=".lab-diff-", suffix=".png", dir=parent or None)
    os.close(fd)
    try:
        canvas.save(tmp_path, format="PNG", pnginfo=PngInfo())
        os.replace(tmp_path, out_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
    return out_path


def _mask_bbox(xs_ys: list[tuple[int, int]]) -> tuple[int, int, int, int] | None:
    if not xs_ys:
        return None
    xs = [p[0] for p in xs_ys]
    ys = [p[1] for p in xs_ys]
    return min(xs), min(ys), max(xs), max(ys)


def compare_images(
    before_path: str,
    after_path: str,
    *,
    diff_out: str | None = None,
    pixel_tolerance: int = 2,
    tile_grid: bool = False,
    rel_label: str | None = None,
    _input_roots: tuple[str, ...] = (),
) -> CompareResult:
    """Compare two PNGs with transparent-pixel normalization and exact max_diff==0 identity."""
    if pixel_tolerance < 0 or pixel_tolerance > 255:
        raise ValueError(f"pixel_tolerance must be in [0, 255], got {pixel_tolerance}")
    if diff_out is not None:
        _validate_diff_output(diff_out, before_path, after_path, input_roots=_input_roots)
    label = rel_label or os.path.basename(after_path)
    with Image.open(before_path) as im1_raw:
        im1 = im1_raw.convert("RGBA")
    with Image.open(after_path) as im2_raw:
        im2 = im2_raw.convert("RGBA")

    if im1.size != im2.size:
        return CompareResult(
            path=label,
            status="size-mismatch",
            before_size=im1.size,
            after_size=im2.size,
        )

    w, h = im1.size
    n_pix = w * h
    b1 = im1.tobytes()
    b2 = im2.tobytes()

    max_diff = 0
    sq_sum = 0
    changed_pixels = 0
    inter = 0
    union = 0
    b_min_x, b_min_y, b_max_x, b_max_y = w, h, -1, -1
    a_min_x, a_min_y, a_max_x, a_max_y = w, h, -1, -1
    heat_buf: bytearray | None = bytearray(n_pix * 4) if diff_out else None

    for idx in range(n_pix):
        off = idx * 4
        r1, g1, bl1, a1 = b1[off], b1[off + 1], b1[off + 2], b1[off + 3]
        r2, g2, bl2, a2 = b2[off], b2[off + 1], b2[off + 2], b2[off + 3]

        if a1 == 0 and a2 == 0:
            dr = dg = db = da = 0
        else:
            dr = abs(r1 - r2)
            dg = abs(g1 - g2)
            db = abs(bl1 - bl2)
            da = abs(a1 - a2)

        pmax = max(dr, dg, db, da)
        if pmax > max_diff:
            max_diff = pmax
        if pmax > pixel_tolerance:
            changed_pixels += 1
        sq_sum += dr * dr + dg * dg + db * db + da * da

        m1 = a1 >= ALPHA_MASK_THRESHOLD
        m2 = a2 >= ALPHA_MASK_THRESHOLD
        if m1 or m2:
            union += 1
            if m1 and m2:
                inter += 1
            x = idx % w
            y = idx // w
            if m1:
                if x < b_min_x:
                    b_min_x = x
                if y < b_min_y:
                    b_min_y = y
                if x > b_max_x:
                    b_max_x = x
                if y > b_max_y:
                    b_max_y = y
            if m2:
                if x < a_min_x:
                    a_min_x = x
                if y < a_min_y:
                    a_min_y = y
                if x > a_max_x:
                    a_max_x = x
                if y > a_max_y:
                    a_max_y = y

        if heat_buf is not None and pmax != 0:
            amp = min(255, pmax * 4)
            heat_buf[off] = 255
            heat_buf[off + 1] = max(0, 255 - amp)
            heat_buf[off + 2] = 40
            heat_buf[off + 3] = min(255, 96 + amp)

    rmse = math.sqrt(sq_sum / (4 * n_pix)) if n_pix else 0.0
    changed_pct = (100.0 * changed_pixels / n_pix) if n_pix else 0.0

    b_empty = b_max_x < 0
    a_empty = a_max_x < 0
    if b_empty and a_empty:
        alpha_iou = 1.0
        bbox_shift: tuple[int, int] | None = (0, 0)
    elif b_empty or a_empty:
        alpha_iou = 0.0
        bbox_shift = None
    else:
        alpha_iou = inter / union if union else 1.0
        bcx = (b_min_x + b_max_x) / 2.0
        bcy = (b_min_y + b_max_y) / 2.0
        acx = (a_min_x + a_max_x) / 2.0
        acy = (a_min_y + a_max_y) / 2.0
        bbox_shift = (round(acx - bcx), round(acy - bcy))

    status: Literal["identical", "changed"] = "identical" if max_diff == 0 else "changed"
    written_diff = None
    if diff_out and heat_buf is not None:
        written_diff = _write_diff_panel(im1, im2, bytes(heat_buf), diff_out, tile_grid=tile_grid)

    return CompareResult(
        path=label,
        status=status,
        before_size=im1.size,
        after_size=im2.size,
        max_diff=max_diff,
        rmse=round(rmse, 6),
        changed_pixel_pct=round(changed_pct, 6),
        alpha_iou=round(alpha_iou, 6),
        bbox_shift=bbox_shift,
        diff_image=written_diff,
    )


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _walk_pngs(root: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for dp, _, fns in os.walk(root, onerror=_raise_walk_error):
        for fn in sorted(fns):
            if fn.lower().endswith(".png"):
                full = os.path.join(dp, fn)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                found[rel] = full
    return found


def compare_dirs(
    before_dir: str,
    after_dir: str,
    *,
    out_dir: str | None = None,
    pixel_tolerance: int = 2,
    tile_grid: bool = False,
) -> list[CompareResult]:
    """Compare all PNG files recursively between two sprite directories."""
    if not os.path.isdir(before_dir):
        raise FileNotFoundError(f"before directory not found: {before_dir}")
    if not os.path.isdir(after_dir):
        raise FileNotFoundError(f"after directory not found: {after_dir}")
    if out_dir is not None and (_paths_overlap(out_dir, before_dir) or _paths_overlap(out_dir, after_dir)):
        raise ValueError(f"diff output directory must not overlap before or after input directories: {out_dir}")
    before_files = _walk_pngs(before_dir)
    after_files = _walk_pngs(after_dir)
    all_keys = sorted(set(before_files) | set(after_files))
    results: list[CompareResult] = []
    for rel in all_keys:
        b = before_files.get(rel)
        a = after_files.get(rel)
        if b is None and a is not None:
            with Image.open(a) as im:
                sz = im.size
            results.append(CompareResult(path=rel, status="added", after_size=sz))
        elif a is None and b is not None:
            with Image.open(b) as im:
                sz = im.size
            results.append(CompareResult(path=rel, status="removed", before_size=sz))
        else:
            assert b is not None and a is not None
            diff_out = os.path.join(out_dir, rel) if out_dir else None
            results.append(
                compare_images(
                    b,
                    a,
                    diff_out=diff_out,
                    pixel_tolerance=pixel_tolerance,
                    tile_grid=tile_grid,
                    rel_label=rel,
                    _input_roots=(before_dir, after_dir),
                )
            )
    return results


def evaluate_regression_gates(
    results: list[CompareResult],
    *,
    fail_on_diff: bool = False,
    max_rmse: float | None = None,
    max_changed_pct: float | None = None,
    min_alpha_iou: float | None = None,
) -> tuple[bool, list[str]]:
    """Evaluate regression gate thresholds. Structural changes ALWAYS fail when any gate is active."""
    gated = fail_on_diff or (max_rmse is not None) or (max_changed_pct is not None) or (min_alpha_iou is not None)
    if not gated:
        return True, []
    if not results:
        return False, ["no PNG files found to compare"]

    failures: list[str] = []
    for r in results:
        if r.status in ("added", "removed", "size-mismatch"):
            failures.append(f"{r.path}: structural change ({r.status})")
            continue
        if fail_on_diff and r.status != "identical":
            failures.append(f"{r.path}: pixel diff detected (max_diff={r.max_diff}, rmse={r.rmse:.4f})")
            continue
        if r.status == "changed":
            if max_rmse is not None and r.rmse is not None and r.rmse > max_rmse:
                failures.append(f"{r.path}: rmse {r.rmse:.4f} > max_rmse {max_rmse}")
            if max_changed_pct is not None and r.changed_pixel_pct is not None and r.changed_pixel_pct > max_changed_pct:
                failures.append(
                    f"{r.path}: changed_pixel_pct {r.changed_pixel_pct:.4f}% > max_changed_pct {max_changed_pct}%"
                )
            if min_alpha_iou is not None and r.alpha_iou is not None and r.alpha_iou < min_alpha_iou:
                failures.append(f"{r.path}: alpha_iou {r.alpha_iou:.4f} < min_alpha_iou {min_alpha_iou}")
    return (not failures), failures
