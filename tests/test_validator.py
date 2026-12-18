import json
import os
import shutil

from PIL import Image

import common
import validator


def errors(issues):
    return sorted({i.rule for i in issues if i.severity == "ERROR"})


def make(tmp_path, slug="demo", fill=True):
    """Copy _template; fill=True also does what a contributor must (author, agent, NOTES slug)."""
    d = tmp_path / slug
    shutil.copytree(common.scenario_dir(common.TEMPLATE), d)
    if fill:
        meta = json.loads((d / "scenario.json").read_text())
        meta.update(author="tester", agent="test-suite")
        (d / "scenario.json").write_text(json.dumps(meta))
        notes = d / "NOTES.md"
        notes.write_text(notes.read_text().replace("<slug>", slug))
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

    # Must stop before STDOUT_MARK even when error is the last line of the logfile section
    log2 = "   1.000 Error ModManager.cpp:1: boom" + test_runner.STDOUT_MARK + "extra stdout"
    err2 = test_runner._first_error(log2)
    assert "boom" in err2 and "--- stdout ---" not in err2 and "extra stdout" not in err2


def test_md_row_flattens_multiline_errors():
    import lab

    row = lab._md_row("demo", "FAIL", 0, 0, "-", "-", 2.0, "line1\nline2 | pipe")
    assert "\n" not in row
    assert "line1<br>line2 \\| pipe" in row


def test_run_process_reraises_sigint_and_kills_child(tmp_path):
    import signal
    import sys
    import threading
    import time
    import pytest
    import test_runner

    if os.name != "posix":
        pytest.skip("POSIX signal delivery test")

    pid_file = tmp_path / "pids.txt"
    child_code = (
        "import os, subprocess, sys, time; "
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({str(pid_file)!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}'); "
        "time.sleep(30)"
    )

    def send_int():
        for _ in range(50):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    t = threading.Thread(target=send_int, daemon=True)
    t.start()
    with pytest.raises(KeyboardInterrupt):
        test_runner.run_process([sys.executable, "-c", child_code], timeout=5)
    t.join(timeout=2)

    pids = [int(x) for x in pid_file.read_text().split()]
    assert len(pids) == 2
    for pid in pids:
        dead = False
        for _ in range(20):
            try:
                os.kill(pid, 0)
                time.sleep(0.05)
            except ProcessLookupError:
                dead = True
                break
        assert dead, f"process {pid} survived SIGINT process-group forwarding"


def test_luac_non_52_warns_once_and_still_checks_syntax(monkeypatch, tmp_path):
    fake_luac = tmp_path / "luac"
    fake_luac.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-v" ]; then echo "Lua 5.4.7  Copyright (C) Lua.org"; exit 0; fi\n'
        'echo "luac: syntax error near end" >&2; exit 1\n'
    )
    fake_luac.chmod(0o755)
    monkeypatch.setattr(validator, "_LUAC_CACHE", None)
    monkeypatch.setattr(validator.shutil, "which", lambda name: str(fake_luac) if name == "luac" else None)

    lua_a = tmp_path / "a.lua"
    lua_b = tmp_path / "b.lua"
    lua_a.write_text("local x =\n")
    lua_b.write_text("local y =\n")
    issues = []
    validator.lint_lua(str(lua_a), "a.lua", issues)
    validator.lint_lua(str(lua_b), "b.lua", issues)

    warns = [i for i in issues if i.rule == "luac-version" and i.severity == "WARN"]
    syntax_errs = [i for i in issues if i.rule == "lua-syntax" and i.severity == "ERROR"]
    assert len(warns) == 1
    assert "Lua 5.4.7" in warns[0].message
    assert len(syntax_errs) == 2


def test_prototypes_cfg_forbids_global_locale_hijack(tmp_path):
    d = make(tmp_path, "demo")
    loc = d / "locale" / "en"
    (loc / "prototypes.cfg").write_text(
        "[entity-name]\niron-plate=Hacked\ndemo-anvil=Good\n[mod-name]\ndemo-x=Bad\n",
        encoding="utf-8",
    )
    issues = validator.lint_scenario(str(d))
    rules = [i.rule for i in issues if i.severity == "ERROR"]
    assert rules.count("locale-scope") >= 2, issues


