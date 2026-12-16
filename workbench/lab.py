#!/usr/bin/env python3
"""Factorio Agent Lab engine CLI.

Your own mod (any folder with an info.json):
  python3 workbench/lab.py mod new <dir> [--name N] [--title T]
  python3 workbench/lab.py mod check <dir> [--with DIR ...] [--space-age] [--settings FILE] [--setting K=V]
  python3 workbench/lab.py mod inspect <dir> [type/name] [--diff vanilla|BASE] [--filter PAT] [--json]
  python3 workbench/lab.py mod test <dir> [--tests DIR] [--with DIR ...] [--added-later] [--save FILE] [--settings FILE]
  python3 workbench/lab.py mod bench <dir> [--save FILE] [--no-baseline] [--budget-ms X] [--ticks N] [--runs R]
  python3 workbench/lab.py mod render <dir> <art/script.py> [--name N] [--footprint 2x2] [--quick]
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

CORE_TRIGGERS = ("workbench/", "sandbox/mod/", ".github/workflows/", "tests/", "examples/", "bin/", "action.yml")


def _print_issues(issues, strict: bool = False) -> int:
    errors = [i for i in issues if i.severity == "ERROR"]
    warns = [i for i in issues if i.severity != "ERROR"]
    for i in issues:
        print(i.format())
    print(f"lint: {len(errors)} error(s), {len(warns)} warning(s)")
    if errors or (strict and warns):
        return 1
    return 0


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

    bench = not a.no_bench
    baselines = []
    rows, failed = [], 0
    for slug in slugs:
        meta = mod_builder.load_meta(common.scenario_dir(slug))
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
        with open(a.summary, "a") as f:
            f.write(f"### Scenario tests (Factorio headless)\n\nEmpty-map baseline: {sbase} ms/tick, measured "
                    f"in alternating rounds with each scenario; delta is the median per-round difference\n\n")
            f.write(_md_row("scenario", "result", "checks passed", "checks failed", "ms/tick", "delta", "budget", "note") + "\n")
            f.write(_md_row(*["---"] * 8) + "\n" + "\n".join(rows) + "\n\n")
    print(f"test: {len(slugs) - failed}/{len(slugs)} scenario(s) passed")
    return 1 if failed else 0


def cmd_bench(a) -> int:
    import test_runner

    if _unknown_slugs([a.slug]):
        return 2
    mod = mod_builder.build(slugs=[a.slug], include_test_assets=True)
    r = test_runner.benchmark_paired(mod, a.slug, a.ticks, a.runs, a.factorio)
    if not r.ok:
        print(f"bench failed: {r.reason}\n{r.tail()}")
        return 1
    print(f"{a.slug}: {r.ms_per_tick:.3f} ms/tick, baseline {r.baseline_ms:.3f}, delta {r.delta_ms:+.3f} "
          f"(median of {a.runs} alternating rounds)")
    return 0


def _render(a, script: str, gfx_dir: str, preview_dir: str, name: str, asset_dir: str) -> int:
    """Run a Blender art script, then pack sheets into gfx_dir and previews into preview_dir."""
    import time
    import pack
    import test_runner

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
    info = pack.pack(out, gfx_dir, preview_dir, name=name,
                     footprint=pack.parse_footprint(a.footprint), line_length=a.line_length,
                     shadow_boost=a.shadow_boost)
    print(f"packed {info['frames']} frames of {info['frame'][0]}x{info['frame'][1]} into {gfx_dir}; "
          f"previews in {preview_dir}")
    if a.emit_lua:
        print(pack.lua_snippet(name, info["frame"][0], info["frame"][1], info["frames"], info["line_length"], asset_dir))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 0


def _resolve_script(base: str, script: str) -> str | None:
    for cand in (script if os.path.isabs(script) else os.path.join(base, script), os.path.abspath(script)):
        if os.path.isfile(cand):
            return cand
    return None


def cmd_render(a) -> int:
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


# ---------------------------------------------------------------- your own mod


def _mods_from(a) -> dict[str, str] | None:
    """{name: dir} for the mod under test (first) and every --with mod, from their info.json."""
    mods = {}
    for d in [a.dir, *(a.with_mods or [])]:
        try:
            info = validator.read_info(d)
        except (FileNotFoundError, ValueError) as e:
            print(f"mod: {e}")
            return None
        name, path = info["name"], os.path.abspath(d)
        if name in common.RESERVED_MOD_NAMES:
            print(f"mod: {d}: the name '{name}' is reserved (the game's or the engine's own mod); rename it in info.json")
            return None
        if name in mods:
            if os.path.realpath(mods[name]) == os.path.realpath(path):
                continue
            print(f"mod: {mods[name]} and {path} are both named '{name}'; Factorio can load only one")
            return None
        mods[name] = path
    return mods


def _disabled(a) -> list[str] | None:
    return [] if a.space_age else None


def _settings_from(a) -> dict | None:
    import own_mod

    try:
        return own_mod.parse_settings(getattr(a, "settings", None), getattr(a, "setting", None))
    except ValueError as e:
        print(f"mod: {e}")
        return None


def _apply_settings(mods: dict[str, str], overrides: dict, work_dir: str) -> dict[str, str]:
    import own_mod

    if not overrides:
        return mods
    smod = own_mod.make_settings_mod(overrides, work_dir, list(mods))
    return {**mods, common.SETTINGS_MOD_NAME: smod}


def cmd_mod_new(a) -> int:
    import own_mod

    name = a.name or os.path.basename(os.path.normpath(a.dir))
    if not validator.MOD_NAME_RE.match(name):
        print(f"mod name '{name}' must match {validator.MOD_NAME_RE.pattern} (pass --name)")
        return 2
    if name in common.RESERVED_MOD_NAMES:
        print(f"mod name '{name}' is reserved (the game's or the engine's own mod); pass --name")
        return 2
    try:
        files = own_mod.scaffold(a.dir, name, a.title, a.author or "you")
    except FileExistsError as e:
        print(f"mod new: {e}")
        return 2
    for f in files:
        print(f"  {os.path.join(a.dir, f)}")
    print(f"created mod '{name}'. Next: lab mod test {a.dir}  (and point your agent at {os.path.join(a.dir, 'AGENTS.md')})")
    return 0


def cmd_mod_agents(a) -> int:
    import own_mod

    print(own_mod.AGENTS_BLOCK, end="")
    return 0


def cmd_mod_check(a) -> int:
    import test_runner

    prefix = getattr(a, "prefix", None)
    locale = getattr(a, "locale", False)
    if prefix is not None:
        if not locale:
            print("mod check: --prefix requires --locale")
            return 2
        if not prefix:
            print("mod check: --prefix must not be empty")
            return 2

    mods = _mods_from(a)
    if mods is None:
        return 2
    overrides = _settings_from(a)
    if overrides is None:
        return 2
    main_name = next(iter(mods))
    issues = []
    for d in mods.values():
        issues += validator.lint_mod(d)
    work = tempfile.mkdtemp(prefix="lab-check-")
    try:
        load_mods = _apply_settings(mods, overrides, work)
        load = test_runner.load_data_stage(load_mods, a.factorio, disabled=_disabled(a))
        baseline_dump = None
        if load.ok and locale and prefix is None:
            base_mods = {k: v for k, v in mods.items() if k != main_name}
            base_work = os.path.join(work, "base")
            os.makedirs(base_work, exist_ok=True)
            base_load_mods = _apply_settings(base_mods, overrides, base_work) if base_mods else {}
            base_load = test_runner.load_data_stage(base_load_mods, a.factorio, disabled=_disabled(a), check_unused=False)
            if base_load.ok:
                baseline_dump = base_load.dump
            else:
                issues.append(validator.Issue(
                    "WARN", "locale-baseline", main_name, 0,
                    f"could not build baseline dump without '{main_name}' ({base_load.reason}); pass --prefix to check locale",
                ))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not load.ok:
        _print_issues(issues, strict=getattr(a, "strict", False))
        print(f"FAIL data stage: {', '.join(mods)} did not load: {load.reason}\n{load.tail(30)}")
        return 1
    for name, d in mods.items():
        issues += validator.check_sprite_specs(load.dump, d, name)
    if getattr(a, "locale", False):
        prefix = getattr(a, "prefix", None)
        if prefix is not None or baseline_dump is not None:
            issues += validator.lint_locale_against_dump(load.dump, mods[main_name], prefix=prefix, baseline_dump=baseline_dump)
    issues += validator.check_unused_prototype_data(load.log)
    rc = _print_issues(issues, strict=getattr(a, "strict", False))
    if rc == 0:
        print(f"check: {', '.join(mods)} load(s) in headless Factorio; sprite specs match their PNGs")
    return rc


def _fmt_val(v, limit: int = 120) -> str:
    s = json.dumps(v, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= limit else s[:limit - 3] + "..."


def cmd_mod_inspect(a) -> int:
    import own_mod
    import test_runner

    mods = _mods_from(a)
    if mods is None:
        return 2
    overrides = _settings_from(a)
    if overrides is None:
        return 2
    work = tempfile.mkdtemp(prefix="lab-inspect-")
    try:
        load_mods = _apply_settings(mods, overrides, work)
        mod_load = test_runner.load_data_stage(load_mods, a.factorio, disabled=_disabled(a), check_unused=False)
        if not mod_load.ok:
            print(f"FAIL data stage: {', '.join(mods)} did not load: {mod_load.reason}\n{mod_load.tail(30)}")
            return 1

        need_vanilla = (a.target is None) or (a.diff == "vanilla")
        base_dump = None
        if need_vanilla:
            base_load = test_runner.load_data_stage({}, a.factorio, disabled=_disabled(a), check_unused=False)
            if not base_load.ok:
                print(f"FAIL vanilla data stage: {base_load.reason}\n{base_load.tail(30)}")
                return 1
            base_dump = base_load.dump
    finally:
        shutil.rmtree(work, ignore_errors=True)

    pat = None
    if a.filter:
        try:
            pat = re.compile(a.filter, re.I)
        except re.error as e:
            print(f"inspect: invalid --filter regex: {e}")
            return 2

    if a.target is None:
        summary = own_mod.diff_dumps(base_dump, mod_load.dump)
        if pat:
            summary = {
                "added": [k for k in summary["added"] if pat.search(k)],
                "removed": [k for k in summary["removed"] if pat.search(k)],
                "modified": {k: v for k, v in summary["modified"].items() if pat.search(k)},
            }
        if a.json_out:
            print(json.dumps(summary, indent=2))
            return 0
        print(f"prototypes ({', '.join(mods)} vs vanilla): "
              f"{len(summary['added'])} added, {len(summary['modified'])} modified, {len(summary['removed'])} removed")
        for k in summary["added"]:
            print(f"  + {k}")
        for k, keys in summary["modified"].items():
            print(f"  ~ {k} ({', '.join(keys[:8])}{', ...' if len(keys) > 8 else ''})")
        for k in summary["removed"]:
            print(f"  - {k}")
        return 0

    key, proto, ambig = own_mod.resolve_prototype(mod_load.dump, a.target)
    if ambig:
        print(f"inspect: '{a.target}' matches multiple prototypes: {', '.join(ambig)} (use type/name)")
        return 2
    if proto is None:
        print(f"inspect: prototype '{a.target}' not found in data.raw")
        return 1

    if a.diff:
        if a.diff == "vanilla":
            bkey, bproto, _ = own_mod.resolve_prototype(base_dump, key)
            if bproto is None:
                print(f"inspect: '{key}' does not exist in vanilla data.raw")
                return 1
        else:
            ref = a.diff if "/" in a.diff else f"{key.split('/', 1)[0]}/{a.diff}"
            bkey, bproto, bambig = own_mod.resolve_prototype(mod_load.dump, ref)
            if bambig:
                print(f"inspect: '{a.diff}' matches multiple prototypes: {', '.join(bambig)} (use type/name)")
                return 2
            if bproto is None:
                print(f"inspect: diff base '{ref}' not found in data.raw")
                return 1
        changes = own_mod.diff_prototypes(proto, bproto)
        if pat:
            changes = [c for c in changes if pat.search(c[1])]
        if a.json_out:
            out = {"target": key, "base": f"vanilla:{bkey}" if a.diff == "vanilla" else bkey,
                   "added": {p: nv for op, p, _, nv in changes if op == "+"},
                   "removed": {p: ov for op, p, ov, _ in changes if op == "-"},
                   "changed": {p: {"from": ov, "to": nv} for op, p, ov, nv in changes if op == "~"}}
            print(json.dumps(out, indent=2))
            return 0
        base_label = f"vanilla {bkey}" if a.diff == "vanilla" else bkey
        print(f"diff {key} vs {base_label} ({len(changes)} change(s)):")
        for op, path, ov, nv in changes:
            if op == "+":
                print(f"  + {path} = {_fmt_val(nv)}")
            elif op == "-":
                print(f"  - {path} = {_fmt_val(ov)}")
            else:
                print(f"  ~ {path}: {_fmt_val(ov)} -> {_fmt_val(nv)}")
        return 0

    shown = proto
    if pat:
        shown = {k: v for k, v in proto.items() if pat.search(k)}
    if a.json_out:
        print(json.dumps(shown, indent=2))
    else:
        print(f"# {key}")
        print(json.dumps(shown, indent=2))
    return 0


def cmd_mod_test(a) -> int:
    import own_mod
    import test_runner

    mods = _mods_from(a)
    if mods is None:
        return 2
    cli_settings = _settings_from(a)
    if cli_settings is None:
        return 2
    if a.added_later and a.save:
        print("mod test: --added-later and --save cannot be used together (use --save to load an existing save, "
              "or --added-later to create a fresh vanilla save first)")
        return 2
    if a.save and not os.path.isfile(a.save):
        print(f"mod test: save file not found: {a.save}")
        return 2
    tests_dir = own_mod.tests_dir_for(a.dir, a.tests)
    if a.tests and not os.path.isdir(a.tests):
        print(f"mod test: no such tests folder: {a.tests}")
        return 2
    # Only the mod under test: --with mods are enabled alongside, their own tests are theirs to run.
    main_name, main_dir = next(iter(mods.items()))
    # Each entry: (kind, owner, dir_or_test_dir, slug, cfg)
    # kind == "scenario": owner is main_name or TESTS_MOD_NAME, dir is mod_dir
    # kind == "save": dir is test_dir (or None for built-in --added-later smoke test)
    runs: list[tuple[str, str, str | None, str, dict]] = []
    try:
        for slug in own_mod.shipped_tests(main_dir):
            cfg = own_mod.load_test_config(os.path.join(main_dir, "scenarios", slug))
            if cfg.get("mode", "scenario") != "scenario":
                raise ValueError(f"scenarios/{slug}/test.json: shipped scenarios only support mode 'scenario' "
                                 f"(put '{cfg['mode']}' tests in {own_mod.TESTS_DIR}/)")
            runs.append(("scenario", main_name, main_dir, slug, cfg))
        extra = own_mod.extra_tests(tests_dir)
        scenario_extra: list[tuple[str, dict]] = []
        save_extra: list[tuple[str, str, dict]] = []
        for slug in extra:
            tpath = os.path.join(tests_dir, slug)
            cfg = own_mod.load_test_config(tpath)
            if own_mod.is_save_test(tpath):
                save_extra.append((slug, tpath, cfg))
            else:
                scenario_extra.append((slug, cfg))
    except ValueError as e:
        print(f"mod test: {e}")
        return 2

    work = tempfile.mkdtemp(prefix="lab-tests-")
    try:
        if scenario_extra:
            tmod = own_mod.make_tests_mod(tests_dir, work, list(mods), [s for s, _ in scenario_extra])
            for slug, cfg in scenario_extra:
                runs.append(("scenario", common.TESTS_MOD_NAME, tmod, slug, cfg))
        for slug, tpath, cfg in save_extra:
            runs.append(("save", common.TESTS_MOD_NAME, tpath, slug, cfg))

        if a.only:
            unknown = sorted(set(a.only) - {r[3] for r in runs})
            if unknown:
                have = ", ".join(sorted({r[3] for r in runs})) or "none"
                print(f"mod test: no test scenario named {', '.join(unknown)}; have: {have}")
                return 2
            runs = [r for r in runs if r[3] in a.only]

        if a.added_later or a.save:
            target_mode = "save" if a.save else "added-later"
            matching = [r for r in runs if r[0] == "save" and r[4].get("mode") == target_mode]
            if a.only:
                # Explicit --only with --added-later / --save runs the selected tests in that mode.
                runs = [
                    ("save", common.TESTS_MOD_NAME,
                     r[2] if r[0] == "save" else os.path.join(tests_dir if r[1] == common.TESTS_MOD_NAME else os.path.join(main_dir, "scenarios"), r[3]),
                     r[3], {**r[4], "mode": target_mode})
                    for r in runs
                ]
            elif matching:
                runs = matching
            else:
                runs = [("save", common.TESTS_MOD_NAME, None,
                         "added-later" if a.added_later else "save-smoke",
                         {"mode": target_mode})]

        if not runs:
            print(f"mod test: no test scenarios found. Add {os.path.join(a.dir, own_mod.TESTS_DIR)}/<name>/"
                  "{control.lua,test.lua} (lab mod new shows the shape) or scenarios/<name>/test.lua")
            return 1

        rows, failed = [], 0
        for idx, (kind, owner, d, slug, cfg) in enumerate(runs):
            merged_settings = {**(cfg.get("settings") or {}), **cli_settings}
            run_ticks = a.ticks if a.ticks is not None else cfg.get("ticks", 3600)
            sub_work = os.path.join(work, f"run-{idx}")
            os.makedirs(sub_work, exist_ok=True)
            if kind == "save":
                mode = cfg.get("mode", "added-later")
                save_file = a.save
                if not save_file and mode == "save":
                    rel_save = cfg.get("save", "")
                    save_file = rel_save if os.path.isabs(rel_save) else os.path.join(d or a.dir, rel_save)
                    if not os.path.isfile(save_file):
                        print(f"mod test: {slug}: save file not found: {save_file}")
                        return 2
                smod = own_mod.make_save_test_mod(
                    sub_work, list(mods), test_dir=d, builtin_mod_name=main_name,
                    require_cfg_change=(mode == "added-later"),
                )
                run_mods = _apply_settings({**mods, common.TESTS_MOD_NAME: smod}, merged_settings, sub_work)
                later = list(run_mods) if (mode == "added-later" and not save_file) else None
                r = test_runner.test_save(
                    run_mods, save=save_file, ticks=run_ticks, factorio=a.factorio, keep=a.keep,
                    disabled=_disabled(a), added_later=later,
                    seed=cfg.get("seed", test_runner.BENCH_SEED),
                    map_gen_settings=cfg.get("map_gen_settings"),
                )
            else:
                others = {n: p for n, p in mods.items() if n != owner}
                if merged_settings:
                    smod = own_mod.make_settings_mod(merged_settings, sub_work, list(mods))
                    others = {**others, common.SETTINGS_MOD_NAME: smod}
                r = test_runner.test_scenario(d, slug, run_ticks, a.factorio, keep=a.keep, mod_name=owner,
                                              extra_mods=others, disabled=_disabled(a))
            status = "PASS" if r.ok else "FAIL"
            failed += not r.ok
            label = slug if owner == common.TESTS_MOD_NAME else f"{owner}/{slug}"
            print(f"{status} {label}: {len(r.passes)} passed, {len(r.fails)} failed checks {r.reason}")
            for f in r.fails:
                print(f"    FAIL {f}")
            if not r.ok and r.reason and not r.fails:
                print(r.tail(30))
            rows.append(_md_row(label, status, len(r.passes), len(r.fails), r.reason or ""))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if a.summary:
        with open(a.summary, "a") as f:
            f.write(f"### Mod tests: {', '.join(mods)} (Factorio headless)\n\n")
            f.write(_md_row("test", "result", "checks passed", "checks failed", "note") + "\n")
            f.write(_md_row(*["---"] * 5) + "\n" + "\n".join(rows) + "\n\n")
    print(f"test: {len(runs) - failed}/{len(runs)} test scenario(s) passed")
    return 1 if failed else 0


def cmd_mod_bench(a) -> int:
    import test_runner

    mods = _mods_from(a)
    if mods is None:
        return 2
    overrides = _settings_from(a)
    if overrides is None:
        return 2
    if a.save and not os.path.isfile(a.save):
        print(f"mod bench: save file not found: {a.save}")
        return 2
    if a.seed is None:
        a.seed = test_runner.BENCH_SEED
    baseline = not a.no_baseline
    work = tempfile.mkdtemp(prefix="lab-bench-")
    try:
        bench_mods = _apply_settings(mods, overrides, work)
        kwargs = {"disabled": _disabled(a), "seed": a.seed}
        if a.save is not None:
            kwargs["save"] = a.save
        if not baseline:
            kwargs["baseline"] = False
        r = test_runner.benchmark_mod(bench_mods, a.ticks, a.runs, a.factorio, **kwargs)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not r.ok:
        print(f"bench failed: {r.reason}\n{r.tail()}")
        return 1
    metric = r.delta_ms if baseline else r.ms_per_tick
    over = a.budget_ms is not None and metric is not None and metric > a.budget_ms
    verdict = "" if a.budget_ms is None else (f"; OVER budget {a.budget_ms}" if over else f"; within budget {a.budget_ms}")
    where = f"save {os.path.basename(a.save)}" if a.save else f"seed {a.seed}"
    if baseline:
        print(f"{', '.join(mods)}: {r.ms_per_tick:.3f} ms/tick, vanilla {r.baseline_ms:.3f}, delta {r.delta_ms:+.3f} "
              f"(median of {a.runs} alternating rounds, {a.ticks} ticks, {where}){verdict}")
    else:
        print(f"{', '.join(mods)}: {r.ms_per_tick:.3f} ms/tick (no baseline; median of {a.runs} run(s), "
              f"{a.ticks} ticks, {where}){verdict}")
    if a.summary:
        with open(a.summary, "a") as f:
            f.write(f"### Mod UPS: {', '.join(mods)}\n\n")
            f.write(_md_row("ms/tick", "vanilla", "delta", "budget", "result") + "\n" + _md_row(*["---"] * 5) + "\n")
            f.write(_md_row(f"{r.ms_per_tick:.3f}",
                            f"{r.baseline_ms:.3f}" if r.baseline_ms is not None else "-",
                            f"{r.delta_ms:+.3f}" if r.delta_ms is not None else "-",
                            a.budget_ms if a.budget_ms is not None else "-", "FAIL" if over else "PASS") + "\n\n")
    return 1 if over else 0


def cmd_mod_render(a) -> int:
    try:
        info = validator.read_info(a.dir)
    except (FileNotFoundError, ValueError) as e:
        print(f"mod: {e}")
        return 2
    script = _resolve_script(a.dir, a.script)
    if not script:
        print(f"no such Blender script: {a.script}")
        return 2
    name = a.name or f"{info['name']}-{os.path.splitext(os.path.basename(script))[0]}"
    preview = a.preview_dir or os.path.join(a.dir, "lab-preview")
    return _render(a, script, os.path.join(a.dir, "graphics"), preview, name, f"__{info['name']}__/graphics")


def _render_args(p) -> None:
    p.add_argument("--name", help="sprite prefix")
    p.add_argument("--footprint", default="3x3")
    p.add_argument("--line-length", type=int, default=8)
    p.add_argument("--shadow-boost", type=float, default=1.0)
    p.add_argument("--quick", action="store_true", help="few samples and 4 frames, for drafts")
    p.add_argument("--emit-lua", action="store_true", help="print a graphics_set snippet")
    p.add_argument("--keep", action="store_true", help="keep the raw renders")
    p.add_argument("--blender")


def _add_mod_parsers(sub) -> None:
    mod = sub.add_parser("mod", help="your own mod: new, check, inspect, test, bench, render (see lab.py mod -h)")
    msub = mod.add_subparsers(dest="mod_cmd", required=True)

    def common_args(p):
        p.add_argument("dir", help="mod folder (holds info.json)")
        p.add_argument("--with", dest="with_mods", action="append", metavar="DIR",
                       help="another mod folder to enable alongside (a dependency, a companion mod); repeatable")
        p.add_argument("--space-age", action="store_true", help="load the DLC mods too (local only: the free "
                       "headless server is base game only)")
        p.add_argument("--settings", metavar="FILE",
                       help="JSON file of mod setting overrides ({name: value}), applied via settings-final-fixes")
        p.add_argument("--setting", action="append", metavar="KEY=VALUE",
                       help="override one mod setting (JSON value or string); repeatable")

    p = msub.add_parser("new", help="scaffold a 2.1 mod with a test scenario and an AGENTS.md block")
    p.add_argument("dir")
    p.add_argument("--name", help="mod name (default: the folder name)")
    p.add_argument("--title")
    p.add_argument("--author")
    p.set_defaults(fn=cmd_mod_new)

    p = msub.add_parser("agents", help="print the AGENTS.md block that tells your agent how to use the engine")
    p.set_defaults(fn=cmd_mod_agents)

    p = msub.add_parser("check", help="static checks, load in headless Factorio, sprite specs vs PNGs, unused data")
    common_args(p)
    p.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p.add_argument("--locale", action="store_true",
                   help="verify owned tiles, fluids, items, recipes, technologies and entities have locale/en/*.cfg entries")
    p.add_argument("--prefix", help="prototype name prefix for --locale (omit to diff against baseline without your mod)")
    p.set_defaults(fn=cmd_mod_check)

    p = msub.add_parser("inspect", help="inspect resolved data.raw prototypes or diff against vanilla")
    common_args(p)
    p.add_argument("target", nargs="?", help="prototype type/name (or bare name); omit to list all changes vs vanilla")
    p.add_argument("--diff", metavar="BASE",
                   help="diff target against 'vanilla' (same prototype in vanilla) or another prototype ([type/]name)")
    p.add_argument("--filter", help="regex filter on prototype names or field paths")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_inspect)

    p = msub.add_parser("test", help="run every test scenario (and migration/save tests) in a throwaway Factorio")
    common_args(p)
    p.add_argument("--tests", help="folder of test-only scenarios (default: <dir>/lab-tests if it exists)")
    p.add_argument("--only", nargs="+", metavar="NAME", help="run only these tests")
    p.add_argument("--ticks", type=int, default=None, help="max ticks per test (default: test.json ticks or 3600)")
    p.add_argument("--added-later", action="store_true",
                   help="test adding the mod to an existing vanilla save (runs migrations / on_configuration_changed)")
    p.add_argument("--save", metavar="FILE", help="run tests against an existing .zip save via --test-save")
    p.add_argument("--keep", action="store_true", help="keep each throwaway instance for inspection")
    p.add_argument("--summary", help="append a markdown results table here (e.g. $GITHUB_STEP_SUMMARY)")
    p.set_defaults(fn=cmd_mod_test)

    p = msub.add_parser("bench", help="UPS cost over the same fixed-seed map (or --save) without your mod")
    common_args(p)
    p.add_argument("--ticks", type=int, default=600)
    p.add_argument("--runs", type=int, default=3, help="alternating vanilla/mod rounds (median delta)")
    p.add_argument("--budget-ms", type=float, help="fail when the delta (or ms/tick with --no-baseline) exceeds this")
    p.add_argument("--seed", type=int, default=None, help="map seed (default: a fixed one)")
    p.add_argument("--save", metavar="FILE", help="benchmark an existing .zip save instead of a fresh map")
    p.add_argument("--no-baseline", action="store_true",
                   help="skip vanilla baseline runs (for saves that depend on your mod's entities)")
    p.add_argument("--summary", help="append a markdown result here (e.g. $GITHUB_STEP_SUMMARY)")
    p.set_defaults(fn=cmd_mod_bench)

    p = msub.add_parser("render", help="run a Blender art script, pack sprites into <dir>/graphics")
    p.add_argument("dir")
    p.add_argument("script", help="Blender script, relative to the mod dir (e.g. art/machine.py)")
    p.add_argument("--preview-dir", help="where contact sheet and GIF go (default: <dir>/lab-preview)")
    _render_args(p)
    p.set_defaults(fn=cmd_mod_render)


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
    _add_mod_parsers(sub)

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
    p.add_argument("--runs", type=int, default=3, help="alternating baseline/scenario rounds (median delta)")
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
    _render_args(p)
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
