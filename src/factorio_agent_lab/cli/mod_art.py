"""Blender rendering, sprite packing, validation, and vanilla comparison CLI commands."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile

from .. import common
from .. import validator

from .helpers import _cli_err, _render_args, _resolve_script


def _render(
    a,
    script: str,
    gfx_dir: str,
    preview_dir: str,
    name: str,
    asset_dir: str,
    *,
    emit_info_lua: bool = False,
    info_lua_name: str = "info.lua",
) -> int:
    """Run a Blender art script, then pack sheets into gfx_dir and previews into preview_dir."""
    import time
    from ..art import pack
    from .. import test_runner

    json_out = getattr(a, "json_out", False)
    try:
        footprint = pack.parse_footprint(a.footprint)
    except ValueError as exc:
        return _cli_err(f"render: {exc}", json_out, code=2)
    if getattr(a, "line_length", 8) < 1:
        return _cli_err("render: --line-length must be >= 1", json_out, code=2)

    blender_bin = common.find_blender(a.blender)
    out = tempfile.mkdtemp(prefix=f"lab-render-{name}-")
    art_dir = common.ART_DIR
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        p for p in (art_dir, os.environ.get("PYTHONPATH")) if p))
    # Blender ignores PYTHONPATH without --python-use-system-env; inject workbench/art explicitly before -P.
    cmd = [blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
           "--python-expr", f"import sys; sys.path.insert(0, {art_dir!r})",
           "-P", script, "--", out] + (["--quick"] if a.quick else [])
    if not json_out:
        print("render:", " ".join(cmd))
    t0 = time.monotonic()
    rc, output = test_runner.run_process(cmd, timeout=None, env=env)
    elapsed = time.monotonic() - t0
    device = re.findall(r"cycles device: (\S+)", output)
    if rc != 0 or not os.path.isfile(os.path.join(out, "idle.png")):
        if not a.keep:
            shutil.rmtree(out, ignore_errors=True)
        if json_out:
            return _cli_err(f"render failed (exit {rc}, {elapsed:.1f}s)", json_out, code=1)
        print(output[-4000:])
        print(f"render failed (exit {rc}, {elapsed:.1f}s)")
        return 1
    if not json_out:
        print(f"rendered with {device[0] if device else '?'} in {elapsed:.1f}s ({out})")
    try:
        info = pack.pack(
            out,
            gfx_dir,
            preview_dir,
            name=name,
            footprint=footprint,
            line_length=a.line_length,
            shadow_boost=a.shadow_boost,
            sharpen=getattr(a, "sharpen", 0.0),
            emit_info_lua=emit_info_lua,
            info_lua_name=info_lua_name,
            validate=getattr(a, "validate", False),
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        if not a.keep:
            shutil.rmtree(out, ignore_errors=True)
        if json_out:
            return _cli_err(f"pack failed: {exc}", json_out, code=1)
        print(f"pack failed: {exc}")
        return 1
    snippet = pack.lua_snippet_from_info(info, asset_dir) if a.emit_lua else None
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    if json_out:
        payload = {
            "ok": True,
            "name": info["name"],
            "device": device[0] if device else None,
            "elapsed_s": round(elapsed, 3),
            "gfx_dir": os.path.abspath(gfx_dir),
            "preview_dir": os.path.abspath(preview_dir),
            "frame": list(info["frame"]),
            "frames": info["frames"],
            "sheet": list(info["sheet"]),
            "info_lua": info["info_lua"],
            "outputs": info["outputs"],
        }
        if snippet is not None:
            payload["lua_snippet"] = snippet
        print(json.dumps(payload, indent=2))
        return 0
    print(f"packed {info['frames']} frames of {info['frame'][0]}x{info['frame'][1]} into {gfx_dir}; "
          f"previews in {preview_dir}")
    if snippet is not None:
        print(snippet)
    return 0


def cmd_mod_render(a) -> int:
    json_out = getattr(a, "json_out", False)
    try:
        info = validator.read_info(a.dir)
    except (FileNotFoundError, ValueError) as e:
        return _cli_err(f"mod: {e}", json_out, code=2)
    script = _resolve_script(a.dir, a.script)
    if not script:
        return _cli_err(f"no such Blender script: {a.script}", json_out, code=2)
    name = a.name or f"{info['name']}-{os.path.splitext(os.path.basename(script))[0]}"
    gfx_dir = a.gfx_dir or os.path.join(a.dir, "graphics")
    preview = a.preview_dir or os.path.join(a.dir, "lab-preview")
    try:
        rel_gfx = os.path.relpath(os.path.abspath(gfx_dir), os.path.abspath(a.dir)).replace(os.sep, "/")
    except ValueError:
        rel_gfx = ".."
    asset_dir = f"__{info['name']}__/{rel_gfx}" if not rel_gfx.startswith("..") else f"__{info['name']}__/graphics"
    # Shared <dir>/graphics holds multiple entities: scope metadata filename by entity prefix unless using a
    # dedicated per-entity --gfx-dir (whose basename matches the entity name).
    default_info_name = "info.lua" if (a.gfx_dir and os.path.basename(os.path.normpath(gfx_dir)) == name) else f"{name}-info.lua"
    return _render(
        a,
        script,
        gfx_dir,
        preview,
        name,
        asset_dir,
        emit_info_lua=not getattr(a, "no_info_lua", False),
        info_lua_name=default_info_name,
    )


def cmd_mod_art_pack(a) -> int:
    from ..art import pack

    json_out = getattr(a, "json_out", False)
    try:
        fp = pack.parse_footprint(a.footprint)
        info = pack.pack(
            a.render_dir,
            a.gfx_dir,
            a.preview_dir,
            name=a.name,
            footprint=fp,
            line_length=a.line_length,
            shadow_boost=a.shadow_boost,
            sharpen=a.sharpen,
            emit_info_lua=not a.no_info_lua,
            info_lua_name=a.info_lua_name,
            validate=a.validate,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        return _cli_err(f"mod art pack: {exc}", json_out, code=1)

    snippet = pack.lua_snippet_from_info(info, a.gfx_path) if a.emit_lua else None
    if json_out:
        payload = {
            "ok": True,
            "name": info["name"],
            "frame": list(info["frame"]),
            "frames": info["frames"],
            "line_length": info["line_length"],
            "sheet": list(info["sheet"]),
            "shift": list(info["shift"]),
            "glow": info["glow"],
            "glow_frames": info["glow_frames"],
            "glow_always": info["glow_always"],
            "glow_working_frames": info["glow_working_frames"],
            "recipe_tint": info["recipe_tint"],
            "tint_frames": info["tint_frames"],
            "info_lua": info["info_lua"],
            "outputs": info["outputs"],
            "errors": [],
        }
        if snippet is not None:
            payload["lua_snippet"] = snippet
        print(json.dumps(payload, indent=2))
        return 0

    print(f"packed {info['name']}: frame={info['frame']} frames={info['frames']} sheet={info['sheet']}")
    if snippet is not None:
        print()
        print(snippet)
    return 0


def cmd_mod_art_validate(a) -> int:
    from ..art import validate as art_validate

    json_out = getattr(a, "json_out", False)
    errs = art_validate.validate_sprite_dir(a.gfx_dir, a.name)
    ok = not errs
    if json_out:
        print(json.dumps({
            "ok": ok,
            "gfx_dir": os.path.abspath(a.gfx_dir),
            "name": a.name,
            "errors": errs,
        }, indent=2))
        return 0 if ok else 1
    if errs:
        for e in errs:
            print(f"ERROR: {e}")
        return 1
    print(f"OK: {a.name} sprites valid in {a.gfx_dir}")
    return 0


def cmd_mod_art_compare(a) -> int:
    from ..art import pack
    from ..art import validate as art_validate

    json_out = getattr(a, "json_out", False)
    try:
        fh = pack.parse_footprint(a.footprint)[1]
    except ValueError as exc:
        return _cli_err(f"mod art compare: {exc}", json_out, code=2)

    out_path = a.out or os.path.join(os.path.abspath(a.gfx_dir), f"{a.name}-compare.png")
    try:
        written = art_validate.compare_against_vanilla(
            a.gfx_dir,
            a.name,
            out_path,
            fh,
            vanilla_dir=a.vanilla_dir,
            include_half_scale=not a.no_half_scale,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        return _cli_err(f"mod art compare: {exc}", json_out, code=1)

    if json_out:
        print(json.dumps({
            "ok": True,
            "gfx_dir": os.path.abspath(a.gfx_dir),
            "name": a.name,
            "out": os.path.abspath(written),
            "half_scale": not a.no_half_scale,
        }, indent=2))
        return 0
    print(f"Wrote comparison sheet: {written}")
    return 0


def register_mod_art(msub, parser_class=None) -> None:
    p = msub.add_parser("render", help="run a Blender art script, pack sprites into <dir>/graphics")
    p.add_argument("dir")
    p.add_argument("script", help="Blender script, relative to the mod dir (e.g. art/machine.py)")
    p.add_argument("--gfx-dir", help="output graphics directory (default: <dir>/graphics)")
    p.add_argument("--preview-dir", help="where contact sheet and GIF go (default: <dir>/lab-preview)")
    p.add_argument("--no-info-lua", action="store_true", help="do not emit info.lua in the graphics directory")
    _render_args(p)
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_render)

    art_p = msub.add_parser("art", help="pack, validate, or compare rendered sprites against vanilla")
    sp_kw = {"parser_class": parser_class} if parser_class is not None else {}
    asub = art_p.add_subparsers(dest="art_cmd", required=True, **sp_kw)

    ap_pack = asub.add_parser("pack", help="pack 2x Blender renders into Factorio HR sprites, info.lua, and previews")
    ap_pack.add_argument("render_dir")
    ap_pack.add_argument("gfx_dir")
    ap_pack.add_argument("preview_dir")
    ap_pack.add_argument("--name", required=True, help="entity sprite filename prefix")
    ap_pack.add_argument("--footprint", default="3x3", help="tile footprint WxH (default: 3x3)")
    ap_pack.add_argument("--line-length", type=int, default=8, help="sprite sheet columns (default: 8)")
    ap_pack.add_argument("--shadow-boost", type=float, default=1.0, help="multiply shadow alpha (default: 1.0)")
    ap_pack.add_argument(
        "--sharpen",
        nargs="?",
        const=0.6,
        default=0.0,
        type=float,
        help="alpha-aware unsharp amount after downscale (pass without value for 0.6)",
    )
    ap_pack.add_argument("--no-info-lua", action="store_true", help="skip emitting info.lua")
    ap_pack.add_argument("--info-lua-name", default="info.lua", help="metadata Lua filename (default: info.lua)")
    ap_pack.add_argument("--validate", action="store_true", help="validate staged sprites before committing outputs")
    ap_pack.add_argument("--gfx-path", default=None, help="Factorio path for --emit-lua")
    ap_pack.add_argument("--emit-lua", action="store_true", help="emit a Factorio 2.1 graphics_set Lua snippet")
    ap_pack.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    ap_pack.set_defaults(fn=cmd_mod_art_pack)

    ap_val = asub.add_parser("validate", help="validate packed sprites in a graphics directory")
    ap_val.add_argument("gfx_dir")
    ap_val.add_argument("name")
    ap_val.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    ap_val.set_defaults(fn=cmd_mod_art_validate)

    ap_cmp = asub.add_parser("compare", help="composite a packed sprite next to vanilla entities at 64 + 32 px/tile")
    ap_cmp.add_argument("gfx_dir")
    ap_cmp.add_argument("name")
    ap_cmp.add_argument("--out", help="output PNG path (default: <gfx_dir>/<name>-compare.png)")
    ap_cmp.add_argument("--footprint", default="3x3", help="tile footprint WxH (default: 3x3)")
    ap_cmp.add_argument("--vanilla-dir", default=None, help="explicit vanilla entity graphics directory")
    ap_cmp.add_argument("--no-half-scale", action="store_true", help="omit the 32 px/tile row")
    ap_cmp.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    ap_cmp.set_defaults(fn=cmd_mod_art_compare)
