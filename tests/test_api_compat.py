"""API surface, signature parity, and monkeypatch propagation regression tests.

Guards the documented ENGINE_API_VERSION surface across modularization and packaging refactors.
"""
from __future__ import annotations

import inspect
import json
import os
import subprocess
from pathlib import Path

import pytest

import audit
import common
import compare as art_compare
import lab
import mod_builder
import own_mod
import pack
import parts as art_parts
import render
import test_runner
import validate
import validator
import wear as art_wear


def _sig_shape(obj) -> list[tuple[str, inspect._ParameterKind, object]]:
    """Return parameter (name, kind, default) tuples independent of annotation stringification."""
    out = []
    for p in inspect.signature(obj).parameters.values():
        default = "<EMPTY>" if p.default is inspect.Parameter.empty else p.default
        out.append((p.name, p.kind, default))
    return out


def test_documented_engine_exports_exist():
    assert common.ENGINE_API_VERSION >= 4
    for name in ("ENGINE_VERSION", "PKG_DIR", "ART_DIR", "is_repo_checkout", "skills_dir", "install_mode", "get_engine_info"):
        assert hasattr(common, name), f"missing common.{name}"

    for name in (
        "Instance",
        "Result",
        "PairedResult",
        "PreviewResult",
        "load_data_stage",
        "run_mod",
        "test_scenario",
        "test_save",
        "benchmark_mod",
        "benchmark_paired",
        "benchmark_configs",
        "generate_map_preview",
        "parse_verbose_timings",
        "top_subsystem_deltas",
        "parse_quantities",
    ):
        assert hasattr(test_runner, name), f"missing test_runner.{name}"

    for name in (
        "lint_mod",
        "check_sprite_specs",
        "derive_proto_categories",
        "lint_locale_against_dump",
    ):
        assert hasattr(validator, name), f"missing validator.{name}"

    for name in (
        "Finding",
        "PrototypeOwnership",
        "resolve_prototype_ownership",
        "load_audit_dumps",
        "audit_changelog_text",
        "audit_static",
        "audit_prototypes",
        "parse_engine_diagnostics",
        "audit_engine",
        "parse_live_probe_log",
        "audit_live",
        "audit_all",
        "package_mod",
        "_qualify_inferred_findings",
        "_tech_reachability",
    ):
        assert hasattr(audit, name), f"missing audit.{name}"

    for name in (
        "TILE",
        "SHADOW_FLOOR",
        "SHARPEN",
        "parse_footprint",
        "ground_shift",
        "crisp",
        "lua_snippet",
        "lua_snippet_from_info",
        "pack",
    ):
        assert hasattr(pack, name), f"missing art.pack.{name}"

    for name in (
        "_has_vanilla_sprites",
        "find_vanilla_entities",
        "validate_sprite_dir",
        "compare_against_vanilla",
    ):
        assert hasattr(validate, name), f"missing art.validate.{name}"

    assert hasattr(render, "render_machine")

    for name in ("CompareResult", "compare_images", "compare_dirs", "evaluate_regression_gates"):
        assert hasattr(art_compare, name), f"missing art.compare.{name}"
    for name in ("WearProfile", "apply_wear"):
        assert hasattr(art_wear, name), f"missing art.wear.{name}"
    for name in ("beveled_housing", "flanged_pipe", "pipe_stub", "pipe_stub_transform", "vent_grille", "bolted_plate", "footing_pad"):
        assert hasattr(art_parts, name), f"missing art.parts.{name}"

    for name in (
        "main",
        "_md_row",
        "mod_builder",
        "subprocess",
        "changed_files",
        "scenarios_for_changes",
        "CORE_TRIGGERS",
        "user_mods_dir",
    ):
        assert hasattr(lab, name), f"missing lab.{name}"


