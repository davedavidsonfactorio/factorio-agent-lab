"""Shared CLI argument, formatting, and mod-loading helpers."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .. import common
from .. import validator


def prog_name() -> str:
    """Display name of the CLI executable (derived from sys.argv[0], defaulting to 'lab')."""
    base = os.path.basename(sys.argv[0]) if sys.argv else ""
    return base or "lab"


def make_factorio_parent() -> argparse.ArgumentParser:
    """Shared parent parser allowing `--factorio` on both root and Factorio-using subcommands."""
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument(
        "--factorio",
        default=argparse.SUPPRESS,
        help="Factorio binary (default: $FACTORIO_BIN, PATH, usual installs)",
    )
    return p


def lab_attr(name: str, default):
    """Resolve an attribute through the top-level lab facade so monkeypatches propagate."""
    for mod_name in ("factorio_agent_lab.lab", "lab"):
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, name):
            return getattr(mod, name)
    return default


def _print_issues(issues, strict: bool = False) -> int:
    errors = [i for i in issues if i.severity == "ERROR"]
    warns = [i for i in issues if i.severity != "ERROR"]
    for i in issues:
        print(i.format())
    print(f"lint: {len(errors)} error(s), {len(warns)} warning(s)")
    if errors or (strict and warns):
        return 1
    return 0


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _md_row(*cells) -> str:
    clean = [str(c).replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>") for c in cells]
    return "| " + " | ".join(clean) + " |"


def _resolve_script(base: str, script: str) -> str | None:
    for cand in (script if os.path.isabs(script) else os.path.join(base, script), os.path.abspath(script)):
        if os.path.isfile(cand):
            return cand
    return None


def _cli_err(msg: str, json_out: bool = False, code: int = 2) -> int:
    if json_out:
        print(json.dumps({"ok": False, "error": msg}, indent=2))
    else:
        print(msg)
    return code


def _mods_from(a, json_out: bool = False) -> dict[str, str] | None:
    """{name: path} for the mod under test (first), every --with mod, and optionally resolved deps."""
    if os.path.isfile(a.dir) and a.dir.lower().endswith(".zip"):
        _cli_err(
            f"mod: {a.dir}: primary target must be a mod folder, not a .zip archive "
            "(.zip archives are supported for --with and resolved dependencies)",
            json_out,
        )
        return None
    mods = {}
    for d in [a.dir, *(a.with_mods or [])]:
        try:
            info = validator.read_info(d)
        except (FileNotFoundError, ValueError) as e:
            _cli_err(f"mod: {e}", json_out)
            return None
        name, path = info["name"], os.path.abspath(d)
        if name in common.RESERVED_MOD_NAMES:
            _cli_err(f"mod: {d}: the name '{name}' is reserved (the game's or the engine's own mod); rename it in info.json", json_out)
            return None
        if name in mods:
            if os.path.realpath(mods[name]) == os.path.realpath(path):
                continue
            _cli_err(f"mod: {mods[name]} and {path} are both named '{name}'; Factorio can load only one", json_out)
            return None
        mods[name] = path

    mods_dirs = list(getattr(a, "mods_dirs", None) or [])
    resolve_deps = bool(getattr(a, "resolve_deps", False))
    if mods_dirs or resolve_deps:
        from .. import deps

        search_dirs = mods_dirs or [common.user_mods_dir()]
        for sdir in search_dirs:
            if not os.path.isdir(sdir):
                _cli_err(f"mod: --mods-dir not found: {sdir}", json_out, code=2)
                return None
        fv, builtins = deps.read_builtin_mod_versions(getattr(a, "factorio", None))
        main_name = next(iter(mods))
        explicit_with = {k: v for k, v in mods.items() if k != main_name}
        try:
            resolved = deps.resolve_mod_dependencies(
                mods[main_name],
                explicit_with,
                search_dirs,
                space_age=bool(getattr(a, "space_age", False)),
                factorio_version=fv,
                builtin_versions=builtins or None,
            )
        except deps.DependencyResolutionError as e:
            _cli_err(f"mod: {e}", json_out, code=2)
            return None
        if not json_out:
            for note in resolved.notes:
                print(f"deps: {note}")
        return resolved.mods
    return mods


def _disabled(a) -> list[str] | None:
    return [] if a.space_age else None


def _settings_from(a, json_out: bool = False) -> dict | None:
    from .. import own_mod

    try:
        return own_mod.parse_settings(getattr(a, "settings", None), getattr(a, "setting", None))
    except ValueError as e:
        _cli_err(f"mod: {e}", json_out)
        return None


def _apply_settings(mods: dict[str, str], overrides: dict, work_dir: str,
                    ignore_unknown: bool = False) -> dict[str, str]:
    from .. import own_mod

    if not overrides:
        return mods
    smod = own_mod.make_settings_mod(overrides, work_dir, list(mods), ignore_unknown=ignore_unknown)
    return {**mods, common.SETTINGS_MOD_NAME: smod}


def _issue_dict(i) -> dict:
    return {"severity": i.severity, "rule": i.rule, "path": i.path, "line": i.line, "message": i.message}


def _render_args(p) -> None:
    p.add_argument("--name", help="sprite prefix")
    p.add_argument("--footprint", default="3x3")
    p.add_argument("--line-length", type=int, default=8)
    p.add_argument("--shadow-boost", type=float, default=1.0)
    p.add_argument(
        "--sharpen",
        nargs="?",
        const=0.6,
        default=0.0,
        type=float,
        help="alpha-aware unsharp amount after downscale (pass without value for 0.6)",
    )
    p.add_argument("--validate", action="store_true", help="validate packed sprites after writing")
    p.add_argument("--quick", action="store_true", help="few samples and 4 frames, for drafts")
    p.add_argument("--emit-lua", action="store_true", help="print a graphics_set snippet")
    p.add_argument("--keep", action="store_true", help="keep the raw renders")
    p.add_argument("--blender")


def common_mod_args(p) -> None:
    p.add_argument("dir", help="mod folder (holds info.json)")
    p.add_argument("--with", dest="with_mods", action="append", metavar="PATH",
                   help="another mod folder or .zip to enable alongside (a dependency, a companion mod); repeatable")
    p.add_argument("--mods-dir", dest="mods_dirs", action="append", metavar="DIR",
                   help="local directory to search for mod folders and .zip dependencies declared in info.json; "
                   "repeatable (enables dependency auto-resolution)")
    p.add_argument("--resolve-deps", action="store_true",
                   help="auto-resolve info.json dependencies from --mods-dir (or your Factorio mods directory when omitted)")
    p.add_argument("--space-age", action="store_true", help="load the DLC mods too (local only: the free "
                   "headless server is base game only)")
    p.add_argument("--settings", metavar="FILE",
                   help="JSON file of mod setting overrides ({name: value}), applied via settings-final-fixes")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE",
                   help="override one mod setting (JSON value or string); repeatable")
