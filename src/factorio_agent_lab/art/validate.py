#!/usr/bin/env python3
"""Generic Factorio sprite-sheet validation, vanilla-sprite discovery, and comparison contact sheets.

Importable as either `art.validate` (with `workbench/` on sys.path) or `validate` (with `workbench/art/` on sys.path).
Direct CLI use:
  python3 workbench/art/validate.py validate <gfx_dir> <name>
  python3 workbench/art/validate.py compare <gfx_dir> <name> [--out PATH] [--footprint 3x3]
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import sys
from PIL import Image, ImageDraw

if __package__:
    from .. import common
    from . import pack as art_pack
else:
    _ART_DIR = os.path.dirname(os.path.abspath(__file__))
    _SRC_DIR = os.path.dirname(os.path.dirname(_ART_DIR))
    if _SRC_DIR not in sys.path:
        sys.path.insert(0, _SRC_DIR)
    from factorio_agent_lab import common  # type: ignore[no-redef]
    import pack as art_pack  # type: ignore[no-redef]

PX = art_pack.TILE  # 64 px/tile (HR sprite scale = 0.5)
AUX_SUFFIXES = ("glow", "glow-working", "tint")


def _has_vanilla_sprites(path: str) -> bool:
    """Return True when `path` contains real vanilla entity PNGs (headless installs ship an empty entity dir)."""
    return os.path.isfile(os.path.join(path, "assembling-machine-2", "assembling-machine-2-base.png"))


def _vanilla_candidates(factorio: str | None = None) -> list[str]:
    """Build ordered, deduplicated candidate directories for vanilla Factorio entity graphics."""
    raw: list[str] = []
    try:
        binary = common.find_factorio(factorio)
    except FileNotFoundError:
        binary = None
    if binary:
        raw.append(os.path.join(common.factorio_root(binary), "data", "base", "graphics", "entity"))

    raw.extend([
        os.path.expanduser("~/snap/steam/common/.local/share/Steam/steamapps/common/Factorio/data/base/graphics/entity"),
        os.path.expanduser("~/.local/share/Steam/steamapps/common/Factorio/data/base/graphics/entity"),
        os.path.expanduser("~/.steam/steam/steamapps/common/Factorio/data/base/graphics/entity"),
        os.path.expanduser(
            "~/Library/Application Support/Steam/steamapps/common/Factorio/"
            "factorio.app/Contents/data/base/graphics/entity"
        ),
        "/Applications/factorio.app/Contents/data/base/graphics/entity",
    ])
    if platform.system() == "Windows":
        raw.extend([
            r"C:\Program Files (x86)\Steam\steamapps\common\Factorio\data\base\graphics\entity",
            r"C:\Program Files\Factorio\data\base\graphics\entity",
        ])

    out: list[str] = []
    seen: set[str] = set()
    for cand in raw:
        norm = os.path.normpath(cand)
        if norm not in seen:
            seen.add(norm)
            out.append(cand)
    return out


def find_vanilla_entities(
    factorio: str | None = None,
    warn_stream=sys.stderr,
) -> tuple[str, list[str]]:
    """Locate vanilla Factorio entity graphics dir; returns `(dir_or_empty, searched_paths)`.

    Checks `$FACTORIO_VANILLA_ENT` first, then the detected Factorio install and standard Steam paths,
    guarding every candidate with `_has_vanilla_sprites()` so headless installs with empty graphics dirs
    fall through cleanly.
    """
    env = os.environ.get("FACTORIO_VANILLA_ENT", "").strip()
    if env:
        expanded = os.path.expanduser(env)
        if os.path.isdir(expanded) and _has_vanilla_sprites(expanded):
            return expanded, [expanded]
        if warn_stream is not None:
            if os.path.isdir(expanded):
                print(
                    f"WARN: FACTORIO_VANILLA_ENT={env!r} exists but lacks vanilla entity sprites "
                    "(assembling-machine-2/assembling-machine-2-base.png; headless install?)",
                    file=warn_stream,
                )
            else:
                print(f"WARN: FACTORIO_VANILLA_ENT={env!r} is not a directory", file=warn_stream)
        return "", [expanded]

    candidates = _vanilla_candidates(factorio)
    for path in candidates:
        if os.path.isdir(path) and _has_vanilla_sprites(path):
            return path, candidates
    return "", candidates


def _alpha_bbox(im: Image.Image) -> tuple[int, int, int, int] | None:
    if im.mode == "RGBA":
        return im.getchannel("A").getbbox()
    return im.getbbox()


def _clips_edge(bb: tuple[int, int, int, int], width: int, height: int) -> bool:
    return bb[0] == 0 or bb[1] == 0 or bb[2] == width or bb[3] == height


def _read_info_lua_frames(gfx_dir: str, name: str, idle_size: tuple[int, int]) -> tuple[int | None, str | None]:
    """Read frame count from `<name>-info.lua` or `info.lua` when present and matching `idle_size`.

    Returns `(frames_or_none, error_or_none)`.
    """
    for fn in (f"{name}-info.lua", "info.lua"):
        p = os.path.join(gfx_dir, fn)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError) as exc:
            return None, f"unreadable metadata file {fn}: {exc}"
        mw = re.search(r"\bwidth\s*=\s*(\d+)", text)
        mh = re.search(r"\bheight\s*=\s*(\d+)", text)
        mf = re.search(r"\bframes\s*=\s*(\d+)", text)
        if mw and mh and mf and (int(mw.group(1)), int(mh.group(1))) == idle_size:
            return int(mf.group(1)), None
    return None, None


def validate_sprite_dir(
    gfx_dir: str,
    name: str,
    *,
    aux_suffixes: tuple[str, ...] = AUX_SUFFIXES,
    frame_count: int | None = None,
) -> list[str]:
    """Validate packed entity sprites in `gfx_dir` for `<name>`. Returns a list of error strings (empty = valid).

    Checks:
    - Required files `<name>-idle.png`, `<name>-shadow.png`, `<name>-icon.png` exist and are readable.
    - RGBA color mode across all sheets.
    - Even frame dimensions on idle (required for `scale = 0.5`).
    - Non-empty alpha channel and zero canvas-edge clipping on idle, shadow, working, and auxiliary frames.
    - Every occupied working frame is non-empty (flags transparent middle/missing frames while allowing
      trailing grid padding cells).
    - Exact 64x64 RGBA non-empty icon.
    - Exact grid alignment of `<name>-working.png` and auxiliary passes (`glow`, `glow-working`, `tint`).
    """
    errs: list[str] = []
    idle_p = os.path.join(gfx_dir, f"{name}-idle.png")
    shadow_p = os.path.join(gfx_dir, f"{name}-shadow.png")
    icon_p = os.path.join(gfx_dir, f"{name}-icon.png")
    working_p = os.path.join(gfx_dir, f"{name}-working.png")

    for req in (idle_p, shadow_p, icon_p):
        if not os.path.isfile(req):
            errs.append(f"missing required file: {os.path.basename(req)}")
    if errs:
        return errs

    def _open(path: str) -> Image.Image | None:
        try:
            with Image.open(path) as im:
                im.load()
                return im.copy()
        except Exception as exc:  # noqa: BLE001
            errs.append(f"unreadable image {os.path.basename(path)}: {exc}")
            return None

    idle = _open(idle_p)
    shadow = _open(shadow_p)
    icon = _open(icon_p)
    if idle is None or shadow is None or icon is None:
        return errs

    if idle.mode != "RGBA":
        errs.append(f"{name}-idle.png mode is {idle.mode}, expected RGBA")
    if idle.width <= 0 or idle.height <= 0 or idle.width % 2 != 0 or idle.height % 2 != 0:
        errs.append(f"{name}-idle.png dimensions {idle.size} must be even (scale=0.5)")
    idle_bb = _alpha_bbox(idle)
    if idle_bb is None:
        errs.append(f"{name}-idle.png is completely transparent")
    elif _clips_edge(idle_bb, idle.width, idle.height):
        errs.append(f"{name}-idle.png clips canvas edge {idle_bb} on {idle.size}; increase canvas size")

    if shadow.mode != "RGBA":
        errs.append(f"{name}-shadow.png mode is {shadow.mode}, expected RGBA")
    if shadow.size != idle.size:
        errs.append(f"{name}-shadow.png size {shadow.size} != idle size {idle.size}")
    sh_bb = _alpha_bbox(shadow) if shadow.mode == "RGBA" else None
    if sh_bb is None:
        errs.append(f"{name}-shadow.png has empty alpha channel")
    elif _clips_edge(sh_bb, shadow.width, shadow.height):
        errs.append(f"{name}-shadow.png clips canvas edge {sh_bb} on {shadow.size}; increase canvas size")

    if icon.size != (64, 64) or icon.mode != "RGBA":
        errs.append(f"{name}-icon.png must be 64x64 RGBA, got {icon.size} {icon.mode}")
    elif _alpha_bbox(icon) is None:
        errs.append(f"{name}-icon.png is completely transparent")

    expected_frames = frame_count
    if expected_frames is None:
        expected_frames, meta_err = _read_info_lua_frames(gfx_dir, name, idle.size)
        if meta_err:
            errs.append(meta_err)

    wk_size: tuple[int, int] | None = None
    if os.path.isfile(working_p):
        wk = _open(working_p)
        if wk is not None:
            wk_size = wk.size
            if wk.mode != "RGBA":
                errs.append(f"{name}-working.png mode is {wk.mode}, expected RGBA")
            if idle.width <= 0 or idle.height <= 0 or wk.width % idle.width != 0 or wk.height % idle.height != 0:
                errs.append(f"{name}-working.png size {wk.size} is not a grid of {idle.size} frames")
            else:
                if _alpha_bbox(wk) is None:
                    errs.append(f"{name}-working.png is completely transparent")
                else:
                    cols, rows = wk.width // idle.width, wk.height // idle.height
                    cell_bbs: list[tuple[int, int, tuple[int, int, int, int] | None]] = []
                    for r in range(rows):
                        for c in range(cols):
                            cell = wk.crop((c * idle.width, r * idle.height, (c + 1) * idle.width, (r + 1) * idle.height))
                            bb = _alpha_bbox(cell)
                            cell_bbs.append((c, r, bb))
                            if bb and _clips_edge(bb, idle.width, idle.height):
                                errs.append(
                                    f"{name}-working.png frame ({c},{r}) clips canvas edge {bb} on {idle.size}; "
                                    "increase canvas size"
                                )
                    last_occupied = max((idx for idx, (_, _, bb) in enumerate(cell_bbs) if bb is not None), default=-1)
                    if expected_frames is not None and expected_frames > 0:
                        if len(cell_bbs) < expected_frames:
                            errs.append(
                                f"{name}-working.png grid has capacity for {len(cell_bbs)} frames, "
                                f"expected {expected_frames}"
                            )
                        check_limit = min(expected_frames, len(cell_bbs))
                    else:
                        check_limit = last_occupied + 1
                    for idx in range(check_limit):
                        c, r, bb = cell_bbs[idx]
                        if bb is None:
                            errs.append(f"{name}-working.png frame ({c},{r}) is completely transparent")
    elif expected_frames is not None and expected_frames > 0:
        errs.append(f"missing required working sheet: {name}-working.png (metadata declares {expected_frames} frames)")

    for opt_suffix in aux_suffixes:
        opt_p = os.path.join(gfx_dir, f"{name}-{opt_suffix}.png")
        if not os.path.isfile(opt_p):
            continue
        opt_im = _open(opt_p)
        if opt_im is None:
            continue
        if opt_im.mode != "RGBA":
            errs.append(f"{name}-{opt_suffix}.png mode is {opt_im.mode}, expected RGBA")

        if opt_suffix == "glow-working":
            size_ok = wk_size is not None and opt_im.size == wk_size
            if not size_ok:
                errs.append(
                    f"{name}-{opt_suffix}.png size {opt_im.size} must match working sheet size {wk_size}"
                )
        else:
            size_ok = opt_im.size == idle.size or (wk_size is not None and opt_im.size == wk_size)
            if not size_ok:
                errs.append(
                    f"{name}-{opt_suffix}.png size {opt_im.size} must match idle {idle.size} or working {wk_size}"
                )

        if not size_ok:
            continue

        if _alpha_bbox(opt_im) is None:
            errs.append(f"{name}-{opt_suffix}.png is completely transparent")
            continue

        if idle.width > 0 and idle.height > 0 and opt_im.width % idle.width == 0 and opt_im.height % idle.height == 0:
            cols, rows = opt_im.width // idle.width, opt_im.height // idle.height
            for r in range(rows):
                for c in range(cols):
                    cell = opt_im.crop((c * idle.width, r * idle.height, (c + 1) * idle.width, (r + 1) * idle.height))
                    bb = _alpha_bbox(cell)
                    if bb and _clips_edge(bb, idle.width, idle.height):
                        errs.append(
                            f"{name}-{opt_suffix}.png frame ({c},{r}) clips canvas edge {bb} on {idle.size}; "
                            "increase canvas size"
                        )

    return errs


def compare_against_vanilla(
    gfx_dir: str,
    name: str,
    out_path: str,
    footprint_h: float = 3.0,
    *,
    vanilla_dir: str | None = None,
    include_half_scale: bool = True,
) -> str:
    """Composite `<name>-idle` + shadow next to vanilla reference entities at 64 px/tile and 32 px/tile.

    When vanilla sprites are unavailable (e.g. headless-only install), renders the entity panel alone cleanly.
    """
    with Image.open(os.path.join(gfx_dir, f"{name}-idle.png")) as im:
        idle = im.convert("RGBA")
    with Image.open(os.path.join(gfx_dir, f"{name}-shadow.png")) as im:
        shadow = im.convert("RGBA")

    if vanilla_dir is None:
        vdir, _ = find_vanilla_entities()
    else:
        vdir = vanilla_dir

    cell_tiles = max(5, (max(idle.width, idle.height) + PX - 1) // PX + 2)
    W = cell_tiles * PX

    def cell() -> Image.Image:
        g = Image.new("RGBA", (W, W), (128, 124, 112, 255))
        d = ImageDraw.Draw(g)
        for i in range(cell_tiles + 1):
            d.line([(i * PX, 0), (i * PX, W)], fill=(110, 106, 96, 255))
            d.line([(0, i * PX), (W, i * PX)], fill=(110, 106, 96, 255))
        return g

    def place(g: Image.Image, im: Image.Image, shift_px: tuple[float, float] = (0.0, 0.0)) -> None:
        x = W // 2 - im.width // 2 + round(shift_px[0] * 2)
        y = W // 2 - im.height // 2 + round(shift_px[1] * 2)
        g.alpha_composite(im, (x, y))

    def norm_shadow(im: Image.Image) -> Image.Image:
        a = im.convert("RGBA").getchannel("A")
        s = Image.new("RGBA", im.size, (0, 0, 0, 0))
        s.putalpha(a.point(lambda v: v // 2))
        return s

    panels: list[tuple[str, Image.Image]] = []
    mine = cell()
    sy = art_pack.ground_shift(footprint_h) * PX
    place(mine, shadow, (0.0, sy / 2))
    place(mine, idle, (0.0, sy / 2))
    panels.append((f"{name} ({idle.width}x{idle.height}) [64 px/tile]", mine))

    if vdir and os.path.isdir(vdir):
        am_dir = os.path.join(vdir, "assembling-machine-2")
        am_files = (
            os.path.join(am_dir, "assembling-machine-2-shadow.png"),
            os.path.join(am_dir, "assembling-machine-2-base.png"),
            os.path.join(am_dir, "assembling-machine-2-anim.png"),
        )
        if all(os.path.isfile(p) for p in am_files):
            g = cell()
            with Image.open(am_files[0]) as sh, Image.open(am_files[1]) as base, Image.open(am_files[2]) as anim:
                place(g, norm_shadow(sh), (45.5, 0.5))
                place(g, base.convert("RGBA"), (0.0, 2.5))
                place(g, anim.convert("RGBA").crop((0, 0, min(148, anim.width), min(158, anim.height))), (1.5, -15.5))
            panels.append(("vanilla assembling-machine-2 (3x3) [64 px/tile]", g))

        ch_dir = os.path.join(vdir, "wooden-chest")
        ch_files = (
            os.path.join(ch_dir, "wooden-chest-shadow.png"),
            os.path.join(ch_dir, "wooden-chest.png"),
        )
        if all(os.path.isfile(p) for p in ch_files):
            g = cell()
            with Image.open(ch_files[0]) as sh, Image.open(ch_files[1]) as body:
                place(g, norm_shadow(sh), (10.0, 6.5))
                place(g, body.convert("RGBA"), (0.5, -2.0))
            panels.append(("vanilla wooden-chest (1x1) [64 px/tile]", g))

    LABEL = 24
    half_h = W // 2 if include_half_scale else 0
    total_h = LABEL + W + (LABEL + half_h if include_half_scale else 0)
    sheet = Image.new("RGBA", (W * len(panels), total_h), (36, 36, 36, 255))
    d = ImageDraw.Draw(sheet)

    for i, (title, im) in enumerate(panels):
        d.text((i * W + 8, 5), title, fill=(235, 235, 235, 255))
        sheet.paste(im, (i * W, LABEL))

    if include_half_scale:
        y_label = LABEL + W
        y_img = y_label + LABEL
        for i, (title, im) in enumerate(panels):
            half_title = title.replace("[64 px/tile]", "[32 px/tile]")
            d.text((i * W + 8, y_label + 5), half_title, fill=(210, 210, 210, 255))
            small = im.resize((W // 2, half_h), Image.LANCZOS)
            sheet.paste(small, (i * W + (W - small.width) // 2, y_img))

    out_abs = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)
    sheet.save(out_abs)
    return out_path


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog=prog, description="Validate and compare packed Factorio sprites.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    vp = sub.add_parser("validate", help="Validate packed sprites in a graphics directory")
    vp.add_argument("gfx_dir")
    vp.add_argument("name")

    cp = sub.add_parser("compare", help="Composite a packed sprite next to vanilla entities at 64 + 32 px/tile")
    cp.add_argument("gfx_dir")
    cp.add_argument("name")
    cp.add_argument("--out", required=True, help="Output PNG path")
    cp.add_argument("--footprint", default="3x3", help="Footprint WxH (sets ground shift; default: 3x3)")
    cp.add_argument("--vanilla-dir", default=None, help="Explicit vanilla entity graphics directory")
    cp.add_argument("--no-half-scale", action="store_true", help="Omit the 32 px/tile second row")

    args = ap.parse_args(argv)
    if args.cmd == "validate":
        errs = validate_sprite_dir(args.gfx_dir, args.name)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(f"OK: {args.name} sprites valid in {args.gfx_dir}")
        return 0

    try:
        fh = art_pack.parse_footprint(args.footprint)[1]
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    written = compare_against_vanilla(
        args.gfx_dir,
        args.name,
        args.out,
        fh,
        vanilla_dir=args.vanilla_dir,
        include_half_scale=not args.no_half_scale,
    )
    print(f"Wrote comparison sheet: {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