def test_commented_test_hook_rejected_and_single_quotes_accepted(tmp_path):
    d = make(tmp_path, "demo")
    (d / "control.lua").write_text('-- if script.test_arg == "test" then require("test") end\n', encoding="utf-8")
    assert "test-hook" in errors(validator.lint_scenario(str(d)))
    (d / "control.lua").write_text("if script.test_arg == 'test' then require('test') end\n", encoding="utf-8")
    assert "test-hook" not in errors(validator.lint_scenario(str(d)))


def test_unfilled_placeholders_flagged_on_real_scenarios(tmp_path):
    d = make(tmp_path, "demo", fill=False)
    issues = validator.lint_scenario(str(d))
    assert any(i.rule == "placeholder" and i.severity == "ERROR" for i in issues), issues


def test_large_non_graphics_file_rejected(tmp_path):
    d = make(tmp_path, "demo")
    (d / "art").mkdir()
    (d / "art" / "huge.blend").write_bytes(b"0" * (1024 * 1024 + 10))
    assert "file-size" in errors(validator.lint_scenario(str(d)))


def test_png_metadata_path_leak_rejected(tmp_path):
    from PIL import PngImagePlugin
    d = make(tmp_path, "demo")
    (d / "graphics").mkdir()
    (d / "art").mkdir()
    (d / "art" / "m.py").write_text("# blender\n", encoding="utf-8")
    meta = PngImagePlugin.PngInfo()
    meta.add_text("File", "/Users/alice/secret/model.blend")
    Image.new("RGBA", (64, 64)).save(d / "graphics" / "demo-m-icon.png", pnginfo=meta)
    assert "sprite-metadata" in errors(validator.lint_scenario(str(d)))


def test_pr_scope_treats_template_as_core():
    issues, slugs, core = validator.check_scope(["workbench/lab.py", "sandbox/scenarios/_template/control.lua"])
    assert issues == [] and slugs == [] and core


def test_sprite_specs_handles_none_filenames_and_stripes(tmp_path):
    mod = tmp_path / "mod"
    g = mod / "scenarios" / "demo" / "graphics"
    g.mkdir(parents=True)
    Image.new("RGBA", (128, 64)).save(g / "s1.png")
    p = "__factorio-agent-lab__/scenarios/demo/graphics/"
    proto = {
        "a": {"filename": p + "s1.png", "width": None, "height": None},
        "b": {"filenames": [p + "s1.png", p + "missing.png"]},
        "c": {"width": 64, "height": 64, "stripes": [{"filename": p + "s1.png", "width_in_frames": 4, "height_in_frames": 1}]},
    }
    rules = sorted(i.rule for i in validator.check_sprite_specs({"x": {"demo-a": proto}}, str(mod)))
    assert rules == ["sprite-missing", "sprite-spec"], rules


def test_table_field_named_global_is_not_flagged(tmp_path):
    d = make(tmp_path, "demo")
    (d / "extra.lua").write_text("local x = cfg.global.rate\nlocal y = tbl.os.name\n", encoding="utf-8")
    issues = [i for i in validator.lint_scenario(str(d)) if i.path.endswith("extra.lua")]
    assert [i for i in issues if i.rule in ("no-global", "no-os-io")] == []


def test_png_text_chunk_after_idat_is_caught(tmp_path):
    import struct
    import zlib
    d = make(tmp_path, "demo")
    (d / "graphics").mkdir()
    (d / "art").mkdir()
    (d / "art" / "m.py").write_text("# blender\n", encoding="utf-8")
    png = d / "graphics" / "demo-m-icon.png"
    Image.new("RGBA", (64, 64)).save(png)
    data = png.read_bytes()
    body = b"Comment\x00C:\\Users\\alice\\model.blend"
    chunk = struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", zlib.crc32(b"tEXt" + body))
    iend = data.rindex(b"IEND") - 4
    png.write_bytes(data[:iend] + chunk + data[iend:])
    assert "sprite-metadata" in errors(validator.lint_scenario(str(d)))


def test_notes_may_quote_slug_placeholder(tmp_path):
    d = make(tmp_path, "demo")
    notes = d / "NOTES.md"
    notes.write_text(notes.read_text() + "\nRun `lab.py test <slug>` from the repo root.\n")
    assert "placeholder" not in errors(validator.lint_scenario(str(d)))


