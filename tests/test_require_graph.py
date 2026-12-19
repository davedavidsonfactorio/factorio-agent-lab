"""Tests for control-stage static require() graph discovery (Issue #8)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import audit
import test_runner
from conftest import engine
from factorio_agent_lab.audit.static import (
    _extract_static_requires,
    _resolve_require_target,
    discover_control_lua_files,
)


def _mk_mod(tmp_path: Path, files: dict[str, str], name: str = "demo-mod") -> Path:
    mod_dir = tmp_path / name
    mod_dir.mkdir(parents=True, exist_ok=True)
    if "info.json" not in files:
        (mod_dir / "info.json").write_text(
            json.dumps({
                "name": name,
                "version": "0.1.0",
                "title": "Demo Mod",
                "author": "tester",
                "factorio_version": "2.1",
                "dependencies": ["base >= 2.1.0"],
            }),
            encoding="utf-8",
        )
    for rel, content in files.items():
        p = mod_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return mod_dir


def _rules(findings, severity=None):
    return {f.rule for f in findings if severity is None or f.severity == severity}


def test_extract_static_requires_lexer_and_edge_cases():
    lua = r'''
local a = require("script.core")
local b = require('backend/worker')
local c = require("slash/with_ext.lua")
local d = require "balance"
local e = require 'ui.sub'
local f = require "ui.panel" .. suffix
local g = require([[ui.theme]])
local h = require [=[backend/deep]=]
local i = require([==[
multiline.lead
]==])
local ok1, opt1 = pcall(require, "backend.opt")
local ok2, opt2 = pcall(require, [[backend.opt_long]])
local esc = require("dir\x2fescaped")
local zesc = require("dir/\z
  continued")

-- Ignored forms: string literals, comments, member calls, dynamic calls
local s1 = 'require("unused_single")'
local s2 = "require('unused_double')"
local s3 = [[require("unused_long")]]
local s4 = [=[pcall(require, "unused_pcall")]=]
-- require("unused_line_comment")
--[[ require("unused_block_comment") ]]
--[==[ require "unused_eq_comment" ]==]
local m1 = obj.require("member_dot")
local m2 = obj:require("member_colon")
local m3 = obj.require "member_bare"
local m4 = obj.pcall(require, "member_pcall")
local dyn1 = require("a." .. var)
local dyn2 = require(var)
local dyn3 = require(fmt("a"))
local dyn4 = pcall(require, "a." .. var)
local dyn5 = pcall(require, var)
local tbl = { require = "not_a_call", n = 1..2, hex = 0x1e }
'''
    specs = _extract_static_requires(lua)
    assert specs == [
        "script.core",
        "backend/worker",
        "slash/with_ext.lua",
        "balance",
        "ui.sub",
        "ui.panel",
        "ui.theme",
        "backend/deep",
        "multiline.lead\n",
        "backend.opt",
        "backend.opt_long",
        "dir/escaped",
        "dir/continued",
    ]


def test_discover_and_audit_nested_layouts_and_all_require_forms(tmp_path):
    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                'local core = require("script.core")\n'
                'local worker = require("backend/worker")\n'
                'local ext = require("slash/with_ext.lua")\n'
                'local bal = require "balance"\n'
                'local suffix = "_v1"\n'
                'local panel_tag = require "ui.panel" .. suffix\n'
                'local theme = require([[ui.theme]])\n'
                'local ok, opt = pcall(require, "backend.opt")\n'
                'local sr1 = require("__demo-mod__/selfreq/mod")\n'
                'local sr2 = require("__demo-mod__.selfdot.mod")\n'
                'script.on_init(function() storage.ready = true end)\n'
                'script.on_configuration_changed(function() end)\n'
            ),
            "balance.lua": (
                "local counter = 0\n"
                "local function bump()\n"
                "  counter = counter + 1\n"
                "end\n"
                "return { bump = bump }\n"
            ),
            "script/core.lua": (
                "script.on_event(defines.events.on_tick, function() end)\n"
                "return {}\n"
            ),
            "backend/worker.lua": (
                "script.on_load(function()\n"
                "  storage.bad = true\n"
                "end)\n"
                "return {}\n"
            ),
            "backend/opt.lua": (
                "script.on_load(function()\n"
                "  local _ = game.tick\n"
                "end)\n"
                "return {}\n"
            ),
            "ui/panel.lua": (
                "script.on_event(defines.events.on_tick, function() end)\n"
                'return "panel"\n'
            ),
            "ui/theme.lua": (
                "local cache = {}\n"
                "local function set_color(c)\n"
                "  cache.primary = c\n"
                "end\n"
                "return { set_color = set_color }\n"
            ),
            "slash/with_ext.lua": (
                "script.on_load(function()\n"
                "  rendering.clear()\n"
                "end)\n"
                "return {}\n"
            ),
            "selfreq/mod.lua": (
                "local flag = false\n"
                "local function enable()\n"
                "  flag = true\n"
                "end\n"
                "return { enable = enable }\n"
            ),
            "selfdot/mod.lua": "return { ok = true }\n",
        },
        name="demo-mod",
    )

    mod_real = mod.resolve()
    discovered = discover_control_lua_files(mod)
    rels = [p.relative_to(mod_real).as_posix() for p in discovered]
    assert rels == [
        "control.lua",
        "script/core.lua",
        "backend/worker.lua",
        "slash/with_ext.lua",
        "balance.lua",
        "ui/panel.lua",
        "ui/theme.lua",
        "backend/opt.lua",
        "selfreq/mod.lua",
        "selfdot/mod.lua",
    ]

    findings = audit.audit_static(mod)
    by_rule_subj = {(f.rule, f.subject) for f in findings}
    assert ("mutable-module-local", "balance.lua:3") in by_rule_subj
    assert ("unsafe-on-load", "backend/worker.lua:1") in by_rule_subj
    assert ("unsafe-on-load", "backend/opt.lua:1") in by_rule_subj
    assert ("unsafe-on-load", "slash/with_ext.lua:1") in by_rule_subj
    assert ("mutable-module-local", "ui/theme.lua:3") in by_rule_subj
    assert ("mutable-module-local", "selfreq/mod.lua:3") in by_rule_subj
    assert ("duplicate-on-event", "ui/panel.lua:1") in by_rule_subj


def test_circular_and_diamond_requires_terminate_without_duplicates(tmp_path):
    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                'require("a")\n'
                'require("b")\n'
                'require("a")\n'
            ),
            "a.lua": (
                'require("b")\n'
                'require("shared")\n'
                "return {}\n"
            ),
            "b.lua": (
                'require("a")\n'
                'require("shared")\n'
                "return {}\n"
            ),
            "shared.lua": (
                "local hits = 0\n"
                "local function bump()\n"
                "  hits = hits + 1\n"
                "end\n"
                "return { bump = bump }\n"
            ),
        },
    )

    mod_real = mod.resolve()
    discovered = discover_control_lua_files(mod)
    rels = [p.relative_to(mod_real).as_posix() for p in discovered]
    assert rels == ["control.lua", "a.lua", "b.lua", "shared.lua"]

    findings = audit.audit_static(mod)
    mut = [f for f in findings if f.rule == "mutable-module-local"]
    assert len(mut) == 1
    assert mut[0].subject == "shared.lua:3"


def test_dot_dotdot_rejected_and_self_prefix_resolves_mod_root_only(tmp_path):
    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": 'require("sub.caller")\n',
            "dup.lua": "return 'root'\n",
            "fallback_root.lua": "return 'fallback'\n",
            "root_only.lua": "script.on_load(function() storage.bad = 1 end)\n",
            "sub/dup.lua": "return 'sub'\n",
            "sub/local_only.lua": "script.on_load(function() storage.bad = 2 end)\n",
            "sub/nested/dummy.lua": "return {}\n",
            "sub/caller.lua": (
                'local d1 = require("dup")\n'
                'local d2 = require("__demo-mod__/dup")\n'
                'local fb = require("fallback_root")\n'
                'local bad1 = pcall(require, "./local_only")\n'
                'local bad2 = pcall(require, "../root_only")\n'
                'local bad3 = pcall(require, "nested/../local_only")\n'
                'local bad4 = pcall(require, "/root_only")\n'
                'local bad5 = pcall(require, "__demo-mod__/local_only")\n'
                'local bad6 = pcall(require, "__demo-mod__.local_only")\n'
                "return { d1, d2, fb }\n"
            ),
        },
        name="demo-mod",
    )

    mod_real = mod.resolve()
    caller = mod_real / "sub" / "caller.lua"

    # Unprefixed prefers caller directory before mod root
    assert _resolve_require_target("dup", caller, mod_real, "demo-mod") == mod_real / "sub" / "dup.lua"
    # Unprefixed falls back to mod root when not in caller dir
    assert _resolve_require_target("fallback_root", caller, mod_real, "demo-mod") == mod_real / "fallback_root.lua"
    # Self-prefixed resolves strictly from mod root (never caller dir)
    assert _resolve_require_target("__demo-mod__/dup", caller, mod_real, "demo-mod") == mod_real / "dup.lua"
    assert _resolve_require_target("__demo-mod__.dup", caller, mod_real, "demo-mod") == mod_real / "dup.lua"
    assert _resolve_require_target("__demo-mod__/local_only", caller, mod_real, "demo-mod") is None
    assert _resolve_require_target("__demo-mod__.local_only", caller, mod_real, "demo-mod") is None
    assert _resolve_require_target("__demo-mod__/sub/local_only", caller, mod_real, "demo-mod") == mod_real / "sub" / "local_only.lua"
    # Without mod_name, self-prefix cannot resolve
    assert _resolve_require_target("__demo-mod__/dup", caller, mod_real, None) is None

    # Rejected specs: ., .., leading /, NUL, %, empty, external mod
    for bad_spec in (
        "",
        ".",
        "..",
        "./local_only",
        "../root_only",
        "nested/../local_only",
        "nested/./dummy",
        "/root_only",
        "\\root_only",
        "__demo-mod__/../root_only",
        "__demo-mod__/./dup",
        "dup\x00.lua",
        "dup%s",
        "__other__/dup",
        "__other__.dup",
    ):
        assert _resolve_require_target(bad_spec, caller, mod_real, "demo-mod") is None, bad_spec

    discovered = discover_control_lua_files(mod)
    rels = [p.relative_to(mod_real).as_posix() for p in discovered]
    assert rels == ["control.lua", "sub/caller.lua", "sub/dup.lua", "dup.lua", "fallback_root.lua"]
    # Neither root_only.lua nor sub/local_only.lua was reached
    assert audit.audit_static(mod) == []


def test_ignores_strings_comments_dynamic_builtin_external_and_missing(tmp_path):
    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                'local ex1 = \'require("unused")\'\n'
                'local ex2 = [[require("unused")]]\n'
                '-- require("unused")\n'
                '--[[ require("unused") ]]\n'
                'local part = "x"\n'
                'local dyn = require("a." .. part)\n'
                'local u = require("util")\n'
                'local m = require("math2d")\n'
                'local g = require("mod-gui")\n'
                'local ev = require("event_handler")\n'
                'local flib = require("__flib__.table")\n'
                'local core = require("__core__/lualib/util")\n'
                'local miss = require("does.not.exist")\n'
                'local ok = pcall(require, "also.missing")\n'
            ),
            "unused.lua": "script.on_load(function() storage.bad = true end)\n",
        },
    )

    mod_real = mod.resolve()
    discovered = discover_control_lua_files(mod)
    assert [p.relative_to(mod_real).as_posix() for p in discovered] == ["control.lua"]
    assert audit.audit_static(mod) == []


def test_non_control_files_and_missing_control_excluded(tmp_path):
    violation = "script.on_load(function() storage.bad = 1 end)\n"
    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": "-- clean control entrypoint\n",
            "data.lua": violation,
            "data-final-fixes.lua": violation,
            "settings.lua": violation,
            "prototypes/item.lua": violation,
            "tests/helper.lua": violation,
            "lab-tests/smoke/test.lua": violation,
            "scripts/unused_harness.lua": violation,
        },
        name="clean-ctrl",
    )

    mod_real = mod.resolve()
    assert [p.relative_to(mod_real).as_posix() for p in discover_control_lua_files(mod)] == ["control.lua"]
    assert audit.audit_static(mod) == []

    # Data-only mod without control.lua returns empty list and zero runtime findings
    data_only = _mk_mod(
        tmp_path,
        {
            "data.lua": violation,
            "scripts/unused.lua": violation,
        },
        name="data-only",
    )
    assert discover_control_lua_files(data_only) == []
    assert audit.audit_static(data_only) == []


def test_symlinks_blocked_for_leaf_and_intermediate_directories(tmp_path):
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.lua"
    outside_file.write_text("script.on_load(function() storage.leaked = 1 end)\n", encoding="utf-8")

    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                'require("leaf_escape")\n'
                'require("leaf_internal")\n'
                'require("ext_dir.secret")\n'
                'require("int_dir.inner")\n'
            ),
            "real_bad.lua": "script.on_load(function() storage.bad_leaf = 1 end)\n",
            "real_sub/inner.lua": "script.on_load(function() storage.bad_dir = 1 end)\n",
        },
        name="sym-mod",
    )

    os.symlink(str(outside_file), str(mod / "leaf_escape.lua"))
    os.symlink(str(mod / "real_bad.lua"), str(mod / "leaf_internal.lua"))
    os.symlink(str(outside_dir), str(mod / "ext_dir"))
    os.symlink(str(mod / "real_sub"), str(mod / "int_dir"))

    mod_real = mod.resolve()
    discovered = discover_control_lua_files(mod)
    assert [p.relative_to(mod_real).as_posix() for p in discovered] == ["control.lua"]
    assert audit.audit_static(mod) == []

    # Symlinked control.lua itself is also rejected
    sym_ctrl_mod = _mk_mod(tmp_path, {}, name="sym-ctrl")
    os.symlink(str(outside_file), str(sym_ctrl_mod / "control.lua"))
    assert discover_control_lua_files(sym_ctrl_mod) == []
    assert audit.audit_static(sym_ctrl_mod) == []


def test_proto_audit_detects_script_gated_recipe_in_backend_module(tmp_path):
    base = {
        "character": {"character": {"name": "character", "crafting_categories": ["crafting"]}},
        "item": {"dm-out": {"name": "dm-out", "icon": "__dm__/out.png"}},
        "recipe": {},
        "technology": {},
    }
    mod_dump = json.loads(json.dumps(base))
    for rname in ("dm-backend-gated", "dm-orphan", "dm-symlink-escape", "dm-unused-script-gated"):
        mod_dump["recipe"][rname] = {
            "name": rname,
            "enabled": False,
            "category": "crafting",
            "ingredients": [],
            "results": [{"type": "item", "name": "dm-out", "amount": 1}],
            "icon": "__dm__/out.png",
        }

    outside = tmp_path / "outside_recipe.lua"
    outside.write_text(
        'game.forces.player.recipes["dm-symlink-escape"].enabled = true\n',
        encoding="utf-8",
    )

    mod = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                'local recipes = require("backend.recipes")\n'
                'pcall(require, "backend.escape")\n'
                "script.on_init(function() recipes.unlock() end)\n"
            ),
            "backend/recipes.lua": (
                "local M = {}\n"
                "function M.unlock()\n"
                '  game.forces.player.recipes["dm-backend-gated"].enabled = true\n'
                "end\n"
                "return M\n"
            ),
            "scripts/unused.lua": (
                'game.forces.player.recipes["dm-unused-script-gated"].enabled = true\n'
            ),
            "locale/en/dm.cfg": (
                "[item-name]\ndm-out=Out\n"
                "[recipe-name]\ndm-backend-gated=Gated\ndm-orphan=Orphan\n"
                "dm-symlink-escape=Esc\ndm-unused-script-gated=Unused\n"
            ),
        },
        name="dm",
    )
    os.symlink(str(outside), str(mod / "backend" / "escape.lua"))

    findings = audit.audit_prototypes(mod_dump, mod, baseline_dump=base, mod_name="dm")
    by_rule = {(f.rule, f.subject): f.severity for f in findings}
    assert by_rule.get(("recipe-script-gated", "recipe/dm-backend-gated")) == "INFO"
    assert ("recipe-unreachable", "recipe/dm-backend-gated") not in by_rule
    assert by_rule.get(("recipe-unreachable", "recipe/dm-orphan")) == "WARN"
    assert by_rule.get(("recipe-unreachable", "recipe/dm-symlink-escape")) == "WARN"
    assert by_rule.get(("recipe-unreachable", "recipe/dm-unused-script-gated")) == "WARN"


@pytest.mark.engine
@engine
def test_engine_factorio_require_precedence_and_restrictions(tmp_path):
    """Confirm Factorio 2.1.28's exact require() resolution matches _resolve_require_target."""
    mod_name = "req-prec-test"
    mod = _mk_mod(
        tmp_path,
        {
            "dup.lua": 'return "root"\n',
            "only_root.lua": 'return "only_root"\n',
            "sub/dup.lua": 'return "sub"\n',
            "sub/only_sub.lua": 'return "only_sub"\n',
            "sub/nested/placeholder.lua": "return true\n",
            "sub/caller.lua": (
                "local results = {}\n"
                "local function check(name, cond)\n"
                "  results[#results + 1] = { name = name, ok = not not cond }\n"
                "end\n"
                'check("unprefixed_caller_dir_wins", require("dup") == "sub")\n'
                'check("unprefixed_falls_back_to_root", require("only_root") == "only_root")\n'
                f'check("self_slash_resolves_mod_root", require("__{mod_name}__/dup") == "root")\n'
                f'check("self_dot_resolves_mod_root", require("__{mod_name}__.dup") == "root")\n'
                f'local ok_self_sub = pcall(require, "__{mod_name}__/only_sub")\n'
                'check("self_prefix_no_caller_dir_fallback", not ok_self_sub)\n'
                'local ok_dotdot = pcall(require, "../only_root")\n'
                'check("dotdot_rejected", not ok_dotdot)\n'
                'local ok_dot = pcall(require, "./only_sub")\n'
                'check("dot_rejected", not ok_dot)\n'
                'local ok_mid_dotdot = pcall(require, "nested/../only_sub")\n'
                'check("mid_dotdot_rejected", not ok_mid_dotdot)\n'
                "return results\n"
            ),
            "control.lua": (
                'local results = require("sub.caller")\n'
                "script.on_init(function()\n"
                "  for _, item in ipairs(results) do\n"
                '    if item.ok then log("LAB-TEST PASS " .. item.name)\n'
                '    else log("LAB-TEST FAIL " .. item.name) end\n'
                "  end\n"
                "end)\n"
            ),
        },
        name=mod_name,
    )

    r = test_runner.run_mod({mod_name: str(mod)}, ticks=5, require_checks=True)
    assert r.ok, r.reason + "\n" + r.tail()
    expected_checks = {
        "unprefixed_caller_dir_wins",
        "unprefixed_falls_back_to_root",
        "self_slash_resolves_mod_root",
        "self_dot_resolves_mod_root",
        "self_prefix_no_caller_dir_fallback",
        "dotdot_rejected",
        "dot_rejected",
        "mid_dotdot_rejected",
    }
    assert expected_checks <= set(r.passes), (r.passes, r.fails)

    # Confirm Python static resolver matches every verified Factorio 2.1.28 behavior
    mod_real = mod.resolve()
    caller = mod_real / "sub" / "caller.lua"
    assert _resolve_require_target("dup", caller, mod_real, mod_name) == mod_real / "sub" / "dup.lua"
    assert _resolve_require_target("only_root", caller, mod_real, mod_name) == mod_real / "only_root.lua"
    assert _resolve_require_target(f"__{mod_name}__/dup", caller, mod_real, mod_name) == mod_real / "dup.lua"
    assert _resolve_require_target(f"__{mod_name}__.dup", caller, mod_real, mod_name) == mod_real / "dup.lua"
    assert _resolve_require_target(f"__{mod_name}__/only_sub", caller, mod_real, mod_name) is None
    assert _resolve_require_target("../only_root", caller, mod_real, mod_name) is None
    assert _resolve_require_target("./only_sub", caller, mod_real, mod_name) is None
    assert _resolve_require_target("nested/../only_sub", caller, mod_real, mod_name) is None
