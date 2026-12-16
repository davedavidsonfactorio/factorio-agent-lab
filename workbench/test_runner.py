"""Run Factorio 2.1 headless in a throwaway instance: scenario tests, UPS benchmarks, data-stage loads.

Every call gets its own temp dir with a config.ini (write-data inside it), a mods/ dir holding the staged
mod and a mod-list.json with the DLC mods off, so the user's saves, mods and settings are never touched
and runs can happen while the game is open.

Behaviour verified on Factorio 2.1.25 / 2.1.28:
  --test-scenario MOD/NAME --test-ticks N --test-arg S
      script.finish_test(true)  -> exit 0, log "Test passed at tick T"
      script.finish_test(false) -> exit 1, log "Test failed at tick T"
      Lua error                 -> exit 1
      N ticks without finishing -> exit 0 (!), log "Ran N ticks without the test finishing"
    so a pass needs exit 0 AND the "Test passed" line AND LAB-TEST passes >= 1 and fails == 0.
  --test-save FILE --test-ticks N --test-arg S
      same exit/pass contract as --test-scenario, loading an existing save (runs migrations and
      on_configuration_changed when newly enabled mods are present; script.test_arg is set throughout).
  --dump-data --check-unused-prototype-data
      dumps data.raw JSON and logs "Warning PrototypeLoader.cpp:...: Value ROOT.<path> was not used."
      for any unread prototype key (0 warnings on vanilla base 2.1.28).
  --scenario2map MOD/NAME  -> <write-data>/saves/MOD/NAME.zip (runs the scenario's on_init)
  --benchmark SAVE --benchmark-ticks N --benchmark-runs R  -> one "avg: X ms" line per run
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import tempfile
from dataclasses import dataclass, field

from common import factorio_root, BASELINE, DLC_MODS, HARNESS_MOD, HARNESS_NAME, MOD_NAME, find_factorio

_RESULT = re.compile(r"LAB-TEST (PASS|FAIL) (\S+) ?(.*)")
_DONE = re.compile(r"LAB-TEST DONE passes=(\d+) fails=(\d+)")
_PASSED = re.compile(r"Test passed at tick (\d+)")
_AVG = re.compile(r"avg:\s*([\d.]+)\s*ms")
STDOUT_MARK = "\n--- stdout ---\n"
_ERROR_LINE = re.compile(r"^.*\b(Error|error while|non-recoverable|Failed to load mods?)\b.*$", re.M)
# Fixed so the with-mod and without-mod maps are the same world, and runs compare across machines.
BENCH_SEED = 123456789


@dataclass
class Result:
    ok: bool = False
    reason: str = ""
    rc: int | None = None
    passes: list = field(default_factory=list)
    fails: list = field(default_factory=list)
    ms_per_tick: float | None = None
    log: str = ""
    dump: dict | None = None

    def tail(self, n: int = 40) -> str:
        return "\n".join(self.log.splitlines()[-n:])


class Instance:
    """A throwaway Factorio instance. Use as a context manager; `keep=True` leaves the dir for debugging.
    harness=True also enables the agent-lab-harness mod, so test.lua can require "__agent-lab-harness__.harness"."""

    def __init__(self, mods: dict[str, str], factorio: str | None = None, keep: bool = False,
                 disabled: list[str] | None = None, harness: bool = False):
        if harness and HARNESS_NAME not in mods:
            mods = {**mods, HARNESS_NAME: HARNESS_MOD}
        self.factorio = find_factorio(factorio)
        self.keep = keep
        self.work = tempfile.mkdtemp(prefix="lab-")
        self.data = os.path.join(self.work, "data")
        self.mods = os.path.join(self.work, "mods")
        os.makedirs(self.data)
        os.makedirs(self.mods)
        self._mod_names = list(mods)
        for name, src in mods.items():
            dst = os.path.join(self.mods, name)
            try:
                os.symlink(os.path.abspath(src), dst, target_is_directory=True)
            except OSError:  # Windows without Developer Mode: no symlink rights
                shutil.copytree(os.path.abspath(src), dst)
        self.set_enabled({m: True for m in mods}, disabled if disabled is not None else DLC_MODS)
        self.config = os.path.join(self.work, "config.ini")
        with open(self.config, "w") as f:
            # Explicit read-data: the placeholder __PATH__system-read-data__ means /usr/share/factorio on Linux
            # unless the install's config-path.cfg says otherwise, which a -c config does not inherit.
            f.write(f"[path]\nread-data={os.path.join(factorio_root(self.factorio), 'data')}\nwrite-data={self.data}\n")

    def set_enabled(self, enabled: dict[str, bool], disabled: list[str] | None = None) -> None:
        entries = [{"name": "base", "enabled": True}]
        entries += [{"name": m, "enabled": bool(e)} for m, e in enabled.items()]
        entries += [{"name": m, "enabled": False} for m in (DLC_MODS if disabled is None else disabled) if m not in enabled]
        with open(os.path.join(self.mods, "mod-list.json"), "w") as f:
            json.dump({"mods": entries}, f)

    def run(self, args: list[str], timeout: int = 600) -> tuple[int, str]:
        cmd = [self.factorio, "-c", self.config, "--mod-directory", self.mods, *args]
        rc, out = run_process(cmd, timeout=timeout)
        logf = os.path.join(self.data, "factorio-current.log")
        log = open(logf, errors="replace").read() if os.path.exists(logf) else ""
        return rc, log + STDOUT_MARK + out

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if not self.keep:
            shutil.rmtree(self.work, ignore_errors=True)


_FACTORIO_TS = re.compile(r"^\s*\d+\.\d+\s+")


def _kill_group(proc: subprocess.Popen, sig: int, hard: bool = False) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, sig)
            return
        except (OSError, ValueError):
            pass
        try:
            proc.send_signal(sig)
        except (OSError, ValueError):
            pass
        return
    # Windows: SIGINT is unsupported by Popen.send_signal; map to CTRL_BREAK_EVENT / terminate / kill.
    try:
        if hard:
            proc.kill()
        elif sig == signal.SIGINT and hasattr(signal, "CTRL_BREAK_EVENT"):
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
    except (OSError, ValueError):
        try:
            proc.kill()
        except OSError:
            pass


def run_process(cmd: list[str], timeout: int | None = 600, env: dict | None = None) -> tuple[int, str]:
    """Run a child command in its own process group with escalating SIGINT/SIGTERM/SIGKILL forwarding.

    After reaping the child and restoring prior handlers, re-raises KeyboardInterrupt on SIGINT
    and re-delivers SIGTERM so outer loops stop instead of starting the next run.
    """
    kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True, "env": env}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    proc: subprocess.Popen | None = None
    sig_count = [0]
    received_sig = [0]

    def _forward(signum, _frame):
        sig_count[0] += 1
        received_sig[0] = signum
        if proc is None:
            return
        if sig_count[0] == 1:
            _kill_group(proc, signum)
        elif sig_count[0] == 2:
            _kill_group(proc, signal.SIGTERM)
        else:
            _kill_group(proc, signal.SIGKILL if os.name == "posix" else signal.SIGTERM, hard=True)

    install_sigs = hasattr(signal, "SIGINT") and hasattr(signal, "SIGTERM")
    prev_int = signal.getsignal(signal.SIGINT) if install_sigs else None
    prev_term = signal.getsignal(signal.SIGTERM) if install_sigs else None
    if install_sigs:
        try:
            signal.signal(signal.SIGINT, _forward)
            signal.signal(signal.SIGTERM, _forward)
        except ValueError:  # non-main thread
            install_sigs = False

    result: tuple[int, str] | None = None
    try:
        if not received_sig[0]:
            proc = subprocess.Popen(cmd, **kwargs)
            if received_sig[0]:
                _kill_group(proc, received_sig[0])
            try:
                out, _ = proc.communicate(timeout=timeout if (timeout and timeout > 0) else None)
                result = (proc.returncode, out or "")
            except subprocess.TimeoutExpired:
                _kill_group(proc, signal.SIGTERM)
                try:
                    out, _ = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    _kill_group(proc, signal.SIGKILL if os.name == "posix" else signal.SIGTERM, hard=True)
                    out, _ = proc.communicate()
                result = (-1, f"TIMEOUT after {timeout}s\n{out or ''}")
    finally:
        if proc is not None and proc.poll() is None:
            _kill_group(proc, signal.SIGKILL if os.name == "posix" else signal.SIGTERM, hard=True)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if install_sigs:
            signal.signal(signal.SIGINT, prev_int if prev_int is not None else signal.SIG_DFL)
            signal.signal(signal.SIGTERM, prev_term if prev_term is not None else signal.SIG_DFL)

    if received_sig[0]:
        if received_sig[0] == signal.SIGINT:
            raise KeyboardInterrupt
        if os.name == "posix":
            os.kill(os.getpid(), received_sig[0])
        raise SystemExit(128 + received_sig[0])

    assert result is not None
    return result


def _first_error(log: str, max_follow: int = 6) -> str:
    """Return the first error line plus up to `max_follow` lines of Lua stack traceback."""
    stdout_sep = STDOUT_MARK.strip()
    lines = log.splitlines()
    for i, ln in enumerate(lines):
        if _ERROR_LINE.search(ln):
            chunk = [ln.strip()]
            for nxt in lines[i + 1:i + 1 + max_follow]:
                s_nxt = nxt.strip()
                if not s_nxt or s_nxt == stdout_sep:
                    break
                if _FACTORIO_TS.match(nxt) and not _ERROR_LINE.search(nxt):
                    break
                chunk.append(s_nxt)
            return "\n".join(chunk)
    return ""


def _logfile_part(log: str) -> str:
    """Factorio echoes its log to stdout; count results from the log file only, else from stdout."""
    head, sep, tail = log.partition(STDOUT_MARK)
    return head if head.strip() else tail


def parse_test(rc: int, log: str) -> Result:
    res = Result(rc=rc, log=log)
    for kind, name, detail in _RESULT.findall(_logfile_part(log)):
        (res.passes if kind == "PASS" else res.fails).append(name if kind == "PASS" else f"{name} {detail}".strip())
    passed_line = _PASSED.search(log) is not None
    finished_failed = "Test failed at tick" in log
    if res.fails:
        res.reason = f"{len(res.fails)} failed check(s)"
    elif finished_failed and not res.passes:
        res.reason = "no passing checks (a test must assert something)"
    elif rc != 0:
        res.reason = f"factorio exited {rc}: {_first_error(log) or 'see log'}"
    elif not passed_line:
        res.reason = "test never called harness.done() before --test-ticks ran out"
    elif not res.passes:
        res.reason = "no passing checks (a test must assert something)"
    else:
        res.ok = True
    return res


def test_scenario(mod_dir: str, slug: str, ticks: int = 600, factorio: str | None = None,
                  timeout: int = 600, keep: bool = False, mod_name: str = MOD_NAME,
                  extra_mods: dict[str, str] | None = None, disabled: list[str] | None = None) -> Result:
    """Run scenario `slug` of mod `mod_name` (default: the sandbox anthology) with --test-arg test until
    harness.done() or `ticks`. extra_mods are enabled alongside; the harness mod always is.
    disabled: mods to switch off (default: the DLC mods; pass [] to load Space Age and friends)."""
    mods = {mod_name: mod_dir, **(extra_mods or {})}
    with Instance(mods, factorio, keep=keep, disabled=disabled, harness=True) as inst:
        rc, log = inst.run(["--test-scenario", f"{mod_name}/{slug}", "--test-ticks", str(ticks),
                            "--test-arg", "test"], timeout)
        return parse_test(rc, log)


def benchmark_scenario(mod_dir: str, slug: str, ticks: int = 600, runs: int = 3, factorio: str | None = None,
                       timeout: int = 900, keep: bool = False) -> Result:
    """Phase 2: convert the scenario to a save (runs on_init) and benchmark it. ms_per_tick = median avg."""
    res = Result()
    with Instance({MOD_NAME: mod_dir}, factorio, keep=keep) as inst:
        rc, log = inst.run(["--scenario2map", f"{MOD_NAME}/{slug}"], timeout)
        save = os.path.join(inst.data, "saves", MOD_NAME, f"{slug}.zip")
        res.log, res.rc = log, rc
        if rc != 0 or not os.path.isfile(save):
            res.reason = f"--scenario2map failed (exit {rc}): {_first_error(log) or 'no save written'}"
            return res
        # One extra run, discarded: the first run in a fresh process carries warm-up cost.
        rc, log = inst.run(["--benchmark", save, "--benchmark-ticks", str(ticks), "--benchmark-runs", str(runs + 1)], timeout)
        res.log += "\n=== benchmark ===\n" + log
        res.rc = rc
        avgs = [float(x) for x in _AVG.findall(log)][1:]  # timings are printed to stdout only
        if rc != 0 or not avgs:
            res.reason = f"--benchmark failed (exit {rc}): {_first_error(log) or 'no timing output'}"
            return res
        res.ms_per_tick = statistics.median(avgs)
        res.ok = True
        return res


@dataclass
class PairedResult(Result):
    """benchmark_paired: ms_per_tick is the scenario's median, baseline_ms the baseline's, delta_ms the median
    of per-round (scenario - baseline) differences."""
    baseline_ms: float | None = None
    delta_ms: float | None = None


def _bench_save(inst: "Instance", save: str, ticks: int, timeout: int) -> tuple[float | None, str, int]:
    # Two runs, the first discarded: the first run in a fresh process carries warm-up cost.
    rc, log = inst.run(["--benchmark", save, "--benchmark-ticks", str(ticks), "--benchmark-runs", "2"], timeout)
    avgs = [float(x) for x in _AVG.findall(log)][1:]
    return (avgs[0] if rc == 0 and avgs else None), log, rc


def benchmark_paired(mod_dir: str, slug: str, ticks: int = 600, rounds: int = 3, factorio: str | None = None,
                     timeout: int = 900) -> PairedResult:
    """UPS cost of `slug` over the empty baseline, measured in alternating rounds in one instance.

    A single baseline taken once, before every scenario, drifts with machine load and warm-up (on a busy
    laptop the same empty map ranged 0.13 to 0.32 ms/tick), which made deltas negative and the budget loose.
    Alternating baseline and scenario and taking the median of the per-round differences cancels that drift.
    """
    res = PairedResult()
    with Instance({MOD_NAME: mod_dir}, factorio) as inst:
        saves = {}
        for name in (BASELINE, slug):
            rc, log = inst.run(["--scenario2map", f"{MOD_NAME}/{name}"], timeout)
            save = os.path.join(inst.data, "saves", MOD_NAME, f"{name}.zip")
            res.log += log
            if rc != 0 or not os.path.isfile(save):
                res.rc = rc
                res.reason = f"--scenario2map {name} failed (exit {rc}): {_first_error(log) or 'no save written'}"
                return res
            saves[name] = save
        base, scen, deltas = [], [], []
        for _ in range(max(1, rounds)):
            pair = []
            for name in (BASELINE, slug):
                ms, log, rc = _bench_save(inst, saves[name], ticks, timeout)
                res.log += f"\n=== benchmark {name} ===\n" + log
                if ms is None:
                    res.rc = rc
                    res.reason = f"--benchmark {name} failed (exit {rc}): {_first_error(log) or 'no timing output'}"
                    return res
                pair.append(ms)
            base.append(pair[0])
            scen.append(pair[1])
            deltas.append(pair[1] - pair[0])
        res.rc = 0
        res.baseline_ms = statistics.median(base)
        res.ms_per_tick = statistics.median(scen)
        res.delta_ms = statistics.median(deltas)
        res.ok = True
        return res


def test_save(mod_dirs: dict[str, str], save: str | None = None, ticks: int = 3600,
              factorio: str | None = None, timeout: int = 600, keep: bool = False,
              disabled: list[str] | None = None, added_later: list[str] | None = None,
              seed: int = BENCH_SEED, map_gen_settings: dict | None = None) -> Result:
    """Run --test-save with harness enabled and --test-arg test.

    When `save` is None, creates a fresh map first (with any `added_later` mods disabled, plus the harness
    disabled), then enables every mod in `mod_dirs` (and the harness) and runs --test-save on that save.
    Use this to test migrations, on_configuration_changed, and adding a mod to an existing save."""
    with Instance(mod_dirs, factorio, keep=keep, disabled=disabled, harness=True) as inst:
        create_log = ""
        if save is None:
            later = set(added_later or [])
            # Leave added_later mods and the harness off while creating the initial save.
            pre_enabled = {m: (m not in later) for m in mod_dirs}
            pre_enabled[HARNESS_NAME] = False
            inst.set_enabled(pre_enabled, disabled)
            save_path = os.path.join(inst.work, "base.zip")
            mgs = os.path.join(inst.work, "map-gen-settings.json")
            # Merge seed as default; an explicit "seed" inside map_gen_settings takes precedence.
            merged_mgs = {"seed": seed, **(map_gen_settings or {})}
            with open(mgs, "w", encoding="utf-8") as f:
                json.dump(merged_mgs, f)
            rc1, create_log = inst.run(["--create", save_path, "--map-gen-settings", mgs], timeout)
            if rc1 != 0 or not os.path.isfile(save_path):
                return Result(ok=False, rc=rc1, log=create_log,
                              reason=f"--create failed (exit {rc1}): {_first_error(create_log) or 'no save written'}")
            all_on = {m: True for m in mod_dirs}
            all_on[HARNESS_NAME] = True
            inst.set_enabled(all_on, disabled)
        else:
            save_path = os.path.abspath(save)
        rc, log = inst.run(["--test-save", save_path, "--test-ticks", str(ticks), "--test-arg", "test"], timeout)
        res = parse_test(rc, log)
        if create_log:
            res.log = "=== create ===\n" + create_log + "\n=== test-save ===\n" + res.log
        return res


def load_data_stage(mod_dirs: dict[str, str], factorio: str | None = None, timeout: int = 300,
                    disabled: list[str] | None = None, check_unused: bool = True) -> Result:
    """Load the data stage only (--dump-data). ok means every mod loaded; the parsed data.raw dump is in .dump.
    disabled: mods to switch off (default: the DLC mods; pass [] to load Space Age and friends).
    check_unused: pass --check-unused-prototype-data so typos and deprecated prototype keys are logged."""
    args = ["--dump-data"] + (["--check-unused-prototype-data"] if check_unused else [])
    with Instance(mod_dirs, factorio, disabled=disabled) as inst:
        rc, log = inst.run(args, timeout)
        dump = os.path.join(inst.data, "script-output", "data-raw-dump.json")
        res = Result(rc=rc, log=log, ok=rc == 0 and os.path.isfile(dump))
        if not res.ok:
            res.reason = _first_error(log) or f"exit {rc}"
        else:
            with open(dump, encoding="utf-8") as f:
                res.dump = json.load(f)
        return res


def run_mod(mod_dirs: dict[str, str], ticks: int = 0, runs: int = 1, factorio: str | None = None,
            map_gen_settings: dict | None = None, timeout: int = 600,
            disabled: list[str] | None = None, require_checks: bool = False) -> Result:
    """Load your own mods on a fresh map: --create a map with the mods enabled, then (ticks > 0) --benchmark
    it. Lines `LAB-TEST PASS/FAIL name` your mod logs are collected. ok means the mods loaded, the map was
    created and no check failed; with require_checks it also needs at least one passing check.
    disabled: mods to switch off (default: the DLC mods; pass [] for a Space Age mod).
    For tests and a UPS delta prefer `lab.py mod test` / `lab.py mod bench` (test_scenario, benchmark_mod)."""
    res = Result()
    with Instance(mod_dirs, factorio, disabled=disabled) as inst:
        save = os.path.join(inst.work, "t.zip")
        args = ["--create", save]
        if map_gen_settings is not None:
            mgs = os.path.join(inst.work, "map-gen-settings.json")
            with open(mgs, "w") as f:
                json.dump(map_gen_settings, f)
            args += ["--map-gen-settings", mgs]
        rc, log = inst.run(args, timeout)
        logs, rcs = [log], [rc]
        if os.path.exists(save) and ticks > 0:
            rc, log = inst.run(["--benchmark", save, "--benchmark-ticks", str(ticks), "--benchmark-runs", str(runs)], timeout)
            logs.append(log)
            rcs.append(rc)
            avgs = [float(x) for x in _AVG.findall(log)]
            if avgs:
                res.ms_per_tick = statistics.median(avgs)
        res.log = "\n=== phase ===\n".join(logs)
        res.rc = rcs[-1]
        for kind, name, detail in _RESULT.findall("\n".join(_logfile_part(x) for x in logs)):
            (res.passes if kind == "PASS" else res.fails).append(name if kind == "PASS" else f"{name} {detail}".strip())
        clean = os.path.exists(save) and all(r == 0 for r in rcs)
        res.ok = bool(clean and not res.fails and (res.passes or not require_checks))
        if clean and res.fails:
            res.reason = f"{len(res.fails)} failed check(s)"
        elif clean and not res.ok:
            res.reason = "no passing checks (require_checks: the mod must log at least one LAB-TEST PASS)"
        elif not res.ok:
            res.reason = _first_error(res.log) or f"exit codes {rcs}"
        return res


def benchmark_mod(mod_dirs: dict[str, str], ticks: int = 600, rounds: int = 3, factorio: str | None = None,
                  disabled: list[str] | None = None, seed: int = BENCH_SEED, timeout: int = 900,
                  save: str | None = None, baseline: bool = True) -> PairedResult:
    """UPS cost of your mods over vanilla: the same fixed-seed fresh map (or an existing `--save`) benchmarked
    once with the mods off (baseline) and once with them on, alternating per round like benchmark_paired.
    delta_ms is the median per-round difference. Pass baseline=False (with save) to time a save that requires
    your mod's entities and cannot be meaningfully compared without them.
    disabled: mods to switch off (default: the DLC mods; pass [] for a Space Age mod)."""
    res = PairedResult()
    off = {m: False for m in mod_dirs}
    on = {m: True for m in mod_dirs}
    with Instance(mod_dirs, factorio, disabled=disabled) as inst:
        saves = {}
        if save is not None:
            abs_save = os.path.abspath(save)
            saves["baseline"] = abs_save
            saves["mod"] = abs_save
        else:
            mgs = os.path.join(inst.work, "map-gen-settings.json")
            with open(mgs, "w") as f:
                json.dump({"seed": seed}, f)
            for name, enabled in (("baseline", off), ("mod", on)):
                if name == "baseline" and not baseline:
                    continue
                inst.set_enabled(enabled, disabled)
                save_path = os.path.join(inst.work, f"{name}.zip")
                rc, log = inst.run(["--create", save_path, "--map-gen-settings", mgs], timeout)
                res.log += f"\n=== create {name} ===\n" + log
                if rc != 0 or not os.path.isfile(save_path):
                    res.rc = rc
                    res.reason = f"--create {name} failed (exit {rc}): {_first_error(log) or 'no save written'}"
                    return res
                saves[name] = save_path
        base, mod, deltas = [], [], []
        for _ in range(max(1, rounds)):
            if baseline:
                pair = []
                for name, enabled in (("baseline", off), ("mod", on)):
                    inst.set_enabled(enabled, disabled)
                    ms, log, rc = _bench_save(inst, saves[name], ticks, timeout)
                    res.log += f"\n=== benchmark {name} ===\n" + log
                    if ms is None:
                        res.rc = rc
                        res.reason = f"--benchmark {name} failed (exit {rc}): {_first_error(log) or 'no timing output'}"
                        return res
                    pair.append(ms)
                base.append(pair[0])
                mod.append(pair[1])
                deltas.append(pair[1] - pair[0])
            else:
                inst.set_enabled(on, disabled)
                ms, log, rc = _bench_save(inst, saves["mod"], ticks, timeout)
                res.log += "\n=== benchmark mod ===\n" + log
                if ms is None:
                    res.rc = rc
                    res.reason = f"--benchmark mod failed (exit {rc}): {_first_error(log) or 'no timing output'}"
                    return res
                mod.append(ms)
        res.rc = 0
        res.baseline_ms = statistics.median(base) if base else None
        res.ms_per_tick = statistics.median(mod)
        res.delta_ms = statistics.median(deltas) if deltas else None
        res.ok = True
        return res
