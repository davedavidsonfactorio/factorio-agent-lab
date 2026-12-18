"""Your-own-mod mode without Factorio: mod lint, sprite prefix, test discovery, scaffold, CLI wiring, bench."""
import json
import os

import pytest

import common
import lab
import own_mod
import test_runner
import validator
from conftest import ROOT


def _mod(tmp_path, name="my-mod", **info):
    d = tmp_path / name
    d.mkdir(parents=True)
    (d / "info.json").write_text(json.dumps({"name": name, "version": "0.1.0", "factorio_version": "2.1", **info}))
    return d


def _rules(issues, severity=None):
    return sorted(i.rule for i in issues if severity is None or i.severity == severity)


def test_lint_mod_info_json(tmp_path):
    assert _rules(validator.lint_mod(str(tmp_path / "nope"))) == ["info-json"]
    d = _mod(tmp_path, version="1.0", factorio_version="2.0")
    issues = [i for i in validator.lint_mod(str(d)) if i.rule == "info-json"]
    assert [(i.severity, "X.Y.Z" in i.message) for i in issues] == [("ERROR", True), ("WARN", False)]


def test_lint_mod_lua_rules_and_legal_style(tmp_path):
    d = _mod(tmp_path)
    (d / "control.lua").write_text("global.x = 1\nlocal r = math.random()\ngoto done\n::done::\n")
    issues = validator.lint_mod(str(d))
    assert ("ERROR", "no-global") in {(i.severity, i.rule) for i in issues}
    # Legal Factorio Lua that the sandbox forbids by style: warnings for your own mod.
    assert _rules(issues, "WARN").count("no-goto") == 2 and "no-math-random" in _rules(issues, "WARN")
    assert "no-goto" not in _rules(issues, "ERROR") and "no-math-random" not in _rules(issues, "ERROR")


def test_lint_mod_locale_and_png(tmp_path):
    d = _mod(tmp_path)
    (d / "locale" / "en").mkdir(parents=True)
    (d / "locale" / "en" / "a.cfg").write_text("[item-name]\nfoo\n")
    (d / "graphics").mkdir()
    (d / "graphics" / "bad.png").write_bytes(b"not a png")
    assert _rules(validator.lint_mod(str(d)), "ERROR") == ["locale-syntax", "sprite-format"]


def test_repo_example_mod_lints_clean():
    issues = validator.lint_mod(os.path.join(ROOT, "examples", "hello-mod"))
    assert _rules(issues, "ERROR") == [], [i.format() for i in issues]


def test_sprite_specs_follow_the_mod_name(tmp_path):
    d = _mod(tmp_path)
    proto = {"picture": {"filename": "__my-mod__/graphics/missing.png", "width": 64, "height": 64}}
    dump = {"container": {"my-mod-chest": proto}}
    assert validator.check_sprite_specs(dump, str(d)) == []  # default: only the anthology's files
    issues = validator.check_sprite_specs(dump, str(d), "my-mod")
    assert [i.rule for i in issues] == ["sprite-missing"]


def _scenario(root, name, test=True):
    s = root / name
    s.mkdir(parents=True)
    (s / "control.lua").write_text('if script.test_arg == "test" then require("test") end\n')
    if test:
        (s / "test.lua").write_text("")
    return s


def test_discovers_shipped_and_lab_tests(tmp_path):
    d = _mod(tmp_path)
    _scenario(d / "scenarios", "tutorial", test=False)  # a normal scenario, no test
    _scenario(d / "scenarios", "shipped")
    _scenario(d / "lab-tests", "smoke")
    _scenario(d / "lab-tests", "_draft")
    assert own_mod.shipped_tests(str(d)) == ["shipped"]
    tdir = own_mod.tests_dir_for(str(d))
    assert tdir == str(d / "lab-tests") and own_mod.extra_tests(tdir) == ["smoke"]
    assert own_mod.tests_dir_for(str(tmp_path / "x"), None) is None


def test_make_tests_mod_depends_on_mods_under_test(tmp_path):
    d = _mod(tmp_path)
    _scenario(d / "lab-tests", "smoke")
    tmod = own_mod.make_tests_mod(str(d / "lab-tests"), str(tmp_path / "out"), ["my-mod", "dep"])
    info = json.load(open(os.path.join(tmod, "info.json")))
    assert info["name"] == common.TESTS_MOD_NAME and info["dependencies"][1:] == ["my-mod", "dep"]
    assert os.path.isfile(os.path.join(tmod, "scenarios", "smoke", "test.lua"))


def test_scaffold(tmp_path):
    files = own_mod.scaffold(str(tmp_path / "new-mod"), "new-mod")
    assert "info.json" in files and os.path.join("lab-tests", "smoke", "test.lua") in files
    test = (tmp_path / "new-mod" / "lab-tests" / "smoke" / "test.lua").read_text()
    assert 'remote.call("new-mod", "started")' in test and "__agent-lab-harness__.harness" in test
    assert _rules(validator.lint_mod(str(tmp_path / "new-mod")), "ERROR") == []
    with pytest.raises(FileExistsError):
        own_mod.scaffold(str(tmp_path / "new-mod"), "new-mod")


def test_mod_test_without_tests_fails(tmp_path, capsys):
    d = _mod(tmp_path)
    assert lab.main(["mod", "test", str(d)]) == 1
    assert "no test scenarios found" in capsys.readouterr().out


def test_mod_test_passes_mod_names_and_flags(tmp_path, monkeypatch):
    d = _mod(tmp_path)
    dep = _mod(tmp_path, "dep")
    _scenario(d / "scenarios", "shipped")
    _scenario(d / "lab-tests", "smoke")
    calls = []

    def fake(mod_dir, slug, ticks, factorio, keep=False, mod_name=None, extra_mods=None, disabled=None):
        calls.append((mod_name, slug, sorted(extra_mods), disabled))
        return test_runner.Result(ok=True, passes=["x"])

    monkeypatch.setattr(test_runner, "test_scenario", fake)
    assert lab.main(["mod", "test", str(d), "--with", str(dep), "--space-age"]) == 0
    assert calls == [("my-mod", "shipped", ["dep"], []),
                     (common.TESTS_MOD_NAME, "smoke", ["dep", "my-mod"], [])]


def test_instance_enables_harness_mod(tmp_path, monkeypatch):
    monkeypatch.setattr(test_runner, "find_factorio", lambda f=None: "/bin/true")
    monkeypatch.setattr(test_runner, "factorio_root", lambda b: str(tmp_path))
    with test_runner.Instance({"my-mod": str(tmp_path)}, harness=True) as inst:
        names = {e["name"]: e["enabled"] for e in json.load(open(os.path.join(inst.mods, "mod-list.json")))["mods"]}
        assert names[common.HARNESS_NAME] and names["my-mod"] and not names["space-age"]
        assert os.path.isfile(os.path.join(inst.mods, common.HARNESS_NAME, "harness.lua"))


