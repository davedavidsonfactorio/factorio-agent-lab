#!/usr/bin/env python3
"""Factorio Agent Lab engine CLI.

Your own mod (any folder with an info.json):
  python3 workbench/lab.py mod new <dir> [--name N] [--title T]
  python3 workbench/lab.py mod audit <dir> [all|static|proto|engine|live|package] [--strict] [--json]
  python3 workbench/lab.py mod check <dir> [--strict] [--locale] [--prefix P] [--with DIR ...] [--space-age] [--json]
  python3 workbench/lab.py mod inspect <dir> [type/name] [--diff vanilla|BASE] [--filter PAT] [--json]
  python3 workbench/lab.py mod test <dir> [--tests DIR] [--added-later] [--upgrade-from DIR] [--save FILE] [--json]
  python3 workbench/lab.py mod bench <dir> [--save FILE] [--no-baseline] [--budget-ms X] [--verbose] [--json]
  python3 workbench/lab.py mod preview <dir> [--out PATH] [--size N] [--planet P] [--seed S] [--quantities A,B] [--json]
  python3 workbench/lab.py mod render <dir> <art/script.py> [--name N] [--footprint 2x2] [--sharpen [AMT]] [--validate] [--quick]
  python3 workbench/lab.py mod art pack <render_dir> <gfx_dir> <preview_dir> --name N [--footprint 3x3] [--sharpen [AMT]] [--validate] [--json]
  python3 workbench/lab.py mod art validate <gfx_dir> <name> [--json]
  python3 workbench/lab.py mod art compare <gfx_dir> <name> [--out PATH] [--footprint 3x3] [--json]
  python3 workbench/lab.py mod agents          (the AGENTS.md block for your mod: lab mod agents >> AGENTS.md)

Sandbox scenarios (the showcase anthology in sandbox/):
  python3 workbench/lab.py new-scenario <slug> [--title T] [--author A]
  python3 workbench/lab.py lint [slug ...] [--changed-since REF]
  python3 workbench/lab.py build [slug ...] [--release]
  python3 workbench/lab.py test [slug ...] [--all] [--changed-since REF] [--no-bench] [--summary FILE]
  python3 workbench/lab.py bench <slug> [--ticks N] [--runs R]
  python3 workbench/lab.py render <slug> <art/script.py> [--name N] [--footprint 2x2] [--quick]
  python3 workbench/lab.py pack <render_dir> <graphics_dir> <preview_dir> --name N ...
  python3 workbench/lab.py install [--mods-dir DIR]
  python3 workbench/lab.py package [--version X.Y.Z] [--out dist]
  python3 workbench/lab.py api <args>          (query the shipped 2.1 API reference, see api.py)
  python3 workbench/lab.py doctor              (what the workbench found: Factorio, Python, Pillow, luac, Blender)

Exit code 0 means everything passed. Factorio is found via --factorio, $FACTORIO_BIN, PATH or the usual
install locations; Blender via --blender, $BLENDER_BIN or PATH.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

from . import common
from . import mod_builder
from .cli.doctor import cmd_doctor, register_doctor
from .cli.helpers import _cli_err, _md_row, prog_name
from .cli.mod_art import (
    cmd_mod_art_compare,
    cmd_mod_art_pack,
    cmd_mod_art_validate,
    cmd_mod_render,
    register_mod_art,
)
from .cli.mod_audit import cmd_mod_audit, register_mod_audit
from .cli.mod_core import (
    cmd_mod_agents,
    cmd_mod_check,
    cmd_mod_inspect,
    cmd_mod_new,
    cmd_mod_preview,
    register_mod_core,
)
from .cli.mod_test import (
    BENCH_NOISY_IQR_BUDGET_RATIO,
    BENCH_NOISY_IQR_DEFAULT_MS,
    _bench_noise_warning,
    cmd_mod_bench,
    cmd_mod_test,
    register_mod_test,
)
from .cli.sandbox import (
    CORE_TRIGGERS,
    changed_files,
    cmd_bench,
    cmd_build,
    cmd_install,
    cmd_lint,
    cmd_new,
    cmd_package,
    cmd_render,
    cmd_test,
    register_sandbox,
    scenarios_for_changes,
    user_mods_dir,
)
from .cli.skills import (
    cmd_skills_install,
    cmd_skills_list,
    cmd_skills_path,
    register_skills,
)


def _add_mod_parsers(sub, parser_class=None) -> None:
    mod = sub.add_parser(
        "mod",
        help="your own mod: new, check, audit, inspect, test, bench, preview, render, art, agents (see lab mod -h)",
    )
    sp_kw = {"parser_class": parser_class} if parser_class is not None else {}
    msub = mod.add_subparsers(dest="mod_cmd", required=True, **sp_kw)
    register_mod_core(msub)
    register_mod_audit(msub)
    register_mod_test(msub)
    register_mod_art(msub, parser_class=parser_class)


class _JsonArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass with per-instance JSON error emission (no mutable class globals)."""

    def __init__(self, *args, json_mode: bool = False, **kwargs):
        self._json_mode = json_mode
        super().__init__(*args, **kwargs)

    def _has_json_option(self) -> bool:
        return any("--json" in act.option_strings for act in self._actions)

    def error(self, message: str):
        if self._json_mode and (self._has_json_option() or self._subparsers is not None):
            print(json.dumps({"ok": False, "error": message}, indent=2))
            raise SystemExit(2)
        super().error(message)


