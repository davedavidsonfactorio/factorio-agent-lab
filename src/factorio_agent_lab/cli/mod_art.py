"""Blender rendering, sprite packing, validation, and vanilla comparison CLI commands."""
from __future__ import annotations

import json
import math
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


def cmd_mod_art_diff(a) -> int:
    from ..art import compare as art_compare

    json_out = getattr(a, "json_out", False)
    before = a.before
    after = a.after
    if not os.path.exists(before):
        return _cli_err(f"art diff: path not found: {before}", json_out, code=2)
    if not os.path.exists(after):
        return _cli_err(f"art diff: path not found: {after}", json_out, code=2)
    if os.path.isdir(before) != os.path.isdir(after):
        return _cli_err("art diff: before and after must both be files or both be directories", json_out, code=2)
    if a.pixel_tolerance < 0 or a.pixel_tolerance > 255:
        return _cli_err("art diff: --pixel-tolerance must be in [0, 255]", json_out, code=2)
    if a.max_rmse is not None and (not math.isfinite(a.max_rmse) or a.max_rmse < 0.0):
        return _cli_err("art diff: --max-rmse must be a finite number >= 0", json_out, code=2)
    if a.max_changed_pct is not None and (not math.isfinite(a.max_changed_pct) or not (0.0 <= a.max_changed_pct <= 100.0)):
        return _cli_err("art diff: --max-changed-pct must be a finite number in [0, 100]", json_out, code=2)
    if a.min_alpha_iou is not None and (not math.isfinite(a.min_alpha_iou) or not (0.0 <= a.min_alpha_iou <= 1.0)):
        return _cli_err("art diff: --min-alpha-iou must be a finite number in [0, 1]", json_out, code=2)

    try:
        if os.path.isdir(before):
            results = art_compare.compare_dirs(
                before,
                after,
                out_dir=a.out,
                pixel_tolerance=a.pixel_tolerance,
                tile_grid=a.tile_grid,
            )
        else:
            diff_out = a.out
            if diff_out and os.path.isdir(diff_out):
                diff_out = os.path.join(diff_out, os.path.basename(after))
            results = [
                art_compare.compare_images(
                    before,
                    after,
                    diff_out=diff_out,
                    pixel_tolerance=a.pixel_tolerance,
                    tile_grid=a.tile_grid,
                )
            ]
    except (FileNotFoundError, OSError, ValueError) as exc:
        return _cli_err(f"art diff: {exc}", json_out, code=2)

    ok, failures = art_compare.evaluate_regression_gates(
        results,
        fail_on_diff=a.fail_on_diff,
        max_rmse=a.max_rmse,
        max_changed_pct=a.max_changed_pct,
        min_alpha_iou=a.min_alpha_iou,
    )
    if json_out:
        print(json.dumps({
            "ok": ok,
            "failures": failures,
            "results": [r.to_dict() for r in results],
        }, indent=2))
        return 0 if ok else 1

    for r in results:
        if r.status in ("identical", "changed"):
            shift = f" shift={r.bbox_shift}" if r.bbox_shift is not None else ""
            print(
                f"  {r.status:13s} {r.path}: max_diff={r.max_diff} rmse={r.rmse:.4f} "
                f"changed={r.changed_pixel_pct:.3f}% iou={r.alpha_iou:.4f}{shift}"
            )
        else:
            print(f"  {r.status:13s} {r.path}")
    for msg in failures:
        print(f"FAIL: {msg}")
    return 0 if ok else 1


def _add_diff_args(p) -> None:
    p.add_argument("before", help="baseline PNG file or sprite directory")
    p.add_argument("after", help="candidate PNG file or sprite directory")
    p.add_argument("--out", help="output PNG path (for files) or directory (for dirs) for 3-panel diff heatmaps")
    p.add_argument("--fail-on-diff", action="store_true", help="exit 1 on any pixel or structural difference")
    p.add_argument("--max-rmse", type=float, default=None, help="fail when RGBA RMSE exceeds this threshold")
    p.add_argument("--max-changed-pct", type=float, default=None, help="fail when changed pixel %% exceeds this threshold")
    p.add_argument("--min-alpha-iou", type=float, default=None, help="fail when silhouette alpha IoU drops below this")
    p.add_argument("--pixel-tolerance", type=int, default=2, help="per-channel tolerance for changed_pixel_pct (default: 2)")
    p.add_argument("--tile-grid", action="store_true", help="draw 64 px/tile grid on visual diff heatmaps")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")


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

    ap_diff = asub.add_parser("diff", help="pixel-level visual diff and regression gate for PNGs or sprite dirs")
    _add_diff_args(ap_diff)
    ap_diff.set_defaults(fn=cmd_mod_art_diff)

    ap_alias = msub.add_parser("art-compare", help="alias for `lab mod art diff`: compare two PNGs or sprite dirs")
    _add_diff_args(ap_alias)
    ap_alias.set_defaults(fn=cmd_mod_art_diff)
