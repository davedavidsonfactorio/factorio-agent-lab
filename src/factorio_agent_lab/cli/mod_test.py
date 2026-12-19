"""Own-mod in-engine test and UPS benchmark CLI commands."""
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
    _md_row,
    _mods_from,
    _settings_from,
    common_mod_args,
    make_factorio_parent,
)


def _parse_version(ver: object) -> tuple[int, ...] | None:
    if not isinstance(ver, str) or not re.match(r"^\d+(\.\d+){1,2}$", ver):
        return None
    parts = [int(p) for p in ver.split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _validate_upgrade_from(from_dir: str, main_name: str, new_version: str,
                           json_out: bool = False) -> tuple[str, str] | None:
    try:
        info = validator.read_info(from_dir)
    except (FileNotFoundError, ValueError) as e:
        _cli_err(f"mod test: --upgrade-from {from_dir}: {e}", json_out)
        return None
    if info["name"] != main_name:
        _cli_err(f"mod test: --upgrade-from mod is named '{info['name']}', expected '{main_name}'", json_out)
        return None
    old_ver_str = info.get("version")
    old_t = _parse_version(old_ver_str)
    new_t = _parse_version(new_version)
    if old_t is None:
        _cli_err(f"mod test: --upgrade-from {from_dir}: invalid version {old_ver_str!r} (expected X.Y.Z)", json_out)
        return None
    if new_t is None:
        _cli_err(f"mod test: invalid target mod version {new_version!r} (expected X.Y.Z)", json_out)
        return None
    if old_t >= new_t:
        _cli_err(
            f"mod test: --upgrade-from version ({old_ver_str}) must be strictly older than target version ({new_version})",
            json_out,
        )
        return None
    return os.path.abspath(from_dir), str(old_ver_str)


def cmd_mod_test(a) -> int:
    from .. import own_mod
    from .. import test_runner

    json_out = getattr(a, "json_out", False)
    if a.ticks is not None and a.ticks < 1:
        return _cli_err("mod test: --ticks must be >= 1", json_out, code=2)
    mods = _mods_from(a, json_out)
    if mods is None:
        return 2
    cli_settings = _settings_from(a, json_out)
    if cli_settings is None:
        return 2
    upgrade_from = getattr(a, "upgrade_from", None)
    mode_flags = [f for f, v in (("--added-later", a.added_later), ("--save", a.save), ("--upgrade-from", upgrade_from)) if v]
    if len(mode_flags) > 1:
        return _cli_err(f"mod test: {' and '.join(mode_flags)} cannot be used together", json_out)
    if a.save and not os.path.isfile(a.save):
        return _cli_err(f"mod test: save file not found: {a.save}", json_out)
    main_name, main_dir = next(iter(mods.items()))
    main_version = str(validator.read_info(main_dir).get("version", ""))
    resolved_upgrade_from: tuple[str, str] | None = None
    if upgrade_from:
        resolved_upgrade_from = _validate_upgrade_from(upgrade_from, main_name, main_version, json_out)
        if resolved_upgrade_from is None:
            return 2
    tests_dir = own_mod.tests_dir_for(a.dir, a.tests)
    if a.tests and not os.path.isdir(a.tests):
        return _cli_err(f"mod test: no such tests folder: {a.tests}", json_out)
    # Only the mod under test: --with mods are enabled alongside, their own tests are theirs to run.
    # Each entry: (kind, owner, dir_or_test_dir, slug, cfg)
    # kind == "scenario": owner is main_name or TESTS_MOD_NAME, dir is mod_dir
    # kind == "save": dir is test_dir (or None for built-in --added-later / --upgrade-from / --save smoke test)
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
        return _cli_err(f"mod test: {e}", json_out)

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
                return _cli_err(f"mod test: no test scenario named {', '.join(unknown)}; have: {have}", json_out)
            runs = [r for r in runs if r[3] in a.only]

        if a.added_later or a.save or resolved_upgrade_from:
            target_mode = "save" if a.save else ("upgrade" if resolved_upgrade_from else "added-later")
            matching = [r for r in runs if r[0] == "save" and r[4].get("mode") == target_mode]
            if a.only:
                # Explicit --only with --added-later / --save / --upgrade-from runs the selected tests in that mode.
                runs = [
                    ("save", common.TESTS_MOD_NAME,
                     r[2] if r[0] == "save" else os.path.join(tests_dir if r[1] == common.TESTS_MOD_NAME else os.path.join(main_dir, "scenarios"), r[3]),
                     r[3], {**r[4], "mode": target_mode})
                    for r in runs
                ]
            elif matching:
                runs = matching
            else:
                default_slug = "upgrade" if resolved_upgrade_from else ("added-later" if a.added_later else "save-smoke")
                runs = [("save", common.TESTS_MOD_NAME, None, default_slug, {"mode": target_mode})]

        if not runs:
            if json_out:
                print(json.dumps({"ok": False, "mods": list(mods), "passed": 0, "failed": 0, "tests": [],
                                  "error": "no test scenarios found"}, indent=2))
                return 1
            print(f"mod test: no test scenarios found. Add {os.path.join(a.dir, own_mod.TESTS_DIR)}/<name>/"
                  "{control.lua,test.lua} (lab mod new shows the shape) or scenarios/<name>/test.lua")
            return 1

        rows, failed = [], 0
        json_results = []
        for idx, (kind, owner, d, slug, cfg) in enumerate(runs):
            merged_settings = {**(cfg.get("settings") or {}), **cli_settings}
            run_ticks = a.ticks if a.ticks is not None else cfg.get("ticks", 3600)
            sub_work = os.path.join(work, f"run-{idx}")
            os.makedirs(sub_work, exist_ok=True)
            mode = cfg.get("mode", "scenario" if kind == "scenario" else "added-later")
            if kind == "save":
                save_file = a.save
                phase2_mods = None
                run_base_mods = dict(mods)
                expected_old_ver = None
                if not save_file and mode == "save":
                    rel_save = cfg.get("save", "")
                    save_file = rel_save if os.path.isabs(rel_save) else os.path.join(d or a.dir, rel_save)
                    if not os.path.isfile(save_file):
                        return _cli_err(f"mod test: {slug}: save file not found: {save_file}", json_out)
                if mode == "upgrade":
                    upg_info = resolved_upgrade_from
                    if not upg_info:
                        rel_from = cfg.get("from", "")
                        cand = rel_from if os.path.isabs(rel_from) else os.path.join(d or a.dir, rel_from)
                        upg_info = _validate_upgrade_from(cand, main_name, main_version, json_out)
                        if upg_info is None:
                            return 2
                    old_dir, expected_old_ver = upg_info
                    run_base_mods[main_name] = old_dir
                    phase2_mods = {main_name: main_dir}
                smod = own_mod.make_save_test_mod(
                    sub_work, list(mods), test_dir=d, builtin_mod_name=main_name,
                    require_cfg_change=(mode == "added-later"),
                    require_upgrade=(mode == "upgrade"),
                    expected_old_version=expected_old_ver,
                    expected_new_version=main_version if mode == "upgrade" else None,
                )
                run_mods = _apply_settings({**run_base_mods, common.TESTS_MOD_NAME: smod}, merged_settings, sub_work)
                if mode == "added-later" and not save_file:
                    later = list(run_mods)
                elif mode == "upgrade":
                    # Create save with old version enabled; keep test mod off until upgrade phase.
                    later = [common.TESTS_MOD_NAME]
                else:
                    later = None
                r = test_runner.test_save(
                    run_mods, save=save_file, ticks=run_ticks, factorio=a.factorio, keep=a.keep,
                    disabled=_disabled(a), added_later=later,
                    seed=cfg.get("seed", test_runner.BENCH_SEED),
                    map_gen_settings=cfg.get("map_gen_settings"),
                    phase2_mods=phase2_mods,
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
            json_results.append({
                "name": label,
                "mode": mode,
                "ok": r.ok,
                "passes": list(r.passes),
                "fails": list(r.fails),
                "reason": r.reason,
            })
            if not json_out:
                print(f"{status} {label}: {len(r.passes)} passed, {len(r.fails)} failed checks {r.reason}")
                for f in r.fails:
                    print(f"    FAIL {f}")
                if not r.ok and r.reason and not r.fails:
                    print(r.tail(30))
            rows.append(_md_row(label, status, len(r.passes), len(r.fails), r.reason or ""))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write(f"### Mod tests: {', '.join(mods)} (Factorio headless)\n\n")
            f.write(_md_row("test", "result", "checks passed", "checks failed", "note") + "\n")
            f.write(_md_row(*["---"] * 5) + "\n" + "\n".join(rows) + "\n\n")
    if json_out:
        print(json.dumps({
            "ok": failed == 0,
            "mods": list(mods),
            "passed": len(runs) - failed,
            "failed": failed,
            "tests": json_results,
        }, indent=2))
    else:
        print(f"test: {len(runs) - failed}/{len(runs)} test scenario(s) passed")
    return 1 if failed else 0


BENCH_NOISY_IQR_DEFAULT_MS = 0.10
BENCH_NOISY_IQR_BUDGET_RATIO = 0.5


def _fmt_ms_pair(value: float, threshold: float) -> tuple[str, str]:
    """Format two ms values at 3 decimals, widening precision if rounding makes them look equal."""
    for places in (3, 4, 6):
        vs, ts = f"{value:.{places}f}", f"{threshold:.{places}f}"
        if vs != ts:
            return vs, ts
    return repr(value), repr(threshold)


def _bench_noise_warning(iqr_ms: float | None, budget_ms: float | None) -> str | None:
    """Return a noisy-host warning message when paired benchmark IQR is high relative to signal, else None.

    Uses 50% of `budget_ms` when a positive budget is supplied, or `BENCH_NOISY_IQR_DEFAULT_MS` (0.10 ms) otherwise.
    """
    if iqr_ms is None:
        return None
    if budget_ms is not None and budget_ms > 0:
        threshold = BENCH_NOISY_IQR_BUDGET_RATIO * budget_ms
        if iqr_ms > threshold:
            iqr_s, thr_s = _fmt_ms_pair(iqr_ms, threshold)
            return (
                f"high benchmark dispersion (IQR {iqr_s} ms > {thr_s} ms, "
                f"50% of {budget_ms:g} ms budget): host CPU load or hybrid P-core/E-core scheduling "
                f"may skew paired timings; consider re-running on an idle machine"
            )
        return None
    threshold = BENCH_NOISY_IQR_DEFAULT_MS
    if iqr_ms > threshold:
        iqr_s, thr_s = _fmt_ms_pair(iqr_ms, threshold)
        return (
            f"high benchmark dispersion (IQR {iqr_s} ms > {thr_s} ms): "
            f"host CPU load or hybrid P-core/E-core scheduling may skew paired timings; "
            f"consider re-running on an idle machine"
        )
    return None


def cmd_mod_bench(a) -> int:
    from .. import test_runner

    json_out = getattr(a, "json_out", False)
    if a.ticks < 1 or a.runs < 1:
        return _cli_err("mod bench: --ticks and --runs must be >= 1", json_out, code=2)
    mods = _mods_from(a, json_out)
    if mods is None:
        return 2
    overrides = _settings_from(a, json_out)
    if overrides is None:
        return 2
    if a.save and not os.path.isfile(a.save):
        return _cli_err(f"mod bench: save file not found: {a.save}", json_out)
    if a.seed is None:
        a.seed = test_runner.BENCH_SEED
    baseline = not a.no_baseline
    verbose = getattr(a, "verbose", False)
    diag_error = ""
    work = tempfile.mkdtemp(prefix="lab-bench-")
    try:
        bench_mods = _apply_settings(mods, overrides, work)
        kwargs: dict = {"disabled": _disabled(a), "seed": a.seed}
        if a.save is not None:
            kwargs["save"] = a.save
        if not baseline:
            kwargs["baseline"] = False
        if verbose:
            kwargs["verbose"] = True
        r = test_runner.benchmark_mod(bench_mods, a.ticks, a.runs, a.factorio, **kwargs)
        metric = r.delta_ms if baseline else r.ms_per_tick
        over = r.ok and a.budget_ms is not None and metric is not None and metric > a.budget_ms
        # When over budget and --verbose wasn't requested, run one fast diagnostic verbose round so agents
        # immediately see which Factorio subsystem (e.g. scriptUpdate vs entityUpdate) caused the regression.
        diag_subsystems = r.subsystem_deltas_ms if baseline else r.subsystems_ms
        if over and not verbose and diag_subsystems is None:
            diag_kwargs = {**kwargs, "verbose": True}
            diag = test_runner.benchmark_mod(bench_mods, a.ticks, 1, a.factorio, **diag_kwargs)
            if diag.ok:
                r.subsystems_ms = diag.subsystems_ms
                r.baseline_subsystems_ms = diag.baseline_subsystems_ms
                r.subsystem_deltas_ms = diag.subsystem_deltas_ms
                diag_subsystems = r.subsystem_deltas_ms if baseline else r.subsystems_ms
            else:
                diag_error = diag.reason or "diagnostic verbose benchmark failed"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not r.ok:
        if json_out:
            print(json.dumps({"ok": False, "mods": list(mods), "error": r.reason, "reason": r.reason}, indent=2))
            return 1
        print(f"bench failed: {r.reason}\n{r.tail()}")
        return 1
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write(f"### Mod UPS: {', '.join(mods)}\n\n")
            f.write(_md_row("ms/tick", "vanilla", "delta", "budget", "result") + "\n" + _md_row(*["---"] * 5) + "\n")
            f.write(_md_row(f"{r.ms_per_tick:.3f}",
                            f"{r.baseline_ms:.3f}" if r.baseline_ms is not None else "-",
                            f"{r.delta_ms:+.3f}" if r.delta_ms is not None else "-",
                            a.budget_ms if a.budget_ms is not None else "-", "FAIL" if over else "PASS") + "\n\n")
    top_subs = (
        test_runner.top_subsystem_deltas(diag_subsystems, limit=8, positive_only=over and not verbose)
        if diag_subsystems else []
    )
    noise_warning = _bench_noise_warning(r.iqr_ms, a.budget_ms) if baseline else None
    if json_out:
        payload: dict = {
            "ok": not over,
            "over_budget": bool(over),
            "mods": list(mods),
            "ms_per_tick": r.ms_per_tick,
            "baseline_ms": r.baseline_ms,
            "delta_ms": r.delta_ms,
            "deltas": r.deltas,
            "iqr_ms": r.iqr_ms,
            "min_delta_ms": r.min_delta_ms,
            "max_delta_ms": r.max_delta_ms,
            "budget_ms": a.budget_ms,
            "ticks": a.ticks,
            "runs": a.runs,
            "seed": None if a.save else a.seed,
            "save": os.path.abspath(a.save) if a.save else None,
            "noisy_host": bool(noise_warning),
        }
        if noise_warning:
            payload["warning"] = noise_warning
        if r.subsystems_ms is not None:
            payload["subsystems_ms"] = r.subsystems_ms
        if r.baseline_subsystems_ms is not None:
            payload["baseline_subsystems_ms"] = r.baseline_subsystems_ms
        if r.subsystem_deltas_ms is not None:
            payload["subsystem_deltas_ms"] = r.subsystem_deltas_ms
        if top_subs:
            payload["top_subsystems"] = [{"name": k, "ms": v} for k, v in top_subs]
        if diag_error:
            payload["diagnostic_error"] = diag_error
        print(json.dumps(payload, indent=2))
        return 1 if over else 0
    verdict = "" if a.budget_ms is None else (f"; OVER budget {a.budget_ms}" if over else f"; within budget {a.budget_ms}")
    where = f"save {os.path.basename(a.save)}" if a.save else f"seed {a.seed}"
    if baseline:
        iqr_s = f", IQR {r.iqr_ms:.3f}" if r.iqr_ms is not None else ""
        print(f"{', '.join(mods)}: {r.ms_per_tick:.3f} ms/tick, vanilla {r.baseline_ms:.3f}, delta {r.delta_ms:+.3f}{iqr_s} "
              f"(median of {a.runs} alternating rounds, {a.ticks} ticks, {where}){verdict}")
    else:
        print(f"{', '.join(mods)}: {r.ms_per_tick:.3f} ms/tick (no baseline; median of {a.runs} run(s), "
              f"{a.ticks} ticks, {where}){verdict}")
    if noise_warning:
        print(f"  WARNING: {noise_warning}")
    if top_subs:
        heading = "subsystem deltas (mod - vanilla):" if baseline else "top subsystems (ms/tick):"
        print(f"  {heading}")
        for name, val in top_subs:
            if baseline:
                mod_v = (r.subsystems_ms or {}).get(name)
                base_v = (r.baseline_subsystems_ms or {}).get(name)
                extra = f" (mod {mod_v:.3f}, vanilla {base_v:.3f})" if mod_v is not None and base_v is not None else ""
                print(f"    {name}: {val:+.3f} ms/tick{extra}")
            else:
                print(f"    {name}: {val:.3f} ms/tick")
    elif diag_error:
        print(f"  subsystem breakdown unavailable: {diag_error}")
    return 1 if over else 0


def register_mod_test(msub) -> None:
    factorio_parent = make_factorio_parent()
    p = msub.add_parser("test", parents=[factorio_parent], help="run every test scenario (and migration/upgrade/save tests) in a throwaway Factorio")
    common_mod_args(p)
    p.add_argument("--tests", help="folder of test-only scenarios (default: <dir>/lab-tests if it exists)")
    p.add_argument("--only", nargs="+", metavar="NAME", help="run only these tests")
    p.add_argument("--ticks", type=int, default=None, help="max ticks per test (default: test.json ticks or 3600)")
    p.add_argument("--added-later", action="store_true",
                   help="test adding the mod to an existing vanilla save (runs migrations / on_configuration_changed)")
    p.add_argument("--upgrade-from", metavar="DIR",
                   help="create a save with an older version of this mod at DIR, swap in <dir>, and run --test-save")
    p.add_argument("--save", metavar="FILE", help="run tests against an existing .zip save via --test-save")
    p.add_argument("--keep", action="store_true", help="keep each throwaway instance for inspection")
    p.add_argument("--summary", help="append a markdown results table here (e.g. $GITHUB_STEP_SUMMARY)")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_test)

    p = msub.add_parser("bench", parents=[factorio_parent], help="UPS cost over the same fixed-seed map (or --save) without your mod")
    common_mod_args(p)
    p.add_argument("--ticks", type=int, default=600)
    p.add_argument("--runs", type=int, default=3, help="alternating vanilla/mod rounds (median delta)")
    p.add_argument("--budget-ms", type=float, help="fail when the delta (or ms/tick with --no-baseline) exceeds this")
    p.add_argument("--seed", type=int, default=None, help="map seed (default: a fixed one)")
    p.add_argument("--save", metavar="FILE", help="benchmark an existing .zip save instead of a fresh map")
    p.add_argument("--no-baseline", action="store_true",
                   help="skip vanilla baseline runs (for saves that depend on your mod's entities)")
    p.add_argument("--verbose", action="store_true",
                   help="pass --benchmark-verbose all and report per-subsystem ms/tick breakdown")
    p.add_argument("--summary", help="append a markdown result here (e.g. $GITHUB_STEP_SUMMARY)")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_bench)