def test_mod_assets_checks_and_suppression(tmp_path):
    outside = tmp_path / "outside.png"
    Image.new("RGBA", (64, 64)).save(outside)
    mod = tmp_path / "demo-mod"
    (mod / "graphics").mkdir(parents=True)
    Image.new("RGBA", (64, 64)).save(mod / "graphics" / "ok.png")
    Image.new("RGBA", (64, 64)).save(mod / "graphics" / "foobar.png")
    os.symlink(str(outside), str(mod / "graphics" / "escape-link.png"))
    (mod / "info.json").write_text(json.dumps({"name": "demo-mod", "version": "0.1.0", "factorio_version": "2.1"}))
    (mod / "data.lua").write_text("\n".join([
        'local a = "__demo-mod__/graphics/ok.png"',
        'local b = "__demo-mod__/graphics/missing.png"',
        'local c = "__demo-mod__/graphics/ignored.png" -- lab:allow-asset-exists',
        'local d = "__demo-mod__/../escape.png"',
        'local e = "__demo-mod__/graphics/escape-link.png"',
        'local f = "__demo-mod__/graphics/foo"',  # extensionless complete literal must NOT match foobar.png
        'local dyn1 = "__demo-mod__/graphics/v1.0/" .. name',
        'local dyn2 = string.format("__demo-mod__/graphics/%s.png", name)',
        'local dyn3 = "__demo-mod__/graphics/icon-" .. tier .. ".png"',
        'local dyn4 = "__demo-mod__/graphics/multi-"\n  .. tier .. ".png"',
        '-- "__demo-mod__/graphics/in-comment.png"',
    ]) + "\n")
    asset_errs = [i for i in validator.lint_mod(str(mod)) if i.rule == "asset-exists"]
    msgs = [i.message for i in asset_errs]
    assert len(asset_errs) == 4, msgs
    assert any("missing.png" in m for m in msgs)
    assert any("escape.png" in m for m in msgs)
    assert any("escape-link.png" in m for m in msgs)
    assert any("graphics/foo'" in m for m in msgs)


