"""Sandbox anthology CLI commands (new-scenario, lint, build, test, bench, render, install, package)."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess

from .. import common
from .. import mod_builder
from .. import validator

from .helpers import (
    _md_row,
    _print_issues,
    _read,
    _render_args,
    _resolve_script,
    _write,
    lab_attr,
    make_factorio_parent,
)
from .mod_art import _render

CORE_TRIGGERS = (
    "src/",
    "workbench/",
    "pyproject.toml",
    "sandbox/mod/",
    ".github/workflows/",
    "tests/",
    "examples/",
    "bin/",
    "action.yml",
)


def _require_checkout(cmd: str) -> bool:
    """Print checkout-only guidance and return False when invoked from a wheel install."""
    if common.is_repo_checkout():
        return True
    print(
        f"lab {cmd} operates on the factorio-agent-lab sandbox anthology checkout "
        f"(not present in wheel installs). For your own mod, use 'lab mod {cmd} <dir>'."
    )
    return False


def changed_files(ref: str) -> list[str]:
    out = lab_attr("subprocess", subprocess).run(["git", "diff", "--name-only", f"{ref}...HEAD"], cwd=common.ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def scenarios_for_changes(files: list[str]) -> list[str]:
    """Changed scenario slugs; every scenario when shared code changed."""
    if any(f.startswith(CORE_TRIGGERS) for f in files):
        return common.list_scenarios(include_template=True)
    slugs = sorted({m.group(1) for f in files if (m := validator.SCENARIO_PATH.match(f))})
    return [s for s in slugs if os.path.isdir(common.scenario_dir(s))]


def cmd_new(a) -> int:
    if not _require_checkout("new-scenario"):
        return 2
    slug = a.slug
    if not common.SLUG_RE.match(slug):
        print(f"slug must match {common.SLUG_RE.pattern}")
        return 2
    if slug in common.RESERVED_SLUGS:
        print(f"'{slug}' is reserved for the host mod")
        return 2
    dst = common.scenario_dir(slug)
    if os.path.exists(dst):
        print(f"{dst} already exists")
        return 2
    shutil.copytree(common.scenario_dir(common.TEMPLATE), dst)
    meta_path = os.path.join(dst, "scenario.json")
    meta = json.loads(_read(meta_path))
    meta.update({"title": a.title or slug.replace("-", " ").capitalize(), "author": a.author or meta["author"],
                 "summary": "One or two sentences players see in Play > Scenarios."})
    _write(meta_path, json.dumps(meta, indent=2) + "\n")
    loc = os.path.join(dst, "locale", "en")
    os.rename(os.path.join(loc, "template.cfg"), os.path.join(loc, f"{slug}.cfg"))
    for fn in ("control.lua", "NOTES.md"):
        p = os.path.join(dst, fn)
        _write(p, _read(p).replace("<slug>", slug).replace('"template.welcome"', f'"{slug}.welcome"'))
    cfg = os.path.join(loc, f"{slug}.cfg")
    _write(cfg, _read(cfg).replace("[template]", f"[{slug}]"))
    print(f"created sandbox/scenarios/{slug}/ - edit control.lua and test.lua, then: lab test {slug}")
    print("before opening a PR, fill in scenario.json author, agent and summary (lint flags the template placeholders)")
    return 0


def cmd_lint(a) -> int:
    if not _require_checkout("lint"):
        return 2
    issues = []
    slugs = a.slugs or None
    if a.changed_since:
        files = changed_files(a.changed_since)
        scope, touched, _ = validator.check_scope(files)
        if not a.allow_mixed:
            issues += scope
        slugs = scenarios_for_changes(files) if slugs is None else slugs
    issues += validator.lint_all(slugs)
    return _print_issues(issues)


def cmd_build(a) -> int:
    if not _require_checkout("build"):
        return 2
    mod = lab_attr("mod_builder", mod_builder).build(slugs=a.slugs or None, include_test_assets=not a.release)
    print(mod)
    return 0


def _unknown_slugs(slugs) -> bool:
    """Print and return True when a requested scenario does not exist (before starting Factorio/Blender)."""
    known = set(common.list_scenarios(include_template=True))
    bad = [s for s in slugs if s not in known]
    if bad:
        print(f"unknown scenario(s): {', '.join(bad)}; have: {', '.join(sorted(known))}")
    return bool(bad)


def cmd_test(a) -> int:
    if not _require_checkout("test"):
        return 2
    from .. import test_runner

    if a.ticks < 1 or a.runs < 1:
        print("test: --ticks and --runs must be >= 1")
        return 2
    if a.slugs and _unknown_slugs(a.slugs):
        return 2
    if a.all or not (a.slugs or a.changed_since):
        slugs = common.list_scenarios(include_template=True)
    elif a.changed_since:
        slugs = scenarios_for_changes(changed_files(a.changed_since))
    else:
        slugs = a.slugs
    if not slugs:
        print("test: no scenarios to test")
        return 0
    # Stage the whole anthology, not just the selected scenarios: the isolation guard and the sprite checks
    # must see a PR's prototypes next to every merged scenario. Tests and benchmarks stay scoped to `slugs`.
    mod = lab_attr("mod_builder", mod_builder).build(slugs=None, include_test_assets=True)

    load = test_runner.load_data_stage({common.MOD_NAME: mod}, a.factorio)
    if not load.ok:
        print(f"FAIL data stage: the mod does not load: {load.reason}\n{load.tail(30)}")
        return 1
    sprite_issues = validator.check_sprite_specs(load.dump, mod)
    if sprite_issues:
        return _print_issues(sprite_issues)
    print("data stage: loads; sprite specs match their PNGs")

    bench = not a.no_bench
    baselines = []
    rows, failed = [], 0
    for slug in slugs:
        meta = lab_attr("mod_builder", mod_builder).load_meta(common.scenario_dir(slug))
        ticks = int(meta.get("test_ticks", 600))
        budget = float(meta.get("ups_budget_ms", 2.0))
        r = test_runner.test_scenario(mod, slug, ticks, a.factorio)
        status = "PASS" if r.ok else "FAIL"
        delta_s, bench_s = "-", "-"
        if r.ok and bench:
            br = test_runner.benchmark_paired(mod, slug, a.ticks, a.runs, a.factorio)
            if not br.ok:
                status, r.reason = "FAIL", br.reason
                print(br.tail())
            else:
                delta = br.delta_ms
                baselines.append(br.baseline_ms)
                bench_s, delta_s = f"{br.ms_per_tick:.3f}", f"{delta:+.3f}"
                if delta > budget:
                    status, r.reason = "FAIL", f"UPS cost {delta:+.3f} ms/tick over budget {budget}"
        if status == "FAIL":
            failed += 1
        print(f"{status} {slug}: {len(r.passes)} passed, {len(r.fails)} failed checks; "
              f"ms/tick {bench_s} (delta {delta_s}, budget {budget}) {r.reason}")
        for f in r.fails:
            print(f"    FAIL {f}")
        if status == "FAIL" and r.reason and not r.fails:
            print(r.tail(30))
        rows.append(_md_row(slug, status, len(r.passes), len(r.fails), bench_s, delta_s, budget, r.reason or ""))

    if a.summary:
        lo, hi = (f"{min(baselines):.3f}", f"{max(baselines):.3f}") if baselines else ("-", "-")
        sbase = lo if lo == hi else f"{lo} to {hi}"
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write(f"### Scenario tests (Factorio headless)\n\nEmpty-map baseline: {sbase} ms/tick, measured "
                    f"in alternating rounds with each scenario; delta is the median per-round difference\n\n")
            f.write(_md_row("scenario", "result", "checks passed", "checks failed", "ms/tick", "delta", "budget", "note") + "\n")
            f.write(_md_row(*["---"] * 8) + "\n" + "\n".join(rows) + "\n\n")
    print(f"test: {len(slugs) - failed}/{len(slugs)} scenario(s) passed")
    return 1 if failed else 0


def cmd_bench(a) -> int:
    if not _require_checkout("bench"):
        return 2
    from .. import test_runner

    if a.ticks < 1 or a.runs < 1:
        print("bench: --ticks and --runs must be >= 1")
        return 2
    if _unknown_slugs([a.slug]):
        return 2
    mod = lab_attr("mod_builder", mod_builder).build(slugs=[a.slug], include_test_assets=True)
    r = test_runner.benchmark_paired(mod, a.slug, a.ticks, a.runs, a.factorio)
    if not r.ok:
        print(f"bench failed: {r.reason}\n{r.tail()}")
        return 1
    print(f"{a.slug}: {r.ms_per_tick:.3f} ms/tick, baseline {r.baseline_ms:.3f}, delta {r.delta_ms:+.3f} "
          f"(median of {a.runs} alternating rounds)")
    return 0


def cmd_render(a) -> int:
    if not _require_checkout("render"):
        return 2
    if _unknown_slugs([a.slug]):
        return 2
    sdir = common.scenario_dir(a.slug)
    script = _resolve_script(sdir, a.script)
    if not script:
        print(f"no such Blender script: {a.script}")
        return 2
    name = a.name or f"{a.slug}-{os.path.splitext(os.path.basename(script))[0]}"
    return _render(a, script, os.path.join(sdir, "graphics"), os.path.join(sdir, "preview"), name,
                   f"__{common.MOD_NAME}__/scenarios/{a.slug}/graphics")


def user_mods_dir() -> str:
    system = platform.system()
    if system == "Darwin":
        return os.path.expanduser("~/Library/Application Support/factorio/mods")
    if system == "Windows":
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming")
        return os.path.join(appdata, "Factorio", "mods")
    candidates = [
        os.path.expanduser("~/.factorio/mods"),
        os.path.expanduser("~/snap/steam/common/.factorio/mods"),
        os.path.expanduser("~/.var/app/com.valvesoftware.Steam/.factorio/mods"),
    ]
    for path in candidates:
        if os.path.isfile(os.path.join(path, "mod-list.json")):
            return path
    for path in candidates:
        if os.path.isdir(path):
            return path
    return candidates[0]


def cmd_install(a) -> int:
    if not _require_checkout("install"):
        return 2
    mods = a.mods_dir or user_mods_dir()
    if not os.path.isdir(mods):
        print(f"mods dir not found: {mods} (start Factorio once, or pass --mods-dir)")
        return 2
    staged = lab_attr("mod_builder", mod_builder).build(out_root=os.path.join(common.BUILD, "release"), include_test_assets=False)
    for entry in os.listdir(mods):  # replace older copies of this mod only
        if entry == common.MOD_NAME or entry.startswith(common.MOD_NAME + "_"):
            path = os.path.join(mods, entry)
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
    zpath = lab_attr("mod_builder", mod_builder).package(staged, mods)
    print(f"installed {zpath}; enable 'Factorio Agent Lab' in Mods, then Play > Scenarios")
    return 0


def cmd_package(a) -> int:
    if not _require_checkout("package"):
        return 2
    staged = lab_attr("mod_builder", mod_builder).build(out_root=os.path.join(common.BUILD, "release"), include_test_assets=False)
    print(lab_attr("mod_builder", mod_builder).package(staged, a.out, a.version))
    return 0


def register_sandbox(sub) -> None:
    p = sub.add_parser("new-scenario", help="copy _template into sandbox/scenarios/<slug>")
    p.add_argument("slug")
    p.add_argument("--title")
    p.add_argument("--author")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("lint", help="static contract + Lua + sprite checks")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--changed-since", help="git ref: lint changed scenarios and check PR scope")
    p.add_argument("--allow-mixed", action="store_true", help="skip the one-scenario-folder PR scope rule")
    p.set_defaults(fn=cmd_lint)

    p = sub.add_parser("build", help="stage the mod into build/factorio-agent-lab")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--release", action="store_true", help="leave out _template and the UPS baseline")
    p.set_defaults(fn=cmd_build)

    factorio_parent = make_factorio_parent()
    p = sub.add_parser("test", parents=[factorio_parent], help="in-engine tests + UPS delta per scenario")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--changed-since", help="git ref: test changed scenarios (all when shared code changed)")
    p.add_argument("--no-bench", action="store_true")
    p.add_argument("--ticks", type=int, default=600, help="benchmark ticks per run")
    p.add_argument("--runs", type=int, default=3, help="alternating baseline/scenario rounds (median delta)")
    p.add_argument("--summary", help="append a markdown results table here (e.g. $GITHUB_STEP_SUMMARY)")
    p.set_defaults(fn=cmd_test)

    p = sub.add_parser("bench", parents=[factorio_parent], help="UPS benchmark of one scenario against the empty baseline")
    p.add_argument("slug")
    p.add_argument("--ticks", type=int, default=600)
    p.add_argument("--runs", type=int, default=3)
    p.set_defaults(fn=cmd_bench)

    p = sub.add_parser("render", help="run a Blender art script and pack sprites into the scenario")
    p.add_argument("slug")
    p.add_argument("script", help="Blender script, relative to the scenario dir (e.g. art/machine.py)")
    _render_args(p)
    p.set_defaults(fn=cmd_render)

    p = sub.add_parser("install", help="build and copy the mod into your Factorio mods dir")
    p.add_argument("--mods-dir")
    p.set_defaults(fn=cmd_install)

    p = sub.add_parser("package", help="build the release zip")
    p.add_argument("--version")
    p.add_argument("--out", "--out-dir", dest="out", default=os.path.join(common.ROOT, "dist"))
    p.set_defaults(fn=cmd_package)
