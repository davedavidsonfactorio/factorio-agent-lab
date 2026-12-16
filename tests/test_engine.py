"""Real Factorio runs: harness semantics and the prototype isolation guard (skipped without Factorio)."""
import os

import pytest

import mod_builder
import test_runner
from conftest import FIXTURES, engine

pytestmark = engine


@pytest.fixture(scope="module")
def harness_mod(tmp_path_factory):
    return mod_builder.build(str(tmp_path_factory.mktemp("h")), include_test_assets=False,
                             scenarios_root=os.path.join(FIXTURES, "harness"))


def test_pass_and_chained_handlers(harness_mod):
    r = test_runner.test_scenario(harness_mod, "h-pass", 120)
    assert r.ok, r.reason + "\n" + r.tail()
    assert r.passes == ["scenario_handler_still_runs", "arg_seen"], "each result counted once"


@pytest.mark.parametrize("slug,reason", [
    ("h-fail", "failed check"),
    ("h-nodone", "never called harness.done()"),
    ("h-nochecks", "no passing checks"),
    ("h-crash", "factorio exited 1"),
])
def test_failures(harness_mod, slug, reason):
    r = test_runner.test_scenario(harness_mod, slug, 120)
    assert not r.ok
    assert reason in r.reason, r.reason


def test_step_error_is_a_failed_check(harness_mod):
    r = test_runner.test_scenario(harness_mod, "h-error", 120)
    assert not r.ok and r.fails and r.fails[0].startswith("step_at_tick_10"), (r.reason, r.fails)
    assert "after_error" in r.passes


def _load(tmp_path, slugs):
    mod = mod_builder.build(str(tmp_path), slugs=slugs, include_test_assets=False,
                            scenarios_root=os.path.join(FIXTURES, "guard"))
    return test_runner.load_data_stage({"factorio-agent-lab": mod})


def test_guard_allows_additive_prototypes(tmp_path):
    r = _load(tmp_path, ["good-proto"])
    assert r.ok, r.reason
    assert "good-proto-crate" in r.dump["item"]


@pytest.mark.parametrize("case,needle", [
    ("bad-mutate", "modified existing prototype item/iron-plate"),
    ("bad-remove", "removed existing prototype recipe/iron-gear-wheel"),
    ("bad-name", "new prototype item/foo-machine must be named 'bad-name-*'"),
    ("bad-path", "outside __factorio-agent-lab__/scenarios/bad-path/"),
    ("bad-recipe", "must set enabled = false"),
    ("bad-raw-swap", "replaced data.raw"),
    ("bad-metatable", "metatable"),
])
def test_guard_blocks_bypass(tmp_path, case, needle):
    r = _load(tmp_path, ["good-proto", case])
    assert not r.ok
    assert f"isolation violation in {case}" in r.log and needle in r.log


def test_benchmark_reports_timing(tmp_path):
    mod = mod_builder.build(str(tmp_path), slugs=[], include_test_assets=True)
    r = test_runner.benchmark_scenario(mod, "lab-baseline", 60, 1)
    assert r.ok and r.ms_per_tick is not None and r.ms_per_tick > 0


def test_paired_benchmark_cancels_baseline_drift(tmp_path):
    # The template does almost nothing, so its paired delta must sit near zero, not far below it as the
    # old once-only baseline produced on a loaded machine.
    mod = mod_builder.build(str(tmp_path), slugs=["_template"], include_test_assets=True)
    r = test_runner.benchmark_paired(mod, "_template", 120, 3)
    assert r.ok, r.reason
    assert r.baseline_ms > 0 and r.ms_per_tick > 0
    assert abs(r.delta_ms) < 0.1, r.delta_ms