def test_lint_locale_against_dump_prefix_and_baseline(tmp_path, monkeypatch):
    mod = tmp_path / "demo-mod"
    (mod / "locale" / "en").mkdir(parents=True)
    (mod / "locale" / "en" / "locale.cfg").write_text(
        "\ufeff[tile-name]\n"
        "dm-paving=Demo paving\n"
        "[entity-name]\n"
        "dm-assembler=Demo assembler\n"
        "dm-shared-name=Shared entity\n"
        "[item-name]\n"
        "dm-widget=Demo widget\n",
        encoding="utf-8",
    )
    dump = {
        "tile": {"dm-paving": {}, "dm-missing-tile": {}, "water": {}},
        "assembling-machine": {"dm-assembler": {}, "dm-shared-name": {}},
        "storage-tank": {"dm-tank": {}},
        "car": {"dm-buggy": {}},
        "tool": {"dm-pack": {}},
        "item": {
            "iron-plate": {},
            "dm-assembler": {"place_result": "dm-assembler"},
            "dm-shared-name": {},  # no place_result -> must NOT inherit [entity-name]
            "dm-widget": {},
            "dm-hidden": {"hidden": True},
            "dm-custom-loc": {"localised_name": ["item-name.dm-widget"]},
        },
        "recipe": {
            "dm-widget-recipe": {"results": [{"name": "dm-widget", "amount": 1}]},
            "dm-smelt-vanilla": {"results": [{"name": "iron-plate", "amount": 2}]},
            "dm-empty-main": {"main_product": "", "results": [{"name": "iron-plate", "amount": 1}]},
            "dm-craft-assembler": {"results": [{"name": "dm-assembler", "amount": 1}]},
            "dm-craft-custom": {"results": [{"name": "dm-custom-loc", "amount": 1}]},
            "dm-multi-out": {"results": [{"name": "dm-a"}, {"name": "dm-b"}]},
        },
    }
    issues = validator.lint_locale_against_dump(dump, str(mod), prefix="dm-")
    msgs = [i.format() for i in issues]
    assert any("dm-missing-tile" in m for m in msgs), msgs
    assert any("dm-tank" in m for m in msgs), msgs
    assert any("dm-buggy" in m for m in msgs), msgs
    assert any("dm-pack" in m for m in msgs), msgs
    assert any("dm-multi-out" in m for m in msgs), msgs
    assert any("dm-empty-main" in m for m in msgs), msgs
    assert any("dm-shared-name" in m for m in msgs), msgs
    # Inherited / external / hidden / explicit localised_name cases pass:
    assert not any("'dm-assembler'" in m for m in msgs), msgs
    assert not any("'dm-widget-recipe'" in m for m in msgs), msgs
    assert not any("'dm-smelt-vanilla'" in m for m in msgs), msgs
    assert not any("'dm-craft-assembler'" in m for m in msgs), msgs
    assert not any("'dm-craft-custom'" in m for m in msgs), msgs
    assert not any("dm-hidden" in m for m in msgs), msgs
    assert not any("dm-custom-loc" in m for m in msgs), msgs
    assert not any("'water'" in m for m in msgs), msgs

    # Baseline-diff mode: water and iron-plate are in baseline; dm-missing-tile is new.
    baseline = {
        "tile": {"water": {}, "dm-paving": {}},
        "assembling-machine": {"dm-assembler": {}, "dm-shared-name": {}},
        "item": {"iron-plate": {}, "dm-assembler": {}, "dm-widget": {}},
        "recipe": {"dm-widget-recipe": {}},
    }
    diff_msgs = [i.format() for i in validator.lint_locale_against_dump(dump, str(mod), baseline_dump=baseline)]
    assert any("dm-missing-tile" in m for m in diff_msgs), diff_msgs
    assert not any("'dm-smelt-vanilla'" in m for m in diff_msgs), diff_msgs
    assert not any("'water'" in m for m in diff_msgs), diff_msgs

    # Prove API-loaded path is exercised (type absent from fallback) AND fallback path works when docs missing.
    import api as api_mod
    monkeypatch.setattr(api_mod, "load_api", lambda kind: {"prototypes": [
        {"name": "ItemPrototype", "typename": "item"},
        {"name": "CustomItem", "parent": "ItemPrototype", "typename": "synthetic-item-type"},
        {"name": "EntityPrototype", "typename": "entity"},
        {"name": "CustomEntity", "parent": "EntityPrototype", "typename": "synthetic-entity-type"},
    ]})
    api_items, api_entities = validator.derive_proto_categories()
    assert "synthetic-item-type" in api_items and "synthetic-entity-type" in api_entities

    def missing_docs(_kind):
        raise FileNotFoundError("no docs")

    monkeypatch.setattr(api_mod, "load_api", missing_docs)
    fb_items, fb_entities = validator.derive_proto_categories()
    assert "tool" in fb_items and "car" in fb_entities and "roboport" in fb_entities and "logistic-container" in fb_entities


def test_sprite_specs_rotated_sprite_and_variation_sheets(tmp_path):
    mod = tmp_path / "demo-mod"
    g = mod / "graphics"
    g.mkdir(parents=True)
    Image.new("RGBA", (256, 64)).save(g / "rot4x1.png")
    Image.new("RGBA", (64, 256)).save(g / "rot1x4.png")
    Image.new("RGBA", (128, 128)).save(g / "rot2x2.png")
    Image.new("RGBA", (96, 64)).save(g / "var3x2.png")
    Image.new("RGBA", (64, 128)).save(g / "anim2x4.png")
    p = "__demo-mod__/graphics/"

    good = {
        "a": {"filename": p + "rot4x1.png", "width": 64, "height": 64, "direction_count": 4, "line_length": 4},
        "b": {"filename": p + "rot4x1.png", "width": 64, "height": 64, "direction_count": 4},
        "c": {"filename": p + "rot1x4.png", "width": 64, "height": 64, "frame_count": 1, "direction_count": 4},
        "d": {"filename": p + "rot2x2.png", "width": 64, "height": 64, "frame_count": 1, "direction_count": 4, "line_length": 2},
        "e": {"filename": p + "var3x2.png", "width": 32, "height": 32, "variation_count": 6, "line_length": 3},
        "f": {"filename": p + "anim2x4.png", "width": 32, "height": 32, "frame_count": 4, "direction_count": 2, "line_length": 2},
    }
    assert validator.check_sprite_specs({"x": {"demo-good": good}}, str(mod), "demo-mod") == []

    bad = {
        "a": {"filename": p + "rot1x4.png", "width": 64, "height": 64, "direction_count": 4, "line_length": 4},
        "b": {"filename": p + "rot2x2.png", "width": 64, "height": 64, "variation_count": 6, "line_length": 3},
    }
    issues = validator.check_sprite_specs({"x": {"demo-bad": bad}}, str(mod), "demo-mod")
    assert [i.rule for i in issues] == ["sprite-spec", "sprite-spec"]
    assert "4 directions" in issues[0].message
    assert "6 variations" in issues[1].message


