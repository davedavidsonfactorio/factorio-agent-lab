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


def test_harness_eq_near_after_and_wait_until(tmp_path):
    import own_mod
    d = tmp_path / "harness-extras"
    own_mod.scaffold(str(d), "harness-extras")
    t = d / "lab-tests" / "smoke" / "test.lua"
    t.write_text('''
local t = require("__agent-lab-harness__.harness")
local counter = 0
t.at(1, function()
  t.eq("eq_num", 42, 42)
  t.eq("eq_table", { a = 1, b = { 2, 3 } }, { a = 1, b = { 2, 3 } })
  t.near("near_ok", 1.004, 1.0, 0.01)
  t.after(5, function()
    counter = 10
    t.eq("after_tick", game.tick, 6)
  end)
  t.wait_until("counter_ready", function() return counter == 10 end, 30, function()
    t.eq("settled_fast", game.tick, 6)
    t.done()
  end)
end)
''')
    import lab
    assert lab.main(["mod", "test", str(d)]) == 0

    # Failure formatting on eq/near + wait_until timeout
    t.write_text('''
local t = require("__agent-lab-harness__.harness")
t.at(1, function()
  t.eq("bad_eq", { x = 1 }, { x = 2 })
  t.near("bad_near", 5.0, 1.0, 0.1)
  t.wait_until("never_ready", function() return false end, 5)
end)
''')
    tmod = own_mod.make_tests_mod(str(d / "lab-tests"), str(tmp_path / "tmod"), ["harness-extras"])
    r = test_runner.test_scenario(tmod, "smoke", 120, mod_name="agent-lab-tests",
                                  extra_mods={"harness-extras": str(d)})
    assert not r.ok
    joined = "\n".join(r.fails)
    assert "bad_eq expected" in joined and "got" in joined
    assert "bad_near expected" in joined
    assert "never_ready timed out after 5 ticks" in joined


def test_mod_check_flags_unused_prototype_data_and_inspect_diffs(tmp_path, capsys):
    import json
    import lab
    import own_mod
    d = tmp_path / "proto-mod"
    own_mod.scaffold(str(d), "proto-mod")
    (d / "data.lua").write_text('''
local box = table.deepcopy(data.raw.container["wooden-chest"])
box.name = "proto-mod-box"
box.max_health = 250
box.typo_unused_field = 999
data:extend({box})
data.raw.recipe["iron-gear-wheel"].energy_required = 2
''')
    assert lab.main(["mod", "check", str(d)]) == 0
    out = capsys.readouterr().out
    assert "unused-prototype-data" in out and "typo_unused_field" in out

    assert lab.main(["mod", "inspect", str(d), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert "container/proto-mod-box" in summary["added"]
    assert "energy_required" in summary["modified"].get("recipe/iron-gear-wheel", [])

    assert lab.main(["mod", "inspect", str(d), "proto-mod-box", "--diff", "wooden-chest", "--json"]) == 0
    diff = json.loads(capsys.readouterr().out)
    assert diff["changed"]["max_health"]["to"] == 250

    assert lab.main(["mod", "inspect", str(d), "recipe/iron-gear-wheel", "--diff", "vanilla", "--json"]) == 0
    vdiff = json.loads(capsys.readouterr().out)
    assert vdiff["added"]["energy_required"] == 2


def test_mod_settings_and_added_later_and_bench_save(tmp_path, capsys):
    import json
    import lab
    import own_mod
    d = tmp_path / "cfg-mig"
    own_mod.scaffold(str(d), "cfg-mig")
    (d / "settings.lua").write_text('''
data:extend({
  { type = "int-setting", name = "cfg-mig-mult", setting_type = "startup", default_value = 1 },
  { type = "bool-setting", name = "cfg-mig-flag", setting_type = "runtime-global", default_value = false },
})
''')
    (d / "control.lua").write_text('''
script.on_init(function() storage.started = true end)
script.on_configuration_changed(function(ev)
  if ev.mod_changes and ev.mod_changes["cfg-mig"] then
    storage.migrated = true
  end
end)
remote.add_interface("cfg-mig", {
  started = function() return storage.started == true end,
  migrated = function() return storage.migrated == true end,
  vals = function()
    return {
      mult = settings.startup["cfg-mig-mult"].value,
      flag = settings.global["cfg-mig-flag"].value,
    }
  end,
})
''')
    # Add a declarative added-later migration test with per-test settings in test.json
    mig = d / "lab-tests" / "migration"
    mig.mkdir()
    (mig / "test.json").write_text(json.dumps({
        "mode": "added-later",
        "settings": {"cfg-mig-mult": 5, "cfg-mig-flag": True},
        "ticks": 120,
    }))
    (mig / "test.lua").write_text('''
local t = require("__agent-lab-harness__.harness")
t.at(1, function()
  t.check("mod_migrated", remote.call("cfg-mig", "migrated"))
  local v = remote.call("cfg-mig", "vals")
  t.eq("startup_mult", v.mult, 5)
  t.eq("global_flag", v.flag, true)
  t.done()
end)
''')
    assert lab.main(["mod", "test", str(d)]) == 0, capsys.readouterr().out
    # CLI --setting overrides test.json settings
    assert lab.main(["mod", "test", str(d), "--only", "migration", "--setting", "cfg-mig-mult=9"]) == 1
    assert "expected 5, got 9" in capsys.readouterr().out

    # Create a vanilla save and run both `mod test --save` and `mod bench --save` on it
    save = str(tmp_path / "vanilla.zip")
    with test_runner.Instance({}) as inst:
        rc, log = inst.run(["--create", save])
        assert rc == 0, log
    assert lab.main(["mod", "test", str(d), "--save", save]) == 0, capsys.readouterr().out
    assert lab.main(["mod", "bench", str(d), "--save", save, "--ticks", "60", "--runs", "1"]) == 0, capsys.readouterr().out
    assert lab.main(["mod", "bench", str(d), "--save", save, "--no-baseline", "--ticks", "60", "--runs", "1"]) == 0, capsys.readouterr().out
