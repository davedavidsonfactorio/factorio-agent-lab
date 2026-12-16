import json
import os
import shutil

from PIL import Image

import common
import validator


def errors(issues):
    return sorted({i.rule for i in issues if i.severity == "ERROR"})


def make(tmp_path, slug="demo"):
    d = tmp_path / slug
    shutil.copytree(common.scenario_dir(common.TEMPLATE), d)
    return d


def test_repo_lints_clean():
    assert errors(validator.lint_all()) == []


def test_template_copy_is_clean(tmp_path):
    assert errors(validator.lint_scenario(str(make(tmp_path)))) == []


def test_bad_slug(tmp_path):
    assert "slug" in errors(validator.lint_scenario(str(make(tmp_path, "Bad_Slug"))))


def test_missing_and_forbidden_files(tmp_path):
    d = make(tmp_path)
    os.remove(d / "NOTES.md")
    (d / "data.lua").write_text("")
    assert {"required-file", "forbidden-file"} <= set(errors(validator.lint_scenario(str(d))))


def test_scenario_json_limits(tmp_path):
    d = make(tmp_path)
    meta = json.loads((d / "scenario.json").read_text())
    meta.update(test_ticks=99999, ups_budget_ms=50, title="")
    (d / "scenario.json").write_text(json.dumps(meta))
    msgs = [i.message for i in validator.lint_scenario(str(d))]
    assert any("test_ticks" in m for m in msgs) and any("ups_budget_ms" in m for m in msgs) and any("title" in m for m in msgs)


def test_test_hook_and_done_required(tmp_path):
    d = make(tmp_path)
    (d / "control.lua").write_text("script.on_init(function() end)\n")
    (d / "test.lua").write_text("-- t.done() only in a comment\n")
    assert {"test-hook", "test-done"} <= set(errors(validator.lint_scenario(str(d))))


def test_lua_rules(tmp_path):
    d = make(tmp_path)
    (d / "extra.lua").write_text(
        "local a = 7 // 2\nlocal b = 1 << 2\nglobal.x = 1\nlocal r = math.random()\n"
        "e.active = false\nlocal s = \"math.random in a string is fine // too\"\n"
        "local ok = (1 ~= 2)\n-- os.time() in a comment is fine\nlocal q = math.random() -- lab:allow-no-math-random\n")
    issues = [i for i in validator.lint_scenario(str(d)) if i.path.endswith("extra.lua")]
    # a Lua 5.2 luac (CI, and Factorio's dialect) also rejects `//` as a syntax error; 5.3+ luac does not
    rules = sorted((i.rule, i.line) for i in issues if i.rule != "lua-syntax")
    assert rules == [("lua52", 1), ("lua52", 2), ("no-active-write", 5), ("no-global", 3), ("no-math-random", 4)], rules


def test_title_keys_are_generated(tmp_path):
    d = make(tmp_path)
    (d / "locale" / "en" / "template.cfg").write_text("scenario-name=Mine\n[template]\nwelcome=hi\nwelcome=again\n")
    assert {"locale-generated", "locale-duplicate"} <= set(errors(validator.lint_scenario(str(d))))


def test_asset_scope_and_existence(tmp_path):
    d = make(tmp_path)
    (d / "prototypes.lua").write_text(
        'local a = "__factorio-agent-lab__/scenarios/other/graphics/x.png"\n'
        'local b = "__factorio-agent-lab__/scenarios/demo/graphics/missing.png"\n')
    assert {"asset-scope", "asset-exists"} <= set(errors(validator.lint_scenario(str(d))))


def test_graphics_need_art_and_rgba(tmp_path):
    d = make(tmp_path)
    (d / "graphics").mkdir()
    Image.new("RGB", (64, 64)).save(d / "graphics" / "demo-thing-icon.png")
    assert {"art-sources", "sprite-format"} <= set(errors(validator.lint_scenario(str(d))))


def test_pr_scope():
    issues, slugs, core = validator.check_scope(["sandbox/scenarios/a/control.lua", "sandbox/scenarios/a/test.lua"])
    assert issues == [] and slugs == ["a"] and not core
    issues, _, _ = validator.check_scope(["sandbox/scenarios/a/control.lua", "sandbox/scenarios/b/control.lua"])
    assert len(issues) == 1
    issues, _, _ = validator.check_scope(["sandbox/scenarios/a/control.lua", "workbench/lab.py"])
    assert len(issues) == 1
    issues, slugs, core = validator.check_scope(["workbench/lab.py", "README.md"])
    assert issues == [] and slugs == [] and core


def test_sprite_specs_against_dump(tmp_path):
    mod = tmp_path / "mod"
    (mod / "scenarios" / "demo" / "graphics").mkdir(parents=True)
    Image.new("RGBA", (200, 100)).save(mod / "scenarios" / "demo" / "graphics" / "sheet.png")
    Image.new("RGBA", (64, 64)).save(mod / "scenarios" / "demo" / "graphics" / "icon.png")
    p = "__factorio-agent-lab__/scenarios/demo/graphics/"
    good = {"icon": p + "icon.png", "icon_size": 64,
            "anim": {"layers": [{"filename": p + "sheet.png", "width": 50, "height": 50, "frame_count": 8, "line_length": 4}]}}
    assert validator.check_sprite_specs({"assembling-machine": {"demo-a": good}}, str(mod)) == []
    bad = {"icon": p + "nope.png",
           "anim": {"filename": p + "sheet.png", "width": 50, "height": 50, "frame_count": 12, "line_length": 4}}
    rules = sorted(i.rule for i in validator.check_sprite_specs({"x": {"demo-b": bad}}, str(mod)))
    assert rules == ["sprite-missing", "sprite-spec"]


def test_reserved_slugs(tmp_path):
    for slug in ("host", "lab-baseline"):
        assert "slug" in errors(validator.lint_scenario(str(make(tmp_path, slug))))


def test_sprite_specs_skip_non_png(tmp_path):
    mod = tmp_path / "mod"
    (mod / "scenarios" / "demo" / "sounds").mkdir(parents=True)
    (mod / "scenarios" / "demo" / "sounds" / "hum.ogg").write_bytes(b"OggS not an image")
    p = "__factorio-agent-lab__/scenarios/demo/sounds/"
    assert validator.check_sprite_specs({"x": {"demo-s": {"sound": {"filename": p + "hum.ogg"}}}}, str(mod)) == []
    rules = [i.rule for i in validator.check_sprite_specs({"x": {"demo-s": {"filename": p + "gone.ogg"}}}, str(mod))]
    assert rules == ["sprite-missing"]


def test_asset_path_traversal(tmp_path):
    d = make(tmp_path)
    (d / "graphics").mkdir()
    (d / "prototypes.lua").write_text('local a = "__factorio-agent-lab__/scenarios/demo/../other/x.png"\n')
    assert "asset-scope" in errors(validator.lint_scenario(str(d)))


def test_runner_first_error_preserves_lua_traceback():
    import test_runner

    log = "\n".join([
        "   0.100 Info ModManager.cpp:100: Loading",
        "   1.234 Error MainLoop.cpp:1429: Exception at tick 12: non-recoverable error",
        "__factorio-agent-lab__/scenarios/demo/control.lua:42: attempt to index nil",
        "stack traceback:",
        "    __factorio-agent-lab__/scenarios/demo/control.lua:42: in function tick",
        "   1.500 Info ServerMultiplayerManager.cpp:900: Goodbye",
    ])
    err = test_runner._first_error(log)
    assert "__factorio-agent-lab__/scenarios/demo/control.lua:42" in err
    assert "stack traceback:" in err
    assert "Goodbye" not in err
