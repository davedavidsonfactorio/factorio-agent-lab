"""Real Factorio runs: harness semantics and the prototype isolation guard (skipped without Factorio)."""
import os

import pytest

import mod_builder
import test_runner
from conftest import FIXTURES, ROOT, engine

pytestmark = [pytest.mark.engine, engine]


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

    # Failure formatting on eq/near + 1-tick wait_until timeout consistency (module scope and inside t.at)
    t.write_text('''
local t = require("__agent-lab-harness__.harness")
local mod_polls, step_polls = 0, 0
t.wait_until("mod_one_tick", function() mod_polls = mod_polls + 1; return false end, 1)
t.at(1, function()
  t.eq("bad_eq", { x = 1 }, { x = 2 })
  t.near("bad_near", 5.0, 1.0, 0.1)
  t.wait_until("step_one_tick", function() step_polls = step_polls + 1; return false end, 1)
end)
t.at(3, function()
  t.eq("mod_polls_count", mod_polls, 1)
  t.eq("step_polls_count", step_polls, 1)
  t.done()
end)
''')
    tmod = own_mod.make_tests_mod(str(d / "lab-tests"), str(tmp_path / "tmod"), ["harness-extras"])
    r = test_runner.test_scenario(tmod, "smoke", 120, mod_name="agent-lab-tests",
                                  extra_mods={"harness-extras": str(d)})
    assert not r.ok
    assert "mod_polls_count" in r.passes and "step_polls_count" in r.passes, (r.passes, r.fails)
    joined = "\n".join(r.fails)
    assert "bad_eq expected" in joined and "got" in joined
    assert "bad_near expected" in joined
    assert "mod_one_tick timed out after 1 ticks" in joined
    assert "step_one_tick timed out after 1 ticks" in joined

    # Concurrent waiters on the same tick: first calls t.done(), second fails -> failure must NOT be skipped.
    t.write_text('''
local t = require("__agent-lab-harness__.harness")
t.wait_until("first_ok", function() return true end, 5, function() t.done() end)
t.wait_until("second_fails", function() return false end, 1)
''')
    tmod2 = own_mod.make_tests_mod(str(d / "lab-tests"), str(tmp_path / "tmod2"), ["harness-extras"])
    r2 = test_runner.test_scenario(tmod2, "smoke", 60, mod_name="agent-lab-tests",
                                   extra_mods={"harness-extras": str(d)})
    assert not r2.ok and any("second_fails" in f for f in r2.fails), (r2.ok, r2.passes, r2.fails)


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

    # Create a save that ALREADY has cfg-mig enabled and has advanced past tick 200 (persists cfg-mig-flag=false).
    import signal
    import subprocess
    import threading
    adv_helper = tmp_path / "adv-helper"
    adv_helper.mkdir()
    (adv_helper / "info.json").write_text(json.dumps({
        "name": "adv-helper", "version": "0.0.1", "title": "t", "author": "t",
        "factorio_version": "2.1", "dependencies": ["base >= 2.1", "cfg-mig"],
    }))
    (adv_helper / "control.lua").write_text(
        'script.on_event(defines.events.on_tick, function(ev)\n'
        '  if ev.tick == 1 then game.speed = 50 end\n'
        '  if ev.tick >= 220 then log("ADV_READY_" .. ev.tick) end\n'
        'end)\n'
    )
    ss = tmp_path / "server-settings.json"
    ss.write_text(json.dumps({
        "name": "t", "description": "", "tags": [], "max_players": 1,
        "visibility": {"public": False, "lan": False},
        "username": "", "password": "", "token": "", "game_password": "",
        "require_user_verification": False, "auto_pause": False,
    }))
    adv_save = str(tmp_path / "advanced.zip")
    with test_runner.Instance({"cfg-mig": str(d), "adv-helper": str(adv_helper)}) as inst:
        rc, log = inst.run(["--create", adv_save])
        assert rc == 0, log
        cmd = [inst.factorio, "-c", inst.config, "--mod-directory", inst.mods,
               "--start-server", adv_save, "--server-settings", str(ss), "--bind", "127.0.0.1:0"]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        ready = threading.Event()
        lines: list[str] = []

        def _read():
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.append(line)
                if "ADV_READY_" in line and not ready.is_set():
                    ready.set()
                    try:
                        proc.send_signal(signal.SIGINT)
                    except OSError:
                        pass

        reader = threading.Thread(target=_read, daemon=True)
        reader.start()
        try:
            reached = ready.wait(timeout=30)
            if not reached and proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            reader.join(timeout=5)
            if proc.stdin:
                proc.stdin.close()
        assert reached, "server did not reach tick 220:\n" + "".join(lines[-20:])

    # Built-in --save smoke test works on an advanced save (> tick 200) that already had cfg-mig active.
    assert lab.main(["mod", "test", str(d), "--save", adv_save]) == 0, capsys.readouterr().out
    # Startup setting override succeeds on an existing save.
    assert lab.main(["mod", "test", str(d), "--save", adv_save, "--setting", "cfg-mig-mult=7"]) == 0, capsys.readouterr().out
    # Conflicting persisted runtime-global setting fails loudly instead of silently using the saved value.
    assert lab.main(["mod", "test", str(d), "--save", adv_save, "--setting", "cfg-mig-flag=true"]) == 1
    assert "persisted in the save" in capsys.readouterr().out

    # Bench against an existing save (both paired and --no-baseline).
    assert lab.main(["mod", "bench", str(d), "--save", adv_save, "--ticks", "60", "--runs", "1"]) == 0, capsys.readouterr().out
    assert lab.main(["mod", "bench", str(d), "--save", adv_save, "--no-baseline", "--ticks", "60", "--runs", "1"]) == 0, capsys.readouterr().out