class FakeModInstance:
    """Records which mods are enabled on each run; writes the save --create asks for."""

    def __init__(self, mods, factorio=None, keep=False, disabled=None, harness=False):
        self.work = FakeModInstance.tmp
        self.enabled = {}
        self.runs = FakeModInstance.runs = []

    def set_enabled(self, enabled, disabled=None):
        self.enabled = dict(enabled)

    def run(self, args, timeout):
        if args[0] == "--create":
            open(args[1], "w").close()
            self.runs.append(("create", os.path.basename(args[1]), dict(self.enabled)))
        return 0, ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_benchmark_mod_alternates_vanilla_and_mod(tmp_path, monkeypatch):
    FakeModInstance.tmp = str(tmp_path)
    monkeypatch.setattr(test_runner, "Instance", FakeModInstance)

    def bench(inst, save, ticks, timeout):
        inst.runs.append(("bench", os.path.basename(save), dict(inst.enabled)))
        return (0.3 if save.endswith("mod.zip") else 0.1), "", 0

    monkeypatch.setattr(test_runner, "_bench_save", bench)
    r = test_runner.benchmark_mod({"my-mod": "x"}, 600, 2)
    assert r.ok and abs(r.delta_ms - 0.2) < 1e-9 and r.baseline_ms == 0.1
    seen = [(kind, save, en["my-mod"]) for kind, save, en in FakeModInstance.runs]
    assert seen == [("create", "baseline.zip", False), ("create", "mod.zip", True),
                    ("bench", "baseline.zip", False), ("bench", "mod.zip", True),
                    ("bench", "baseline.zip", False), ("bench", "mod.zip", True)]
    seed = json.load(open(tmp_path / "map-gen-settings.json"))["seed"]
    assert seed == test_runner.BENCH_SEED


def test_mod_bench_budget(tmp_path, monkeypatch, capsys):
    d = _mod(tmp_path)
    monkeypatch.setattr(test_runner, "benchmark_mod", lambda *a, **k: test_runner.PairedResult(
        ok=True, ms_per_tick=0.5, baseline_ms=0.1, delta_ms=0.4))
    assert lab.main(["mod", "bench", str(d), "--budget-ms", "1.0"]) == 0
    assert lab.main(["mod", "bench", str(d), "--budget-ms", "0.2"]) == 1
    assert "OVER budget 0.2" in capsys.readouterr().out


def test_same_name_twice_is_refused(tmp_path, capsys):
    d = _mod(tmp_path / "a")
    other = _mod(tmp_path / "b")  # also named my-mod
    assert lab.main(["mod", "check", str(d), "--with", str(other)]) == 2
    assert "both named 'my-mod'" in capsys.readouterr().out


def test_same_folder_twice_is_fine(tmp_path, monkeypatch):
    d = _mod(tmp_path)
    seen = []
    monkeypatch.setattr(test_runner, "benchmark_mod", lambda mods, *a, **k: seen.append(mods) or
                        test_runner.PairedResult(ok=True, ms_per_tick=0.1, baseline_ms=0.1, delta_ms=0.0))
    assert lab.main(["mod", "bench", str(d), "--with", str(d)]) == 0
    assert seen == [{"my-mod": str(d)}]


@pytest.mark.parametrize("name", [common.HARNESS_NAME, common.TESTS_MOD_NAME, common.SETTINGS_MOD_NAME, "base", "space-age"])
def test_reserved_names_refused(tmp_path, capsys, name):
    assert lab.main(["mod", "new", str(tmp_path / "x"), "--name", name]) == 2
    assert not (tmp_path / "x").exists()
    d = _mod(tmp_path, name)
    assert lab.main(["mod", "test", str(d)]) == 2
    assert "reserved" in capsys.readouterr().out
    assert "info-json" in _rules(validator.lint_mod(str(d)), "ERROR")


def test_only_unknown_name_lists_available(tmp_path, capsys):
    d = _mod(tmp_path)
    _scenario(d / "lab-tests", "smoke")
    assert lab.main(["mod", "test", str(d), "--only", "nope"]) == 2
    assert "no test scenario named nope; have: smoke" in capsys.readouterr().out


def test_missing_tests_folder(tmp_path, capsys):
    d = _mod(tmp_path)
    assert lab.main(["mod", "test", str(d), "--tests", str(tmp_path / "gone")]) == 2
    assert "no such tests folder" in capsys.readouterr().out


def test_with_mods_tests_do_not_run(tmp_path, monkeypatch):
    d = _mod(tmp_path)
    dep = _mod(tmp_path, "dep")
    _scenario(dep / "scenarios", "dep-own")
    _scenario(d / "lab-tests", "smoke")
    calls = []
    monkeypatch.setattr(test_runner, "test_scenario", lambda mod_dir, slug, *a, **k: calls.append(slug) or
                        test_runner.Result(ok=True, passes=["x"]))
    assert lab.main(["mod", "test", str(d), "--with", str(dep)]) == 0
    assert calls == ["smoke"]


def test_bench_space_age_flag_reaches_runner(tmp_path, monkeypatch):
    d = _mod(tmp_path)
    seen = {}
    monkeypatch.setattr(test_runner, "benchmark_mod", lambda mods, *a, **k: seen.update(k) or
                        test_runner.PairedResult(ok=True, ms_per_tick=0.1, baseline_ms=0.1, delta_ms=0.0))
    assert lab.main(["mod", "bench", str(d), "--space-age"]) == 0
    assert seen["disabled"] == []


def test_check_unused_prototype_data_parses_and_deduplicates():
    log = (
        "0.240 Warning PrototypeLoader.cpp:266: Value ROOT.container.my-box.not_a_real_field was not used.\n"
        "0.241 Warning PrototypeLoader.cpp:266: Value ROOT.container.my-box.picture.hr_version was not used.\n"
        "\n--- stdout ---\n"
        "0.240 Warning PrototypeLoader.cpp:266: Value ROOT.container.my-box.not_a_real_field was not used.\n"
    )
    issues = validator.check_unused_prototype_data(log)
    assert len(issues) == 2
    assert all(i.severity == "WARN" and i.rule == "unused-prototype-data" for i in issues)
    assert [(i.path, "not_a_real_field" in i.message or "picture.hr_version" in i.message) for i in issues] == [
        ("container/my-box", True),
        ("container/my-box", True),
    ]


def test_parse_settings_and_make_settings_mod(tmp_path):
    import subprocess
    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({"my-mod-mult": 3, "my-mod-name": "café\nline2", "my-mod-ctrl": "a\x00b"}))
    parsed = own_mod.parse_settings(str(sf), ["my-mod-mult=7", "my-mod-flag=true", "my-mod-mode=fast"])
    assert parsed == {
        "my-mod-mult": 7, "my-mod-name": "café\nline2", "my-mod-ctrl": "a\x00b",
        "my-mod-flag": True, "my-mod-mode": "fast",
    }
    smod = own_mod.make_settings_mod(parsed, str(tmp_path / "out"), ["my-mod"])
    info = json.load(open(os.path.join(smod, "info.json")))
    assert info["name"] == common.SETTINGS_MOD_NAME and "my-mod" in info["dependencies"]
    lua = open(os.path.join(smod, "settings-final-fixes.lua"), encoding="utf-8").read()
    assert '["my-mod-mult"] = 7' in lua and '["my-mod-flag"] = true' in lua and '["my-mod-mode"] = "fast"' in lua
    assert "café\\nline2" in lua and "\\u" not in lua and "\\000" in lua
    luac, is_52, _ = validator._luac_info()
    if luac and is_52:
        for fn in ("settings-final-fixes.lua", "control.lua"):
            p = subprocess.run([luac, "-p", os.path.join(smod, fn)], capture_output=True, text=True)
            assert p.returncode == 0, f"{fn} failed luac5.2: {p.stderr}"
    for bad in (["missing_equals"], ["k=null"], ["k=NaN"], ["k=Infinity"]):
        with pytest.raises(ValueError):
            own_mod.parse_settings(None, bad)
    bad_json = tmp_path / "bad.json"
    bad_json.write_text('{"x": null}')
    with pytest.raises(ValueError):
        own_mod.parse_settings(str(bad_json), None)
    tcfg_dir = tmp_path / "tcfg"
    tcfg_dir.mkdir()
    (tcfg_dir / "test.json").write_text('{"settings": {"x": null}}')
    with pytest.raises(ValueError):
        own_mod.load_test_config(str(tcfg_dir))