def _has_json_flag_before_separator(argv: list[str]) -> bool:
    for tok in argv:
        if tok == "--":
            return False
        if tok == "--json":
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    prog = prog_name()
    if argv[:1] and argv[0].startswith("--factorio="):
        argv = ["--factorio", argv[0].split("=", 1)[1]] + argv[1:]
    delegated_factorio: str | None = None
    if argv[:1] == ["--factorio"] and len(argv) >= 3 and argv[2] in ("api", "pack"):
        delegated_factorio = argv[1]
        argv = argv[2:]
    if argv[:1] in (["api"], ["pack"]):
        saved_bin = os.environ.get("FACTORIO_BIN")
        saved_root = os.environ.get("FACTORIO_ROOT")
        if delegated_factorio is not None:
            os.environ["FACTORIO_BIN"] = delegated_factorio
            os.environ.pop("FACTORIO_ROOT", None)  # an explicit binary wins over an inherited root
        try:
            if argv[:1] == ["api"]:
                from . import api
                api.load_api.cache_clear()
                return api.main(argv[1:], prog=f"{prog} api") or 0
            from .art import pack
            try:
                return pack.main(argv[1:], prog=f"{prog} pack")
            except (FileNotFoundError, ValueError, OSError) as exc:
                print(f"pack: {exc}")
                return 2
        finally:
            if delegated_factorio is not None:
                if saved_bin is None:
                    os.environ.pop("FACTORIO_BIN", None)
                else:
                    os.environ["FACTORIO_BIN"] = saved_bin
                if saved_root is None:
                    os.environ.pop("FACTORIO_ROOT", None)
                else:
                    os.environ["FACTORIO_ROOT"] = saved_root

    json_requested = _has_json_flag_before_separator(argv)

    def _parser_factory(*args, **kwargs):
        return _JsonArgumentParser(*args, json_mode=json_requested, **kwargs)

    ap = _JsonArgumentParser(
        prog=prog,
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        json_mode=json_requested,
    )
    ap.add_argument("--factorio", default=None, help="Factorio binary (default: $FACTORIO_BIN, PATH, usual installs)")
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_parser_factory)
    _add_mod_parsers(sub, parser_class=_parser_factory)
    register_sandbox(sub)
    register_doctor(sub)
    register_skills(sub, parser_class=_parser_factory)
    sub.add_parser("api", help="query the shipped Factorio API reference (see api.py --help)")
    sub.add_parser("pack", help="pack renders into sprites (see art/pack.py --help)")

    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        if json_requested and isinstance(e.code, int) and e.code != 0:
            return e.code
        raise

    json_out = bool(getattr(a, "json_out", False))
    try:
        return a.fn(a)
    except (OSError, ValueError, re.error) as exc:
        return _cli_err(str(exc), json_out, code=2)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        return _cli_err(detail or str(exc), json_out, code=2)


if __name__ == "__main__":
    raise SystemExit(main())
