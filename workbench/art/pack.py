#!/usr/bin/env python3
"""Downscale 2x Blender renders into Factorio HR sprite sheets, icons, info.lua, and preview images.

Usually called through `python3 workbench/lab.py render <slug> <script>` or `lab mod art pack`. Direct use:
  python3 workbench/art/pack.py <render_dir> <graphics_dir> <preview_dir> \\
      --name my-mod-machine --footprint 3x3 --line-length 8 --shadow-boost 1.0 --sharpen 0.6 \\
      --gfx-path __my-mod__/graphics --emit-lua

Input (from render.render_machine):
  Required: idle.png, shadow.png at 2x HR (128 px/tile).
  Optional: working_NN.png, glow.png or glow_NN.png, glow_working_NN.png, tint.png or tint_NN.png,
            render_meta.json.

Output:
  <name>-idle.png, <name>-shadow.png, <name>-icon.png (64x64 RGBA), optional <name>-working.png,
  <name>-glow.png, <name>-glow-working.png, <name>-tint.png, optional info.lua,
  plus preview-idle.png, preview-working.gif, contact.png on a 64 px/tile grid.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageMath

TILE = 64  # HR pixels per tile (drawn at scale = 0.5 in Factorio)
SHADOW_FLOOR = 12  # alpha /255; drops faint path-traced shadow-catcher noise across the canvas
SHARPEN = {"radius": 1.0, "amount": 0.6}  # default alpha-aware unsharp mask parameters


def parse_footprint(spec: str) -> tuple[float, float]:
    parts = spec.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"footprint must be WxH (e.g. 3x3), got {spec!r}")
    w, h = float(parts[0]), float(parts[1])
    if w <= 0 or h <= 0:
        raise ValueError(f"footprint dimensions must be positive, got {spec!r}")
    return w, h


def ground_shift(footprint_h: float) -> float:
    """Tiles to shift a sprite down so its ground front edge meets the footprint's front edge.

    A 45 degree orthographic camera foreshortens ground depth by cos(45), while the Factorio tile grid does not.
    """
    return round(footprint_h / 2 * (1 - math.cos(math.radians(45))), 4)


def crisp(im: Image.Image, amount: float | None = None, radius: float | None = None) -> Image.Image:
    """Alpha-aware unsharp mask after downscaling.

    Normalizes the Gaussian blur by blurred alpha so transparent pixels (RGB 0) do not darken or halo
    sprite outlines. The alpha channel is preserved unchanged.
    """
    rad = SHARPEN["radius"] if radius is None else float(radius)
    amt = SHARPEN["amount"] if amount is None else float(amount)
    if amt < 0:
        raise ValueError(f"sharpen amount must be >= 0, got {amt}")
    if amt == 0:
        return im
    rgba = im.convert("RGBA")
    a = rgba.getchannel("A")
    ab = a.filter(ImageFilter.GaussianBlur(rad))
    bands = []
    for c in rgba.convert("RGB").split():
        pmb = ImageChops.multiply(c, a).filter(ImageFilter.GaussianBlur(rad))
        out = ImageMath.lambda_eval(
            lambda e: e["convert"](
                e["min"](
                    e["max"](
                        e["c"] * (1.0 + e["amt"]) - e["amt"] * e["pmb"] * 255.0 / e["max"](e["ab"], 1.0),
                        0.0,
                    ),
                    255.0,
                ),
                "L",
            ),
            c=c.convert("F"),
            pmb=pmb.convert("F"),
            ab=ab.convert("F"),
            amt=amt,
        )
        bands.append(out)
    res = Image.merge("RGB", bands)
    res.putalpha(a)
    return res


def _flattened_data(im: Image.Image):
    """Return flat pixel sequence without Pillow 14 deprecation warnings (compatible with older Pillow too)."""
    fn = getattr(im, "get_flattened_data", None)
    return fn() if fn is not None else im.getdata()


def _clean_glow(im: Image.Image) -> Image.Image:
    """Strip near-black denoising noise from additive/emissive glow passes."""
    data = list(_flattened_data(im))
    out = []
    for r, g, b, _a in data:
        mx = max(r, g, b)
        if mx < 10:
            out.append((0, 0, 0, 0))
        elif mx < 24:
            f = (mx - 10) / 14.0
            out.append((round(r * f), round(g * f), round(b * f), 255))
        else:
            out.append((r, g, b, 255))
    res = Image.new("RGBA", im.size)
    res.putdata(out)
    return res


def _clean_tint(im: Image.Image) -> Image.Image:
    """Convert a monochrome emissive mask into a white RGBA recipe-tint overlay."""
    data = list(_flattened_data(im))
    out = []
    for r, g, b, _a in data:
        lum = max(r, g, b)
        if lum < 12:
            out.append((0, 0, 0, 0))
        else:
            alpha = min(220, round((lum - 12) / 243.0 * 220))
            out.append((255, 255, 255, alpha))
    res = Image.new("RGBA", im.size)
    res.putdata(out)
    return res


def lua_snippet(
    name: str,
    width: int,
    height: int,
    frame_count: int,
    line_length: int,
    gfx_rel: str | None = None,
) -> str:
    """Emit a Factorio 2.1 CraftingMachineGraphicsSet snippet.

    WorkingVisualisations requires idle_animation and animation to have identical frame counts, so
    both idle layers repeat `frame_count` times when animated.
    """
    base = gfx_rel or "__factorio-agent-lab__/scenarios/<slug>/graphics"
    fc = max(1, frame_count)
    rep = f"        repeat_count = {fc},\n" if fc > 1 else ""
    if frame_count > 0:
        anim = (
            f'      {{\n'
            f'        filename = "{base}/{name}-working.png",\n'
            f'        width = {width},\n'
            f'        height = {height},\n'
            f'        frame_count = {frame_count},\n'
            f'        line_length = {min(line_length, frame_count)},\n'
            f'        animation_speed = 0.25,\n'
            f'        scale = 0.5,\n'
            f'      }},'
        )
    else:
        anim = (
            f'      {{\n'
            f'        filename = "{base}/{name}-idle.png",\n'
            f'        width = {width},\n'
            f'        height = {height},\n'
            f'        scale = 0.5,\n'
            f'      }},'
        )
    return (
        f'-- Factorio 2.1 graphics_set snippet for {name}\n'
        f'icon = "{base}/{name}-icon.png",\n'
        f'icon_size = 64,\n'
        f'icons = nil,\n'
        f'graphics_set = {{\n'
        f'  idle_animation = {{\n'
        f'    layers = {{\n'
        f'      {{\n'
        f'        filename = "{base}/{name}-idle.png",\n'
        f'        width = {width},\n'
        f'        height = {height},\n'
        f'{rep}'
        f'        scale = 0.5,\n'
        f'      }},\n'
        f'      {{\n'
        f'        filename = "{base}/{name}-shadow.png",\n'
        f'        width = {width},\n'
        f'        height = {height},\n'
        f'{rep}'
        f'        draw_as_shadow = true,\n'
        f'        scale = 0.5,\n'
        f'      }},\n'
        f'    }},\n'
        f'  }},\n'
        f'  animation = {{\n'
        f'    layers = {{\n'
        f'{anim}\n'
        f'      {{\n'
        f'        filename = "{base}/{name}-shadow.png",\n'
        f'        width = {width},\n'
        f'        height = {height},\n'
        f'{rep}'
        f'        draw_as_shadow = true,\n'
        f'        scale = 0.5,\n'
        f'      }},\n'
        f'    }},\n'
        f'  }},\n'
        f'}},'
    )


def _format_info_lua(
    width: int,
    height: int,
    frames: int,
    line_length: int,
    shift_y: float,
    *,
    has_glow: bool = False,
    glow_frames: int = 0,
    glow_always: bool = False,
    glow_working_frames: int = 0,
    has_tint: bool = False,
    tint_frames: int = 0,
) -> str:
    """Format a Lua table describing packed sprite-sheet dimensions, frame counts, and auxiliary passes."""
    extra_fields: list[str] = []
    if has_glow:
        extra_fields.append("glow = true")
        if glow_frames > 1:
            extra_fields.append(f"glow_frames = {glow_frames}")
        if glow_always:
            extra_fields.append("glow_always = true")
    if glow_working_frames > 0:
        extra_fields.append(f"glow_working_frames = {glow_working_frames}")
    if has_tint:
        extra_fields.append("recipe_tint = true")
        if tint_frames > 1:
            extra_fields.append(f"tint_frames = {tint_frames}")
    extra_lua = (", " + ", ".join(extra_fields)) if extra_fields else ""
    ll = min(line_length, frames) if frames else 0
    return (
        "-- generated by workbench/art/pack.py; do not edit\n"
        f"return {{ width = {width}, height = {height}, frames = {frames}, line_length = {ll}, "
        f"shift = {{ 0, {shift_y} }}{extra_lua} }}\n"
    )


def _collect_sequence_files(
    src: str,
    prefix: str,
    *,
    exclude_prefixes: tuple[str, ...] = (),
    expected_count: int | None = None,
    require_working: bool = False,
) -> list[str]:
    """Return ordered filenames `<prefix>_NN.png` in `src`, raising ValueError on gaps, duplicates, or count mismatch."""
    entries = sorted(os.listdir(src))
    pat = re.compile(rf"^{re.escape(prefix)}_(\d+)\.png$")
    by_idx: dict[int, str] = {}
    bad: list[str] = []

    for fn in entries:
        if not fn.startswith(f"{prefix}_") or not fn.endswith(".png"):
            continue
        if any(fn.startswith(f"{ex}_") for ex in exclude_prefixes):
            continue
        m = pat.match(fn)
        if not m:
            bad.append(fn)
            continue
        idx = int(m.group(1))
        if idx in by_idx:
            raise ValueError(f"{prefix} frame sequence has duplicate index {idx}: {by_idx[idx]!r} and {fn!r}")
        by_idx[idx] = fn

    if bad:
        raise ValueError(f"{prefix} frame sequence contains non-numeric frame filename(s): {bad}")
    if not by_idx:
        return []

    if require_working and (expected_count is None or expected_count == 0):
        raise ValueError(f"{prefix} frame sequence present ({len(by_idx)} frame(s)) without working frames")

    if expected_count is not None and expected_count > 0:
        expected_indices = set(range(expected_count))
        actual_indices = set(by_idx)
        if actual_indices != expected_indices:
            missing = [f"{prefix}_{i:02d}.png" for i in sorted(expected_indices - actual_indices)]
            extra = [by_idx[i] for i in sorted(actual_indices - expected_indices)]
            raise ValueError(
                f"{prefix} frame sequence mismatch vs {expected_count} working frames "
                f"(missing={missing}, extra={extra})"
            )
    else:
        max_idx = max(by_idx)
        expected_indices = set(range(max_idx + 1))
        missing_indices = sorted(expected_indices - set(by_idx))
        if missing_indices:
            missing = [f"{prefix}_{i:02d}.png" for i in missing_indices]
            raise ValueError(f"{prefix} frame sequence has gap(s): missing={missing}")

    return [by_idx[i] for i in sorted(by_idx)]


def pack(
    src: str,
    gfx: str,
    prev: str,
    name: str = "machine",
    footprint: tuple[float, float] = (3.0, 3.0),
    line_length: int = 8,
    shadow_boost: float = 1.0,
    sharpen: float = 0.0,
    shadow_floor: int = SHADOW_FLOOR,
    emit_info_lua: bool = True,
    apply_ground_shift: bool = False,
) -> dict:
    """Pack 2x Blender renders in `src` into HR sprites in `gfx` and preview sheets in `prev`."""
    if line_length < 1:
        raise ValueError(f"line_length must be >= 1, got {line_length}")
    if shadow_boost < 0:
        raise ValueError(f"shadow_boost must be >= 0, got {shadow_boost}")
    if sharpen < 0:
        raise ValueError(f"sharpen must be >= 0, got {sharpen}")
    if shadow_floor < 0 or shadow_floor > 255:
        raise ValueError(f"shadow_floor must be in 0..255, got {shadow_floor}")

    src, gfx, prev = (os.path.abspath(p) for p in (src, gfx, prev))

    # Load and validate ALL inputs BEFORE touching any existing outputs so a failed render never wipes good art.
    def _open_raw(filename: str) -> Image.Image:
        with Image.open(os.path.join(src, filename)) as raw:
            return raw.convert("RGBA")

    def _downscale(raw: Image.Image, do_sharpen: bool = True) -> Image.Image:
        im = raw.resize((raw.width // 2, raw.height // 2), Image.LANCZOS)  # 2x render -> HR
        if do_sharpen and sharpen > 0:
            im = crisp(im, sharpen)
        return im

    idle_raw = _open_raw("idle.png")
    raw_size = idle_raw.size
    if raw_size[0] < 2 or raw_size[1] < 2:
        raise ValueError(f"idle.png raw size {raw_size} is too small to downscale 2x")

    shadow_raw = _open_raw("shadow.png")
    if shadow_raw.size != raw_size:
        raise ValueError(f"shadow.png size {shadow_raw.size} does not match idle.png size {raw_size}")

    working_files = _collect_sequence_files(src, "working")
    frames: list[Image.Image] = []
    for fn in working_files:
        raw = _open_raw(fn)
        if raw.size != raw_size:
            raise ValueError(f"{fn} size {raw.size} does not match idle.png size {raw_size}")
        frames.append(_downscale(raw, do_sharpen=True))

    idle = _downscale(idle_raw, do_sharpen=True)
    shadow = _downscale(shadow_raw, do_sharpen=False)
    W, H = idle.size

    meta_path = os.path.join(src, "render_meta.json")
    meta: dict = {}
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as mf:
            loaded_meta = json.load(mf)
        if not isinstance(loaded_meta, dict):
            raise ValueError("render_meta.json must contain a JSON object")
        meta = loaded_meta

    def _pack_sheet(imgs: list[Image.Image]) -> Image.Image:
        cols = min(line_length, len(imgs))
        rows = (len(imgs) + line_length - 1) // line_length
        sheet_im = Image.new("RGBA", (W * cols, H * rows))
        for idx, fim in enumerate(imgs):
            sheet_im.paste(fim, ((idx % line_length) * W, (idx // line_length) * H))
        return sheet_im

    def _load_aux_sequence(
        prefix: str,
        cleaner,
        *,
        exclude_prefixes: tuple[str, ...] = (),
        require_working: bool = False,
    ) -> list[Image.Image]:
        seq_files = _collect_sequence_files(
            src,
            prefix,
            exclude_prefixes=exclude_prefixes,
            expected_count=len(frames) if frames else (0 if require_working else None),
            require_working=require_working,
        )
        imgs: list[Image.Image] = []
        for fn in seq_files:
            raw = _open_raw(fn)
            if raw.size != raw_size:
                raise ValueError(f"{fn} size {raw.size} does not match idle.png size {raw_size}")
            imgs.append(cleaner(_downscale(raw, do_sharpen=False)))
        return imgs

    glow_img: Image.Image | None = None
    glow_frames = 0
    g_seq = _load_aux_sequence("glow", _clean_glow, exclude_prefixes=("glow_working",))
    if g_seq:
        if any(im.getbbox() for im in g_seq):
            glow_img = _pack_sheet(g_seq)
            glow_frames = len(g_seq)
    elif os.path.exists(os.path.join(src, "glow.png")):
        g_raw = _open_raw("glow.png")
        if g_raw.size != raw_size:
            raise ValueError(f"glow.png size {g_raw.size} does not match idle.png size {raw_size}")
        g_im = _clean_glow(_downscale(g_raw, do_sharpen=False))
        if g_im.getbbox():
            glow_img = g_im
            glow_frames = 1

    glow_working_img: Image.Image | None = None
    glow_working_frames = 0
    gw_seq = _load_aux_sequence("glow_working", _clean_glow, require_working=True)
    if gw_seq and any(im.getbbox() for im in gw_seq):
        glow_working_img = _pack_sheet(gw_seq)
        glow_working_frames = len(gw_seq)

    tint_img: Image.Image | None = None
    tint_frames = 0
    t_seq = _load_aux_sequence("tint", _clean_tint)
    if t_seq:
        if any(im.getbbox() for im in t_seq):
            tint_img = _pack_sheet(t_seq)
            tint_frames = len(t_seq)
    elif os.path.exists(os.path.join(src, "tint.png")):
        t_raw = _open_raw("tint.png")
        if t_raw.size != raw_size:
            raise ValueError(f"tint.png size {t_raw.size} does not match idle.png size {raw_size}")
        t_im = _clean_tint(_downscale(t_raw, do_sharpen=False))
        if t_im.getbbox():
            tint_img = t_im
            tint_frames = 1

    os.makedirs(gfx, exist_ok=True)
    os.makedirs(prev, exist_ok=True)

    # Clear stale outputs for this entity (including animated previews when switching to static).
    for suffix in ("idle", "working", "shadow", "icon", "glow", "glow-working", "tint"):
        stale = os.path.join(gfx, f"{name}-{suffix}.png")
        if os.path.exists(stale):
            os.remove(stale)
    for stale_prev in ("preview-idle.png", "preview-working.gif", "contact.png"):
        sp = os.path.join(prev, stale_prev)
        if os.path.exists(sp):
            os.remove(sp)

    # Floor faint path-traced shadow-catcher noise across the canvas so shadow bounding boxes are tight.
    a = shadow.getchannel("A")
    if shadow_floor > 0:
        a = a.point(lambda v: 0 if v < shadow_floor else v)
    if shadow_boost != 1.0:
        a = a.point(lambda v: min(255, round(v * shadow_boost)))
    shadow_img = Image.new("RGBA", shadow.size, (0, 0, 0, 0))
    shadow_img.putalpha(a)

    outputs: list[str] = []

    def _save_gfx(fn: str, im: Image.Image) -> None:
        im.save(os.path.join(gfx, fn))
        outputs.append(fn)

    _save_gfx(f"{name}-idle.png", idle)
    _save_gfx(f"{name}-shadow.png", shadow_img)
    if glow_img is not None:
        _save_gfx(f"{name}-glow.png", glow_img)
    if glow_working_img is not None:
        _save_gfx(f"{name}-glow-working.png", glow_working_img)
    if tint_img is not None:
        _save_gfx(f"{name}-tint.png", tint_img)

    sheet_size = (0, 0)
    if frames:
        sheet = _pack_sheet(frames)
        _save_gfx(f"{name}-working.png", sheet)
        sheet_size = sheet.size

    bbox = idle.getbbox()
    if bbox:
        icon = idle.crop(bbox)
        side = max(icon.size)
        sq = Image.new("RGBA", (side, side))
        sq.paste(icon, ((side - icon.width) // 2, (side - icon.height) // 2))
        _save_gfx(f"{name}-icon.png", sq.resize((64, 64), Image.LANCZOS))
    else:
        _save_gfx(f"{name}-icon.png", Image.new("RGBA", (64, 64), (0, 0, 0, 0)))

    fw, fh = footprint
    shift_y = ground_shift(fh)
    glow_always = bool(meta.get("glow_always")) if glow_img is not None else False
    info_lua_path: str | None = None
    if emit_info_lua:
        info_lua_path = os.path.join(gfx, "info.lua")
        with open(info_lua_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(
                _format_info_lua(
                    W,
                    H,
                    len(frames),
                    line_length,
                    shift_y,
                    has_glow=glow_img is not None,
                    glow_frames=glow_frames,
                    glow_always=glow_always,
                    glow_working_frames=glow_working_frames,
                    has_tint=tint_img is not None,
                    tint_frames=tint_frames,
                )
            )

    grid_tiles = max(7, int(max(fw, fh)) + 4, -(-max(W, H) // TILE) + 2)
    if grid_tiles % 2 == 0:
        grid_tiles += 1

    def ground(tiles: int = grid_tiles) -> Image.Image:
        g = Image.new("RGBA", (tiles * TILE, tiles * TILE), (58, 66, 40, 255))
        d = ImageDraw.Draw(g)
        for i in range(tiles + 1):
            d.line([(i * TILE, 0), (i * TILE, tiles * TILE)], fill=(48, 55, 33, 255))
            d.line([(0, i * TILE), (tiles * TILE, i * TILE)], fill=(48, 55, 33, 255))
        return g

    def compose(sprite: Image.Image, show_footprint: bool = True) -> Image.Image:
        g = ground()
        c = grid_tiles * TILE // 2
        if show_footprint:
            ImageDraw.Draw(g).rectangle(
                [c - fw / 2 * TILE, c - fh / 2 * TILE, c + fw / 2 * TILE, c + fh / 2 * TILE],
                outline=(200, 200, 90, 255),
                width=1,
            )
        y_off = round(shift_y * TILE) if apply_ground_shift else 0
        off = (c - W // 2, c - H // 2 + y_off)
        g.alpha_composite(shadow_img, off)
        g.alpha_composite(sprite, off)
        return g

    compose(idle).save(os.path.join(prev, "preview-idle.png"))
    if frames:
        gif = [compose(f, show_footprint=False).convert("RGB") for f in frames]
        gif[0].save(
            os.path.join(prev, "preview-working.gif"),
            save_all=True,
            append_images=gif[1:],
            duration=1000 // 15,
            loop=0,
        )
        mid = frames[len(frames) // 4]
        row = [compose(idle), compose(frames[0], show_footprint=False), compose(mid, show_footprint=False)]
        contact = Image.new("RGBA", (sum(r.width for r in row), row[0].height))
        x = 0
        for r in row:
            contact.paste(r, (x, 0))
            x += r.width
        contact.save(os.path.join(prev, "contact.png"))

    return {
        "name": name,
        "frame": (W, H),
        "frames": len(frames),
        "line_length": line_length,
        "sheet": sheet_size,
        "shift": (0.0, shift_y),
        "glow": glow_img is not None,
        "glow_frames": glow_frames,
        "glow_always": glow_always,
        "glow_working_frames": glow_working_frames,
        "recipe_tint": tint_img is not None,
        "tint_frames": tint_frames,
        "info_lua": info_lua_path,
        "outputs": outputs,
    }


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog=prog, description="Pack 2x Blender renders into Factorio HR sprites and previews.")
    ap.add_argument("render_dir")
    ap.add_argument("mod_graphics_dir")
    ap.add_argument("preview_dir")
    ap.add_argument("--name", required=True, help="Entity file prefix, <slug>-<thing> in the sandbox")
    ap.add_argument("--footprint", default="3x3", help="Tile footprint WxH for preview outline (default: 3x3)")
    ap.add_argument("--line-length", type=int, default=8, help="Sprite sheet columns (default: 8)")
    ap.add_argument("--shadow-boost", type=float, default=1.0, help="Multiply shadow alpha (e.g. 2.0 for denser shadows)")
    ap.add_argument(
        "--sharpen",
        nargs="?",
        const=SHARPEN["amount"],
        default=0.0,
        type=float,
        help=f"Alpha-aware unsharp amount after downscale (pass without value for {SHARPEN['amount']})",
    )
    ap.add_argument("--no-info-lua", action="store_true", help="Do not write info.lua into the graphics directory")
    ap.add_argument("--validate", action="store_true", help="Validate packed sprites after writing")
    ap.add_argument("--gfx-path", default=None, help="Factorio path of the graphics dir for --emit-lua")
    ap.add_argument("--emit-lua", action="store_true", help="Print a Factorio 2.1 graphics_set Lua snippet")
    args = ap.parse_args(argv)

    try:
        info = pack(
            args.render_dir,
            args.mod_graphics_dir,
            args.preview_dir,
            name=args.name,
            footprint=parse_footprint(args.footprint),
            line_length=args.line_length,
            shadow_boost=args.shadow_boost,
            sharpen=args.sharpen,
            emit_info_lua=not args.no_info_lua,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.validate:
        try:
            from . import validate as art_validate
        except ImportError:
            import validate as art_validate
        errs = art_validate.validate_sprite_dir(args.mod_graphics_dir, args.name)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1

    print("sheet", info["sheet"], "frame", info["frame"], "frames", info["frames"])
    if args.emit_lua:
        print()
        print(lua_snippet(info["name"], info["frame"][0], info["frame"][1], info["frames"], info["line_length"], args.gfx_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
