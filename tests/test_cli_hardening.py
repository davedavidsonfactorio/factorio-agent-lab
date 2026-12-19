"""Unit tests for CLI fail-safety, additive JSON parity, cross-platform helpers, lab api UX, and audit outputs."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import api as api_mod
import audit
import common
import lab
import test_runner
import validator


def _make_mod(tmp_path: Path, name: str = "hard-mod", extra: dict[str, str] | None = None) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "info.json").write_text(json.dumps({
        "name": name,
        "version": "0.1.0",
        "title": "Hard Mod",
        "author": "tester",
        "factorio_version": "2.1",
    }), encoding="utf-8")
    for rel, content in (extra or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return d


def test_doctor_json_has_ok_and_ready(monkeypatch, capsys):
    monkeypatch.setattr(common, "find_factorio", lambda f=None: "/fake/bin/x64/factorio")
    monkeypatch.setattr(common, "factorio_root", lambda b: "/fake")
    monkeypatch.setattr(
        lab.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="Version: 2.1.28\n", stderr=""),
    )
    monkeypatch.setattr(common, "find_blender", lambda b=None: (_ for _ in ()).throw(FileNotFoundError("no blender")))

    assert lab.main(["doctor", "--json", "--factorio", "/fake/bin/x64/factorio"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["ready"] is True


def test_missing_factorio_emits_json_error_without_traceback(tmp_path, monkeypatch, capsys):
    d = _make_mod(tmp_path)

    def boom(*a, **kw):
        raise FileNotFoundError("Factorio binary not found")

    monkeypatch.setattr(test_runner, "load_data_stage", boom)
    rc = lab.main(["mod", "check", str(d), "--json", "--factorio", "/nonexistent/factorio"])
    assert rc == 2
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False
    assert "Factorio binary not found" in doc["error"]


def test_mod_bench_and_preview_failures_include_error_and_reason(tmp_path, monkeypatch, capsys):
    d = _make_mod(tmp_path)
    monkeypatch.setattr(
        test_runner,
        "benchmark_mod",
        lambda *a, **kw: test_runner.PairedResult(ok=False, reason="bench exploded"),
    )
    assert lab.main(["mod", "bench", str(d), "--json"]) == 1
    bdoc = json.loads(capsys.readouterr().out)
    assert bdoc["ok"] is False
    assert bdoc["reason"] == "bench exploded"
    assert bdoc["error"] == "bench exploded"

    monkeypatch.setattr(
        test_runner,
        "generate_map_preview",
        lambda *a, **kw: test_runner.PreviewResult(ok=False, reason="preview exploded"),
    )
    assert lab.main(["mod", "preview", str(d), "--json"]) == 1
    pdoc = json.loads(capsys.readouterr().out)
    assert pdoc["ok"] is False
    assert pdoc["reason"] == "preview exploded"
    assert pdoc["error"] == "preview exploded"


def test_mod_new_json_and_invalid_ticks_runs_rejected_upfront(tmp_path, capsys):
    target = tmp_path / "fresh-mod"
    assert lab.main(["mod", "new", str(target), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["name"] == "fresh-mod"
    assert any(p.endswith("info.json") for p in doc["files"])

    assert lab.main(["mod", "test", str(target), "--ticks", "0", "--json"]) == 2
    assert "--ticks must be >= 1" in json.loads(capsys.readouterr().out)["error"]

    assert lab.main(["mod", "bench", str(target), "--runs", "0", "--json"]) == 2
    assert "--ticks and --runs must be >= 1" in json.loads(capsys.readouterr().out)["error"]


def test_mod_render_validates_footprint_before_blender_and_passes_exit_code(tmp_path, monkeypatch, capsys):
    d = _make_mod(tmp_path, extra={"art/box.py": "# dummy\n"})
    called = []
    monkeypatch.setattr(common, "find_blender", lambda b=None: "/usr/bin/blender")
    monkeypatch.setattr(test_runner, "run_process", lambda cmd, **kw: called.append(cmd) or (1, "boom"))

    # Bad footprint fails BEFORE Blender is invoked
    assert lab.main(["mod", "render", str(d), "art/box.py", "--footprint", "not-a-fp", "--json"]) == 2
    assert called == []
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Valid footprint invokes Blender with --python-exit-code 1
    assert lab.main(["mod", "render", str(d), "art/box.py", "--footprint", "2x2", "--json"]) == 1
    assert len(called) == 1
    cmd = called[0]
    assert "--python-exit-code" in cmd
    assert cmd[cmd.index("--python-exit-code") + 1] == "1"
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_subcommand_factorio_flag_reaches_runner(tmp_path, monkeypatch, capsys):
    d = _make_mod(tmp_path)
    seen = []

    def fake_load(mods, factorio=None, **kw):
        seen.append(factorio)
        return test_runner.Result(ok=True, dump={})

    monkeypatch.setattr(test_runner, "load_data_stage", fake_load)
    assert lab.main(["mod", "check", str(d), "--factorio", "/custom/factorio", "--json"]) == 0
    assert seen == ["/custom/factorio"]


def test_api_define_filter_concept_limit_search_stderr_and_regex_error(tmp_path, monkeypatch, capsys):
    fake_rt = {
        "classes": [],
        "events": [],
        "concepts": [{
            "name": "BigTable",
            "type": {
                "complex_type": "table",
                "parameters": [{"name": f"p{i}", "order": i, "type": "uint"} for i in range(5)],
            },
        }],
        "defines": [{
            "name": "entity_status",
            "values": [
                {"name": "working", "description": "Active"},
                {"name": "no_power", "description": "Unpowered"},
                {"name": "low_power", "description": "Low"},
            ],
        }],
    }
    fake_pt = {"prototypes": [], "types": []}
    monkeypatch.setattr(api_mod, "load_api", lambda stage: fake_rt if stage == "runtime" else fake_pt)

    # define --filter
    assert api_mod.main(["define", "entity_status", "-f", "power"]) == 0
    out = capsys.readouterr().out
    assert ".no_power" in out and ".low_power" in out and ".working" not in out

    # concept --limit
    assert api_mod.main(["concept", "BigTable", "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "p0" in out and "p1" in out and "3 more" in out

    # search no matches -> stderr
    assert api_mod.main(["search", "definitely_not_here_xyz"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "No matches" in captured.err

    # invalid regex -> exit 2 on stderr
    assert api_mod.main(["search", "[unclosed"]) == 2
    assert "invalid regex" in capsys.readouterr().err

    # empty defines. path -> exit 2 cleanly (no AssertionError)
    assert api_mod.main(["define", "defines."]) == 2
    assert "must name a key" in capsys.readouterr().err

    # malformed UTF-8 API doc -> exit 2 cleanly and restores FACTORIO_BIN / FACTORIO_ROOT
    bad_root = tmp_path / "bad-factorio"
    (bad_root / "doc-html").mkdir(parents=True)
    (bad_root / "doc-html" / "runtime-api.json").write_bytes(b"\xff\xfe\xfd")
    fake_bin = bad_root / "bin" / "x64" / "factorio"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("", encoding="utf-8")
    monkeypatch.undo()  # use real load_api for this check
    monkeypatch.setenv("FACTORIO_BIN", "/orig/factorio")
    monkeypatch.setenv("FACTORIO_ROOT", "/orig/root")
    assert lab.main(["--factorio", str(fake_bin), "api", "class", "LuaEntity"]) == 2
    assert os.environ.get("FACTORIO_BIN") == "/orig/factorio"
    assert os.environ.get("FACTORIO_ROOT") == "/orig/root"


def test_mod_audit_summary_and_sarif(tmp_path, capsys):
    d = _make_mod(tmp_path, extra={"control.lua": "script.on_init(function() end)\n"})
    summary_file = tmp_path / "summary.md"
    sarif_file = tmp_path / "out" / "audit.sarif"

    rc = lab.main([
        "mod", "audit", str(d), "static",
        "--summary", str(summary_file),
        "--sarif", str(sarif_file),
        "--json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["warnings"] >= 1

    md = summary_file.read_text(encoding="utf-8")
    assert "### Mod audit (static): PASS" in md
    assert "missing-config-changed" in md

    sarif = json.loads(sarif_file.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    results = sarif["runs"][0]["results"]
    assert any(r["ruleId"] == "missing-config-changed" and r["level"] == "warning" for r in results)
    loc = next(r for r in results if r["ruleId"] == "missing-config-changed")["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "control.lua"
    assert loc["region"]["startLine"] == 1

    # Dotted non-file subjects must NOT receive fabricated locations
    from factorio_agent_lab.cli.mod_audit import _resolve_sarif_location
    assert _resolve_sarif_location("ROOT.recipe.foo.bar", d) is None


def test_doctor_marks_broken_factorio_probe_unready(monkeypatch, capsys):
    monkeypatch.setattr(common, "find_factorio", lambda f=None: "/fake/bin/x64/factorio")
    monkeypatch.setattr(common, "factorio_root", lambda b: "/fake")
    monkeypatch.setattr(
        lab.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="segfault"),
    )
    monkeypatch.setattr(common, "find_blender", lambda b=None: (_ for _ in ()).throw(FileNotFoundError("no blender")))

    assert lab.main(["doctor", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False and doc["ready"] is False
    assert doc["factorio"]["ok"] is False

    # Non-numeric version string (e.g. 'Version: unknown') must also fail readiness
    monkeypatch.setattr(
        lab.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="Version: unknown\n", stderr=""),
    )
    assert lab.main(["doctor", "--json"]) == 1
    doc2 = json.loads(capsys.readouterr().out)
    assert doc2["ok"] is False and doc2["ready"] is False and doc2["factorio"]["ok"] is False


def test_recipe_script_gated_info_vs_unreachable_warn(tmp_path):
    base = {
        "character": {"character": {"name": "character", "crafting_categories": ["crafting"]}},
        "item": {"hm-out": {"name": "hm-out", "icon": "__hm__/out.png"}},
        "recipe": {},
        "technology": {},
    }
    mod_dump = json.loads(json.dumps(base))
    mod_dump["recipe"]["hm-gated"] = {
        "name": "hm-gated",
        "enabled": False,
        "category": "crafting",
        "ingredients": [],
        "results": [{"type": "item", "name": "hm-out", "amount": 1}],
        "icon": "__hm__/out.png",
    }
    mod_dump["recipe"]["hm-orphan"] = {
        "name": "hm-orphan",
        "enabled": False,
        "category": "crafting",
        "ingredients": [],
        "results": [{"type": "item", "name": "hm-out", "amount": 1}],
        "icon": "__hm__/out.png",
    }
    mod_dump["recipe"]["hm-explicit-false"] = {
        "name": "hm-explicit-false",
        "enabled": False,
        "category": "crafting",
        "ingredients": [],
        "results": [{"type": "item", "name": "hm-out", "amount": 1}],
        "icon": "__hm__/out.png",
    }
    mod_dump["recipe"]["hm-symlink-escape"] = {
        "name": "hm-symlink-escape",
        "enabled": False,
        "category": "crafting",
        "ingredients": [],
        "results": [{"type": "item", "name": "hm-out", "amount": 1}],
        "icon": "__hm__/out.png",
    }
    mod_dump["recipe"]["hm-unrelated-dyn"] = {
        "name": "hm-unrelated-dyn",
        "enabled": False,
        "category": "crafting",
        "ingredients": [],
        "results": [{"type": "item", "name": "hm-out", "amount": 1}],
        "icon": "__hm__/out.png",
    }
    mod_dump["recipe"]["hm-in-string"] = {
        "name": "hm-in-string",
        "enabled": False,
        "category": "crafting",
        "ingredients": [],
        "results": [{"type": "item", "name": "hm-out", "amount": 1}],
        "icon": "__hm__/out.png",
    }
    outside = tmp_path / "outside.lua"
    outside.write_text('game.forces.player.recipes["hm-symlink-escape"].enabled = true\n', encoding="utf-8")
    d = _make_mod(tmp_path, name="hm", extra={
        "control.lua": (
            'script.on_init(function()\n'
            '  game.forces.player.recipes["hm-gated"].enabled = true\n'
            '  game.forces.player.recipes["hm-explicit-false"].enabled = false\n'
            '  log("hm-unrelated-dyn")\n'
            '  local other = "hm-gated"\n'
            '  game.forces.player.recipes[other].enabled = true\n'
            '  log(\'recipes["hm-in-string"].enabled = true\')\n'
            'end)\n'
        ),
        "locale/en/hm.cfg": (
            "[item-name]\nhm-out=Out\n[recipe-name]\nhm-gated=Gated\n"
            "hm-orphan=Orphan\nhm-explicit-false=False\nhm-symlink-escape=Esc\n"
            "hm-unrelated-dyn=Dyn\nhm-in-string=Str\n"
        ),
    })
    (d / "scripts").mkdir()
    os.symlink(str(outside), str(d / "scripts" / "escape.lua"))
    findings = audit.audit_prototypes(mod_dump, d, baseline_dump=base, mod_name="hm")
    by_rule = {(f.rule, f.subject): f.severity for f in findings}
    assert by_rule.get(("recipe-script-gated", "recipe/hm-gated")) == "INFO"
    assert ("recipe-unreachable", "recipe/hm-gated") not in by_rule
    assert by_rule.get(("recipe-unreachable", "recipe/hm-orphan")) == "WARN"
    assert by_rule.get(("recipe-unreachable", "recipe/hm-explicit-false")) == "WARN"
    assert by_rule.get(("recipe-unreachable", "recipe/hm-symlink-escape")) == "WARN"
    assert by_rule.get(("recipe-unreachable", "recipe/hm-unrelated-dyn")) == "WARN"
    assert by_rule.get(("recipe-unreachable", "recipe/hm-in-string")) == "WARN"


def test_cross_platform_helpers(tmp_path, monkeypatch):
    # Cross-drive relpath fallback
    monkeypatch.setattr(validator.os.path, "relpath", lambda p, b: (_ for _ in ()).throw(ValueError("different drives")))
    res = validator._safe_relpath(str(tmp_path / "a.lua"), "/other")
    assert res.endswith("/a.lua") and "\\" not in res

    # Windows Blender version sorting
    bf = tmp_path / "Blender Foundation"
    for ver in ("Blender 3.6", "Blender 4.2", "Blender 4.10"):
        p = bf / ver / "blender.exe"
        p.parent.mkdir(parents=True)
        p.write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    cands = common._windows_blender_candidates()
    assert cands[0].endswith(os.path.join("Blender 4.10", "blender.exe"))
    assert cands[1].endswith(os.path.join("Blender 4.2", "blender.exe"))
    assert cands[2].endswith(os.path.join("Blender 3.6", "blender.exe"))


def test_user_mods_dir_detects_snap_and_flatpak_on_linux(tmp_path, monkeypatch):
    from factorio_agent_lab.cli import sandbox

    monkeypatch.setattr(sandbox.platform, "system", lambda: "Linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    # Default when nothing exists
    assert sandbox.user_mods_dir() == str(tmp_path / ".factorio" / "mods")

    # Empty ~/.factorio/mods without mod-list.json yields to Snap Steam with mod-list.json
    (tmp_path / ".factorio" / "mods").mkdir(parents=True)
    snap_mods = tmp_path / "snap" / "steam" / "common" / ".factorio" / "mods"
    snap_mods.mkdir(parents=True)
    (snap_mods / "mod-list.json").write_text('{"mods":[]}', encoding="utf-8")
    assert sandbox.user_mods_dir() == str(snap_mods)

    # Flatpak detected when Snap lacks mod-list.json
    (snap_mods / "mod-list.json").unlink()
    flatpak_mods = tmp_path / ".var" / "app" / "com.valvesoftware.Steam" / ".factorio" / "mods"
    flatpak_mods.mkdir(parents=True)
    (flatpak_mods / "mod-list.json").write_text('{"mods":[]}', encoding="utf-8")
    assert sandbox.user_mods_dir() == str(flatpak_mods)

    # Standard ~/.factorio/mods wins when it has mod-list.json
    (tmp_path / ".factorio" / "mods" / "mod-list.json").write_text('{"mods":[]}', encoding="utf-8")
    assert sandbox.user_mods_dir() == str(tmp_path / ".factorio" / "mods")