def test_run_mod_player_added_later_phase2_upgrade_and_mod_files(tmp_path):
    import json

    # 1. player=True: game.players[1] joins and on_player_created fires.
    pmod = _standalone_mod(
        tmp_path / "p",
        'script.on_event(defines.events.on_player_created, function(ev)\n'
        '  local p = game.get_player(ev.player_index)\n'
        '  if p and p.valid then log("LAB-TEST PASS player_created") end\n'
        'end)\n'
        'script.on_event(defines.events.on_tick, function(ev)\n'
        '  if ev.tick == 5 then\n'
        '    if game.get_player(1) ~= nil then log("LAB-TEST PASS player_1_exists") end\n'
        '    script.finish_test(true)\n'
        '  end\n'
        'end)\n',
    )
    r = test_runner.run_mod({"lab-standalone": pmod}, ticks=30, player=True, require_checks=True)
    assert r.ok, r.reason + "\n" + r.tail()
    assert "player_created" in r.passes and "player_1_exists" in r.passes

    # 1b. player=True defaults to require_finish=True: a test that logs PASS without finish_test fails,
    #     while explicit require_finish=False allows fixed-duration player runs.
    p_nofinish = _standalone_mod(
        tmp_path / "pnf",
        'script.on_init(function() log("LAB-TEST PASS init_only") end)\n',
    )
    r_nf = test_runner.run_mod({"lab-standalone": p_nofinish}, ticks=5, player=True, require_checks=True)
    assert not r_nf.ok and "finish_test" in r_nf.reason, (r_nf.ok, r_nf.reason)
    r_fixed = test_runner.run_mod({"lab-standalone": p_nofinish}, ticks=5, player=True,
                                  require_checks=True, require_finish=False)
    assert r_fixed.ok and r_fixed.passes == ["init_only"], r_fixed.reason

    # 2. added_later: mod is disabled during --create and triggers on_configuration_changed in Phase 2.
    amod = _standalone_mod(
        tmp_path / "al",
        'script.on_configuration_changed(function(ev)\n'
        '  if ev.mod_changes and ev.mod_changes["lab-standalone"] then\n'
        '    log("LAB-TEST PASS added_later_cfg_changed")\n'
        '  end\n'
        'end)\n',
    )
    r_al = test_runner.run_mod({"lab-standalone": amod}, ticks=10, added_later=["lab-standalone"], require_checks=True)
    assert r_al.ok and "added_later_cfg_changed" in r_al.passes, r_al.reason + "\n" + r_al.tail()

    # 3. phase2_mods: upgrade synthetic mod v0.1.0 -> v0.2.0 and migrate persisted storage state.
    v1 = tmp_path / "upg-v1" / "upg-mod"
    v1.mkdir(parents=True)
    (v1 / "info.json").write_text(json.dumps({
        "name": "upg-mod", "version": "0.1.0", "title": "t", "author": "t",
        "factorio_version": "2.1", "dependencies": ["base >= 2.1"],
    }))
    (v1 / "control.lua").write_text('script.on_init(function() storage.schema = 1; storage.counter = 7 end)\n')

    v2 = tmp_path / "upg-v2" / "upg-mod"
    v2.mkdir(parents=True)
    (v2 / "info.json").write_text(json.dumps({
        "name": "upg-mod", "version": "0.2.0", "title": "t", "author": "t",
        "factorio_version": "2.1", "dependencies": ["base >= 2.1"],
    }))
    (v2 / "control.lua").write_text(
        'script.on_configuration_changed(function(ev)\n'
        '  local mc = ev.mod_changes and ev.mod_changes["upg-mod"]\n'
        '  if mc and mc.old_version == "0.1.0" and mc.new_version == "0.2.0" and storage.schema == 1 then\n'
        '    storage.schema = 2\n'
        '    storage.counter = storage.counter * 10\n'
        '    log("LAB-TEST PASS upgraded_storage_v1_to_v2")\n'
        '  end\n'
        'end)\n'
        'script.on_event(defines.events.on_tick, function()\n'
        '  if storage.schema == 2 and storage.counter == 70 then\n'
        '    log("LAB-TEST PASS migrated_value_persisted")\n'
        '  end\n'
        'end)\n'
    )
    r_upg = test_runner.run_mod(
        {"upg-mod": str(v1)}, ticks=5, phase2_mods={"upg-mod": str(v2)}, require_checks=True,
    )
    assert r_upg.ok, r_upg.reason + "\n" + r_upg.tail()
    assert "upgraded_storage_v1_to_v2" in r_upg.passes and "migrated_value_persisted" in r_upg.passes

    # 4. mod_files + custom result_prefix (without touching the source directory).
    fmod = _standalone_mod(
        tmp_path / "mf",
        'local cfg = require("cfg")\n'
        'script.on_init(function()\n'
        '  if cfg.magic == 1337 then log("CUSTOM-TEST PASS injected_cfg_loaded") end\n'
        'end)\n',
    )
    r_mf = test_runner.run_mod(
        {"lab-standalone": fmod}, ticks=5,
        mod_files={"lab-standalone": {"cfg.lua": "return { magic = 1337 }\n"}},
        result_prefix="CUSTOM-TEST", require_checks=True,
    )
    assert r_mf.ok and r_mf.passes == ["injected_cfg_loaded"], r_mf.reason + "\n" + r_mf.tail()
    assert not os.path.exists(os.path.join(fmod, "cfg.lua"))