def test_prototype_resolve_and_diffs():
    base = {
        "container": {"wooden-chest": {"name": "wooden-chest", "max_health": 100, "picture": {"width": 64, "height": 64}}},
        "item": {"wooden-chest": {"name": "wooden-chest", "stack_size": 50}},
        "recipe": {"old-recipe": {"name": "old-recipe"}},
    }
    mod = {
        "container": {
            "wooden-chest": {"name": "wooden-chest", "max_health": 200, "picture": {"width": 64, "height": 64}},
            "steel-box": {"name": "steel-box", "max_health": 350, "extra": True, "picture": {"width": 128, "height": 64}},
        },
        "item": {"wooden-chest": {"name": "wooden-chest", "stack_size": 50}},
        "recipe": {},
    }
    summary = own_mod.diff_dumps(base, mod)
    assert summary["added"] == ["container/steel-box"]
    assert summary["removed"] == ["recipe/old-recipe"]
    assert summary["modified"] == {"container/wooden-chest": ["max_health"]}

    key, proto, ambig = own_mod.resolve_prototype(mod, "steel-box")
    assert key == "container/steel-box" and proto["max_health"] == 350 and ambig == []
    key, proto, ambig = own_mod.resolve_prototype(mod, "wooden-chest")
    assert key is None and ambig == ["container/wooden-chest", "item/wooden-chest"]
    key, proto, ambig = own_mod.resolve_prototype(mod, "container/wooden-chest")
    assert key == "container/wooden-chest" and proto["max_health"] == 200

    changes = own_mod.diff_prototypes(mod["container"]["steel-box"], base["container"]["wooden-chest"])
    by_path = {path: (op, ov, nv) for op, path, ov, nv in changes}
    assert by_path["extra"] == ("+", None, True)
    assert by_path["max_health"] == ("~", 100, 350)
    assert by_path["picture.width"] == ("~", 64, 128)

    # Bool vs int must not be conflated (Python has True == 1, False == 0).
    b_bool = {"item": {"x": {"flag": False, "nested": {"v": True}}}}
    m_int = {"item": {"x": {"flag": 0, "nested": {"v": 1}}}}
    assert own_mod.diff_dumps(b_bool, m_int)["modified"] == {"item/x": ["flag", "nested"]}
    bd = {p: (op, ov, nv) for op, p, ov, nv in own_mod.diff_prototypes(m_int["item"]["x"], b_bool["item"]["x"])}
    assert bd["flag"] == ("~", False, 0) and bd["nested.v"] == ("~", True, 1)


