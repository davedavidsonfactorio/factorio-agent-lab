"""Stage the runnable anthology mod from sandbox/mod + sandbox/scenarios/<slug>/.

Factorio's Lua cannot list directories, and prototype locale must live in the mod's top-level locale/,
so scenario folders are assembled here instead of being registered by hand. That keeps every scenario PR
inside its own folder. The staged layout:

  build/factorio-agent-lab/
    info.json data.lua lib/ locale/<lang>/host.cfg      <- sandbox/mod
    scenarios_manifest.lua                               <- generated
    locale/<lang>/<slug>.cfg                             <- scenarios/<slug>/locale/<lang>/prototypes.cfg
    scenarios/<slug>/                                    <- scenario files minus art/, preview/, NOTES.md
      description.json, locale/<lang>/zz-lab.cfg         <- generated from scenario.json
"""
from __future__ import annotations

import json
import re
import os
import shutil
import zipfile

from .common import BASELINE, BUILD, HOST_MOD, MOD_NAME, SCENARIOS, TEMPLATE, WORKBENCH, list_scenarios

SKIP_DIRS = {"art", "preview", "__pycache__"}
SKIP_FILES = {"NOTES.md", ".DS_Store"}
BASELINE_SRC = os.path.join(WORKBENCH, "baseline")


def _lua_str(s: str) -> str:
    return json.dumps(s)  # JSON string escapes are valid Lua string escapes for our ASCII-safe use


def load_meta(src: str) -> dict:
    with open(os.path.join(src, "scenario.json"), encoding="utf-8") as f:
        return json.load(f)


