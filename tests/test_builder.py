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
