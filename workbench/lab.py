#!/usr/bin/env python3
"""Factorio Agent Lab workbench CLI.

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
import platform
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "art"))

import common  # noqa: E402
import mod_builder  # noqa: E402
import validator  # noqa: E402

CORE_TRIGGERS = ("workbench/", "sandbox/mod/", ".github/workflows/", "tests/")


def _print_issues(issues) -> int:
    errors = [i for i in issues if i.severity == "ERROR"]
    for i in issues:
        print(i.format())
    print(f"lint: {len(errors)} error(s), {len(issues) - len(errors)} warning(s)")
    return 1 if errors else 0


def changed_files(ref: str) -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{ref}...HEAD"], cwd=common.ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def scenarios_for_changes(files: list[str]) -> list[str]:
    """Changed scenario slugs; every scenario when shared code changed."""
    if any(f.startswith(CORE_TRIGGERS) for f in files):
        return common.list_scenarios(include_template=True)
    slugs = sorted({m.group(1) for f in files if (m := validator.SCENARIO_PATH.match(f))})
    return [s for s in slugs if os.path.isdir(common.scenario_dir(s))]


# ---------------------------------------------------------------- commands


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def cmd_new(a) -> int:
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
    print(f"created sandbox/scenarios/{slug}/ - edit control.lua and test.lua, then: python3 workbench/lab.py test {slug}")
    print("before opening a PR, fill in scenario.json author, agent and summary (lint flags the template placeholders)")
    return 0


def cmd_doctor(a) -> int:
    """Report each tool the workbench uses; exit 1 when a required one (Factorio, Pillow) is missing."""
    ok = True
    print(f"python   {platform.python_version()} ({sys.executable})")
    try:
        import PIL
        print(f"pillow   {PIL.__version__}")
    except ImportError:
        ok = False
        print("pillow   MISSING: python3 -m pip install -r requirements.txt")
    try:
        fbin = common.find_factorio(a.factorio)
        try:
            out = subprocess.run([fbin, "--version"], capture_output=True, text=True, timeout=60).stdout
            ver = (re.search(r"Version: (\S+)", out) or [None, "unknown"])[1]
        except (OSError, subprocess.SubprocessError):
            ver = "unknown (could not run --version)"
        docs = os.path.join(common.factorio_root(fbin), "doc-html")
        print(f"factorio {ver} ({fbin})")
        print(f"api docs {'found' if os.path.isdir(docs) else 'MISSING (lab.py api needs ' + docs + ')'}")
    except FileNotFoundError as e:
        ok = False
        print(f"factorio MISSING: {e}")
    luac, is_52, warn = validator._luac_info()
    print(f"luac     {luac or 'missing'}" + (f" ({warn})" if warn else " (Lua 5.2)" if is_52 else ""))
    try:
        print(f"blender  {common.find_blender(getattr(a, 'blender', None))} (only for lab.py render)")
    except FileNotFoundError:
        print("blender  not found (only needed for lab.py render; set BLENDER_BIN)")
    print("doctor: ready" if ok else "doctor: missing required tools (see above)")
    return 0 if ok else 1


def cmd_lint(a) -> int:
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
    mod = mod_builder.build(slugs=a.slugs or None, include_test_assets=not a.release)
    print(mod)
    return 0


def _md_row(*cells) -> str:
    clean = [str(c).replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>") for c in cells]
    return "| " + " | ".join(clean) + " |"


def _unknown_slugs(slugs) -> bool:
    """Print and return True when a requested scenario does not exist (before starting Factorio/Blender)."""
    known = set(common.list_scenarios(include_template=True))
    bad = [s for s in slugs if s not in known]
    if bad:
        print(f"unknown scenario(s): {', '.join(bad)}; have: {', '.join(sorted(known))}")
    return bool(bad)


def cmd_test(a) -> int:
    import test_runner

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
    mod = mod_builder.build(slugs=None, include_test_assets=True)

    load = test_runner.load_data_stage({common.MOD_NAME: mod}, a.factorio)
    if not load.ok:
        print(f"FAIL data stage: the mod does not load: {load.reason}\n{load.tail(30)}")
        return 1
    sprite_issues = validator.check_sprite_specs(load.dump, mod)
    if sprite_issues:
        return _print_issues(sprite_issues)
    print("data stage: loads; sprite specs match their PNGs")

    baseline = None
    if not a.no_bench:
        b = test_runner.benchmark_scenario(mod, common.BASELINE, a.ticks, a.runs, a.factorio)
        if not b.ok:
            print(f"baseline benchmark failed: {b.reason}\n{b.tail()}")
            return 1
        baseline = b.ms_per_tick
        print(f"baseline: {baseline:.3f} ms/tick (empty map, {a.ticks} ticks x {a.runs} runs)")

    rows, failed = [], 0
    for slug in slugs:
        meta = mod_builder.load_meta(common.scenario_dir(slug))
        ticks = int(meta.get("test_ticks", 600))
        budget = float(meta.get("ups_budget_ms", 2.0))
        r = test_runner.test_scenario(mod, slug, ticks, a.factorio)
        status = "PASS" if r.ok else "FAIL"
        delta_s, bench_s = "-", "-"
        if r.ok and baseline is not None:
            br = test_runner.benchmark_scenario(mod, slug, a.ticks, a.runs, a.factorio)
            if not br.ok:
                status, r.reason = "FAIL", br.reason
                print(br.tail())
            else:
                delta = br.ms_per_tick - baseline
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
        sbase = f"{baseline:.3f}" if baseline is not None else "-"
        with open(a.summary, "a") as f:
            f.write(f"### Scenario tests (Factorio headless)\n\nBaseline: {sbase} ms/tick\n\n")
            f.write(_md_row("scenario", "result", "checks passed", "checks failed", "ms/tick", "delta", "budget", "note") + "\n")
            f.write(_md_row(*["---"] * 8) + "\n" + "\n".join(rows) + "\n\n")
    print(f"test: {len(slugs) - failed}/{len(slugs)} scenario(s) passed")
    return 1 if failed else 0


def cmd_bench(a) -> int:
    import test_runner

    if _unknown_slugs([a.slug]):
        return 2
    mod = mod_builder.build(slugs=[a.slug], include_test_assets=True)
    r, base = test_runner.benchmark_delta(mod, a.slug, a.ticks, a.runs, a.factorio)
    if not r.ok or base is None:
        print(f"bench failed: {r.reason}\n{r.tail()}")
        return 1
    print(f"{a.slug}: {r.ms_per_tick:.3f} ms/tick, baseline {base:.3f}, delta {r.ms_per_tick - base:+.3f}")
    return 0


def cmd_render(a) -> int:
    import time
    import pack
    import test_runner

    if _unknown_slugs([a.slug]):
        return 2
    sdir = common.scenario_dir(a.slug)
    script = a.script if os.path.isabs(a.script) else os.path.join(sdir, a.script)
    if not os.path.isfile(script):
        script = os.path.abspath(a.script)
    if not os.path.isfile(script):
        print(f"no such Blender script: {a.script}")
        return 2
    name = a.name or f"{a.slug}-{os.path.splitext(os.path.basename(script))[0]}"
    out = tempfile.mkdtemp(prefix=f"lab-render-{name}-")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        p for p in (os.path.join(HERE, "art"), os.environ.get("PYTHONPATH")) if p))
    cmd = [common.find_blender(a.blender), "-b", "--factory-startup", "-P", script, "--", out] + (["--quick"] if a.quick else [])
    print("render:", " ".join(cmd))
    t0 = time.monotonic()
    rc, output = test_runner.run_process(cmd, timeout=None, env=env)
    elapsed = time.monotonic() - t0
    device = re.findall(r"cycles device: (\S+)", output)
    if rc != 0 or not os.path.isfile(os.path.join(out, "idle.png")):
        print(output[-4000:])
        print(f"render failed (exit {rc}, {elapsed:.1f}s)")
        return 1
    print(f"rendered with {device[0] if device else '?'} in {elapsed:.1f}s ({out})")
    info = pack.pack(out, os.path.join(sdir, "graphics"), os.path.join(sdir, "preview"), name=name,
                     footprint=pack.parse_footprint(a.footprint), line_length=a.line_length,
                     shadow_boost=a.shadow_boost)
    print(f"packed {info['frames']} frames of {info['frame'][0]}x{info['frame'][1]} into sandbox/scenarios/{a.slug}/graphics")
    if a.emit_lua:
        print(pack.lua_snippet(name, info["frame"][0], info["frame"][1], info["frames"], info["line_length"],
                               f"__{common.MOD_NAME}__/scenarios/{a.slug}/graphics"))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 0


def user_mods_dir() -> str:
    system = platform.system()
    if system == "Darwin":
        return os.path.expanduser("~/Library/Application Support/factorio/mods")
    if system == "Windows":
        return os.path.join(os.environ.get("APPDATA", ""), "Factorio", "mods")
    return os.path.expanduser("~/.factorio/mods")


def cmd_install(a) -> int:
    mods = a.mods_dir or user_mods_dir()
    if not os.path.isdir(mods):
        print(f"mods dir not found: {mods} (start Factorio once, or pass --mods-dir)")
        return 2
    staged = mod_builder.build(out_root=os.path.join(common.BUILD, "release"), include_test_assets=False)
    for entry in os.listdir(mods):  # replace older copies of this mod only
        if entry == common.MOD_NAME or entry.startswith(common.MOD_NAME + "_"):
            path = os.path.join(mods, entry)
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
    zpath = mod_builder.package(staged, mods)
    print(f"installed {zpath}; enable 'Factorio Agent Lab' in Mods, then Play > Scenarios")
    return 0


def cmd_package(a) -> int:
    staged = mod_builder.build(out_root=os.path.join(common.BUILD, "release"), include_test_assets=False)
    print(mod_builder.package(staged, a.out, a.version))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] and argv[0].startswith("--factorio="):
        argv = ["--factorio", argv[0].split("=", 1)[1]] + argv[1:]
    if argv[:1] == ["--factorio"] and len(argv) >= 3 and argv[2] in ("api", "pack"):
        os.environ["FACTORIO_BIN"] = argv[1]
        os.environ.pop("FACTORIO_ROOT", None)  # an explicit binary wins over an inherited root
        argv = argv[2:]
    if argv[:1] == ["api"]:
        import api
        return api.main(argv[1:], prog="lab.py api") or 0
    if argv[:1] == ["pack"]:
        import pack
        return pack.main(argv[1:], prog="lab.py pack")

    ap = argparse.ArgumentParser(prog="lab.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--factorio", help="Factorio binary (default: $FACTORIO_BIN, PATH, usual installs)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new-scenario", help="copy _template into sandbox/scenarios/<slug>")
    p.add_argument("slug")
    p.add_argument("--title")
    p.add_argument("--author")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("doctor", help="show which Factorio, Python, Pillow, luac and Blender the workbench uses")
    p.add_argument("--blender", help="Blender binary (default: $BLENDER_BIN, PATH, usual installs)")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("lint", help="static contract + Lua + sprite checks")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--changed-since", help="git ref: lint changed scenarios and check PR scope")
    p.add_argument("--allow-mixed", action="store_true", help="skip the one-scenario-folder PR scope rule")
    p.set_defaults(fn=cmd_lint)

    p = sub.add_parser("build", help="stage the mod into build/factorio-agent-lab")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--release", action="store_true", help="leave out _template and the UPS baseline")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("test", help="in-engine tests + UPS delta per scenario")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--changed-since", help="git ref: test changed scenarios (all when shared code changed)")
    p.add_argument("--no-bench", action="store_true")
    p.add_argument("--ticks", type=int, default=600, help="benchmark ticks per run")
    p.add_argument("--runs", type=int, default=3, help="benchmark runs (median)")
    p.add_argument("--summary", help="append a markdown results table here (e.g. $GITHUB_STEP_SUMMARY)")
    p.set_defaults(fn=cmd_test)

    p = sub.add_parser("bench", help="UPS benchmark of one scenario against the empty baseline")
    p.add_argument("slug")
    p.add_argument("--ticks", type=int, default=600)
    p.add_argument("--runs", type=int, default=3)
    p.set_defaults(fn=cmd_bench)

    p = sub.add_parser("render", help="run a Blender art script and pack sprites into the scenario")
    p.add_argument("slug")
    p.add_argument("script", help="Blender script, relative to the scenario dir (e.g. art/machine.py)")
    p.add_argument("--name", help="sprite prefix (default <slug>-<script name>)")
    p.add_argument("--footprint", default="3x3")
    p.add_argument("--line-length", type=int, default=8)
    p.add_argument("--shadow-boost", type=float, default=1.0)
    p.add_argument("--quick", action="store_true", help="few samples and 4 frames, for drafts")
    p.add_argument("--emit-lua", action="store_true", help="print a graphics_set snippet")
    p.add_argument("--keep", action="store_true", help="keep the raw renders")
    p.add_argument("--blender")
    p.set_defaults(fn=cmd_render)

    p = sub.add_parser("install", help="build and copy the mod into your Factorio mods dir")
    p.add_argument("--mods-dir")
    p.set_defaults(fn=cmd_install)

    p = sub.add_parser("package", help="build the release zip")
    p.add_argument("--version")
    p.add_argument("--out", default=os.path.join(common.ROOT, "dist"))
    p.set_defaults(fn=cmd_package)

    sub.add_parser("api", help="query the shipped Factorio API reference (see api.py --help)")
    sub.add_parser("pack", help="pack renders into sprites (see art/pack.py --help)")

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