def _generate_scenario_image(src: str, dst: str) -> None:
    """Create scenarios/<slug>/image.png for Factorio's Start New Game screen if not provided."""
    out = os.path.join(dst, "image.png")
    if os.path.isfile(out):
        return

    gfx_dir = os.path.join(src, "graphics")
    idle_path = None
    if os.path.isdir(gfx_dir):
        idles = sorted(f for f in os.listdir(gfx_dir) if f.endswith("-idle.png"))
        if idles:
            idle_path = os.path.join(gfx_dir, idles[0])
    prev_idle = os.path.join(src, "preview", "preview-idle.png")
    if not idle_path and not os.path.isfile(prev_idle):
        return

    try:
        from PIL import Image, ImageDraw, PngImagePlugin
    except ImportError as e:
        raise RuntimeError(f"Pillow is required to generate scenario preview image.png: {e}") from e

    w, h = 960, 540
    bg = (58, 66, 40)
    grid = (46, 54, 32)

    def _canvas():
        im = Image.new("RGBA", (w, h), bg + (255,))
        draw = ImageDraw.Draw(im)
        step = 64
        ox = (w // 2) % step
        oy = (h // 2) % step
        for x in range(ox, w, step):
            draw.line([(x, 0), (x, h)], fill=grid + (255,), width=1)
        for y in range(oy, h, step):
            draw.line([(0, y), (w, y)], fill=grid + (255,), width=1)
        return im

    if idle_path:
        shadow_path = idle_path[: -len("-idle.png")] + "-shadow.png"
        canvas = _canvas()
        with Image.open(idle_path) as raw_idle:
            idle = raw_idle.convert("RGBA")
        # Fit oversized sprites inside the frame and gently scale up small ones.
        scale = min(1.5, (h * 0.78) / max(1, idle.height), (w * 0.78) / max(1, idle.width))
        if scale < 1.0 or scale > 1.05:
            nw = max(1, int(round(idle.width * scale)))
            nh = max(1, int(round(idle.height * scale)))
            idle = idle.resize((nw, nh), Image.LANCZOS)
        else:
            nw, nh = idle.size
        px = (w - nw) // 2
        py = (h - nh) // 2
        if os.path.isfile(shadow_path):
            with Image.open(shadow_path) as raw_sh:
                sh = raw_sh.convert("RGBA")
            if sh.size != (nw, nh):
                sh = sh.resize((nw, nh), Image.LANCZOS)
            # Suppress faint 1-4/255 Cycles shadow-catcher sky halo on the dark terrain backdrop.
            r, g, b, a = sh.split()
            a = a.point(lambda v: 0 if v <= 4 else v)
            sh = Image.merge("RGBA", (r, g, b, a))
            canvas.alpha_composite(sh, (px, py))
        canvas.alpha_composite(idle, (px, py))
        canvas.convert("RGB").save(out, pnginfo=PngImagePlugin.PngInfo(), optimize=True)
        return

    canvas = _canvas()
    with Image.open(prev_idle) as raw_prev:
        prev = raw_prev.convert("RGBA")
    scale = min((w * 0.85) / max(1, prev.width), (h * 0.85) / max(1, prev.height), 1.0)
    nw, nh = max(1, int(round(prev.width * scale))), max(1, int(round(prev.height * scale)))
    if (nw, nh) != prev.size:
        prev = prev.resize((nw, nh), Image.LANCZOS)
    canvas.alpha_composite(prev, ((w - nw) // 2, (h - nh) // 2))
    canvas.convert("RGB").save(out, pnginfo=PngImagePlugin.PngInfo(), optimize=True)


def _copy_scenario(src: str, dst: str, slug: str, mod_dir: str, order: str) -> dict:
    meta = load_meta(src)
    for dirpath, dirnames, filenames in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        top = rel.split(os.sep)[0]
        if top in SKIP_DIRS:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn in SKIP_FILES or fn.startswith("."):
                continue
            s = os.path.join(dirpath, fn)
            parts = os.path.normpath(os.path.join(rel, fn)).split(os.sep)
            if len(parts) == 3 and parts[0] == "locale" and parts[2] == "prototypes.cfg":
                out = os.path.join(mod_dir, "locale", parts[1], f"{slug}.cfg")
            else:
                out = os.path.join(dst, *parts)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copy2(s, out)

    _generate_scenario_image(src, dst)
    with open(os.path.join(dst, "description.json"), "w", encoding="utf-8") as f:
        json.dump({"order": order, "multiplayer-compatible": bool(meta.get("multiplayer", False))}, f, indent=2)
    gen = os.path.join(dst, "locale", "en", "zz-lab.cfg")
    os.makedirs(os.path.dirname(gen), exist_ok=True)
    summary = meta.get("summary", "").replace("\n", "\\n")
    with open(gen, "w", encoding="utf-8") as f:
        f.write(f"scenario-name={meta['title']}\n")
        f.write(f"description={summary}\\n\\nBy {meta.get('author', 'unknown')}. "
                f"Built with a coding agent in Factorio Agent Lab.\n")
    return {"slug": slug, "has_prototypes": os.path.isfile(os.path.join(src, "prototypes.lua")), "meta": meta}


def build(
    out_root: str = BUILD,
    slugs: list[str] | None = None,
    include_test_assets: bool = True,
    scenarios_root: str = SCENARIOS,
) -> str:
    """Stage the mod into <out_root>/factorio-agent-lab and return that path.

    include_test_assets adds the _template scenario and the empty lab-baseline scenario used as the
    UPS reference; release builds leave them out so players only see real scenarios.
    """
    mod_dir = os.path.join(out_root, MOD_NAME)
    if os.path.exists(mod_dir):
        shutil.rmtree(mod_dir)
    shutil.copytree(HOST_MOD, mod_dir, ignore=shutil.ignore_patterns(".DS_Store", "scenarios_manifest.lua"))

    if scenarios_root == SCENARIOS:
        available = list_scenarios(include_template=include_test_assets)
    else:
        available = sorted(d for d in os.listdir(scenarios_root) if os.path.isdir(os.path.join(scenarios_root, d)))
    chosen = available if slugs is None else list(slugs)
    if include_test_assets and slugs is not None and os.path.isdir(os.path.join(scenarios_root, TEMPLATE)):
        chosen = sorted(set(chosen) | {TEMPLATE})
    missing = [s for s in chosen if not os.path.isdir(os.path.join(scenarios_root, s))]
    if missing:
        raise FileNotFoundError(f"unknown scenario(s): {', '.join(missing)}")

    entries = []
    for i, slug in enumerate(sorted(chosen)):
        src = os.path.join(scenarios_root, slug)
        entries.append(_copy_scenario(src, os.path.join(mod_dir, "scenarios", slug), slug, mod_dir, f"m-{i:03d}"))
    if include_test_assets:
        shutil.copytree(BASELINE_SRC, os.path.join(mod_dir, "scenarios", BASELINE))

    lines = ["-- Generated by workbench/mod_builder.py. Do not edit.", "return {"]
    for e in entries:
        lines.append(f"  {{ slug = {_lua_str(e['slug'])}, has_prototypes = {'true' if e['has_prototypes'] else 'false'} }},")
    lines.append("}")
    with open(os.path.join(mod_dir, "scenarios_manifest.lua"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return mod_dir


def mod_version(mod_dir: str) -> str:
    with open(os.path.join(mod_dir, "info.json"), encoding="utf-8") as f:
        return json.load(f)["version"]


def package(mod_dir: str, out_dir: str, version: str | None = None) -> str:
    """Zip a staged mod the way Factorio expects: <name>_<version>.zip holding <name>_<version>/."""
    version = version or mod_version(mod_dir)
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"mod version must be X.Y.Z (Factorio's format), got {version!r}")
    if version != mod_version(mod_dir):
        info_path = os.path.join(mod_dir, "info.json")
        with open(info_path, encoding="utf-8") as f:
            info = json.load(f)
        info["version"] = version
        with open(info_path, "w", encoding="utf-8") as f:
            json.dump(info, f, indent=2)
    folder = f"{MOD_NAME}_{version}"
    os.makedirs(out_dir, exist_ok=True)
    zpath = os.path.join(out_dir, f"{folder}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, _, filenames in os.walk(mod_dir):
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                z.write(full, os.path.join(folder, os.path.relpath(full, mod_dir)))
    return zpath