def test_audit_and_lab_signature_parity():
    PO = inspect.Parameter.POSITIONAL_OR_KEYWORD
    KW = inspect.Parameter.KEYWORD_ONLY
    VP = inspect.Parameter.VAR_POSITIONAL

    expected = {
        audit.resolve_prototype_ownership: [
            ("dump", PO, "<EMPTY>"),
            ("baseline_dump", KW, None),
            ("prefix", KW, None),
            ("has_with_mods", KW, False),
            ("baseline_error", KW, ""),
        ],
        audit.load_audit_dumps: [
            ("mods", PO, "<EMPTY>"),
            ("main_name", PO, "<EMPTY>"),
            ("overrides", KW, None),
            ("factorio", KW, None),
            ("disabled", KW, None),
            ("need_baseline", KW, True),
        ],
        audit.audit_changelog_text: [
            ("text", PO, "<EMPTY>"),
            ("subject", PO, "changelog.txt"),
        ],
        audit.audit_static: [
            ("mod_dir", PO, "<EMPTY>"),
        ],
        audit.audit_prototypes: [
            ("dump", PO, "<EMPTY>"),
            ("mod_dir", PO, None),
            ("prefix", KW, None),
            ("baseline_dump", KW, None),
            ("mod_name", KW, None),
            ("has_with_mods", KW, False),
            ("baseline_error", KW, ""),
            ("extra_mod_dirs", KW, None),
        ],
        audit.parse_engine_diagnostics: [
            ("log_text", PO, "<EMPTY>"),
            ("locale_dir", PO, "<EMPTY>"),
            ("prefix", KW, None),
            ("mod_name", KW, ""),
            ("ownership", KW, None),
            ("all_mods", KW, False),
            ("prefix_only_unused", KW, False),
            ("hidden_by_cat", KW, None),
            ("dump", KW, None),
            ("require_locale_files", KW, False),
        ],
        audit.audit_engine: [
            ("mod_dir", PO, "<EMPTY>"),
            ("prefix", KW, None),
            ("with_mods", KW, None),
            ("overrides", KW, None),
            ("factorio", KW, None),
            ("disabled", KW, None),
            ("all_mods", KW, False),
            ("prefix_only_unused", KW, False),
            ("timeout", KW, 120),
            ("ownership", KW, None),
            ("dump", KW, None),
        ],
        audit.parse_live_probe_log: [
            ("rc", PO, "<EMPTY>"),
            ("log_text", PO, "<EMPTY>"),
            ("mod_name", PO, "<EMPTY>"),
        ],
        audit.audit_live: [
            ("mod_dir", PO, "<EMPTY>"),
            ("prefix", KW, None),
            ("with_mods", KW, None),
            ("overrides", KW, None),
            ("factorio", KW, None),
            ("disabled", KW, None),
            ("ticks", KW, 130),
            ("timeout", KW, 120),
            ("ownership", KW, None),
        ],
        audit.audit_all: [
            ("mod_dir", PO, "<EMPTY>"),
            ("prefix", KW, None),
            ("verify_prefix", KW, False),
            ("with_mods", KW, None),
            ("overrides", KW, None),
            ("factorio", KW, None),
            ("disabled", KW, None),
            ("all_mods", KW, False),
            ("prefix_only_unused", KW, False),
            ("ticks", KW, 130),
            ("timeout", KW, 120),
        ],
        audit.package_mod: [
            ("mod_dir", PO, "<EMPTY>"),
            ("out_dir", PO, None),
            ("strict", KW, False),
        ],
        audit._qualify_inferred_findings: [
            ("findings", PO, "<EMPTY>"),
        ],
        audit._tech_reachability: [
            ("all_techs", PO, "<EMPTY>"),
            ("allow_script_disabled", KW, False),
        ],
        lab.main: [
            ("argv", PO, None),
        ],
        lab._md_row: [
            ("cells", VP, "<EMPTY>"),
        ],
        lab.changed_files: [
            ("ref", PO, "<EMPTY>"),
        ],
        lab.scenarios_for_changes: [
            ("files", PO, "<EMPTY>"),
        ],
        lab.user_mods_dir: [],
    }
    for fn, want in expected.items():
        assert _sig_shape(fn) == want, f"signature mismatch on {fn.__qualname__}"


def _make_min_mod(tmp_path: Path, name: str = "compat-mod") -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "info.json").write_text(json.dumps({
        "name": name,
        "version": "0.1.0",
        "title": "Compat Mod",
        "author": "tester",
        "factorio_version": "2.1",
    }), encoding="utf-8")
    return d


def test_audit_all_monkeypatch_propagation(tmp_path, monkeypatch):
    mod_dir = _make_min_mod(tmp_path)
    calls: list[str] = []
    fake_dump = {"item": {"cm-a": {"name": "cm-a"}}}
    fake_base = {"item": {}}

    def fake_load_dumps(mods, main_name, **kw):
        calls.append("load_audit_dumps")
        return test_runner.Result(ok=True, dump=fake_dump), fake_base, ""

    monkeypatch.setattr(audit, "load_audit_dumps", fake_load_dumps)
    monkeypatch.setattr(audit, "audit_static", lambda d: (calls.append("static"), [audit.Finding("INFO", "s", "s", "ok")])[1])
    monkeypatch.setattr(audit, "audit_prototypes", lambda dump, d, **kw: (calls.append("proto"), [audit.Finding("INFO", "p", "p", "ok")])[1])
    monkeypatch.setattr(audit, "audit_engine", lambda d, **kw: (calls.append("engine"), [audit.Finding("INFO", "e", "e", "ok")])[1])
    monkeypatch.setattr(audit, "audit_live", lambda d, **kw: (calls.append("live"), [audit.Finding("INFO", "l", "l", "ok")])[1])

    findings = audit.audit_all(mod_dir)
    assert calls == ["static", "load_audit_dumps", "proto", "engine", "live"]
    assert [f.rule for f in findings] == ["s", "p", "e", "l"]


