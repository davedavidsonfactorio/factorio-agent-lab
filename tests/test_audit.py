import json

import audit
import lab


def _rules(findings, severity=None):
    return {f.rule for f in findings if severity is None or f.severity == severity}


# ---------------------------------------------------------------------------
# 1. Changelog validation
# ---------------------------------------------------------------------------

def test_changelog_valid():
    txt = (
        "-" * 99 + "\n"
        "Version: 0.1.0\n"
        "Date: 2026-12-16\n"
        "  Features:\n"
        "    - Added a sorting machine.\n"
        "      Includes a new recipe.\n"
        "  Bugfixes:\n"
        "    - Fixed the machine icon.\n"
    )
    assert audit.audit_changelog_text(txt) == []


def test_changelog_catches_format_violations():
    bad = (
        "-" * 99 + "\n"
        "Version: 0.0.0\n"
        "Date: 2026-12-16\n"
        "Date: 2026-12-17\n"
        "    - Entry before category\n"
        "  Features:\n"
        "\t- Tabbed line\n"
        "    - Trailing space \n"
    )
    findings = audit.audit_changelog_text(bad)
    msgs = "\n".join(f.message for f in findings)
    assert "0.0.0" in msgs
    assert "duplicate Date:" in msgs
    assert "before any 2-space category" in msgs
    assert "tabs are forbidden" in msgs
    assert "trailing whitespace" in msgs


def test_changelog_catches_duplicate_version_and_blank_after_sep():
    bad = (
        "-" * 99 + "\n"
        "\n"
        "Version: 0.1.0\n"
        + "-" * 99 + "\n"
        "Version: 0.1.0\n"
        + "-" * 99 + "\n"
        "Version: 0.1.0\n"
    )
    findings = audit.audit_changelog_text(bad)
    msgs = "\n".join(f.message for f in findings)
    assert "not blank" in msgs
    assert "duplicate version" in msgs


# ---------------------------------------------------------------------------
# 2. Static runtime / desync / lifecycle checks
# ---------------------------------------------------------------------------

def _mk_mod(tmp_path, files: dict[str, str]):
    mod_dir = tmp_path / "sample"
    mod_dir.mkdir(parents=True)
    for rel, content in files.items():
        p = mod_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return mod_dir


def test_static_catches_duplicate_events_and_unsafe_on_load(tmp_path):
    root = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                "script.on_init(function() storage.x = 1 end)\n"
                "script.on_load(function()\n"
                "  local _ = game.tick\n"
                "  rendering.clear()\n"
                "  storage.x = 2\n"
                "end)\n"
                "script.on_event(defines.events.on_tick, function() end)\n"
                "script.on_event(defines.events.on_tick, function() end)\n"
                "script.on_nth_tick(60, function() end)\n"
                "script.on_nth_tick(60, function() end)\n"
                "script.on_event(defines.events.on_built_entity, function() end)\n"
            ),
            ".DS_Store": "junk",
        },
    )
    findings = audit.audit_static(root)
    assert "unsafe-on-load" in _rules(findings, "ERROR")
    assert len([f for f in findings if f.rule == "unsafe-on-load"]) == 3
    assert len([f for f in findings if f.rule == "duplicate-on-event"]) == 2
    assert "incomplete-build-events" in _rules(findings, "WARN")
    assert "missing-config-changed" in _rules(findings, "WARN")
    assert "stray-mod-file" in _rules(findings, "WARN")


def test_static_handles_list_events_nil_unreg_and_storage_alias(tmp_path):
    root = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                "local alias\n"
                "local function tick() end\n"
                "script.on_init(function()\n"
                "  storage.data = {}\n"
                "  alias = storage.data\n"
                "  script.on_event(defines.events.on_tick, tick)\n"
                "end)\n"
                "script.on_configuration_changed(function() end)\n"
                "script.on_load(function()\n"
                "  alias = storage.data\n"
                "  script.on_event(defines.events.on_tick, tick)\n"
                "end)\n"
                "script.on_event(defines.events.on_tick, nil)\n"
                "script.on_event({\n"
                "  defines.events.on_built_entity,\n"
                "  defines.events.on_robot_built_entity,\n"
                "  defines.events.script_raised_built,\n"
                "  defines.events.script_raised_revive,\n"
                "  defines.events.on_entity_cloned,\n"
                "}, function() end)\n"
            )
        },
    )
    assert audit.audit_static(root) == []


def test_static_allows_safe_on_load_and_complete_events(tmp_path):
    root = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                "local M = {}\n"
                "local CONST = { a = 1 }\n"
                "local lookup = {}\n"
                "for _, k in ipairs({'a'}) do lookup[k] = true end\n"
                "script.on_init(function() storage.data = {} end)\n"
                "script.on_configuration_changed(function() end)\n"
                "script.on_load(function()\n"
                "  local ref = storage.data\n"
                "  if ref and ref.active then script.on_event(defines.events.on_tick, function() end) end\n"
                "end)\n"
                "local function on_built(e) local x = lookup[e.name]; return CONST.a, x end\n"
                "script.on_event(defines.events.on_built_entity, on_built)\n"
                "script.on_event(defines.events.on_robot_built_entity, on_built)\n"
                "script.on_event(defines.events.script_raised_built, on_built)\n"
                "script.on_event(defines.events.script_raised_revive, on_built)\n"
                "script.on_event(defines.events.on_entity_cloned, on_built)\n"
                "return M\n"
            )
        },
    )
    findings = audit.audit_static(root)
    assert findings == []


