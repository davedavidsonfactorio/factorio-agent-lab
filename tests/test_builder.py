import json
import os
import zipfile

import common
import mod_builder
from conftest import FIXTURES


def test_build_stages_scenarios_and_manifest(tmp_path):
    mod = mod_builder.build(str(tmp_path), slugs=["pulse-forge"], include_test_assets=True)
    manifest = open(os.path.join(mod, "scenarios_manifest.lua")).read()
    assert '{ slug = "pulse-forge", has_prototypes = true }' in manifest
    assert '{ slug = "_template", has_prototypes = false }' in manifest
    sdir = os.path.join(mod, "scenarios", "pulse-forge")
    assert os.path.isfile(os.path.join(sdir, "control.lua"))
    assert not os.path.exists(os.path.join(sdir, "art")), "Blender sources stay out of the mod"
    assert not os.path.exists(os.path.join(sdir, "preview"))
    assert not os.path.exists(os.path.join(sdir, "NOTES.md"))
    assert os.path.isdir(os.path.join(mod, "scenarios", common.BASELINE))


def test_prototype_locale_moves_to_mod_level(tmp_path):
    mod = mod_builder.build(str(tmp_path), slugs=["pulse-forge"])
    merged = os.path.join(mod, "locale", "en", "pulse-forge.cfg")
    assert "[entity-name]" in open(merged).read()
    assert not os.path.exists(os.path.join(mod, "scenarios", "pulse-forge", "locale", "en", "prototypes.cfg"))
    assert os.path.isfile(os.path.join(mod, "scenarios", "pulse-forge", "locale", "en", "pulse-forge.cfg"))


def test_generated_description_and_title(tmp_path):
    mod = mod_builder.build(str(tmp_path), slugs=["one-chunk-rush"])
    sdir = os.path.join(mod, "scenarios", "one-chunk-rush")
    desc = json.load(open(os.path.join(sdir, "description.json")))
    assert desc["multiplayer-compatible"] is True
    gen = open(os.path.join(sdir, "locale", "en", "zz-lab.cfg")).read()
    assert gen.startswith("scenario-name=One-chunk rush\n")


def test_release_build_has_no_test_assets(tmp_path):
    mod = mod_builder.build(str(tmp_path), include_test_assets=False)
    names = os.listdir(os.path.join(mod, "scenarios"))
    assert common.TEMPLATE not in names and common.BASELINE not in names
    assert {"one-chunk-rush", "pulse-forge"} <= set(names)


def test_package_layout(tmp_path):
    mod = mod_builder.build(str(tmp_path / "b"), include_test_assets=False)
    z = mod_builder.package(mod, str(tmp_path / "dist"), "0.1.7")
    assert os.path.basename(z) == "factorio-agent-lab_0.1.7.zip"
    with zipfile.ZipFile(z) as f:
        names = f.namelist()
        assert "factorio-agent-lab_0.1.7/info.json" in names
        assert json.loads(f.read("factorio-agent-lab_0.1.7/info.json"))["version"] == "0.1.7"


def test_unknown_scenario_is_an_error(tmp_path):
    import pytest
    with pytest.raises(FileNotFoundError):
        mod_builder.build(str(tmp_path), slugs=["does-not-exist"])


def test_fixture_root(tmp_path):
    mod = mod_builder.build(str(tmp_path), slugs=["good-proto"], include_test_assets=False,
                            scenarios_root=os.path.join(FIXTURES, "guard"))
    assert "good-proto" in open(os.path.join(mod, "scenarios_manifest.lua")).read()


def test_new_scenario_keeps_locale(tmp_path, monkeypatch):
    import shutil
    import lab
    scen = tmp_path / "scenarios"
    shutil.copytree(common.scenario_dir(common.TEMPLATE), scen / common.TEMPLATE)
    monkeypatch.setattr(common, "SCENARIOS", str(scen))
    assert lab.main(["new-scenario", "my-idea"]) == 0
    cfg = (scen / "my-idea" / "locale" / "en" / "my-idea.cfg").read_text(encoding="utf-8")
    assert cfg.startswith("[my-idea]") and "welcome=" in cfg
    assert lab.main(["new-scenario", "host"]) == 2


def test_test_stages_whole_anthology(tmp_path, monkeypatch):
    import lab
    import test_runner
    seen = {}

    def fake_build(**kw):
        seen.update(kw)
        raise SystemExit(0)
    monkeypatch.setattr(lab.mod_builder, "build", fake_build)
    try:
        lab.main(["test", "pulse-forge", "--no-bench"])
    except SystemExit:
        pass
    assert seen.get("slugs") is None and seen.get("include_test_assets") is True


def test_lab_forwards_global_factorio_flag(monkeypatch, tmp_path, capsys):
    import os
    import lab
    fake = tmp_path / "fx" / "bin" / "x64" / "factorio"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    monkeypatch.setenv("FACTORIO_BIN", "placeholder")  # monkeypatch restores both after lab.main rewrites them
    monkeypatch.setenv("FACTORIO_ROOT", "/stale-root-must-be-ignored")
    rc = lab.main(["--factorio", str(fake), "api", "class", "LuaEntity"])
    assert rc != 0
    err = capsys.readouterr().err
    assert str(tmp_path / "fx") in err and "stale-root" not in err, err
    assert os.environ["FACTORIO_BIN"] == "placeholder"
    assert os.environ["FACTORIO_ROOT"] == "/stale-root-must-be-ignored"


def test_instance_keeps_dlc_when_asked(tmp_path):
    import json
    import test_runner
    fake = tmp_path / "factorio"
    fake.write_text("")
    inst = test_runner.Instance({"x": str(tmp_path)}, factorio=str(fake), disabled=[])
    inst.set_enabled({"x": True}, [])
    names = [m["name"] for m in json.load(open(f"{inst.mods}/mod-list.json"))["mods"]]
    assert names == ["base", "x"]


def test_package_rejects_bad_version(tmp_path):
    import pytest
    mod = mod_builder.build(str(tmp_path / "m"), slugs=[], include_test_assets=False)
    with pytest.raises(ValueError):
        mod_builder.package(mod, str(tmp_path / "dist"), "0.1")


def test_unknown_slug_stops_before_factorio(monkeypatch, capsys):
    import lab
    monkeypatch.setattr(mod_builder, "build", lambda *a, **k: (_ for _ in ()).throw(AssertionError("built")))
    for argv in (["test", "no-such-scenario"], ["bench", "no-such-scenario"], ["render", "no-such-scenario", "x.py"]):
        assert lab.main(argv) == 2, argv
    assert "unknown scenario(s): no-such-scenario" in capsys.readouterr().out


def test_vanilla_prefers_definitions(capsys):
    import api
    import pytest
    try:
        api.base_protos()
    except FileNotFoundError:
        pytest.skip("Factorio not installed")
    assert api.main(["vanilla", "electronic-circuit", "--in", "recipe", "--lines", "6"]) == 0
    first = capsys.readouterr().out.split("===")[2]
    import re
    assert re.search(r'(?m)^\s*\d+ \|\s*name\s*=\s*"electronic-circuit"', first), first


def test_doctor_reports_tools(capsys):
    import lab
    rc = lab.main(["doctor"])
    out = capsys.readouterr().out
    assert rc in (0, 1) and "python" in out and "luac" in out and out.strip().splitlines()[-1].startswith("doctor:")