def test_mod_inspect_cli_summary_diff_and_json(tmp_path, monkeypatch, capsys):
    d = _mod(tmp_path)
    base_dump = {"container": {"wooden-chest": {"name": "wooden-chest", "max_health": 100}}}
    mod_dump = {"container": {
        "wooden-chest": {"name": "wooden-chest", "max_health": 150},
        "my-chest": {"name": "my-chest", "max_health": 300},
    }}

    def fake_load(mods, *a, **k):
        return test_runner.Result(ok=True, dump=base_dump if not mods else mod_dump)

    monkeypatch.setattr(test_runner, "load_data_stage", fake_load)
    assert lab.main(["mod", "inspect", str(d), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["added"] == ["container/my-chest"] and out["modified"] == {"container/wooden-chest": ["max_health"]}

    assert lab.main(["mod", "inspect", str(d), "my-chest", "--diff", "wooden-chest", "--json"]) == 0
    diff_out = json.loads(capsys.readouterr().out)
    assert diff_out["changed"]["max_health"] == {"from": 150, "to": 300}

    assert lab.main(["mod", "inspect", str(d), "container/wooden-chest", "--diff", "vanilla", "--json"]) == 0
    vdiff = json.loads(capsys.readouterr().out)
    assert vdiff["changed"]["max_health"] == {"from": 100, "to": 150}

    assert lab.main(["mod", "inspect", str(d), "--filter", "["]) == 2


def test_save_test_discovery_and_test_json(tmp_path, monkeypatch):
    d = _mod(tmp_path)
    mig = d / "lab-tests" / "migration"
    mig.mkdir(parents=True)
    (mig / "test.lua").write_text("")
    (mig / "test.json").write_text(json.dumps({"mode": "added-later", "ticks": 240, "settings": {"my-opt": 2}}))
    assert own_mod.is_save_test(str(mig))
    assert own_mod.extra_tests(str(d / "lab-tests")) == ["migration"]

    seen = []

    def fake_save(mods, **k):
        seen.append((sorted(mods), k))
        return test_runner.Result(ok=True, passes=["migrated"])

    monkeypatch.setattr(test_runner, "test_save", fake_save)
    assert lab.main(["mod", "test", str(d)]) == 0
    assert len(seen) == 1
    mod_names, kw = seen[0]
    assert common.TESTS_MOD_NAME in mod_names and common.SETTINGS_MOD_NAME in mod_names and "my-mod" in mod_names
    assert kw["ticks"] == 240 and set(kw["added_later"]) == set(mod_names)


def test_mod_test_added_later_builtin_smoke(tmp_path, monkeypatch, capsys):
    d = _mod(tmp_path)
    # A mode:"save" test must NOT suppress --added-later's migration check.
    save_file = tmp_path / "existing.zip"
    save_file.write_bytes(b"zip")
    st = d / "lab-tests" / "loaded"
    st.mkdir(parents=True)
    (st / "test.lua").write_text("")
    (st / "test.json").write_text(json.dumps({"mode": "save", "save": str(save_file)}))

    seen = []
    monkeypatch.setattr(test_runner, "test_save", lambda mods, **k: seen.append((mods, k)) or
                        test_runner.Result(ok=True, passes=["mod_active"]))
    assert lab.main(["mod", "test", str(d), "--added-later"]) == 0
    assert len(seen) == 1 and common.TESTS_MOD_NAME in seen[0][0]
    assert seen[0][1]["save"] is None and set(seen[0][1]["added_later"]) == set(seen[0][0])

    # --added-later and --save are mutually exclusive.
    assert lab.main(["mod", "test", str(d), "--added-later", "--save", str(save_file)]) == 2
    assert "cannot be used together" in capsys.readouterr().out

    # Shipped scenarios cannot declare mode: added-later or save.
    ship = _scenario(d / "scenarios", "bad-ship")
    (ship / "test.json").write_text(json.dumps({"mode": "added-later"}))
    assert lab.main(["mod", "test", str(d)]) == 2
    assert "shipped scenarios only support mode 'scenario'" in capsys.readouterr().out


def test_test_save_merges_seed_into_map_gen_settings(tmp_path, monkeypatch):
    FakeModInstance.tmp = str(tmp_path)
    monkeypatch.setattr(test_runner, "Instance", FakeModInstance)
    monkeypatch.setattr(test_runner, "parse_test", lambda rc, log: test_runner.Result(ok=True, passes=["ok"]))

    test_runner.test_save({"my-mod": "x"}, added_later=["my-mod"], seed=777,
                          map_gen_settings={"width": 64})
    mgs = json.load(open(tmp_path / "map-gen-settings.json"))
    assert mgs == {"seed": 777, "width": 64}

    # Explicit seed inside map_gen_settings takes precedence over seed arg.
    test_runner.test_save({"my-mod": "x"}, added_later=["my-mod"], seed=777,
                          map_gen_settings={"seed": 999, "width": 64})
    mgs = json.load(open(tmp_path / "map-gen-settings.json"))
    assert mgs == {"seed": 999, "width": 64}


def test_mod_bench_save_and_no_baseline(tmp_path, monkeypatch, capsys):
    d = _mod(tmp_path)
    save = tmp_path / "factory.zip"
    save.write_bytes(b"zip")
    seen = {}

    def fake_bench(mods, ticks, runs, factorio, **k):
        seen.update(k)
        return test_runner.PairedResult(ok=True, ms_per_tick=0.45, baseline_ms=None, delta_ms=None)

    monkeypatch.setattr(test_runner, "benchmark_mod", fake_bench)
    assert lab.main(["mod", "bench", str(d), "--save", str(save), "--no-baseline", "--budget-ms", "1.0"]) == 0
    assert seen["save"] == str(save) and seen["baseline"] is False
    assert "no baseline" in capsys.readouterr().out
    assert lab.main(["mod", "bench", str(d), "--save", str(save), "--no-baseline", "--budget-ms", "0.2"]) == 1


def test_action_yml_has_no_unquoted_input_interpolation_in_run():
    text = open(os.path.join(ROOT, "action.yml"), encoding="utf-8").read()
    assert "using: composite" in text
    # Every ${{ inputs.* }} must appear in env: or with:/key:, never inside a bash run: block.
    in_run = False
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.startswith("run:"):
            in_run = True
            run_indent = indent
            continue
        if in_run and stripped and indent <= run_indent:
            in_run = False
        if in_run:
            assert "${{ inputs." not in line, f"action.yml:{i} interpolates inputs directly in shell run block"


def test_engine_api_version_and_mod_check_strict_and_locale(tmp_path, monkeypatch, capsys):
    assert isinstance(common.ENGINE_API_VERSION, int) and common.ENGINE_API_VERSION >= 1
    d = _mod(tmp_path)
    (d / "control.lua").write_text("local x = math.random()\n")
    (d / "locale" / "en").mkdir(parents=True)
    (d / "locale" / "en" / "locale.cfg").write_text("[entity-name]\nmy-box=My box\n")

    mod_dump = {"container": {"my-box": {}, "my-untranslated": {}, "wooden-chest": {}}}
    base_dump = {"container": {"wooden-chest": {}}}

    def fake_load(mods, factorio=None, disabled=None, check_unused=True):
        return test_runner.Result(ok=True, dump=mod_dump if mods else base_dump)

    monkeypatch.setattr(test_runner, "load_data_stage", fake_load)

    # Without --strict, math.random warning exits 0; with --strict it exits 1.
    assert lab.main(["mod", "check", str(d)]) == 0
    assert lab.main(["mod", "check", str(d), "--strict"]) == 1

    # Remove warning, verify --locale catches untranslated prototype via both --prefix and baseline diff.
    (d / "control.lua").write_text("local x = 1\n")
    capsys.readouterr()
    assert lab.main(["mod", "check", str(d), "--locale", "--prefix", "my-"]) == 1
    assert "my-untranslated" in capsys.readouterr().out

    assert lab.main(["mod", "check", str(d), "--locale"]) == 1
    assert "my-untranslated" in capsys.readouterr().out

    # Adding the missing locale makes --locale --strict pass.
    (d / "locale" / "en" / "locale.cfg").write_text("[entity-name]\nmy-box=My box\nmy-untranslated=Box 2\n")
    assert lab.main(["mod", "check", str(d), "--locale", "--strict"]) == 0
    assert lab.main(["mod", "check", str(d), "--locale", "--prefix", "my-", "--strict"]) == 0

    # If baseline load fails (e.g. dependency coupling), emit WARN [locale-baseline] -> fails under --strict.
    def fail_base(mods, factorio=None, disabled=None, check_unused=True):
        if not mods:
            return test_runner.Result(ok=False, reason="baseline failed")
        return test_runner.Result(ok=True, dump=mod_dump)

    monkeypatch.setattr(test_runner, "load_data_stage", fail_base)
    assert lab.main(["mod", "check", str(d), "--locale"]) == 0
    assert lab.main(["mod", "check", str(d), "--locale", "--strict"]) == 1
    assert "locale-baseline" in capsys.readouterr().out

    # --prefix requires --locale, and empty --prefix is rejected.
    assert lab.main(["mod", "check", str(d), "--prefix", "my-"]) == 2
    assert "--prefix requires --locale" in capsys.readouterr().out
    assert lab.main(["mod", "check", str(d), "--locale", "--prefix", ""]) == 2
    assert "must not be empty" in capsys.readouterr().out


def test_mod_files_safe_copy_traversal_and_symlink_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr(test_runner, "find_factorio", lambda f=None: "/bin/true")
    monkeypatch.setattr(test_runner, "factorio_root", lambda b: str(tmp_path))

    d = _mod(tmp_path / "src")
    (d / "control.lua").write_text("-- original\n")
    (d / "sub").mkdir()
    (d / "sub" / "real.lua").write_text("return 1\n")
    # Intra-mod symlink is allowed and dereferenced safely during copy.
    os.symlink(str(d / "sub" / "real.lua"), str(d / "intra.lua"))

    with test_runner.Instance({"my-mod": str(d)},
                              mod_files={"my-mod": {"generated/cfg.lua": "return 42\n", "control.lua": "-- injected\n"}}) as inst:
        injected_dir = os.path.join(inst.mods, "my-mod")
        assert not os.path.islink(injected_dir)
        assert open(os.path.join(injected_dir, "generated", "cfg.lua")).read() == "return 42\n"
        assert open(os.path.join(injected_dir, "control.lua")).read() == "-- injected\n"
        assert not os.path.islink(os.path.join(injected_dir, "intra.lua"))
    # Source checkout must be completely untouched.
    assert (d / "control.lua").read_text() == "-- original\n"
    assert not (d / "generated").exists()

    # Path traversal and invalid relative paths must be rejected.
    for bad in ("../escape.lua", "/etc/passwd", "a/../../escape.lua", "", "a\x00b.lua", "C:\\evil.lua", "./a.lua"):
        with pytest.raises(ValueError):
            test_runner.Instance({"my-mod": str(d)}, mod_files={"my-mod": {bad: "x"}})

    # Unknown mod in mod_files must be rejected.
    with pytest.raises(ValueError, match="unknown mod"):
        test_runner.Instance({"my-mod": str(d)}, mod_files={"ghost": {"a.lua": "x"}})

    # Escaping symlink inside source mod must be rejected when copying for mod_files.
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    os.symlink(str(outside), str(d / "escape.lua"))
    with pytest.raises(ValueError, match="escaping mod directory"):
        test_runner.Instance({"my-mod": str(d)}, mod_files={"my-mod": {"cfg.lua": "return 1\n"}})


def test_parse_verbose_timings_and_top_subsystems():
    log = (
        "log header\n"
        + test_runner.STDOUT_MARK
        + "  Performed 2 updates in 0.400 ms\n"
        + "  avg: 0.200 ms, min: 0.150 ms, max: 0.250 ms\n"
        + "run 1:\n"
        + "tick,timestamp,wholeUpdate,gameUpdate,entityUpdate,scriptUpdate,\n"
        + "t0,10,500000,490000,100000,300000,\n"
        + "t1,20,300000,290000,100000,100000,\n"
        + "run 2:\n"
        + "tick,timestamp,wholeUpdate,gameUpdate,entityUpdate,scriptUpdate,\n"
        + "t0,10,200000,195000,50000,120000,\n"
        + "t1,20,240000,235000,70000,160000,\n"
        + "   0.350 Goodbye\n"
    )
    runs = test_runner.parse_verbose_timings(log)
    assert len(runs) == 2
    assert "tick" not in runs[0] and "timestamp" not in runs[0]
    assert abs(runs[0]["scriptUpdate"] - 0.200) < 1e-9
    assert abs(runs[1]["wholeUpdate"] - 0.220) < 1e-9
    assert abs(runs[1]["entityUpdate"] - 0.060) < 1e-9
    assert abs(runs[1]["scriptUpdate"] - 0.140) < 1e-9

    top = test_runner.top_subsystem_deltas(runs[1], limit=5)
    assert [k for k, _ in top] == ["scriptUpdate", "entityUpdate"]


def test_parse_quantities_deduplicates_stdout_echo():
    line = "   0.317 iron-ore: totalEntityCount=642, totalRichness=314001, minRichness=1, avgRichness=489.0981, maxRichness=1602\n"
    line2 = "   0.317 big-rock: totalEntityCount=49, totalRichness=0, minRichness=0, avgRichness=0.0000, maxRichness=0\n"
    log = line + line2 + test_runner.STDOUT_MARK + line + line2
    q = test_runner.parse_quantities(log)
    assert q["iron-ore"] == {
        "count": 642, "total_richness": 314001, "min_richness": 1, "avg_richness": 489.0981, "max_richness": 1602,
    }
    assert q["big-rock"]["count"] == 49 and q["big-rock"]["total_richness"] == 0


def test_benchmark_configs_balanced_ab_ba_schedule_and_dispersion(tmp_path, monkeypatch):
    created = []

    class FakeCfgInstance:
        def __init__(self, mods, factorio=None, keep=False, disabled=None, harness=False, mod_files=None):
            self.work = str(tmp_path / f"w-{len(created)}")
            os.makedirs(self.work, exist_ok=True)
            self.tag = "b" if (mod_files and "heavy" in str(mod_files)) else "a"
            created.append(self.tag)

        def run(self, args, timeout):
            if args[0] == "--create":
                open(args[1], "w").close()
            return 0, ""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(test_runner, "Instance", FakeCfgInstance)

    order = []
    # Linear drift (+0.10 per invocation) PLUS order bias cancelled by AB / BA pairing.
    def fake_bench(inst, save, ticks, timeout):
        idx = len(order)
        order.append(inst.tag)
        drift = 0.10 * idx
        true_cost = 0.50 if inst.tag == "b" else 0.10
        return true_cost + drift, "", 0

    monkeypatch.setattr(test_runner, "_bench_save", fake_bench)

    with pytest.raises(ValueError, match="blocks"):
        test_runner.benchmark_configs({"m": "x"}, blocks=0)

    r = test_runner.benchmark_configs(
        {"m": "x"},
        config_a={"mod_files": {"m": {"c.lua": "light"}}},
        config_b={"mod_files": {"m": {"c.lua": "heavy"}}},
        ticks=120,
        blocks=2,
    )
    assert r.ok, r.reason
    # Exact AB, BA, AB, BA schedule across 2 blocks = 8 invocations, 4 pairs.
    assert order == ["a", "b", "b", "a", "a", "b", "b", "a"]
    assert len(r.deltas) == 4
    # AB pairs give 0.40 + 0.10 = 0.50; BA pairs give 0.40 - 0.10 = 0.30; median is exact 0.40!
    assert abs(r.delta_ms - 0.40) < 1e-9
    assert abs(r.min_delta_ms - 0.30) < 1e-9
    assert abs(r.max_delta_ms - 0.50) < 1e-9
    assert abs(r.iqr_ms - 0.20) < 1e-9


def test_run_mod_validation_errors():
    with pytest.raises(ValueError, match="ticks > 0"):
        test_runner.run_mod({"m": "x"}, ticks=0, player=True)
    with pytest.raises(ValueError, match="ticks > 0"):
        test_runner.run_mod({"m": "x"}, ticks=0, added_later=["m"])
    with pytest.raises(ValueError, match="ticks > 0"):
        test_runner.run_mod({"m": "x"}, ticks=0, phase2_mods={"m": "y"})
    with pytest.raises(ValueError, match="unknown mod"):
        test_runner.run_mod({"m": "x"}, ticks=10, added_later=["nope"])
    with pytest.raises(ValueError, match="unknown mod"):
        test_runner.run_mod({"m": "x"}, ticks=10, mod_files={"nope": {"a.lua": "x"}})
    with pytest.raises(ValueError, match="result_prefix"):
        test_runner.run_mod({"m": "x"}, ticks=10, result_prefix="")


def test_cli_json_outputs_and_validations(tmp_path, monkeypatch, capsys):
    assert common.ENGINE_API_VERSION == 3

    # 1. lab doctor --json
    with monkeypatch.context() as mp:
        mp.setattr(common, "find_factorio", lambda f=None: "/fake/bin/x64/factorio")
        mp.setattr(common, "find_blender", lambda b=None: (_ for _ in ()).throw(FileNotFoundError()))
        mp.setattr(lab.subprocess, "run", lambda *a, **k: type("P", (), {"stdout": "Version: 2.1.28", "returncode": 0})())
        assert lab.main(["doctor", "--json"]) == 0
        doc = json.loads(capsys.readouterr().out)
        assert doc["ready"] is True and doc["engine_api_version"] == 3 and doc["factorio"]["version"] == "2.1.28"

    # 2. lab mod check --json (pass, real issues serialization, and data-stage failure)
    d = _mod(tmp_path)
    (d / "control.lua").write_text("local x = 1\n")
    monkeypatch.setattr(test_runner, "load_data_stage", lambda *a, **k: test_runner.Result(ok=True, dump={}))
    assert lab.main(["mod", "check", str(d), "--json"]) == 0
    chk = json.loads(capsys.readouterr().out)
    assert chk["ok"] is True and chk["data_stage_ok"] is True and chk["errors"] == 0

    (d / "control.lua").write_text("global.bad = 1\nlocal r = math.random()\n")
    assert lab.main(["mod", "check", str(d), "--json"]) == 1
    chk_iss = json.loads(capsys.readouterr().out)
    assert chk_iss["ok"] is False and chk_iss["errors"] >= 1 and chk_iss["warnings"] >= 1
    assert any(it["rule"] == "no-global" and it["path"].endswith("control.lua") for it in chk_iss["issues"])
    (d / "control.lua").write_text("local x = 1\n")

    monkeypatch.setattr(test_runner, "load_data_stage", lambda *a, **k: test_runner.Result(ok=False, reason="boom"))
    assert lab.main(["mod", "check", str(d), "--json"]) == 1
    chk_fail = json.loads(capsys.readouterr().out)
    assert chk_fail["ok"] is False and chk_fail["data_stage_ok"] is False and chk_fail["data_stage_reason"] == "boom"

    # 3. lab mod test --json + --upgrade-from validations
    _scenario(d / "lab-tests", "smoke")
    monkeypatch.setattr(test_runner, "test_scenario", lambda *a, **k: test_runner.Result(ok=True, passes=["ok1"]))
    assert lab.main(["mod", "test", str(d), "--json"]) == 0
    tres = json.loads(capsys.readouterr().out)
    assert tres["ok"] is True and tres["passed"] == 1 and tres["tests"][0]["name"] == "smoke"

    other = _mod(tmp_path / "wrong-name", name="different-mod")
    assert lab.main(["mod", "test", str(d), "--upgrade-from", str(other)]) == 2
    assert "expected 'my-mod'" in capsys.readouterr().out
    assert lab.main(["mod", "test", str(d), "--added-later", "--upgrade-from", str(d)]) == 2
    assert "cannot be used together" in capsys.readouterr().out

    # 4. lab mod bench --json + auto-verbose on budget failure
    bench_calls = []

    def fake_bench(mods, ticks, runs, factorio=None, **kw):
        bench_calls.append((runs, kw.get("verbose", False)))
        if kw.get("verbose"):
            return test_runner.PairedResult(
                ok=True, ms_per_tick=0.5, baseline_ms=0.1, delta_ms=0.4, deltas=[0.4],
                subsystems_ms={"scriptUpdate": 0.42}, baseline_subsystems_ms={"scriptUpdate": 0.02},
                subsystem_deltas_ms={"scriptUpdate": 0.40},
            )
        return test_runner.PairedResult(ok=True, ms_per_tick=0.5, baseline_ms=0.1, delta_ms=0.4, deltas=[0.4])

    monkeypatch.setattr(test_runner, "benchmark_mod", fake_bench)
    assert lab.main(["mod", "bench", str(d), "--budget-ms", "0.2", "--json"]) == 1
    bres = json.loads(capsys.readouterr().out)
    assert bres["ok"] is False and bres["over_budget"] is True
    assert bench_calls == [(3, False), (1, True)]
    assert bres["top_subsystems"][0]["name"] == "scriptUpdate"

    # 5. lab mod preview --json + argument validation
    monkeypatch.setattr(test_runner, "generate_map_preview", lambda mods, out, **kw: test_runner.PreviewResult(
        ok=True, out_path=os.path.abspath(out),
        quantities={"iron-ore": {"count": 100, "total_richness": 50000, "min_richness": 10, "avg_richness": 500.0, "max_richness": 900}},
    ))
    assert lab.main(["mod", "preview", str(d), "--out", str(tmp_path / "p.png"), "--size", "256",
                     "--offset", "10,-20", "--quantities", "iron-ore", "--json"]) == 0
    pres = json.loads(capsys.readouterr().out)
    assert pres["ok"] is True and pres["size"] == 256 and pres["offset"] == [10, -20]
    assert pres["quantities"]["iron-ore"]["count"] == 100

    assert lab.main(["mod", "preview", str(d), "--offset", "bad"]) == 2
    assert "--offset expects X,Y" in capsys.readouterr().out
    assert lab.main(["mod", "preview", str(d), "--size", "0"]) == 2
    assert "--size must be >= 1" in capsys.readouterr().out


def test_render_injects_art_dir_via_python_expr(tmp_path, monkeypatch):
    d = _mod(tmp_path)
    script = d / "art" / "m.py"
    script.parent.mkdir()
    script.write_text("# dummy\n")
    seen_cmd = []
    monkeypatch.setattr(common, "find_blender", lambda b=None: "/usr/bin/blender")
    monkeypatch.setattr(test_runner, "run_process", lambda cmd, **kw: seen_cmd.extend(cmd) or (1, "fail"))
    assert lab.main(["mod", "render", str(d), "art/m.py"]) == 1
    idx_expr = seen_cmd.index("--python-expr")
    idx_p = seen_cmd.index("-P")
    assert idx_expr < idx_p
    assert "sys.path.insert(0," in seen_cmd[idx_expr + 1] and "art" in seen_cmd[idx_expr + 1]


def test_instance_rejects_unsafe_mod_names_without_deleting_external_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(test_runner, "find_factorio", lambda f=None: "/bin/true")
    monkeypatch.setattr(test_runner, "factorio_root", lambda b: str(tmp_path))

    d = _mod(tmp_path / "src")
    victim = tmp_path / "victim"
    victim.mkdir()
    sentinel = victim / "keep.txt"
    sentinel.write_text("precious")

    for bad_name in (str(victim), "../victim", "a/b", "a\\b", ".", "..", "", "bad:name"):
        with pytest.raises(ValueError):
            test_runner.Instance({bad_name: str(d)})
        assert sentinel.read_text() == "precious"

    with test_runner.Instance({"my-mod": str(d)}) as inst:
        for bad_name in (str(victim), "../victim", "a/b"):
            with pytest.raises(ValueError):
                inst.swap_mod(bad_name, str(d))
            assert sentinel.read_text() == "precious"


def test_upgrade_direction_and_json_validation_errors_and_bench_summary_and_stale_preview(tmp_path, monkeypatch, capsys):
    # 1. --upgrade-from rejects equal-version and downgrade (newer source) mods, and emits JSON on --json.
    v1 = _mod(tmp_path / "v1", name="upg", version="0.1.0")
    v2 = _mod(tmp_path / "v2", name="upg", version="0.2.0")
    v2_same = _mod(tmp_path / "v2s", name="upg", version="0.2.0")
    v3 = _mod(tmp_path / "v3", name="upg", version="0.3.0")

    assert lab.main(["mod", "test", str(v2), "--upgrade-from", str(v2_same), "--json"]) == 2
    err_eq = json.loads(capsys.readouterr().out)
    assert err_eq["ok"] is False and "strictly older" in err_eq["error"]

    assert lab.main(["mod", "test", str(v2), "--upgrade-from", str(v3), "--json"]) == 2
    err_down = json.loads(capsys.readouterr().out)
    assert err_down["ok"] is False and "strictly older" in err_down["error"]

    # 2. Exit-code-2 validation errors produce valid JSON across check, inspect, test, bench, preview.
    assert lab.main(["mod", "check", str(v1), "--prefix", "upg-", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    assert lab.main(["mod", "inspect", str(tmp_path / "missing"), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    assert lab.main(["mod", "test", str(v1), "--added-later", "--save", str(tmp_path / "x.zip"), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    assert lab.main(["mod", "bench", str(v1), "--save", str(tmp_path / "missing.zip"), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    assert lab.main(["mod", "preview", str(v1), "--offset", "nope", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 3. bench --json --summary writes Markdown summary AND preserves over-budget error + diagnostic_error on verbose fail.
    summary_file = tmp_path / "summary.md"

    def fake_bench_diag_fail(mods, ticks, runs, factorio=None, **kw):
        if kw.get("verbose"):
            return test_runner.PairedResult(ok=False, reason="no verbose timing output")
        return test_runner.PairedResult(ok=True, ms_per_tick=0.6, baseline_ms=0.1, delta_ms=0.5, deltas=[0.5])

    with monkeypatch.context() as mp:
        mp.setattr(test_runner, "benchmark_mod", fake_bench_diag_fail)
        assert lab.main(["mod", "bench", str(v1), "--budget-ms", "0.2", "--summary", str(summary_file), "--json"]) == 1
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is False and out["over_budget"] is True
        assert out["diagnostic_error"] == "no verbose timing output"
        assert "### Mod UPS:" in summary_file.read_text() and "FAIL" in summary_file.read_text()

    # 4. _bench_save_verbose preserves avg but sets subs=None when verbose CSV is missing, and
    #    benchmark_mod(verbose=True) surfaces "no verbose timing output" through the real path.
    class FakeNoVerboseInst:
        def __init__(self, mods, factorio=None, disabled=None):
            self.work = str(tmp_path / "nv-work")
            os.makedirs(self.work, exist_ok=True)

        def set_enabled(self, enabled, disabled=None):
            pass

        def run(self, args, timeout):
            if args[0] == "--create":
                open(args[1], "w").close()
                return 0, ""
            return 0, "log" + test_runner.STDOUT_MARK + "  avg: 0.1 ms\n  avg: 0.2 ms\n"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    ms, subs, _, _ = test_runner._bench_save_verbose(FakeNoVerboseInst({}), "s.zip", 10, 60)
    assert ms == 0.2 and subs is None
    with monkeypatch.context() as mp:
        mp.setattr(test_runner, "Instance", FakeNoVerboseInst)
        br = test_runner.benchmark_mod({"upg": str(v1)}, ticks=10, rounds=1, verbose=True)
        assert not br.ok and "no verbose timing output" in br.reason

    # 4b. parse_verbose_timings rejects truncated tick counts, malformed numeric rows, and empty columns.
    trunc_log = (
        test_runner.STDOUT_MARK
        + "run 1:\ntick,timestamp,scriptUpdate,\nt0,10,100000,\n"
        + "run 2:\ntick,timestamp,scriptUpdate,\nt0,10,100000,\n"
    )
    assert test_runner.parse_verbose_timings(trunc_log, expected_ticks=2) == [None, None]
    malformed_log = (
        test_runner.STDOUT_MARK
        + "run 1:\ntick,timestamp,scriptUpdate,\nt0,10,100000,\nt1,20,NaN_BAD,\n"
    )
    assert test_runner.parse_verbose_timings(malformed_log, expected_ticks=2) == [None]
    no_cols_log = test_runner.STDOUT_MARK + "run 1:\ntick,timestamp,\nt0,10,\n"
    assert test_runner.parse_verbose_timings(no_cols_log, expected_ticks=1) == [None]

    # 5. generate_map_preview rejects stale-only, invalid-PNG, and missing-quantity runs without clobbering dest.
    stale = tmp_path / "stale.png"
    stale.write_bytes(b"stale-bytes")

    class FakePreviewInst:
        mode = "empty"

        def __init__(self, mods, factorio=None, disabled=None):
            self.work = str(tmp_path / f"prev-work-{self.mode}")
            os.makedirs(self.work, exist_ok=True)

        def run(self, args, timeout):
            out = args[args.index("--generate-map-preview") + 1]
            if self.mode == "garbage":
                with open(out, "wb") as f:
                    f.write(b"not a real png at all")
            elif self.mode == "missing-qty":
                from PIL import Image
                Image.new("RGB", (64, 64), (10, 20, 30)).save(out, format="PNG")
                return 0, "   0.1 iron-ore: totalEntityCount=5, totalRichness=10, minRichness=1, avgRichness=2.0, maxRichness=3\n"
            return 0, "no output"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    with monkeypatch.context() as mp:
        mp.setattr(test_runner, "Instance", FakePreviewInst)
        FakePreviewInst.mode = "empty"
        pr = test_runner.generate_map_preview({"upg": str(v1)}, str(stale), size=64)
        assert not pr.ok and stale.read_bytes() == b"stale-bytes"

        FakePreviewInst.mode = "garbage"
        pr2 = test_runner.generate_map_preview({"upg": str(v1)}, str(stale), size=64)
        assert not pr2.ok and "invalid preview PNG" in pr2.reason and stale.read_bytes() == b"stale-bytes"

        FakePreviewInst.mode = "missing-qty"
        pr3 = test_runner.generate_map_preview({"upg": str(v1)}, str(stale), size=64, quantities=["iron-ore", "copper-ore"])
        assert not pr3.ok and "copper-ore" in pr3.reason and stale.read_bytes() == b"stale-bytes"

    # 6. argparse type errors emit valid JSON when --json is passed.
    assert lab.main(["mod", "preview", str(v1), "--size", "invalid", "--json"]) == 2
    ap_err1 = json.loads(capsys.readouterr().out)
    assert ap_err1["ok"] is False and "invalid" in ap_err1["error"]

    assert lab.main(["mod", "bench", str(v1), "--budget-ms", "bad", "--json"]) == 2
    ap_err2 = json.loads(capsys.readouterr().out)
    assert ap_err2["ok"] is False and "bad" in ap_err2["error"]

    # 7. run_mod(require_finish=True) requires player=True.
    with pytest.raises(ValueError, match="require_finish"):
        test_runner.run_mod({"upg": str(v1)}, ticks=10, player=False, require_finish=True)


def test_lint_mod_active_write_warn_and_with_dep_not_linted(tmp_path, monkeypatch, capsys):
    from PIL import Image

    target = _mod(tmp_path / "t", name="target-mod")
    (target / "control.lua").write_text("local row = {}\nrow.active = true\n", encoding="utf-8")
    issues = validator.lint_mod(str(target))
    assert _rules(issues, "WARN") == ["no-active-write"]
    assert _rules(issues, "ERROR") == []

    # Clean target without active write for strict --with isolation test
    (target / "control.lua").write_text("local x = 1\n", encoding="utf-8")
    dep = _mod(tmp_path / "d", name="dep-mod")
    (dep / "tests").mkdir()
    (dep / "tests" / "runner.lua").write_text("os.execute('echo hi')\n", encoding="utf-8")
    (dep / "graphics").mkdir()
    Image.new("RGBA", (32, 32)).save(dep / "graphics" / "too-small.png")
    (dep / "locale" / "en").mkdir(parents=True)
    (dep / "locale" / "en" / "dep.cfg").write_text("[item-name]\ntm-shared=Shared From Dep\n", encoding="utf-8")

    # Dep's Lua errors, undersized sprite, and unused-prototype warning must fail checking dep directly
    # but NOT fail `lab mod check target --with dep --locale --strict`.
    dep_unused = "   0.500 Warning PrototypeLoader.cpp:10: Value ROOT.item.dep-item.stale_field was not used.\n"
    base_dump = {
        "item": {"dep-item": {"name": "dep-item", "icon": "__dep-mod__/graphics/too-small.png", "icon_size": 64}},
    }
    mod_dump = {
        "item": {
            "dep-item": {"name": "dep-item", "icon": "__dep-mod__/graphics/too-small.png", "icon_size": 64},
            "tm-shared": {"name": "tm-shared"},
        },
    }

    def fake_load(mods, factorio=None, disabled=None, check_unused=True):
        is_target = "target-mod" in mods
        log = dep_unused if check_unused else ""
        return test_runner.Result(ok=True, dump=mod_dump if is_target else base_dump, log=log)

    monkeypatch.setattr(test_runner, "load_data_stage", fake_load)

    # Checking dep directly fails on its Lua error + undersized sprite + unused field
    rc_dep = lab.main(["mod", "check", str(dep), "--strict", "--json"])
    dep_payload = json.loads(capsys.readouterr().out)
    assert rc_dep == 1
    dep_rules = {i["rule"] for i in dep_payload["issues"]}
    assert {"no-os-io", "sprite-spec", "unused-prototype-data"} <= dep_rules

    # Checking target --with dep --locale --strict succeeds with 0 errors and 0 warnings
    rc = lab.main(["mod", "check", str(target), "--with", str(dep), "--locale", "--strict", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    assert payload["errors"] == 0 and payload["warnings"] == 0
    assert not any("dep-mod" in i["path"] or i["rule"] in ("no-os-io", "sprite-spec", "unused-prototype-data") for i in payload["issues"])

    # A target-added unused-prototype warning is still reported even when dep warnings are filtered out
    target_unused = "   0.501 Warning PrototypeLoader.cpp:10: Value ROOT.item.tm-shared.bad_key was not used.\n"

    def fake_load_target_warn(mods, factorio=None, disabled=None, check_unused=True):
        is_target = "target-mod" in mods
        log = (dep_unused + target_unused) if (is_target and check_unused) else (dep_unused if check_unused else "")
        return test_runner.Result(ok=True, dump=mod_dump if is_target else base_dump, log=log)

    monkeypatch.setattr(test_runner, "load_data_stage", fake_load_target_warn)
    rc_warn = lab.main(["mod", "check", str(target), "--with", str(dep), "--strict", "--json"])
    warn_payload = json.loads(capsys.readouterr().out)
    assert rc_warn == 1
    unused_msgs = [i["message"] for i in warn_payload["issues"] if i["rule"] == "unused-prototype-data"]
    assert len(unused_msgs) == 1 and "bad_key" in unused_msgs[0], unused_msgs


def test_first_error_bridges_blank_line_in_non_recoverable_traceback():
    log = (
        "   0.877 Script @__demo__/control.lua:1: ok\n"
        "   0.911 Goodbye\n"
        + test_runner.STDOUT_MARK
        + "   0.877 Checksum for script __demo__/control.lua: 123\n"
        + "Error: The mod Demo (1.0.0) caused a non-recoverable error.\n"
        + "Please report this error to the mod author.\n"
        + "\n"
        + "Error while running event demo::on_init()\n"
        + "LuaItemPrototype doesn't contain key fuel_category.\n"
        + "stack traceback:\n"
        + "\t[C]: in function '__index'\n"
        + "\t__demo__/scripts/init.lua:42: in function 'setup'\n"
        + "   0.911 Goodbye\n"
    )
    err = test_runner._first_error(log)
    assert "non-recoverable error" in err
    assert "Error while running event demo::on_init()" in err
    assert "LuaItemPrototype doesn't contain key fuel_category." in err
    assert "__demo__/scripts/init.lua:42" in err
    assert "Goodbye" not in err

    # Unrelated non-traceback text after a blank line must NOT be attached
    unrelated = (
        "Error: Failed to load mods: missing dependency.\n"
        "\n"
        "unrelated summary footer\n"
    )
    err2 = test_runner._first_error(unrelated)
    assert "Failed to load mods" in err2
    assert "unrelated summary footer" not in err2


def test_mod_preview_help_notes_autoplace_only(capsys):
    with pytest.raises(SystemExit) as exc:
        lab.main(["mod", "preview", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--generate-map-preview" in out
    assert "autoplace" in out
    assert "control.lua" in out and "on_init" in out


def test_mod_bench_displays_iqr_and_noisy_host_warnings(tmp_path, monkeypatch, capsys):
    d = _mod(tmp_path)

    def _run_bench(iqr_ms, delta_ms=0.05, extra_args=()):
        def fake_bench(mods, ticks, runs, factorio=None, **kw):
            baseline = kw.get("baseline", True)
            return test_runner.PairedResult(
                ok=True,
                ms_per_tick=0.25,
                baseline_ms=0.20 if baseline else None,
                delta_ms=delta_ms if baseline else None,
                deltas=[delta_ms] if baseline else [],
                iqr_ms=iqr_ms if baseline else None,
                min_delta_ms=delta_ms if baseline else None,
                max_delta_ms=delta_ms if baseline else None,
            )

        monkeypatch.setattr(test_runner, "benchmark_mod", fake_bench)
        rc = lab.main(["mod", "bench", str(d), *extra_args])
        return rc, capsys.readouterr().out

    # 1. No budget, low IQR (0.04 <= 0.10): shows IQR alongside delta, no warning.
    rc, out = _run_bench(0.04)
    assert rc == 0
    assert "delta +0.050, IQR 0.040" in out
    assert "WARNING:" not in out

    # JSON preserves existing keys, reports noisy_host=False and omits warning.
    rc, out = _run_bench(0.04, extra_args=("--json",))
    assert rc == 0
    payload = json.loads(out)
    assert payload["ok"] is True and payload["iqr_ms"] == 0.04
    assert payload["noisy_host"] is False and "warning" not in payload

    # 2. No budget, exact threshold boundary (0.10): no warning.
    rc, out = _run_bench(0.10)
    assert rc == 0 and "IQR 0.100" in out and "WARNING:" not in out

    # 3. No budget, high IQR (0.15 > 0.10): emits noisy-host warning, exit stays 0.
    rc, out = _run_bench(0.15)
    assert rc == 0
    assert "delta +0.050, IQR 0.150" in out
    assert "WARNING:" in out and "0.150" in out and "0.100" in out
    assert "P-core/E-core" in out and "idle machine" in out

    rc, out = _run_bench(0.15, extra_args=("--json",))
    assert rc == 0
    payload = json.loads(out)
    assert payload["ok"] is True and payload["noisy_host"] is True
    assert "0.150" in payload["warning"] and "idle machine" in payload["warning"]

    # 4. With --budget-ms 0.5 (threshold 0.25): 0.20 is quiet, 0.25 boundary is quiet, 0.30 warns.
    rc, out = _run_bench(0.20, extra_args=("--budget-ms", "0.5"))
    assert rc == 0 and "IQR 0.200" in out and "WARNING:" not in out

    rc, out = _run_bench(0.25, extra_args=("--budget-ms", "0.5"))
    assert rc == 0 and "IQR 0.250" in out and "WARNING:" not in out

    rc, out = _run_bench(0.30, extra_args=("--budget-ms", "0.5"))
    assert rc == 0 and "IQR 0.300" in out and "WARNING:" in out
    assert "0.250" in out and "50%" in out

    # 5. Tight --budget-ms 0.1 (threshold 0.05): 0.07 < 0.10 still warns because it exceeds 50% of budget.
    rc, out = _run_bench(0.07, extra_args=("--budget-ms", "0.1"))
    assert rc == 0 and "IQR 0.070" in out and "WARNING:" in out and "0.050" in out

    # 6. --no-baseline: no IQR printed, no noisy-host warning.
    save = tmp_path / "factory.zip"
    save.write_bytes(b"zip")
    rc, out = _run_bench(0.50, extra_args=("--save", str(save), "--no-baseline"))
    assert rc == 0 and "IQR" not in out and "WARNING:" not in out

    rc, out = _run_bench(0.50, extra_args=("--save", str(save), "--no-baseline", "--json"))
    assert rc == 0
    payload = json.loads(out)
    assert payload["noisy_host"] is False and "warning" not in payload

    # 7. Non-positive --budget-ms falls back to default 0.10 threshold (avoids warning on tiny IQR).
    rc, out = _run_bench(0.01, delta_ms=0.0, extra_args=("--budget-ms", "0.0"))
    assert rc == 0 and "WARNING:" not in out
    rc, out = _run_bench(0.15, delta_ms=0.0, extra_args=("--budget-ms", "0.0"))
    assert rc == 0 and "WARNING:" in out

    # 8. IQR just above threshold widens precision instead of printing misleading equal bounds.
    rc, out = _run_bench(0.1004)
    assert rc == 0 and "WARNING:" in out
    assert "IQR 0.1004 ms > 0.1000 ms" in out
    assert "0.100 ms > 0.100 ms" not in out

    rc, out = _run_bench(0.1000001)
    assert rc == 0 and "WARNING:" in out
    assert "IQR 0.1000001 ms > 0.1 ms" in out


