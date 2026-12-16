#!/usr/bin/env python3
"""Downscale 2x Blender renders into Factorio HR sprite sheets, icons, and preview images.

Usually called through `python3 workbench/lab.py render <slug> <script>`. Direct use:
  python3 workbench/art/pack.py <render_dir> <graphics_dir> <preview_dir> \
      --name my-scenario-machine --footprint 3x3 --line-length 8 --shadow-boost 1.0 \
      --gfx-path __factorio-agent-lab__/scenarios/my-scenario/graphics --emit-lua

Input (from render.render_machine): idle.png, working_NN.png, shadow.png at 2x HR (128 px/tile).
Output: <name>-idle.png, <name>-working.png (sheet), <name>-shadow.png, <name>-icon.png (64x64),
plus preview-idle.png, preview-working.gif, contact.png on a 64 px/tile grid.
"""
from __future__ import annotations

import argparse
import glob
import os
from PIL import Image, ImageDraw

TILE = 64  # HR pixels per tile (drawn at scale = 0.5 in Factorio)


def parse_footprint(spec: str) -> tuple[float, float]:
    parts = spec.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"footprint must be WxH (e.g. 3x3), got {spec!r}")
    return float(parts[0]), float(parts[1])


def lua_snippet(name: str, width: int, height: int, frame_count: int, line_length: int, gfx_rel: str | None = None) -> str:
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


def pack(
    src: str,
    gfx: str,
    prev: str,
    name: str = "machine",
    footprint: tuple[float, float] = (3.0, 3.0),
    line_length: int = 8,
    shadow_boost: float = 1.0,
) -> dict:
    src, gfx, prev = (os.path.abspath(p) for p in (src, gfx, prev))
    os.makedirs(gfx, exist_ok=True)
    os.makedirs(prev, exist_ok=True)

    def load(filename: str) -> Image.Image:
        im = Image.open(os.path.join(src, filename)).convert("RGBA")
        return im.resize((im.width // 2, im.height // 2), Image.LANCZOS)  # 2x render -> HR

    # Load all inputs BEFORE removing any existing outputs so a failed/empty render never wipes good art.
    idle = load("idle.png")
    frames = [load(os.path.basename(p)) for p in sorted(glob.glob(os.path.join(src, "working_*.png")))]
    shadow = load("shadow.png")
    W, H = idle.size

    # Clear stale outputs for this entity (including animated previews when switching to static).
    for suffix in ("idle", "working", "shadow", "icon"):
        stale = os.path.join(gfx, f"{name}-{suffix}.png")
        if os.path.exists(stale):
            os.remove(stale)
    for stale_prev in ("preview-idle.png", "preview-working.gif", "contact.png"):
        sp = os.path.join(prev, stale_prev)
        if os.path.exists(sp):
            os.remove(sp)

    a = shadow.getchannel("A")
    if shadow_boost != 1.0:
        a = a.point(lambda v: min(255, round(v * shadow_boost)))
    shadow_img = Image.new("RGBA", shadow.size, (0, 0, 0, 0))
    shadow_img.putalpha(a)

    idle.save(os.path.join(gfx, f"{name}-idle.png"))
    shadow_img.save(os.path.join(gfx, f"{name}-shadow.png"))

    sheet_size = (0, 0)
    if frames:
        cols = min(line_length, len(frames))
        rows = (len(frames) + line_length - 1) // line_length
        sheet = Image.new("RGBA", (W * cols, H * rows))
        for i, f in enumerate(frames):
            sheet.paste(f, ((i % line_length) * W, (i // line_length) * H))
        sheet.save(os.path.join(gfx, f"{name}-working.png"))
        sheet_size = sheet.size

    bbox = idle.getbbox()
    if bbox:
        icon = idle.crop(bbox)
        side = max(icon.size)
        sq = Image.new("RGBA", (side, side))
        sq.paste(icon, ((side - icon.width) // 2, (side - icon.height) // 2))
        sq.resize((64, 64), Image.LANCZOS).save(os.path.join(gfx, f"{name}-icon.png"))
    else:
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(os.path.join(gfx, f"{name}-icon.png"))

    fw, fh = footprint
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
        off = (c - W // 2, c - H // 2)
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
    ap.add_argument("--gfx-path", default=None, help="Factorio path of the graphics dir for --emit-lua")
    ap.add_argument("--emit-lua", action="store_true", help="Print a Factorio 2.1 graphics_set Lua snippet")
    args = ap.parse_args(argv)

    info = pack(
        args.render_dir,
        args.mod_graphics_dir,
        args.preview_dir,
        name=args.name,
        footprint=parse_footprint(args.footprint),
        line_length=args.line_length,
        shadow_boost=args.shadow_boost,
    )
    print("sheet", info["sheet"], "frame", info["frame"], "frames", info["frames"])
    if args.emit_lua:
        print()
        print(lua_snippet(info["name"], info["frame"][0], info["frame"][1], info["frames"], info["line_length"], args.gfx_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