def test_static_mutable_module_locals_and_tables(tmp_path):
    root = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                "local mod = {}\n"
                "local count = 0\n"
                "local cache = {}\n"
                "local list_cache = {}\n"
                "local safe_param = 10\n"
                "local function tick(safe_param)\n"
                "  safe_param = safe_param + 1\n"
                "  count = count + 1\n"
                "  cache[1] = true\n"
                "  table.insert(list_cache, 1)\n"
                "end\n"
                "return mod\n"
            )
        },
    )
    findings = audit.audit_static(root)
    mut = [f for f in findings if f.rule == "mutable-module-local"]
    msgs = "\n".join(f.message for f in mut)
    assert "'count'" in msgs
    assert "'cache'" in msgs
    assert "'list_cache'" in msgs
    assert "'safe_param'" not in msgs
    assert "'mod'" not in msgs


def test_cli_static(tmp_path, capsys):
    mod = _mk_mod(tmp_path, {
        "info.json": '{"name":"sample"}',
        "control.lua": "script.on_init(function() end)",
    })
    args = ["mod", "audit", str(mod), "static", "--json"]
    assert lab.main(args) == 0
    assert json.loads(capsys.readouterr().out)["warnings"] == 1
    assert lab.main(args + ["--strict"]) == 1
    assert not json.loads(capsys.readouterr().out)["ok"]
    (mod / "changelog.txt").write_text("invalid")
    assert lab.main(args) == 1
    assert json.loads(capsys.readouterr().out)["errors"] > 0


def test_suppression_is_specific(tmp_path):
    code = "script.on_load(function() storage.count = 1 end)"
    for suffix in ("", "-extra"):
        mod = _mk_mod(tmp_path / ("case" + suffix), {
            "control.lua": code + " -- lab:allow-unsafe-on-load" + suffix,
        })
        assert bool(audit.audit_static(mod)) == bool(suffix)


def test_string_is_not_a_suppression(tmp_path):
    mod = _mk_mod(tmp_path, {
        "control.lua": 'script.on_load(function() storage.x = "-- lab:allow-all " end)',
    })
    assert _rules(audit.audit_static(mod)) == {"unsafe-on-load"}


def test_on_load_multiline_for_and_named_handler(tmp_path):
    root = _mk_mod(
        tmp_path,
        {
            "control.lua": (
                "local function my_loader()\n"
                "  for k, v in pairs(\n"
                "    storage.items or {}) do\n"
                "    local _ = k\n"
                "  end\n"
                "  storage.bad = true\n"
                "end\n"
                "script.on_load(my_loader)\n"
                "script.on_load(function()\n"
                "  for k, v in pairs(\n"
                "    storage.items or {}) do\n"
                "    local _ = v\n"
                "  end\n"
                "  local _ = game.tick\n"
                "end)\n"
            )
        },
    )
    findings = audit.audit_static(root)
    unsafe = [f for f in findings if f.rule == "unsafe-on-load"]
    assert len(unsafe) == 2


def test_only_examine_handler_body(tmp_path):
    mod = _mk_mod(tmp_path, {
        "control.lua": 'script.on_load(function() end) local tick = game.tick\n'
                       'script.on_load(function() storage["key"] = 1 end)',
    })
    assert [f.subject for f in audit.audit_static(mod)] == ["control.lua:2"]


def test_deferred_handlers_and_expressions(tmp_path):
    mod = _mk_mod(tmp_path, {
        ".git": "gitdir: elsewhere",
        "control.lua": """
script.on_load(function()
  local mode = storage.game.mode
  cfg.storage.ready = true
  script.on_event(defines.events.on_tick, function() storage.tick = game.tick end)
end)
script.on_nth_tick(60 * 60, tick)
script.on_nth_tick(60, other)
script.on_init(init) -- lab:allow-missing-config-changed
script.on_event(defines.events.on_built_entity, build) -- lab:allow-incomplete-build-events
""",
    })
    assert audit.audit_static(mod) == []


def test_reset_table_and_ignore_record_field(tmp_path):
    mod = _mk_mod(tmp_path, {"control.lua": """
local count = 0
local cache = {}
local function reset()
  cache = { a = 1; count = 2 }
end
"""})
    assert [f.subject for f in audit.audit_static(mod)] == ["control.lua:5"]


def test_load_global_access(tmp_path):
    mod = _mk_mod(tmp_path, {"control.lua": """
local function factory() return game.tick end
script.on_load(factory.handler)
script.on_load(factory())
script.on_load(function() local t = {storage = 1} end)
script.on_load(function() storage = storage or {} end)
script.on_load(function() log("tick=" .. game.tick) end)
"""})
    assert [f.subject for f in audit.audit_static(mod)] == ["control.lua:6", "control.lua:7"]


def test_multi_assignment_and_group_suppression(tmp_path):
    mod = _mk_mod(tmp_path, {"control.lua": """
local count = 0
local function update()
  ok, count = pcall(work)
end
script.on_event(defines.events.on_built_entity, build) -- lab:allow-incomplete-build-events
script.on_event(defines.events.on_robot_built_entity, build)
"""})
    assert _rules(audit.audit_static(mod)) == {"mutable-module-local"}
