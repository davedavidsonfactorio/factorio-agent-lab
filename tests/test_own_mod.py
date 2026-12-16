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


@pytest.mark.parametrize("name", [common.HARNESS_NAME, common.TESTS_MOD_NAME, "base", "space-age"])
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