def test_audit_engine_standalone_monkeypatch_propagation(tmp_path, monkeypatch):
    mod_dir = _make_min_mod(tmp_path)
    seen: list[str] = []

    def fake_load_dumps(mods, main_name, **kw):
        seen.append("load_audit_dumps")
        return test_runner.Result(ok=True, dump={"item": {"cm-x": {"name": "cm-x"}}}), {"item": {}}, ""

    def fake_resolve(dump, **kw):
        seen.append("resolve_prototype_ownership")
        return audit.PrototypeOwnership(mode="diff", added={"item": {"cm-x"}})

    class FakeInst:
        def __init__(self, *a, **kw):
            self.data = str(tmp_path / "wd")
            os.makedirs(os.path.join(self.data, "script-output"), exist_ok=True)
            seen.append("Instance")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def run(self, args, timeout=120):
            seen.append("Instance.run")
            so = Path(self.data, "script-output")
            for cat in ("item", "entity", "recipe", "fluid", "tile", "technology"):
                payload = {"names": {"cm-x": "X"} if cat == "item" else {}, "descriptions": {}}
                (so / f"{cat}-locale.json").write_text(json.dumps(payload), encoding="utf-8")
            return 0, ""

    monkeypatch.setattr(audit, "load_audit_dumps", fake_load_dumps)
    monkeypatch.setattr(audit, "resolve_prototype_ownership", fake_resolve)
    monkeypatch.setattr(test_runner, "Instance", FakeInst)

    findings = audit.audit_engine(mod_dir)
    assert seen == ["load_audit_dumps", "resolve_prototype_ownership", "Instance", "Instance.run"]
    assert not [f for f in findings if f.severity == "ERROR"]


def test_audit_live_standalone_monkeypatch_propagation(tmp_path, monkeypatch):
    mod_dir = _make_min_mod(tmp_path)
    seen: list[str] = []

    def fake_load_dumps(mods, main_name, **kw):
        seen.append("load_audit_dumps")
        return test_runner.Result(ok=True, dump={"item": {"cm-x": {"name": "cm-x"}}}), {"item": {}}, ""

    def fake_resolve(dump, **kw):
        seen.append("resolve_prototype_ownership")
        return audit.PrototypeOwnership(mode="diff", added={"item": {"cm-x"}})

    class FakeInst:
        def __init__(self, *a, **kw):
            self.work = str(tmp_path / "inst")
            os.makedirs(self.work, exist_ok=True)
            seen.append("Instance")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def swap_mod(self, name, path):
            seen.append("swap_mod")

        def set_enabled(self, enabled, disabled=None):
            seen.append("set_enabled")

        def run(self, args, timeout=120):
            seen.append(args[0])
            if args[0] == "--create":
                Path(args[1]).write_bytes(b"zip")
                return 0, ""
            if args[0] == "--benchmark":
                return 0, "Performed 10 updates in 1.000 ms\n  avg: 0.100 ms"
            return 0, f"0.100 Script @__{common.AUDIT_PROBE_MOD_NAME}__/control.lua:10: LAB-AUDIT SUMMARY ok\n0.200 Test passed at tick 10."

    monkeypatch.setattr(audit, "load_audit_dumps", fake_load_dumps)
    monkeypatch.setattr(audit, "resolve_prototype_ownership", fake_resolve)
    monkeypatch.setattr(test_runner, "Instance", FakeInst)

    findings = audit.audit_live(mod_dir, ticks=10)
    assert seen[:3] == ["load_audit_dumps", "resolve_prototype_ownership", "Instance"]
    assert "--create" in seen
    assert "--test-save" in seen
    assert not [f for f in findings if f.severity == "ERROR"]


def test_lab_cli_monkeypatch_propagation(monkeypatch, capsys):
    seen_build: list[tuple] = []
    monkeypatch.setattr(
        lab.mod_builder,
        "build",
        lambda slugs=None, include_test_assets=True: seen_build.append((slugs, include_test_assets)) or "/tmp/built",
    )
    assert lab.main(["build", "demo"]) == 0
    assert seen_build == [(["demo"], True)]

    seen_sub: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen_sub.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="mock 1.0\n", stderr="")

    monkeypatch.setattr(lab.subprocess, "run", fake_run)
    assert lab.changed_files("HEAD~1") == ["mock 1.0"]
    assert seen_sub and seen_sub[0][:2] == ["git", "diff"]
