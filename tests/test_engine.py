"""Real Factorio runs: harness semantics and the prototype isolation guard (skipped without Factorio)."""
import os

import pytest

import mod_builder
import test_runner
from conftest import FIXTURES, ROOT, engine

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


def test_old_harness_path_still_works(harness_mod):
    # h-fail requires "__factorio-agent-lab__.lib.harness", the re-export kept for older scenarios.
    src = open(os.path.join(FIXTURES, "harness", "h-fail", "test.lua")).read()
    assert "__factorio-agent-lab__.lib.harness" in src
    r = test_runner.test_scenario(harness_mod, "h-fail", 120)
    assert "failed check" in r.reason, r.reason + "\n" + r.tail()


def test_benchmark_reports_timing(tmp_path):
    mod = mod_builder.build(str(tmp_path), slugs=[], include_test_assets=True)
    r = test_runner.benchmark_scenario(mod, "lab-baseline", 60, 1)
    assert r.ok and r.ms_per_tick is not None and r.ms_per_tick > 0


def test_paired_benchmark_cancels_baseline_drift(tmp_path):
    # The template does almost nothing, so its paired delta must sit near zero.
    mod = mod_builder.build(str(tmp_path), slugs=["_template"], include_test_assets=True)
    r = test_runner.benchmark_paired(mod, "_template", 600, 3)
    assert r.ok, r.reason
    assert r.baseline_ms > 0 and r.ms_per_tick > 0
    assert abs(r.delta_ms) < 0.5, r.delta_ms  # smoke bound; drift cancellation is unit-tested


def _standalone_mod(root, control):
    d = root / "lab-standalone"
    d.mkdir(parents=True)
    (d / "info.json").write_text('{"name":"lab-standalone","version":"0.0.1","title":"t","author":"t",'
                                 '"factorio_version":"2.1","dependencies":["base >= 2.1.0"]}')
    (d / "control.lua").write_text(control)
    return str(d)


def test_run_mod_standalone_pass_and_fail_reason(tmp_path):
    ok = _standalone_mod(tmp_path / "a",
                         'script.on_init(function() log("LAB-TEST PASS init_ran") end)')
    r = test_runner.run_mod({"lab-standalone": ok}, ticks=60)
    assert r.ok and r.passes == ["init_ran"] and r.ms_per_tick is not None, r.reason
    bad = _standalone_mod(tmp_path / "b",
                          'script.on_init(function() log("LAB-TEST FAIL init_ran boom") end)')
    r = test_runner.run_mod({"lab-standalone": bad})
    assert not r.ok and r.fails == ["init_ran boom"]
    assert r.reason == "1 failed check(s)", r.reason


def test_run_mod_require_checks(tmp_path):
    quiet = _standalone_mod(tmp_path / "q", "script.on_init(function() end)")
    assert test_runner.run_mod({"lab-standalone": quiet}).ok, "loading alone is fine by default"
    r = test_runner.run_mod({"lab-standalone": quiet}, require_checks=True)
    assert not r.ok and "no passing checks" in r.reason


def test_example_mod_check_test_bench(capsys):
    import lab
    example = os.path.join(ROOT, "examples", "hello-mod")
    assert lab.main(["mod", "check", example]) == 0, capsys.readouterr().out
    assert lab.main(["mod", "test", example]) == 0, capsys.readouterr().out
    assert lab.main(["mod", "bench", example, "--ticks", "120", "--runs", "1", "--budget-ms", "1.0"]) == 0, \
        capsys.readouterr().out


def test_mod_test_reports_failing_lab_test(tmp_path, capsys):
    import lab
    import own_mod
    d = tmp_path / "fail-mod"
    own_mod.scaffold(str(d), "fail-mod")
    t = d / "lab-tests" / "smoke" / "test.lua"
    t.write_text(t.read_text().replace("== 1)", "== 2)"))
    assert lab.main(["mod", "test", str(d)]) == 1
    out = capsys.readouterr().out
    assert "FAIL smoke" in out and "FAIL chest_placed" in out