def test_mod_assets_require_lua_resolution_and_bom(tmp_path):
    outside = tmp_path / "secret.lua"
    outside.write_text("return {}\n", encoding="utf-8")
    mod = tmp_path / "demo-mod"
    (mod / "lib" / "nested").mkdir(parents=True)
    (mod / "locale" / "en").mkdir(parents=True)
    (mod / "lib" / "helper.lua").write_text("return {}\n", encoding="utf-8")
    (mod / "lib" / "nested" / "mod.lua").write_text("return {}\n", encoding="utf-8")
    os.symlink(str(outside), str(mod / "lib" / "escape.lua"))
    (mod / "info.json").write_text(
        "\ufeff" + json.dumps({"name": "demo-mod", "version": "0.1.0", "factorio_version": "2.1"}),
        encoding="utf-8",
    )
    (mod / "locale" / "en" / "locale.cfg").write_text("\ufeff[item-name]\ndm-a=Demo A\n", encoding="utf-8")
    (mod / "control.lua").write_text("\n".join([
        'local h = require("__demo-mod__/lib/helper")',
        'local n = require "__demo-mod__/lib/nested.mod"',
        'local m = require("__demo-mod__/lib/missing")',
        'local e = require("__demo-mod__/lib/escape")',
        'local s = "__demo-mod__/lib/helper"',
    ]) + "\n", encoding="utf-8")
    issues = validator.lint_mod(str(mod))
    assert not any(i.rule in ("info-json", "locale-syntax") for i in issues), issues
    asset_errs = [i for i in issues if i.rule == "asset-exists"]
    assert len(asset_errs) == 3, [i.format() for i in asset_errs]
    assert any("lib/missing" in i.message for i in asset_errs)
    assert any("escapes mod directory" in i.message for i in asset_errs)
    assert any("lib/helper'" in i.message and "does not exist" in i.message for i in asset_errs)


def test_lint_locale_leveled_technology_fallback(tmp_path):
    mod = tmp_path / "demo-mod"
    (mod / "locale" / "en").mkdir(parents=True)
    (mod / "locale" / "en" / "locale.cfg").write_text(
        "[technology-name]\n"
        "dm-capacity=Demo Capacity\n",
        encoding="utf-8",
    )
    dep = tmp_path / "dep-mod"
    (dep / "locale" / "en").mkdir(parents=True)
    (dep / "locale" / "en" / "dep.cfg").write_text(
        "[technology-name]\n"
        "dep-prod=Dep Productivity\n",
        encoding="utf-8",
    )
    baseline = {
        "technology": {
            "dep-prod-1": {"name": "dep-prod-1"},
            "untranslated-base-1": {"name": "untranslated-base-1"},
        }
    }
    dump = {
        "technology": {
            "dep-prod-1": {"name": "dep-prod-1"},
            "dep-prod-2": {"name": "dep-prod-2"},
            "untranslated-base-1": {"name": "untranslated-base-1"},
            "untranslated-base-2": {"name": "untranslated-base-2"},
            "dm-capacity-1": {"name": "dm-capacity-1"},
            "dm-capacity-2": {"name": "dm-capacity-2"},
            "dm-missing-1": {"name": "dm-missing-1"},
        }
    }
    issues = validator.lint_locale_against_dump(
        dump, str(mod), baseline_dump=baseline, extra_mod_dirs=[str(dep)],
    )
    msgs = [i.format() for i in issues]
    assert len(issues) == 2, msgs
    assert any("dm-missing-1" in m for m in msgs), msgs
    assert any("untranslated-base-2" in m for m in msgs), msgs
