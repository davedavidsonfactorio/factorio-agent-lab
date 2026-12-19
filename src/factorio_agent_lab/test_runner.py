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
  --benchmark-verbose all  -> per-run CSV blocks ("run N:", "tick,timestamp,wholeUpdate,...", "t0,...") in ns/tick
  --generate-map-preview PATH --map-preview-size N --map-gen-seed S --report-quantities P1,P2
      writes a PNG map preview and logs "<proto>: totalEntityCount=..., totalRichness=..., minRichness=..., avgRichness=..., maxRichness=..."
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field

from . import validator
from .common import factorio_root, BASELINE, DLC_MODS, HARNESS_MOD, HARNESS_NAME, MOD_NAME, SETTINGS_MOD_NAME, find_factorio

_RESULT = re.compile(r"LAB-TEST (PASS|FAIL) (\S+) ?(.*)")
_DONE = re.compile(r"LAB-TEST DONE passes=(\d+) fails=(\d+)")
_PASSED = re.compile(r"Test passed at tick (\d+)")
_AVG = re.compile(r"avg:\s*([\d.]+)\s*ms")
_QUANTITY = re.compile(
    r"^\s*\d+\.\d+\s+(\S+?):\s+totalEntityCount=(\d+),\s+totalRichness=(\d+),\s+"
    r"minRichness=(\d+),\s+avgRichness=([\d.]+),\s+maxRichness=(\d+)\s*$",
    re.M,
)
_VERBOSE_RUN_RE = re.compile(r"^run\s+(\d+):\s*$")
_UMBRELLA_SUBSYSTEMS = frozenset({"wholeUpdate", "gameUpdate", "latencyUpdate"})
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


def _validate_rel_path(rel_path: str) -> str:
    """Validate a relative path inside an injected mod directory (reject absolute, empty, null, or .. traversal)."""
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise ValueError(f"mod_files: invalid relative path {rel_path!r}")
    # Reject POSIX or Windows absolute paths and drive prefixes.
    if os.path.isabs(rel_path) or rel_path.startswith(("/", "\\")) or (len(rel_path) >= 2 and rel_path[1] == ":"):
        raise ValueError(f"mod_files: path must be relative, got {rel_path!r}")
    parts = re.split(r"[/\\]", rel_path)
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"mod_files: path must not contain empty, '.' or '..' segments: {rel_path!r}")
    return os.path.join(*parts)


def _copy_mod_safe(src: str, dst: str) -> None:
    """Copy a mod directory into `dst` without preserving symlinks, rejecting any symlink escaping `src`."""
    src_real = os.path.realpath(src)
    if not os.path.isdir(src_real):
        raise FileNotFoundError(f"mod directory not found: {src}")
    for root, dirs, files in os.walk(src_real, followlinks=False):
        for entry in (*dirs, *files):
            full = os.path.join(root, entry)
            if os.path.islink(full):
                target = os.path.realpath(full)
                try:
                    outside = os.path.commonpath([src_real, target]) != src_real
                except ValueError:
                    outside = True
                if outside:
                    raise ValueError(f"mod_files: refusing to copy symlink escaping mod directory: {full} -> {target}")
                if not os.path.exists(target):
                    raise ValueError(f"mod_files: refusing to copy broken symlink: {full}")
    shutil.copytree(src_real, dst, symlinks=False)


