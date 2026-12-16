"""benchmark_paired without Factorio: a drifting machine must not leak into the delta."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "workbench"))

import common  # noqa: E402
import test_runner  # noqa: E402


class FakeInstance:
    def __init__(self, mods, factorio=None, keep=False, disabled=None):
        self.data = FakeInstance.tmp

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, args, timeout):
        name = args[1].split("/", 1)[1]
        d = os.path.join(self.data, "saves", common.MOD_NAME)
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, f"{name}.zip"), "w").close()
        return 0, ""


def _drifting(cost, drift):
    calls = {"n": 0}

    def bench(inst, save, ticks, timeout):
        # Machine slows down by `drift` ms/tick on every run, baseline and scenario alike.
        load = drift * calls["n"]
        calls["n"] += 1
        base = 0.2 + load
        return (base + cost if not save.endswith(f"{common.BASELINE}.zip") else base), "", 0

    return bench


def test_paired_delta_ignores_drift(tmp_path, monkeypatch):
    FakeInstance.tmp = str(tmp_path)
    monkeypatch.setattr(test_runner, "Instance", FakeInstance)
    monkeypatch.setattr(test_runner, "_bench_save", _drifting(cost=0.5, drift=0.2))
    r = test_runner.benchmark_paired("unused", "slug", 600, 5)
    assert r.ok, r.reason
    # Per round the scenario runs right after its baseline, so each difference is cost + one drift step.
    assert abs(r.delta_ms - 0.7) < 1e-9
    # A once-only baseline (first run, 0.2) against the scenario median (0.2 + 0.5 + 0.2*5) would say 1.5.
    assert r.ms_per_tick - r.baseline_ms < 1.5


def test_paired_reports_failed_benchmark(tmp_path, monkeypatch):
    FakeInstance.tmp = str(tmp_path)
    monkeypatch.setattr(test_runner, "Instance", FakeInstance)
    monkeypatch.setattr(test_runner, "_bench_save", lambda inst, save, ticks, timeout: (None, "boom", 1))
    r = test_runner.benchmark_paired("unused", "slug", 600, 3)
    assert not r.ok and "failed (exit 1)" in r.reason