def test_mod_test_upgrade_from_and_json(tmp_path, capsys):
    import json
    import lab

    v1 = tmp_path / "v1" / "upg-cli"
    v1.mkdir(parents=True)
    (v1 / "info.json").write_text(json.dumps({
        "name": "upg-cli", "version": "0.1.0", "title": "t", "author": "t",
        "factorio_version": "2.1", "dependencies": ["base >= 2.1"],
    }))
    (v1 / "control.lua").write_text('script.on_init(function() storage.val = 3 end)\n')

    v2 = tmp_path / "v2" / "upg-cli"
    v2.mkdir(parents=True)
    (v2 / "info.json").write_text(json.dumps({
        "name": "upg-cli", "version": "0.2.0", "title": "t", "author": "t",
        "factorio_version": "2.1", "dependencies": ["base >= 2.1"],
    }))
    (v2 / "control.lua").write_text(
        'script.on_configuration_changed(function(ev)\n'
        '  local mc = ev.mod_changes and ev.mod_changes["upg-cli"]\n'
        '  if mc and mc.old_version == "0.1.0" and mc.new_version == "0.2.0" then\n'
        '    storage.val = (storage.val or 0) + 100\n'
        '  end\n'
        'end)\n'
        'remote.add_interface("upg-cli", { val = function() return storage.val end })\n'
    )
    # Built-in --upgrade-from smoke test with --json verifies exact old/new versions.
    assert lab.main(["mod", "test", str(v2), "--upgrade-from", str(v1), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["passed"] == 1
    assert "upgrade_old_version" in out["tests"][0]["passes"]
    assert "upgrade_new_version" in out["tests"][0]["passes"]

    # Declarative lab-tests/<name>/test.json mode="upgrade" runs automatically under `lab mod test`.
    ut = v2 / "lab-tests" / "v1-to-v2"
    ut.mkdir(parents=True)
    (ut / "test.json").write_text(json.dumps({"mode": "upgrade", "from": str(v1), "ticks": 60}))
    (ut / "test.lua").write_text(
        'local t = require("__agent-lab-harness__.harness")\n'
        't.after(1, function()\n'
        '  t.eq("migrated_val", remote.call("upg-cli", "val"), 103)\n'
        '  t.done()\n'
        'end)\n'
    )
    assert lab.main(["mod", "test", str(v2), "--json"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] is True and out2["tests"][0]["mode"] == "upgrade"
    assert "migrated_val" in out2["tests"][0]["passes"]


def test_benchmark_configs_verbose_and_bench_budget_auto_breakdown(tmp_path, capsys):
    import json
    import lab

    heavy = _standalone_mod(
        tmp_path / "perf",
        'local cfg = require("cfg")\n'
        'script.on_event(defines.events.on_tick, function()\n'
        '  local s = 0\n'
        '  for i = 1, cfg.iters do s = s + math.sqrt(i) end\n'
        '  storage.last = s\n'
        'end)\n',
    )
    # 1. benchmark_configs (balanced AB/BA) with verbose=True isolates scriptUpdate delta.
    r = test_runner.benchmark_configs(
        {"lab-standalone": heavy},
        config_a={"mod_files": {"lab-standalone": {"cfg.lua": "return { iters = 1 }\n"}}},
        config_b={"mod_files": {"lab-standalone": {"cfg.lua": "return { iters = 25000 }\n"}}},
        ticks=60, blocks=1, verbose=True,
    )
    assert r.ok, r.reason + "\n" + r.tail()
    assert len(r.deltas) == 2 and r.delta_ms > 0.1, (r.delta_ms, r.deltas)
    assert r.subsystem_deltas_ms is not None and r.subsystem_deltas_ms.get("scriptUpdate", 0) > 0.1

    # 2. lab mod bench with impossible budget automatically runs verbose breakdown & reports scriptUpdate.
    (tmp_path / "perf" / "lab-standalone" / "cfg.lua").write_text("return { iters = 25000 }\n")
    assert lab.main(["mod", "bench", heavy, "--ticks", "60", "--runs", "1", "--budget-ms", "0.01", "--json"]) == 1
    bres = json.loads(capsys.readouterr().out)
    assert bres["ok"] is False and bres["over_budget"] is True
    assert bres["subsystem_deltas_ms"]["scriptUpdate"] > 0.1
    assert any(item["name"] == "scriptUpdate" for item in bres["top_subsystems"])


def test_mod_preview_and_check_json_real_factorio(tmp_path, capsys):
    import json
    from PIL import Image
    import lab

    example = os.path.join(ROOT, "examples", "hello-mod")
    assert lab.main(["mod", "check", example, "--json"]) == 0
    chk = json.loads(capsys.readouterr().out)
    assert chk["ok"] is True and chk["data_stage_ok"] is True and chk["errors"] == 0
    # In environments without luac5.2 installed, only the toolchain luac-version warning is expected.
    assert all(it["rule"] == "luac-version" for it in chk["issues"])

    out_png = tmp_path / "preview.png"
    assert lab.main([
        "mod", "preview", example, "--out", str(out_png), "--size", "128",
        "--quantities", "iron-ore,copper-ore", "--json",
    ]) == 0
    pres = json.loads(capsys.readouterr().out)
    assert pres["ok"] is True and os.path.isfile(pres["out"])
    assert pres["quantities"]["iron-ore"]["count"] > 0
    assert pres["quantities"]["copper-ore"]["count"] > 0
    with Image.open(out_png) as img:
        assert img.size == (128, 128)