def _write_mod_files(mod_dst: str, files: dict[str, str]) -> None:
    """Write injected files into a copied throwaway mod directory, enforcing strict containment."""
    dst_real = os.path.realpath(mod_dst)
    for rel, content in files.items():
        if not isinstance(content, str):
            raise TypeError(f"mod_files: content for {rel!r} must be str, got {type(content).__name__}")
        safe_rel = _validate_rel_path(rel)
        target = os.path.realpath(os.path.join(dst_real, safe_rel))
        try:
            inside = os.path.commonpath([dst_real, target]) == dst_real and target != dst_real
        except ValueError:
            inside = False
        if not inside:
            raise ValueError(f"mod_files: resolved path escapes mod directory: {rel!r}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)


def _validate_mod_name(name: str) -> str:
    """Ensure a mod name is a single safe path component inside the throwaway mods/ directory."""
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ValueError(f"invalid mod name: {name!r}")
    if name in (".", "..") or "/" in name or "\\" in name or ":" in name or os.path.isabs(name):
        raise ValueError(f"mod name must be a single path component, got {name!r}")
    return name


def _mod_dest(mods_dir: str, name: str) -> str:
    safe_name = _validate_mod_name(name)
    mods_real = os.path.realpath(mods_dir)
    dst = os.path.join(mods_real, safe_name)
    # Check lexical parent containment without resolving a final symlink target.
    if os.path.dirname(os.path.abspath(dst)) != mods_real:
        raise ValueError(f"mod destination escapes mods directory: {name!r}")
    return dst


def _remove_mod_entry(path: str) -> None:
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def _validate_mod_spec(name: str, src: str, files: dict[str, str] | None = None) -> tuple[str, bool]:
    """Validate mod name, source path, and zip info.json BEFORE any filesystem mutation.

    Returns `(dest_entry_name, is_zip)` where `dest_entry_name` is a single validated filename inside mods/."""
    _validate_mod_name(name)
    if os.path.isfile(src):
        if not src.lower().endswith(".zip"):
            raise ValueError(f"mod source for '{name}' must be a directory or .zip archive, got file: {src}")
        if files:
            raise ValueError(f"mod_files: cannot inject files into zipped mod '{name}' ({src})")
        info = validator.read_info(src)
        info_name, version = validator.validate_zip_mod_metadata(info, f"zipped mod {src}", expected_name=name)
        _validate_mod_name(info_name)
        dest_name = f"{info_name}_{version}.zip"
        _validate_mod_name(dest_name)
        return dest_name, True
    if os.path.isdir(src):
        return name, False
    raise FileNotFoundError(f"mod source for '{name}' not found: {src}")


def _install_mod_entry(src: str, dst: str, files: dict[str, str] | None = None,
                       allow_replace: bool = False, *, is_zip: bool | None = None) -> None:
    zip_mode = (os.path.isfile(src) and src.lower().endswith(".zip")) if is_zip is None else bool(is_zip)
    if zip_mode and files:
        raise ValueError(f"mod_files: cannot inject files into zipped mod ({src})")
    if os.path.lexists(dst):
        if not allow_replace:
            raise FileExistsError(f"refusing to overwrite existing mod entry: {dst}")
        _remove_mod_entry(dst)
    if zip_mode:
        abs_src = os.path.abspath(src)
        try:
            os.symlink(abs_src, dst, target_is_directory=False)
        except OSError:  # Windows without Developer Mode: no symlink rights
            shutil.copy2(abs_src, dst)
        return
    if files:
        _copy_mod_safe(src, dst)
        _write_mod_files(dst, files)
        return
    try:
        os.symlink(os.path.abspath(src), dst, target_is_directory=True)
    except OSError:  # Windows without Developer Mode: no symlink rights
        shutil.copytree(os.path.abspath(src), dst)


class Instance:
    """A throwaway Factorio instance. Use as a context manager; `keep=True` leaves the dir for debugging.
    harness=True also enables the agent-lab-harness mod, so test.lua can require "__agent-lab-harness__.harness"."""

    def __init__(self, mods: dict[str, str], factorio: str | None = None, keep: bool = False,
                 disabled: list[str] | None = None, harness: bool = False,
                 mod_files: dict[str, dict[str, str]] | None = None):
        if harness and HARNESS_NAME not in mods:
            mods = {**mods, HARNESS_NAME: HARNESS_MOD}
        for name in mods:
            _validate_mod_name(name)
        if mod_files:
            unknown = sorted(set(mod_files) - set(mods))
            if unknown:
                raise ValueError(f"mod_files references unknown mod(s): {', '.join(unknown)}")
        prepared: list[tuple[str, str, str, bool]] = []
        for name, src in mods.items():
            dest_name, is_zip = _validate_mod_spec(name, src, (mod_files or {}).get(name))
            prepared.append((name, src, dest_name, is_zip))
        self.factorio = find_factorio(factorio)
        self.keep = keep
        self.work = tempfile.mkdtemp(prefix="lab-")
        self.data = os.path.join(self.work, "data")
        self.mods = os.path.join(self.work, "mods")
        os.makedirs(self.data)
        os.makedirs(self.mods)
        self._mod_names = list(mods)
        self._staged_paths: dict[str, str] = {}
        try:
            for name, src, dest_name, is_zip in prepared:
                dst = _mod_dest(self.mods, dest_name)
                _install_mod_entry(src, dst, (mod_files or {}).get(name), allow_replace=False, is_zip=is_zip)
                self._staged_paths[name] = dst
        except Exception:
            if not self.keep:
                shutil.rmtree(self.work, ignore_errors=True)
            raise
        self.set_enabled({m: True for m in mods}, disabled if disabled is not None else DLC_MODS)
        self.config = os.path.join(self.work, "config.ini")
        with open(self.config, "w", encoding="utf-8") as f:
            # Explicit read-data: the placeholder __PATH__system-read-data__ means /usr/share/factorio on Linux
            # unless the install's config-path.cfg says otherwise, which a -c config does not inherit.
            f.write(f"[path]\nread-data={os.path.join(factorio_root(self.factorio), 'data')}\nwrite-data={self.data}\n")

    def swap_mod(self, name: str, src: str, files: dict[str, str] | None = None) -> None:
        """Replace or add `name` inside this throwaway mods/ directory without modifying any source checkout.

        Validates replacement metadata before mutating any existing entry, moves any prior entry (same
        path or different dir/zip version) to a backup before publishing, and restores the backup if
        publication fails so two versions are never left installed simultaneously."""
        dest_name, is_zip = _validate_mod_spec(name, src, files)
        dst = _mod_dest(self.mods, dest_name)
        old_dst = self._staged_paths.get(name)
        mods_real = os.path.realpath(self.mods)
        stage_path = os.path.join(mods_real, f".lab-stage-{uuid.uuid4().hex}")
        try:
            _install_mod_entry(src, stage_path, files, allow_replace=False, is_zip=is_zip)
        except Exception:
            if os.path.lexists(stage_path):
                _remove_mod_entry(stage_path)
            raise

        # Move both any colliding `dst` and any distinct `old_dst` (e.g. dir<->zip or zip version bump)
        # to temporary backups BEFORE publishing `stage_path -> dst`.
        backups: list[tuple[str, str]] = []  # (original_path, backup_path)
        to_backup: list[str] = []
        if os.path.lexists(dst):
            to_backup.append(dst)
        if old_dst and os.path.abspath(old_dst) != os.path.abspath(dst) and os.path.lexists(old_dst):
            to_backup.append(old_dst)

        def _restore_backups() -> None:
            for orig, bak in reversed(backups):
                if os.path.lexists(bak) and not os.path.lexists(orig):
                    os.rename(bak, orig)

        try:
            for orig in to_backup:
                bak = os.path.join(mods_real, f".lab-backup-{uuid.uuid4().hex}")
                os.rename(orig, bak)
                backups.append((orig, bak))
            os.rename(stage_path, dst)
        except Exception:
            try:
                _restore_backups()
            finally:
                if os.path.lexists(stage_path):
                    try:
                        _remove_mod_entry(stage_path)
                    except OSError:
                        pass
            raise

        self._staged_paths[name] = dst
        if name not in self._mod_names:
            self._mod_names.append(name)

        # Best-effort cleanup of dot-prefixed backup entries after atomic swap; never leave two live versions.
        for _, bak in backups:
            if os.path.lexists(bak):
                try:
                    _remove_mod_entry(bak)
                except OSError:
                    pass

    def set_enabled(self, enabled: dict[str, bool], disabled: list[str] | None = None) -> None:
        entries = [{"name": "base", "enabled": True}]
        entries += [{"name": m, "enabled": bool(e)} for m, e in enabled.items()]
        entries += [{"name": m, "enabled": False} for m in (DLC_MODS if disabled is None else disabled) if m not in enabled]
        with open(os.path.join(self.mods, "mod-list.json"), "w", encoding="utf-8") as f:
            json.dump({"mods": entries}, f)

    def run(self, args: list[str], timeout: int = 600) -> tuple[int, str]:
        cmd = [self.factorio, "-c", self.config, "--mod-directory", self.mods, *args]
        rc, out = run_process(cmd, timeout=timeout)
        logf = os.path.join(self.data, "factorio-current.log")
        log = open(logf, encoding="utf-8", errors="replace").read() if os.path.exists(logf) else ""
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


_ERROR_CONT_LINE = re.compile(
    r"^(?:Error\b|stack traceback:|Lua[A-Za-z0-9_]*\b|attempt to\b|__[^_\s]+__/|\[C\]:)"
)


def _first_error(log: str, max_follow: int = 12) -> str:
    """Return the first error line plus up to `max_follow` lines of Lua stack traceback.

    Factorio separates the header (`Error: The mod ... caused a non-recoverable error.` /
    `Please report this error to the mod author.`) from `Error while running event ...` and
    `stack traceback:` with a single blank line; bridge that blank line only when the next
    non-blank line is a recognizable error or Lua traceback continuation."""
    stdout_sep = STDOUT_MARK.strip()
    lines = log.splitlines()
    n = len(lines)
    for i, ln in enumerate(lines):
        if _ERROR_LINE.search(ln):
            chunk = [ln.strip()]
            j = i + 1
            while j < n and len(chunk) <= max_follow:
                nxt = lines[j]
                s_nxt = nxt.strip()
                if s_nxt == stdout_sep:
                    break
                if not s_nxt:
                    # Bridge at most one blank line when followed by an error/traceback continuation.
                    if j + 1 < n:
                        peek = lines[j + 1]
                        s_peek = peek.strip()
                        if s_peek and s_peek != stdout_sep and (
                            _ERROR_LINE.search(peek) or _ERROR_CONT_LINE.match(s_peek)
                        ):
                            j += 1
                            continue
                    break
                if _FACTORIO_TS.match(nxt) and not _ERROR_LINE.search(nxt):
                    break
                chunk.append(s_nxt)
                j += 1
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
    """Paired benchmark result: ms_per_tick is the target/config-B median, baseline_ms the baseline/config-A
    median, delta_ms the median of per-pair (target - baseline) differences, plus dispersion and optional
    --benchmark-verbose subsystem breakdowns (ms/tick)."""
    baseline_ms: float | None = None
    delta_ms: float | None = None
    deltas: list[float] = field(default_factory=list)
    iqr_ms: float | None = None
    min_delta_ms: float | None = None
    max_delta_ms: float | None = None
    subsystems_ms: dict[str, float] | None = None
    baseline_subsystems_ms: dict[str, float] | None = None
    subsystem_deltas_ms: dict[str, float] | None = None


@dataclass
class PreviewResult(Result):
    """Mapgen preview result: PNG path and optional --report-quantities stats per entity prototype."""
    out_path: str = ""
    quantities: dict[str, dict[str, int | float]] = field(default_factory=dict)


def _dispersion(deltas: list[float]) -> tuple[float | None, float | None, float | None]:
    """Return (iqr_ms, min_delta_ms, max_delta_ms) for a list of paired deltas."""
    if not deltas:
        return None, None, None
    s = sorted(deltas)
    lo, hi = s[0], s[-1]
    if len(s) == 1:
        return 0.0, lo, hi
    # Inclusive quartiles work cleanly for small sample sizes (n >= 2) as well as larger ones.
    q1, _, q3 = statistics.quantiles(s, n=4, method="inclusive")
    return q3 - q1, lo, hi


def parse_verbose_timings(log: str, expected_ticks: int | None = None) -> list[dict[str, float] | None]:
    """Parse Factorio `--benchmark-verbose` stdout CSV blocks into per-run subsystem mean ms/tick dicts.

    Factorio logs each run as `run N:` followed by a header (`tick,timestamp,wholeUpdate,...`) and `t<k>,...`
    rows whose values are nanoseconds per tick. `tick` and `timestamp` are excluded.
    A run block with malformed rows, zero subsystem columns, or (when expected_ticks is set) a row count
    other than expected_ticks is recorded as None so callers cannot silently accept truncated profiling data.
    """
    _, sep, tail = log.partition(STDOUT_MARK)
    text = tail if sep else log
    runs: list[dict[str, float] | None] = []
    in_run = False
    cols: list[str] | None = None
    totals: list[float] | None = None
    count = 0
    malformed = False

    def _flush() -> None:
        nonlocal in_run, cols, totals, count, malformed
        if not in_run and cols is None:
            return
        if cols and totals is not None and count > 0 and not malformed:
            sub_map = {
                name: (total / count) / 1_000_000.0
                for name, total in zip(cols, totals)
                if name not in ("tick", "timestamp")
            }
            ticks_ok = expected_ticks is None or count == expected_ticks
            runs.append(sub_map if (sub_map and ticks_ok) else None)
        else:
            runs.append(None)
        in_run = False
        cols = None
        totals = None
        count = 0
        malformed = False

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _VERBOSE_RUN_RE.match(line):
            _flush()
            in_run = True
            continue
        if line.startswith("tick,"):
            if cols is not None:
                _flush()
            in_run = True
            cols = [c.strip() for c in line.split(",") if c.strip()]
            totals = [0.0] * len(cols)
            count = 0
            malformed = False
            continue
        if cols is not None and totals is not None and line.startswith("t") and "," in line:
            parts = line.split(",")
            if parts[0][1:].isdigit():
                if len(parts) < len(cols):
                    malformed = True
                    continue
                try:
                    vals = [float(parts[i]) for i in range(1, len(cols))]
                except ValueError:
                    malformed = True
                    continue
                for idx, val in enumerate(vals, start=1):
                    totals[idx] += val
                count += 1
                continue
        if in_run or cols is not None:
            _flush()
    _flush()
    return runs


def top_subsystem_deltas(deltas: dict[str, float], limit: int = 8,
                         min_abs_ms: float = 0.0005, positive_only: bool = False) -> list[tuple[str, float]]:
    """Return top non-umbrella subsystem entries sorted by magnitude (or positive value when positive_only)."""
    items = [
        (k, v) for k, v in deltas.items()
        if k not in _UMBRELLA_SUBSYSTEMS and (v >= min_abs_ms if positive_only else abs(v) >= min_abs_ms)
    ]
    items.sort(key=(lambda kv: kv[1]) if positive_only else (lambda kv: abs(kv[1])), reverse=True)
    return items[:limit]


def _median_subsystem_maps(maps: list[dict[str, float]]) -> dict[str, float] | None:
    if not maps:
        return None
    keys = sorted({k for m in maps for k in m})
    return {k: statistics.median(m[k] for m in maps if k in m) for k in keys}


def parse_quantities(log: str) -> dict[str, dict[str, int | float]]:
    """Parse Factorio `--report-quantities` log lines into `{proto_name: {count, total_richness, ...}}`."""
    out: dict[str, dict[str, int | float]] = {}
    for m in _QUANTITY.finditer(_logfile_part(log)):
        name = m.group(1)
        out[name] = {
            "count": int(m.group(2)),
            "total_richness": int(m.group(3)),
            "min_richness": int(m.group(4)),
            "avg_richness": float(m.group(5)),
            "max_richness": int(m.group(6)),
        }
    return out


def _bench_save(inst: "Instance", save: str, ticks: int, timeout: int) -> tuple[float | None, str, int]:
    # Two runs, the first discarded: the first run in a fresh process carries warm-up cost.
    rc, log = inst.run(["--benchmark", save, "--benchmark-ticks", str(ticks), "--benchmark-runs", "2"], timeout)
    avgs = [float(x) for x in _AVG.findall(log)][1:]
    return (avgs[0] if rc == 0 and avgs else None), log, rc


def _bench_save_verbose(inst: "Instance", save: str, ticks: int, timeout: int,
                        verbose_metrics: str = "all") -> tuple[float | None, dict[str, float] | None, str, int]:
    rc, log = inst.run(["--benchmark", save, "--benchmark-ticks", str(ticks), "--benchmark-runs", "2",
                        "--benchmark-verbose", verbose_metrics], timeout)
    avgs = [float(x) for x in _AVG.findall(log)][1:]
    vruns = parse_verbose_timings(log, expected_ticks=ticks)[1:]
    ms = avgs[0] if rc == 0 and avgs else None
    subs = vruns[0] if (rc == 0 and ms is not None and vruns and vruns[0] is not None) else None
    return ms, subs, log, rc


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
        res.deltas = deltas
        res.delta_ms = statistics.median(deltas)
        res.iqr_ms, res.min_delta_ms, res.max_delta_ms = _dispersion(deltas)
        res.ok = True
        return res


def test_save(mod_dirs: dict[str, str], save: str | None = None, ticks: int = 3600,
              factorio: str | None = None, timeout: int = 600, keep: bool = False,
              disabled: list[str] | None = None, added_later: list[str] | None = None,
              seed: int = BENCH_SEED, map_gen_settings: dict | None = None,
              phase2_mods: dict[str, str] | None = None) -> Result:
    """Run --test-save with harness enabled and --test-arg test.

    When `save` is None, creates a fresh map first (with any `added_later` mods disabled, plus the harness
    disabled), optionally swaps in `phase2_mods` (for v1 -> v2 upgrade tests), then enables every mod and
    the harness and runs --test-save on that save. Use this to test migrations, on_configuration_changed,
    version upgrades, and adding a mod to an existing save."""
    if save is not None and phase2_mods:
        raise ValueError("test_save: phase2_mods cannot be used with an existing save")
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
            all_names = list(mod_dirs)
            for pname, psrc in (phase2_mods or {}).items():
                inst.swap_mod(pname, psrc)
                if pname not in all_names:
                    all_names.append(pname)
            all_on = {m: True for m in all_names}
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
            disabled: list[str] | None = None, require_checks: bool = False,
            player: bool = False, added_later: list[str] | None = None,
            phase2_mods: dict[str, str] | None = None,
            mod_files: dict[str, dict[str, str]] | None = None,
            result_prefix: str = "LAB-TEST", harness: bool = False,
            require_finish: bool | None = None, keep: bool = False) -> Result:
    """Load your own mods on a fresh map: --create a map, then (ticks > 0) run Phase 2 via --benchmark
    (or --test-save when player=True so game.players[1] joins and on_player_created / GUI work).

    Optional overhaul-mod hooks:
      player:         run Phase 2 with --test-save --test-ticks N --test-arg test instead of --benchmark
      added_later:    mods kept disabled during --create and enabled before Phase 2 (on_configuration_changed)
      phase2_mods:    {name: dir} swapped into the throwaway mods/ dir between --create and Phase 2 (upgrades)
      mod_files:      {name: {rel_path: text}} written into a safe copy of that mod in the throwaway instance
      result_prefix:  log marker prefix (default "LAB-TEST") for "<PREFIX> PASS/FAIL <name> [detail]" lines
      harness:        enable agent-lab-harness alongside your mods (default False)
      require_finish: require Factorio's "Test passed at tick" marker in Phase 2 (defaults to True when
                      player=True so timed-out tests cannot falsely pass; pass require_finish=False for
                      fixed-duration player runs that do not call script.finish_test)
    """
    if not result_prefix or not result_prefix.strip():
        raise ValueError("run_mod: result_prefix must be a non-empty string")
    if ticks < 0:
        raise ValueError("run_mod: ticks must be >= 0")
    if require_finish and not player:
        raise ValueError("run_mod: require_finish requires player=True")
    if (player or added_later or phase2_mods) and ticks <= 0:
        raise ValueError("run_mod: player, added_later, and phase2_mods require ticks > 0")
    later = set(added_later or [])
    unknown_later = sorted(later - set(mod_dirs))
    if unknown_later:
        raise ValueError(f"run_mod: added_later references unknown mod(s): {', '.join(unknown_later)}")
    if mod_files:
        all_known = set(mod_dirs) | set(phase2_mods or {})
        unknown_files = sorted(set(mod_files) - all_known)
        if unknown_files:
            raise ValueError(f"run_mod: mod_files references unknown mod(s): {', '.join(unknown_files)}")

    enforce_finish = bool(player) if require_finish is None else bool(require_finish)
    phase1_files = {k: v for k, v in (mod_files or {}).items() if k in mod_dirs} or None
    result_re = _RESULT if result_prefix == "LAB-TEST" else re.compile(
        rf"{re.escape(result_prefix)} (PASS|FAIL) (\S+) ?(.*)"
    )
    res = Result()
    phase2_log = ""
    with Instance(mod_dirs, factorio, keep=keep, disabled=disabled, harness=harness,
                  mod_files=phase1_files) as inst:
        if later:
            pre_enabled = {m: (m not in later) for m in mod_dirs}
            if harness:
                pre_enabled[HARNESS_NAME] = True
            inst.set_enabled(pre_enabled, disabled)
        save = os.path.join(inst.work, "t.zip")
        args = ["--create", save]
        if map_gen_settings is not None:
            mgs = os.path.join(inst.work, "map-gen-settings.json")
            with open(mgs, "w", encoding="utf-8") as f:
                json.dump(map_gen_settings, f)
            args += ["--map-gen-settings", mgs]
        rc, log = inst.run(args, timeout)
        logs, rcs = [log], [rc]
        if os.path.exists(save) and rc == 0 and ticks > 0:
            if phase2_mods:
                for pname, psrc in phase2_mods.items():
                    inst.swap_mod(pname, psrc, (mod_files or {}).get(pname))
            if later or phase2_mods:
                all_names = list(dict.fromkeys([*mod_dirs, *(phase2_mods or {})]))
                post_enabled = {m: True for m in all_names}
                if harness:
                    post_enabled[HARNESS_NAME] = True
                inst.set_enabled(post_enabled, disabled)
            if player:
                rc, log = inst.run(["--test-save", save, "--test-ticks", str(ticks), "--test-arg", "test"], timeout)
                phase2_log = log
            else:
                rc, log = inst.run(["--benchmark", save, "--benchmark-ticks", str(ticks),
                                    "--benchmark-runs", str(runs)], timeout)
                phase2_log = log
                avgs = [float(x) for x in _AVG.findall(log)]
                if avgs:
                    res.ms_per_tick = statistics.median(avgs)
            logs.append(log)
            rcs.append(rc)
        res.log = "\n=== phase ===\n".join(logs)
        res.rc = rcs[-1]
        for kind, name, detail in result_re.findall("\n".join(_logfile_part(x) for x in logs)):
            (res.passes if kind == "PASS" else res.fails).append(name if kind == "PASS" else f"{name} {detail}".strip())
        clean = os.path.exists(save) and all(r == 0 for r in rcs)
        finish_ok = (not enforce_finish) or (_PASSED.search(phase2_log) is not None)
        res.ok = bool(clean and finish_ok and not res.fails and (res.passes or not require_checks))
        if clean and res.fails:
            res.reason = f"{len(res.fails)} failed check(s)"
        elif clean and not finish_ok:
            res.reason = "test never called script.finish_test(true) before --test-ticks ran out"
        elif clean and not res.ok:
            res.reason = f"no passing checks (require_checks: the mod must log at least one {result_prefix} PASS)"
        elif not res.ok:
            res.reason = _first_error(res.log) or f"exit codes {rcs}"
        return res


