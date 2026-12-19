"""Own-mod scaffold, agents, check, inspect, and preview CLI commands."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile

from .. import common
from .. import validator

from .helpers import (
    _apply_settings,
    _cli_err,
    _disabled,
    _issue_dict,
    _mods_from,
    _print_issues,
    _settings_from,
    common_mod_args,
    make_factorio_parent,
)


def cmd_mod_new(a) -> int:
    from .. import own_mod

    json_out = getattr(a, "json_out", False)
    name = a.name or os.path.basename(os.path.normpath(a.dir))
    if not validator.MOD_NAME_RE.match(name):
        return _cli_err(f"mod name '{name}' must match {validator.MOD_NAME_RE.pattern} (pass --name)", json_out, code=2)
    if name in common.RESERVED_MOD_NAMES:
        return _cli_err(f"mod name '{name}' is reserved (the game's or the engine's own mod); pass --name", json_out, code=2)
    try:
        files = own_mod.scaffold(a.dir, name, a.title, a.author or "you")
    except FileExistsError as e:
        return _cli_err(f"mod new: {e}", json_out, code=2)
    if json_out:
        print(json.dumps({
            "ok": True,
            "name": name,
            "dir": os.path.abspath(a.dir),
            "files": [os.path.join(a.dir, f) for f in files],
        }, indent=2))
        return 0
    for f in files:
        print(f"  {os.path.join(a.dir, f)}")
    print(f"created mod '{name}'. Next: lab mod test {a.dir}  (and point your agent at {os.path.join(a.dir, 'AGENTS.md')})")
    return 0


def cmd_mod_agents(a) -> int:
    from .. import own_mod

    print(own_mod.AGENTS_BLOCK, end="")
    return 0


def cmd_mod_check(a) -> int:
    from .. import test_runner

    prefix = getattr(a, "prefix", None)
    locale = getattr(a, "locale", False)
    strict = getattr(a, "strict", False)
    json_out = getattr(a, "json_out", False)
    if prefix is not None:
        if not locale:
            return _cli_err("mod check: --prefix requires --locale", json_out)
        if not prefix:
            return _cli_err("mod check: --prefix must not be empty", json_out)

    mods = _mods_from(a, json_out)
    if mods is None:
        return 2
    overrides = _settings_from(a, json_out)
    if overrides is None:
        return 2
    main_name = next(iter(mods))
    # Only lint the target mod: --with mods are dependencies enabled alongside, not under static review.
    issues = validator.lint_mod(mods[main_name])
    work = tempfile.mkdtemp(prefix="lab-check-")
    try:
        load_mods = _apply_settings(mods, overrides, work)
        load = test_runner.load_data_stage(load_mods, a.factorio, disabled=_disabled(a))
        baseline_dump = None
        baseline_unused: set[tuple[str, str]] = set()
        need_baseline = load.ok and ((locale and prefix is None) or len(mods) > 1)
        if need_baseline:
            base_mods = {k: v for k, v in mods.items() if k != main_name}
            base_work = os.path.join(work, "base")
            os.makedirs(base_work, exist_ok=True)
            base_load_mods = _apply_settings(base_mods, overrides, base_work) if base_mods else {}
            base_load = test_runner.load_data_stage(
                base_load_mods, a.factorio, disabled=_disabled(a), check_unused=(len(mods) > 1),
            )
            if base_load.ok:
                baseline_dump = base_load.dump
                if len(mods) > 1:
                    baseline_unused = {
                        (i.path, i.message) for i in validator.check_unused_prototype_data(base_load.log)
                    }
            elif locale and prefix is None:
                issues.append(validator.Issue(
                    "WARN", "locale-baseline", main_name, 0,
                    f"could not build baseline dump without '{main_name}' ({base_load.reason}); pass --prefix to check locale",
                ))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not load.ok:
        errors = [i for i in issues if i.severity == "ERROR"]
        warns = [i for i in issues if i.severity != "ERROR"]
        if json_out:
            print(json.dumps({
                "ok": False,
                "mods": list(mods),
                "strict": strict,
                "data_stage_ok": False,
                "data_stage_reason": load.reason,
                "errors": len(errors),
                "warnings": len(warns),
                "issues": [_issue_dict(i) for i in issues],
            }, indent=2))
            return 1
        _print_issues(issues, strict=strict)
        print(f"FAIL data stage: {', '.join(mods)} did not load: {load.reason}\n{load.tail(30)}")
        return 1
    issues += validator.check_sprite_specs(load.dump, mods[main_name], main_name)
    if locale:
        if prefix is not None or baseline_dump is not None:
            extra_dirs = [d for n, d in mods.items() if n != main_name]
            issues += validator.lint_locale_against_dump(
                load.dump, mods[main_name], prefix=prefix, baseline_dump=baseline_dump, extra_mod_dirs=extra_dirs,
            )
    unused_issues = validator.check_unused_prototype_data(load.log)
    if baseline_unused:
        unused_issues = [i for i in unused_issues if (i.path, i.message) not in baseline_unused]
    issues += unused_issues
    errors = [i for i in issues if i.severity == "ERROR"]
    warns = [i for i in issues if i.severity != "ERROR"]
    rc = 1 if (errors or (strict and warns)) else 0
    if json_out:
        print(json.dumps({
            "ok": rc == 0,
            "mods": list(mods),
            "strict": strict,
            "data_stage_ok": True,
            "data_stage_reason": "",
            "errors": len(errors),
            "warnings": len(warns),
            "issues": [_issue_dict(i) for i in issues],
        }, indent=2))
        return rc
    _print_issues(issues, strict=strict)
    if rc == 0:
        print(f"check: {', '.join(mods)} load(s) in headless Factorio; sprite specs match their PNGs")
    return rc


def _fmt_val(v, limit: int = 120) -> str:
    s = json.dumps(v, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= limit else s[:limit - 3] + "..."


def cmd_mod_inspect(a) -> int:
    from .. import own_mod
    from .. import test_runner

    json_out = getattr(a, "json_out", False)
    mods = _mods_from(a, json_out)
    if mods is None:
        return 2
    overrides = _settings_from(a, json_out)
    if overrides is None:
        return 2
    work = tempfile.mkdtemp(prefix="lab-inspect-")
    try:
        load_mods = _apply_settings(mods, overrides, work)
        mod_load = test_runner.load_data_stage(load_mods, a.factorio, disabled=_disabled(a), check_unused=False)
        if not mod_load.ok:
            if json_out:
                return _cli_err(f"data stage failed: {mod_load.reason}", json_out, code=1)
            print(f"FAIL data stage: {', '.join(mods)} did not load: {mod_load.reason}\n{mod_load.tail(30)}")
            return 1

        need_vanilla = (a.target is None) or (a.diff == "vanilla")
        base_dump = None
        if need_vanilla:
            base_load = test_runner.load_data_stage({}, a.factorio, disabled=_disabled(a), check_unused=False)
            if not base_load.ok:
                if json_out:
                    return _cli_err(f"vanilla data stage failed: {base_load.reason}", json_out, code=1)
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
            return _cli_err(f"inspect: invalid --filter regex: {e}", json_out)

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
        return _cli_err(f"inspect: '{a.target}' matches multiple prototypes: {', '.join(ambig)} (use type/name)", json_out, code=2)
    if proto is None:
        return _cli_err(f"inspect: prototype '{a.target}' not found in data.raw", json_out, code=1)

    if a.diff:
        if a.diff == "vanilla":
            bkey, bproto, _ = own_mod.resolve_prototype(base_dump, key)
            if bproto is None:
                return _cli_err(f"inspect: '{key}' does not exist in vanilla data.raw", json_out, code=1)
        else:
            ref = a.diff if "/" in a.diff else f"{key.split('/', 1)[0]}/{a.diff}"
            bkey, bproto, bambig = own_mod.resolve_prototype(mod_load.dump, ref)
            if bambig:
                return _cli_err(f"inspect: '{a.diff}' matches multiple prototypes: {', '.join(bambig)} (use type/name)", json_out, code=2)
            if bproto is None:
                return _cli_err(f"inspect: diff base '{ref}' not found in data.raw", json_out, code=1)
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


def _parse_offset(raw: str | None) -> tuple[int, int] | None:
    if not raw:
        return None
    parts = raw.split(",")
    if len(parts) != 2:
        raise ValueError(f"--offset expects X,Y integers, got {raw!r}")
    try:
        return int(parts[0].strip()), int(parts[1].strip())
    except ValueError as e:
        raise ValueError(f"--offset expects X,Y integers, got {raw!r}") from e


def cmd_mod_preview(a) -> int:
    from .. import test_runner

    json_out = getattr(a, "json_out", False)
    mods = _mods_from(a, json_out)
    if mods is None:
        return 2
    overrides = _settings_from(a, json_out)
    if overrides is None:
        return 2
    if a.size < 1:
        return _cli_err("mod preview: --size must be >= 1", json_out)
    try:
        offset = _parse_offset(a.offset)
    except ValueError as e:
        return _cli_err(f"mod preview: {e}", json_out)
    mgs = None
    if a.map_gen_settings:
        try:
            mgs = json.load(open(a.map_gen_settings, encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return _cli_err(f"mod preview: --map-gen-settings {a.map_gen_settings}: {e}", json_out)
        if not isinstance(mgs, dict):
            return _cli_err(f"mod preview: --map-gen-settings {a.map_gen_settings}: must be a JSON object", json_out)
    quantities: list[str] = []
    for item in a.quantities or []:
        quantities.extend(p.strip() for p in item.split(",") if p.strip())
    seed = a.seed if a.seed is not None else (None if mgs and "seed" in mgs else test_runner.BENCH_SEED)
    out_path = a.out or os.path.join(a.dir, "lab-preview", "map-preview.png")
    json_out = getattr(a, "json_out", False)
    work = tempfile.mkdtemp(prefix="lab-preview-")
    try:
        prev_mods = _apply_settings(mods, overrides, work)
        r = test_runner.generate_map_preview(
            prev_mods, out_path, size=a.size, seed=seed, planet=a.planet, offset=offset,
            quantities=quantities or None, map_gen_settings=mgs,
            factorio=a.factorio, disabled=_disabled(a),
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not r.ok:
        if json_out:
            print(json.dumps({"ok": False, "mods": list(mods), "error": r.reason, "reason": r.reason}, indent=2))
            return 1
        print(f"preview failed: {r.reason}\n{r.tail(30)}")
        return 1
    if json_out:
        print(json.dumps({
            "ok": True,
            "mods": list(mods),
            "out": r.out_path,
            "size": a.size,
            "seed": seed,
            "planet": a.planet,
            "offset": list(offset) if offset else None,
            "quantities": r.quantities,
        }, indent=2))
        return 0
    where = f"planet={a.planet} " if a.planet else ""
    seed_s = f"seed={seed}" if seed is not None else "seed=from-settings"
    print(f"preview: wrote {r.out_path} ({a.size}x{a.size}, {where}{seed_s})")
    for proto, stats in sorted(r.quantities.items()):
        print(f"  {proto}: count={stats['count']}, total_richness={stats['total_richness']}, "
              f"avg_richness={stats['avg_richness']:.1f} (min={stats['min_richness']}, max={stats['max_richness']})")
    return 0


def register_mod_core(msub) -> None:
    factorio_parent = make_factorio_parent()
    p = msub.add_parser("new", help="scaffold a 2.1 mod with a test scenario and an AGENTS.md block")
    p.add_argument("dir")
    p.add_argument("--name", help="mod name (default: the folder name)")
    p.add_argument("--title")
    p.add_argument("--author")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_new)

    p = msub.add_parser("agents", help="print the AGENTS.md block that tells your agent how to use the engine")
    p.set_defaults(fn=cmd_mod_agents)

    p = msub.add_parser("check", parents=[factorio_parent], help="static checks, load in headless Factorio, sprite specs vs PNGs, unused data")
    common_mod_args(p)
    p.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p.add_argument("--locale", action="store_true",
                   help="verify owned tiles, fluids, items, recipes, technologies and entities have locale/en/*.cfg entries")
    p.add_argument("--prefix", help="prototype name prefix for --locale (omit to diff against baseline without your mod)")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_check)

    p = msub.add_parser("inspect", parents=[factorio_parent], help="inspect resolved data.raw prototypes or diff against vanilla")
    common_mod_args(p)
    p.add_argument("target", nargs="?", help="prototype type/name (or bare name); omit to list all changes vs vanilla")
    p.add_argument("--diff", metavar="BASE",
                   help="diff target against 'vanilla' (same prototype in vanilla) or another prototype ([type/]name)")
    p.add_argument("--filter", "-f", help="regex filter on prototype names or field paths")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_inspect)

    p = msub.add_parser(
        "preview",
        parents=[factorio_parent],
        help="render a headless mapgen PNG preview and optional entity/resource quantities",
        description=(
            "Render a headless mapgen PNG preview and optional entity/resource quantities via Factorio's "
            "--generate-map-preview. Note: --generate-map-preview evaluates data-stage autoplace only; "
            "control.lua on_init terrain/map edits are not executed (important for skyblock or scenario "
            "mods that stamp starting zones at runtime)."
        ),
    )
    common_mod_args(p)
    p.add_argument("--out", metavar="PATH", help="output PNG path (default: <dir>/lab-preview/map-preview.png)")
    p.add_argument("--size", type=int, default=512, help="preview width/height in pixels (default: 512)")
    p.add_argument("--offset", metavar="X,Y", help="map center offset in tiles (e.g. 128,-64)")
    p.add_argument("--planet", help="planet prototype name to preview (e.g. nauvis or a custom planet)")
    p.add_argument("--seed", type=int, default=None, help="map seed (default: fixed BENCH_SEED unless in --map-gen-settings)")
    p.add_argument("--map-gen-settings", metavar="FILE", help="JSON file of Factorio map-gen-settings")
    p.add_argument("--quantities", action="append", metavar="PROTO,...",
                   help="entity prototype names to count/report (comma-separated or repeatable)")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_preview)