def benchmark_mod(mod_dirs: dict[str, str], ticks: int = 600, rounds: int = 3, factorio: str | None = None,
                  disabled: list[str] | None = None, seed: int = BENCH_SEED, timeout: int = 900,
                  save: str | None = None, baseline: bool = True, verbose: bool = False) -> PairedResult:
    """UPS cost of your mods over vanilla: the same fixed-seed fresh map (or an existing `--save`) benchmarked
    once with the mods off (baseline) and once with them on, alternating per round like benchmark_paired.
    delta_ms is the median per-round difference. Pass baseline=False (with save) to time a save that requires
    your mod's entities and cannot be meaningfully compared without them.
    verbose=True passes `--benchmark-verbose all` and populates subsystems_ms / subsystem_deltas_ms.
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
            with open(mgs, "w", encoding="utf-8") as f:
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
        base_subs: list[dict[str, float]] = []
        mod_subs: list[dict[str, float]] = []
        sub_deltas: list[dict[str, float]] = []
        for _ in range(max(1, rounds)):
            if baseline:
                pair = []
                pair_subs: list[dict[str, float] | None] = []
                for name, enabled in (("baseline", off), ("mod", on)):
                    inst.set_enabled(enabled, disabled)
                    if verbose:
                        ms, subs, log, rc = _bench_save_verbose(inst, saves[name], ticks, timeout)
                    else:
                        ms, log, rc = _bench_save(inst, saves[name], ticks, timeout)
                        subs = None
                    res.log += f"\n=== benchmark {name} ===\n" + log
                    if ms is None or (verbose and subs is None):
                        res.rc = rc
                        what = "no verbose timing output" if (verbose and ms is not None) else "no timing output"
                        res.reason = f"--benchmark {name} failed (exit {rc}): {_first_error(log) or what}"
                        return res
                    pair.append(ms)
                    pair_subs.append(subs)
                base.append(pair[0])
                mod.append(pair[1])
                deltas.append(pair[1] - pair[0])
                if verbose:
                    assert pair_subs[0] is not None and pair_subs[1] is not None
                    base_subs.append(pair_subs[0])
                    mod_subs.append(pair_subs[1])
                    keys = set(pair_subs[0]) | set(pair_subs[1])
                    sub_deltas.append({k: pair_subs[1].get(k, 0.0) - pair_subs[0].get(k, 0.0) for k in keys})
            else:
                inst.set_enabled(on, disabled)
                if verbose:
                    ms, subs, log, rc = _bench_save_verbose(inst, saves["mod"], ticks, timeout)
                else:
                    ms, log, rc = _bench_save(inst, saves["mod"], ticks, timeout)
                    subs = None
                res.log += "\n=== benchmark mod ===\n" + log
                if ms is None or (verbose and subs is None):
                    res.rc = rc
                    what = "no verbose timing output" if (verbose and ms is not None) else "no timing output"
                    res.reason = f"--benchmark mod failed (exit {rc}): {_first_error(log) or what}"
                    return res
                mod.append(ms)
                if verbose:
                    assert subs is not None
                    mod_subs.append(subs)
        res.rc = 0
        res.baseline_ms = statistics.median(base) if base else None
        res.ms_per_tick = statistics.median(mod)
        res.deltas = deltas
        res.delta_ms = statistics.median(deltas) if deltas else None
        res.iqr_ms, res.min_delta_ms, res.max_delta_ms = _dispersion(deltas)
        if verbose:
            res.baseline_subsystems_ms = _median_subsystem_maps(base_subs)
            res.subsystems_ms = _median_subsystem_maps(mod_subs)
            res.subsystem_deltas_ms = _median_subsystem_maps(sub_deltas)
        res.ok = True
        return res


def benchmark_configs(mod_dirs: dict[str, str], *, config_a: dict | None = None, config_b: dict | None = None,
                      ticks: int = 600, blocks: int = 2, factorio: str | None = None,
                      disabled: list[str] | None = None, seed: int = BENCH_SEED,
                      map_gen_settings: dict | None = None, save: str | None = None,
                      timeout: int = 900, verbose: bool = False) -> PairedResult:
    """Balanced AB/BA paired benchmark comparing two configs (config_a = baseline, config_b = target).

    Each block executes one AB pair followed by one BA pair (2 * blocks measured pairs total), discarding
    a warm-up run on every invocation. This cancels both linear drift and order/thermal bias.

    config_a / config_b are optional dicts with any subset of:
      mod_dirs:   extra or overridden {mod_name: dir}
      mod_files:  {mod_name: {rel_path: text}} injected into a safe throwaway copy
      settings:   {setting_name: value} applied via agent-lab-settings
      disabled:   override disabled mods list
      save:       per-config existing save path (defaults to shared `save`, or --create with identical mapgen)
    """
    if blocks < 1 or isinstance(blocks, bool):
        raise ValueError("benchmark_configs: blocks must be an integer >= 1")
    cfg_a = dict(config_a or {})
    cfg_b = dict(config_b or {})
    res = PairedResult()

    def _prepare(label: str, cfg: dict, stack: contextlib.ExitStack) -> tuple[Instance, str] | None:
        mods = {**mod_dirs, **(cfg.get("mod_dirs") or {})}
        cfg_disabled = cfg["disabled"] if "disabled" in cfg else disabled
        settings_overrides = cfg.get("settings")
        if settings_overrides:
            import own_mod
            swork = tempfile.mkdtemp(prefix=f"lab-cfg-{label}-")
            stack.callback(shutil.rmtree, swork, True)
            smod = own_mod.make_settings_mod(settings_overrides, swork, list(mods))
            mods = {**mods, SETTINGS_MOD_NAME: smod}
        inst = stack.enter_context(
            Instance(mods, factorio, disabled=cfg_disabled, mod_files=cfg.get("mod_files"))
        )
        cfg_save = cfg.get("save") or save
        if cfg_save is not None:
            return inst, os.path.abspath(cfg_save)
        mgs_path = os.path.join(inst.work, "map-gen-settings.json")
        merged_mgs = {"seed": seed, **(map_gen_settings or {})}
        with open(mgs_path, "w", encoding="utf-8") as f:
            json.dump(merged_mgs, f)
        save_path = os.path.join(inst.work, f"cfg-{label}.zip")
        rc, log = inst.run(["--create", save_path, "--map-gen-settings", mgs_path], timeout)
        res.log += f"\n=== create {label} ===\n" + log
        if rc != 0 or not os.path.isfile(save_path):
            res.rc = rc
            res.reason = f"--create {label} failed (exit {rc}): {_first_error(log) or 'no save written'}"
            return None
        return inst, save_path

    with contextlib.ExitStack() as stack:
        prep_a = _prepare("a", cfg_a, stack)
        if prep_a is None:
            return res
        prep_b = _prepare("b", cfg_b, stack)
        if prep_b is None:
            return res
        inst_a, save_a = prep_a
        inst_b, save_b = prep_b
        endpoints = {"a": (inst_a, save_a), "b": (inst_b, save_b)}

        a_vals, b_vals, deltas = [], [], []
        a_subs: list[dict[str, float]] = []
        b_subs: list[dict[str, float]] = []
        sub_deltas: list[dict[str, float]] = []

        # Strictly balanced AB, BA schedule per block.
        schedule = [("a", "b"), ("b", "a")] * blocks
        for first, second in schedule:
            pair_ms: dict[str, float] = {}
            pair_sub: dict[str, dict[str, float] | None] = {}
            for tag in (first, second):
                inst, spath = endpoints[tag]
                if verbose:
                    ms, subs, log, rc = _bench_save_verbose(inst, spath, ticks, timeout)
                else:
                    ms, log, rc = _bench_save(inst, spath, ticks, timeout)
                    subs = None
                res.log += f"\n=== benchmark {tag} ===\n" + log
                if ms is None or (verbose and subs is None):
                    res.rc = rc
                    what = "no verbose timing output" if (verbose and ms is not None) else "no timing output"
                    res.reason = f"--benchmark {tag} failed (exit {rc}): {_first_error(log) or what}"
                    return res
                pair_ms[tag] = ms
                pair_sub[tag] = subs
            a_vals.append(pair_ms["a"])
            b_vals.append(pair_ms["b"])
            deltas.append(pair_ms["b"] - pair_ms["a"])
            if verbose:
                assert pair_sub["a"] is not None and pair_sub["b"] is not None
                a_subs.append(pair_sub["a"])
                b_subs.append(pair_sub["b"])
                keys = set(pair_sub["a"]) | set(pair_sub["b"])
                sub_deltas.append({k: pair_sub["b"].get(k, 0.0) - pair_sub["a"].get(k, 0.0) for k in keys})

        res.rc = 0
        res.baseline_ms = statistics.median(a_vals)
        res.ms_per_tick = statistics.median(b_vals)
        res.deltas = deltas
        res.delta_ms = statistics.median(deltas)
        res.iqr_ms, res.min_delta_ms, res.max_delta_ms = _dispersion(deltas)
        if verbose:
            res.baseline_subsystems_ms = _median_subsystem_maps(a_subs)
            res.subsystems_ms = _median_subsystem_maps(b_subs)
            res.subsystem_deltas_ms = _median_subsystem_maps(sub_deltas)
        res.ok = True
        return res


def _verify_png(path: str, expected_size: int) -> str | None:
    """Verify a preview file is a readable PNG with the expected dimensions; return error string or None."""
    if not os.path.isfile(path) or os.path.getsize(path) <= 0:
        return "no preview PNG written"
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(path) as img:
            img.load()
            if img.format != "PNG":
                return f"expected PNG preview, got {img.format or 'unknown'}"
            if img.size != (expected_size, expected_size):
                return f"expected {expected_size}x{expected_size} PNG, got {img.size[0]}x{img.size[1]}"
    except (OSError, UnidentifiedImageError, ValueError) as e:
        return f"invalid preview PNG: {e}"
    return None


def generate_map_preview(mod_dirs: dict[str, str], out_path: str, size: int = 512,
                         seed: int | None = BENCH_SEED, planet: str | None = None,
                         offset: tuple[int, int] | None = None,
                         quantities: list[str] | None = None,
                         map_gen_settings: dict | None = None,
                         factorio: str | None = None, disabled: list[str] | None = None,
                         timeout: int = 300) -> PreviewResult:
    """Render a headless Factorio map preview PNG and optionally report entity/resource quantities.

    Note: Factorio's `--generate-map-preview` evaluates data-stage `autoplace` only; `control.lua`
    `on_init` terrain/map edits are not executed.
    """
    if size < 1 or isinstance(size, bool):
        raise ValueError("generate_map_preview: size must be a positive integer")
    abs_out = os.path.abspath(out_path)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)
    clean_q = [q.strip() for q in (quantities or []) if q and q.strip()]
    res = PreviewResult(out_path=abs_out)
    with Instance(mod_dirs, factorio, disabled=disabled) as inst:
        tmp_out = os.path.join(inst.work, "preview.png")
        args = ["--generate-map-preview", tmp_out, "--map-preview-size", str(size)]
        if offset is not None:
            args += ["--map-preview-offset", f"{offset[0]},{offset[1]}"]
        if planet:
            args += ["--map-preview-planet", planet]
        if map_gen_settings is not None:
            mgs = os.path.join(inst.work, "map-gen-settings.json")
            with open(mgs, "w", encoding="utf-8") as f:
                json.dump(map_gen_settings, f)
            args += ["--map-gen-settings", mgs]
        if seed is not None:
            args += ["--map-gen-seed", str(seed)]
        if clean_q:
            args += ["--report-quantities", ",".join(clean_q)]
        rc, log = inst.run(args, timeout)
        res.rc = rc
        res.log = log
        res.quantities = parse_quantities(log)
        if rc != 0:
            res.ok = False
            res.reason = _first_error(log) or f"--generate-map-preview failed (exit {rc})"
            return res
        png_err = _verify_png(tmp_out, size)
        if png_err:
            res.ok = False
            res.reason = _first_error(log) or png_err
            return res
        missing_q = [q for q in clean_q if q not in res.quantities]
        if missing_q:
            res.ok = False
            res.reason = f"missing quantity report for: {', '.join(missing_q)}"
            return res
        # Stage in destination directory before os.replace so cross-filesystem moves stay atomic.
        fd, stage_path = tempfile.mkstemp(prefix=".lab-preview-", suffix=".tmp", dir=parent or ".")
        os.close(fd)
        try:
            shutil.copyfile(tmp_out, stage_path)
            os.replace(stage_path, abs_out)
        except Exception:
            if os.path.exists(stage_path):
                os.unlink(stage_path)
            raise
        res.ok = True
        return res
