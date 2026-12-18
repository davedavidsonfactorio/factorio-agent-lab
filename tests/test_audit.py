import json
import os

import pytest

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


# ---------------------------------------------------------------------------
# 3. Prototype ownership & best-practices checks
# ---------------------------------------------------------------------------

def _base_dump():
    return {
        "character": {"character": {"name": "character", "crafting_categories": ["crafting"]}},
        "assembling-machine": {
            "assembling-machine-1": {
                "name": "assembling-machine-1",
                "crafting_categories": ["crafting", "basic-crafting"],
                "fluid_boxes": [],
            },
            "chemical-plant": {
                "name": "chemical-plant",
                "crafting_categories": ["chemistry"],
                "fluid_boxes": [
                    {"production_type": "input"},
                    {"production_type": "output"},
                ],
            },
        },
        "item-subgroup": {
            "intermediate-product": {"name": "intermediate-product"},
            "raw-material": {"name": "raw-material"},
        },
        "item": {
            "iron-plate": {"name": "iron-plate", "icon": "__base__/graphics/icons/iron-plate.png"},
            "coal": {"name": "coal", "icon": "__base__/graphics/icons/coal.png", "fuel_category": "chemical", "fuel_value": "4MJ"},
        },
        "fluid": {
            "water": {"name": "water", "icon": "__base__/graphics/icons/fluid/water.png"},
        },
        "tile": {
            "grass-1": {"name": "grass-1", "layer": 26},
            "refined-concrete": {"name": "refined-concrete", "layer": 26, "layer_group": "ground-artificial"},
        },
        "recipe": {
            "iron-gear-wheel": {
                "name": "iron-gear-wheel",
                "category": "crafting",
                "ingredients": [{"type": "item", "name": "iron-plate", "amount": 2}],
                "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
            }
        },
        "technology": {
            "automation": {"name": "automation", "icon": "__base__/graphics/technology/automation-1.png"},
            "hidden-base-tech": {"name": "hidden-base-tech", "hidden": True, "icon": "__base__/graphics/technology/automation-1.png"},
        },
    }


def test_ownership_resolution_modes():
    base = _base_dump()
    mod = json.loads(json.dumps(base))
    mod["item"]["demo-widget"] = {"name": "demo-widget", "icon": "__demo__/icon.png"}
    mod["item"]["bare-widget"] = {"name": "bare-widget", "icon": "__demo__/icon.png"}
    mod["item"]["iron-plate"]["stack_size"] = 200  # modified pre-existing prototype

    # 1. Prefix mode (fast path, no baseline)
    own_prefix = audit.resolve_prototype_ownership(mod, prefix="demo-")
    assert own_prefix.mode == "prefix"
    assert own_prefix.added == {"item": {"demo-widget"}}
    assert own_prefix.modified == {}

    # 2. Exact baseline diff (separates additions from modifications)
    own_exact = audit.resolve_prototype_ownership(mod, baseline_dump=base)
    assert own_exact.mode == "exact"
    assert own_exact.added == {"item": {"demo-widget", "bare-widget"}}
    assert own_exact.modified == {"item": {"iron-plate"}}

    # 3. Inferred ownership when --with companion mods are present
    own_inf = audit.resolve_prototype_ownership(mod, baseline_dump=base, has_with_mods=True)
    assert own_inf.mode == "inferred"
    assert own_inf.added == {"item": {"demo-widget", "bare-widget"}}
    assert own_inf.modified == {"item": {"iron-plate"}}

    # 4. Uncertain when neither prefix nor baseline is available
    own_unc = audit.resolve_prototype_ownership(mod, baseline_error="circular dependency")
    assert own_unc.mode == "uncertain"
    assert "circular dependency" in own_unc.reason


def test_proto_audit_icons_recipes_tech_entities_spoilage_and_tiles(tmp_path):
    base = _base_dump()
    mod = json.loads(json.dumps(base))
    # Modify a vanilla prototype to verify it is NOT audited as an owned addition
    mod["item"]["iron-plate"]["stack_size"] = 500
    mod["tile"]["grass-1"]["tint"] = [1, 1, 1]

    # Owned items: missing icon, bad subgroup, duplicate order, dangling place_result, minable mismatch, spoilage issues
    mod["item"]["spoil-a"] = {
        "name": "spoil-a",
        "icon": "__demo__/graphics/a.png",
        "subgroup": "intermediate-product",
        "order": "a[dup]",
        "spoil_ticks": 600,
        "spoil_result": "spoil-b",
    }
    mod["item"]["spoil-b"] = {
        "name": "spoil-b",
        "icon": "__demo__/graphics/b.png",
        "subgroup": "intermediate-product",
        "order": "a[dup]",
        "spoil_ticks": 600,
        "spoil_result": "spoil-a",  # cycle!
    }
    mod["item"]["no-icon-item"] = {
        "name": "no-icon-item",
        "subgroup": "no-such-subgroup",
        "place_result": "missing-entity",
        "place_as_tile": {"result": "missing-tile"},
        "spoil_ticks": 300,  # vanishes silently
    }
    mod["item"]["machine-item"] = {
        "name": "machine-item",
        "icon": "__demo__/graphics/m.png",
        "place_result": "bad-machine",
    }

    # Owned fluid without icon
    mod["fluid"]["bad-fluid"] = {"name": "bad-fluid"}

    # Owned tiles: one collides with grass-1 (ground-natural, layer 26), one is in ground-artificial layer 99 (ok)
    mod["tile"]["colliding-tile"] = {"name": "colliding-tile", "layer": 26}
    mod["tile"]["unique-tile"] = {"name": "unique-tile", "layer": 99, "layer_group": "ground-artificial"}

    # Owned entity: inverted box, bad pipe connections, missing graphics, uncovered fuel, minable roundtrip mismatch
    mod["assembling-machine"]["bad-machine"] = {
        "name": "bad-machine",
        "collision_box": [[1, 1], [-1, -1]],
        "selection_box": [[-1, -1], [1, 1]],
        "minable": {"result": "iron-plate"},
        "energy_source": {"type": "burner", "fuel_categories": ["exotic-fuel"]},
        "fluid_boxes": [
            {
                "production_type": "input",
                "pipe_connections": [
                    {"position": [0, 1], "direction": 0},
                    {"position": [0, 1], "direction": 0},
                    {"position": [5, 5], "direction": 0},
                ],
            }
        ],
    }

    # Owned recipes: no crafter, fluidbox shortfall, spoilage decay loop, multi-output missing icon & order, unreachable
    mod["recipe"]["no-crafter-recipe"] = {
        "name": "no-crafter-recipe",
        "category": "nonexistent-cat",
        "icon": "__demo__/graphics/r.png",
        "ingredients": [{"type": "item", "name": "iron-plate", "amount": 1}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }
    mod["recipe"]["too-many-fluids"] = {
        "name": "too-many-fluids",
        "category": "chemistry",
        "icon": "__demo__/graphics/r.png",
        "ingredients": [
            {"type": "fluid", "name": "water", "amount": 10},
            {"type": "fluid", "name": "bad-fluid", "amount": 10},
        ],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }
    mod["recipe"]["spoil-loop"] = {
        "name": "spoil-loop",
        "category": "crafting",
        "ingredients": [{"type": "item", "name": "spoil-a", "amount": 1}],
        "results": [{"type": "item", "name": "spoil-a", "amount": 1}],
    }
    mod["recipe"]["multi-out-no-icon"] = {
        "name": "multi-out-no-icon",
        "category": "crafting",
        "enabled": False,
        "ingredients": [{"type": "item", "name": "iron-plate", "amount": 1}],
        "results": [
            {"type": "item", "name": "iron-plate", "amount": 1},
            {"type": "item", "name": "coal", "amount": 1},
        ],
    }

    # Owned technologies: missing icon, dangling prereq, cycle, dangling unlock, dangling trigger,
    # dangling ingredient, unreachable via hidden prereq, duplicate unlock
    mod["technology"]["tech-a"] = {
        "name": "tech-a",
        "prerequisites": ["tech-b", "missing-tech"],
        "effects": [
            {"type": "unlock-recipe", "recipe": "missing-recipe"},
            {"type": "unlock-recipe", "recipe": "spoil-loop"},
        ],
        "research_trigger": {"type": "craft-item", "item": "missing-trigger-item"},
        "unit": {"count": 10, "time": 10, "ingredients": [["missing-pack", 1]]},
    }
    mod["technology"]["tech-b"] = {
        "name": "tech-b",
        "icon": "__demo__/graphics/t.png",
        "prerequisites": ["tech-a"],
        "effects": [{"type": "unlock-recipe", "recipe": "spoil-loop"}],
    }
    mod["technology"]["tech-blocked"] = {
        "name": "tech-blocked",
        "icon": "__demo__/graphics/t.png",
        "prerequisites": ["hidden-base-tech"],
        "effects": [{"type": "unlock-recipe", "recipe": "blocked-recipe"}],
    }
    mod["recipe"]["blocked-recipe"] = {
        "name": "blocked-recipe",
        "category": "crafting",
        "enabled": False,
        "icon": "__demo__/graphics/r.png",
        "ingredients": [{"type": "item", "name": "iron-plate", "amount": 1}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }

    mod_dir = _mk_mod(tmp_path, {
        "info.json": '{"name":"demo","version":"0.1.0","title":"Demo","author":"test","factorio_version":"2.1"}',
        "locale/en/locale.cfg": "[item-name]\nspoil-a=Spoil A\n",
    })

    findings = audit.audit_prototypes(mod, mod_dir, baseline_dump=base)
    rules_err = _rules(findings, "ERROR")
    rules_warn = _rules(findings, "WARN")

    assert {
        "missing-icon",
        "dangling-subgroup",
        "dangling-place-result",
        "dangling-place-tile",
        "spoilage-cycle",
        "invalid-box",
        "duplicate-pipe-connection",
        "pipe-connection-oob",
        "fuel-uncovered",
        "recipe-no-crafter",
        "recipe-fluidbox-shortfall",
        "spoilage-decay-loop",
        "tech-dangling-prereq",
        "tech-cycle",
        "tech-dangling-unlock",
        "tech-dangling-trigger",
        "tech-dangling-ingredient",
        "locale-complete",
    } <= rules_err

    assert {
        "shared-tile-layer",
        "duplicate-order",
        "spoilage-vanish",
        "minable-roundtrip",
        "missing-pipe-covers",
        "missing-entity-graphics",
        "recipe-ui-order",
        "recipe-unreachable",
        "tech-duplicate-unlock",
        "tech-unreachable",
    } <= rules_warn

    # Ensure modified vanilla prototypes were not flagged as owned
    subjects = {f.subject for f in findings}
    assert "item/iron-plate" not in subjects
    assert "grass-1" not in subjects
    # Ensure unique-tile in different layer_group did not collide
    tile_msgs = [f.subject for f in findings if f.rule == "shared-tile-layer"]
    assert tile_msgs == ["colliding-tile"]


def test_proto_audit_unprefixed_and_uncertain(tmp_path):
    base = _base_dump()
    mod = json.loads(json.dumps(base))
    mod["item"]["demo-ok"] = {"name": "demo-ok", "icon": "__demo__/ok.png"}
    mod["item"]["unprefixed-oops"] = {"name": "unprefixed-oops", "icon": "__demo__/oops.png"}
    mod_dir = _mk_mod(tmp_path, {
        "info.json": '{"name":"demo","version":"0.1.0","title":"Demo","author":"test","factorio_version":"2.1"}',
        "locale/en/locale.cfg": "[item-name]\ndemo-ok=Demo OK\nunprefixed-oops=Oops\n",
    })

    # Both prefix and baseline_dump: flags unprefixed additions explicitly
    findings = audit.audit_prototypes(mod, mod_dir, prefix="demo-", baseline_dump=base)
    unpref = [f for f in findings if f.rule == "unprefixed-prototype"]
    assert len(unpref) == 1 and unpref[0].subject == "item/unprefixed-oops"

    # Neither prefix nor baseline_dump: reports uncertain ownership instead of guessing
    uncertain = audit.audit_prototypes(mod, mod_dir, baseline_error="hard dependency failed")
    assert len(uncertain) == 1
    assert uncertain[0].rule == "ownership-uncertain"
    assert uncertain[0].severity == "WARN"
    assert "hard dependency failed" in uncertain[0].message

    # Prefix with failed baseline (--verify-prefix failure): reports uncertainty instead of silently skipping
    vp_fail = audit.audit_prototypes(mod, mod_dir, prefix="demo-", baseline_error="baseline failed")
    assert "ownership-uncertain" in _rules(vp_fail, "WARN")


def test_proto_audit_overhaul_hidden_unlockers_script_gated_techs_and_identifier_prefixes(tmp_path):
    base = _base_dump()
    base["technology"]["vanilla-tech"] = {
        "name": "vanilla-tech",
        "icon": "__base__/t.png",
        "effects": [{"type": "unlock-recipe", "recipe": "vanilla-recipe"}],
    }
    base["recipe"]["vanilla-recipe"] = {
        "name": "vanilla-recipe",
        "category": "crafting",
        "enabled": False,
        "icon": "__base__/r.png",
        "ingredients": [{"type": "item", "name": "iron-plate", "amount": 1}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }

    mod = json.loads(json.dumps(base))
    # Total conversion hides vanilla tech and re-assigns vanilla recipe to an owned tech
    mod["technology"]["vanilla-tech"]["hidden"] = True
    mod["technology"]["vanilla-tech"]["enabled"] = False
    mod["technology"]["demo-stage-1"] = {
        "name": "demo-stage-1",
        "icon": "__demo__/t1.png",
        "enabled": True,
        "effects": [{"type": "unlock-recipe", "recipe": "vanilla-recipe"}],
    }
    # Progressive script-gated tech (enabled=false, not hidden) unlocking an owned recipe
    mod["technology"]["demo-stage-2"] = {
        "name": "demo-stage-2",
        "icon": "__demo__/t2.png",
        "enabled": False,
        "visible_when_disabled": False,
        "prerequisites": ["demo-stage-1"],
        "effects": [{"type": "unlock-recipe", "recipe": "demo-stage-2-recipe"}],
    }
    # Enabled tech depending on a disabled (script-gated) prerequisite
    mod["technology"]["demo-stage-3"] = {
        "name": "demo-stage-3",
        "icon": "__demo__/t3.png",
        "enabled": True,
        "prerequisites": ["demo-stage-2"],
    }
    mod["recipe"]["demo-stage-2-recipe"] = {
        "name": "demo-stage-2-recipe",
        "category": "crafting",
        "enabled": False,
        "icon": "__demo__/r2.png",
        "ingredients": [{"type": "item", "name": "iron-plate", "amount": 1}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }
    # Identifier-style prototypes using underscore variant of hyphenated prefix + one genuinely unprefixed layer
    mod["collision-layer"] = {"demo_layer": {"name": "demo_layer"}, "bare_layer": {"name": "bare_layer"}}
    mod["noise-expression"] = {"demo_noise": {"name": "demo_noise"}}
    mod["noise-function"] = {"demo_fn": {"name": "demo_fn"}}
    # Non-identifier prototype using underscore form must still be flagged as unprefixed
    mod["item"]["demo_underscore_item"] = {"name": "demo_underscore_item", "icon": "__demo__/i.png"}

    # 1. With control.lua: script-gated tech & hidden vanilla unlocker produce no false WARNs; identifier prefixes accepted
    mod_scripted = _mk_mod(tmp_path / "scripted", {
        "info.json": '{"name":"demo","version":"0.1.0","title":"Demo","author":"test","factorio_version":"2.1"}',
        "control.lua": "-- runtime enables progressive techs\n",
        "locale/en/locale.cfg": (
            "[technology-name]\ndemo-stage-1=Stage 1\ndemo-stage-2=Stage 2\ndemo-stage-3=Stage 3\n"
            "[recipe-name]\ndemo-stage-2-recipe=Stage 2 Recipe\n"
            "[item-name]\ndemo_underscore_item=Underscore Item\n"
        ),
    })
    findings = audit.audit_prototypes(mod, mod_scripted, prefix="demo-", baseline_dump=base)
    assert "tech-duplicate-unlock" not in _rules(findings, "WARN")
    assert "tech-unreachable" not in _rules(findings, "WARN")
    assert "recipe-unreachable" not in _rules(findings, "WARN")
    assert "tech-script-gated" in _rules(findings, "INFO")
    unpref = sorted(f.subject for f in findings if f.rule == "unprefixed-prototype")
    assert unpref == ["collision-layer/bare_layer", "item/demo_underscore_item"]

    # 2. Even with control.lua, a script-gated tech depending on a hidden tech is still flagged unreachable
    mod_bad_prereq = json.loads(json.dumps(mod))
    mod_bad_prereq["technology"]["demo-stage-2"]["prerequisites"] = ["hidden-base-tech"]
    bad_findings = audit.audit_prototypes(mod_bad_prereq, mod_scripted, prefix="demo-", baseline_dump=base)
    assert "tech-unreachable" in _rules(bad_findings, "WARN")
    assert "recipe-unreachable" in _rules(bad_findings, "WARN")

    # 3. Without control.lua (data-only mod): enabled=false tech & its recipe ARE flagged unreachable
    mod_data_only = _mk_mod(tmp_path / "data-only", {
        "info.json": '{"name":"demo","version":"0.1.0","title":"Demo","author":"test","factorio_version":"2.1"}',
        "locale/en/locale.cfg": (
            "[technology-name]\ndemo-stage-1=Stage 1\ndemo-stage-2=Stage 2\ndemo-stage-3=Stage 3\n"
            "[recipe-name]\ndemo-stage-2-recipe=Stage 2 Recipe\n"
            "[item-name]\ndemo_underscore_item=Underscore Item\n"
        ),
    })
    data_only_findings = audit.audit_prototypes(mod, mod_data_only, prefix="demo-", baseline_dump=base)
    unreach_subjects = {f.subject for f in data_only_findings if f.rule == "tech-unreachable"}
    assert {"tech/demo-stage-2", "tech/demo-stage-3"} <= unreach_subjects, unreach_subjects
    assert "recipe-unreachable" in _rules(data_only_findings, "WARN")
    assert "tech-script-gated" not in _rules(data_only_findings, "INFO")

    # 4. Duplicate-unlock distinguishes `hidden` from `enabled`: a hidden+enabled tech is ignored,
    # while a visible+disabled tech alongside a visible+enabled tech IS reported as a duplicate unlock.
    mod_dup = json.loads(json.dumps(mod))
    mod_dup["technology"]["hidden-enabled-tech"] = {
        "name": "hidden-enabled-tech",
        "icon": "__base__/t.png",
        "hidden": True,
        "enabled": True,
        "effects": [{"type": "unlock-recipe", "recipe": "vanilla-recipe"}],
    }
    mod_dup["technology"]["demo-visible-disabled"] = {
        "name": "demo-visible-disabled",
        "icon": "__demo__/t3.png",
        "hidden": False,
        "enabled": False,
        "effects": [{"type": "unlock-recipe", "recipe": "vanilla-recipe"}],
    }
    dup_findings = audit.audit_prototypes(mod_dup, mod_scripted, prefix="demo-", baseline_dump=base)
    dup_warns = [f for f in dup_findings if f.rule == "tech-duplicate-unlock"]
    assert len(dup_warns) == 1
    assert dup_warns[0].subject == "recipe/vanilla-recipe"
    assert "demo-stage-1" in dup_warns[0].message
    assert "demo-visible-disabled" in dup_warns[0].message
    assert "hidden-enabled-tech" not in dup_warns[0].message
    assert "vanilla-tech" not in dup_warns[0].message

    # 5. Prefix-only ownership resolution (no baseline) and parse_engine_diagnostics --prefix-only filtering
    own_prefix = audit.resolve_prototype_ownership(mod, prefix="demo-")
    assert own_prefix.owns("collision-layer", "demo_layer")
    assert own_prefix.owns("noise-expression", "demo_noise")
    assert own_prefix.owns("noise-function", "demo_fn")
    assert not own_prefix.owns("collision-layer", "bare_layer")
    assert not own_prefix.owns("item", "demo_underscore_item")

    loc_dir = tmp_path / "empty-loc"
    loc_dir.mkdir()
    diag_log = "\n".join([
        "   0.500 Warning PrototypeLoader.cpp:123: Value ROOT.collision-layer.demo_layer.extra was not used.",
        "   0.501 Warning PrototypeLoader.cpp:123: Value ROOT.collision-layer.bare_layer.extra was not used.",
        "   0.502 Warning PrototypeLoader.cpp:123: Value ROOT.noise-expression.demo_noise.extra was not used.",
        "   0.503 Warning PrototypeLoader.cpp:123: Value ROOT.noise-function.demo_fn.extra was not used.",
        "   0.504 Warning PrototypeLoader.cpp:123: Value ROOT.item.demo_underscore_item.extra was not used.",
        "   0.505 Warning PrototypeLoader.cpp:123: Value ROOT.item.demo-ok.extra was not used.",
    ])
    diag_findings = audit.parse_engine_diagnostics(
        diag_log, loc_dir, prefix="demo-", prefix_only_unused=True
    )
    unused_subjects = sorted(f.subject for f in diag_findings if f.rule == "unused-prototype-data")
    assert unused_subjects == [
        "ROOT.collision-layer.demo_layer.extra",
        "ROOT.item.demo-ok.extra",
        "ROOT.noise-expression.demo_noise.extra",
        "ROOT.noise-function.demo_fn.extra",
    ]


def test_cli_proto_validation(tmp_path, capsys):
    mod = _mk_mod(tmp_path, {
        "info.json": '{"name":"sample","version":"0.1.0","title":"Sample","author":"test","factorio_version":"2.1"}',
    })
    assert lab.main(["mod", "audit", str(mod), "proto", "--prefix", "", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "proto", "--verify-prefix", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    # Static mode rejects proto-only options
    assert lab.main(["mod", "audit", str(mod), "static", "--prefix", "foo-", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "static", "--space-age", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_static_on_load_table_insert_alias_and_block_shadowing(tmp_path):
    mod = _mk_mod(tmp_path, {
        "control.lua": """
local count = 0
local loop_var = 0
local function tick(cond)
  if cond then
    local count = 10
    count = count + 1
  end
  count = count + 1
  for loop_var = 1, 3 do
    local _ = loop_var
  end
  loop_var = loop_var + 1
end
script.on_load(function()
  table.insert(storage.queue, 1)
end)
script.on_load(function()
  local state = storage.data
  state.count = 1
end)
script.on_load(function()
  local state = storage.data
  state.settings.enabled = true
end)
script.on_load(function()
  local state = storage.data
  state["a"].b = 1
end)
""",
    })
    findings = audit.audit_static(mod)
    mut = [f for f in findings if f.rule == "mutable-module-local"]
    assert {f.subject for f in mut} == {"control.lua:9", "control.lua:13"}
    unsafe = [f for f in findings if f.rule == "unsafe-on-load"]
    assert [f.subject for f in unsafe] == ["control.lua:15", "control.lua:18", "control.lua:22", "control.lua:26"]


def test_proto_deep_tech_chain_fixed_recipe_fluid_filter_and_external_art():
    base = _base_dump()
    mod = json.loads(json.dumps(base))

    # 1,200-node tech chain sorted forward (deep-tech-0000 -> deep-tech-0001 -> ... -> deep-tech-1199)
    # so the first traversal from sorted order must descend all 1,200 nodes without hitting recursion limit
    for idx in range(1200):
        name = f"deep-tech-{idx:04d}"
        mod["technology"][name] = {
            "name": name,
            "icon": "__demo__/t.png",
            "prerequisites": [f"deep-tech-{idx + 1:04d}"] if idx < 1199 else [],
        }

    # Unsatisfiable overlapping fluid-box matching (12 boxes vs 13 ingredients, plus Hall-violating overlap)
    mod["assembling-machine"]["big-plant"] = {
        "name": "big-plant",
        "crafting_categories": ["big-fluid-cat"],
        "picture": {"filename": "__art-lib__/graphics/big.png"},
        "fluid_boxes": [{"production_type": "input", "pipe_covers": {}} for _ in range(12)],
    }
    mod["recipe"]["too-many-13-fluids"] = {
        "name": "too-many-13-fluids",
        "category": "big-fluid-cat",
        "icon": "__art-lib__/graphics/r.png",
        "ingredients": [{"type": "fluid", "name": "water", "amount": 1} for _ in range(13)],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }
    mod["assembling-machine"]["overlap-plant"] = {
        "name": "overlap-plant",
        "crafting_categories": ["overlap-cat"],
        "picture": {"filename": "__art-lib__/graphics/ov.png"},
        "fluid_boxes": [
            {"production_type": "input", "filter": "water", "pipe_covers": {}},
            {"production_type": "input", "filter": "crude-oil", "pipe_covers": {}},
            {"production_type": "input", "filter": "crude-oil", "pipe_covers": {}},
        ],
    }
    mod["recipe"]["two-water-need"] = {
        "name": "two-water-need",
        "category": "overlap-cat",
        "icon": "__art-lib__/graphics/r.png",
        "ingredients": [
            {"type": "fluid", "name": "water", "amount": 5},
            {"type": "fluid", "name": "water", "amount": 5},
        ],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }

    # Machine with fixed_recipe cannot craft another recipe in the same category
    mod["assembling-machine"]["fixed-only"] = {
        "name": "fixed-only",
        "crafting_categories": ["exotic-cat"],
        "fixed_recipe": "other-recipe",
        "picture": {"filename": "__art-lib__/graphics/machine.png"},
    }
    mod["recipe"]["blocked-by-fixed"] = {
        "name": "blocked-by-fixed",
        "category": "exotic-cat",
        "icon": "__art-lib__/graphics/r.png",
        "ingredients": [{"type": "item", "name": "iron-plate", "amount": 1}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }

    # Machine with water-filtered input box cannot craft recipe requiring crude-oil
    mod["fluid"]["crude-oil"] = {"name": "crude-oil", "icon": "__art-lib__/graphics/oil.png"}
    mod["assembling-machine"]["water-plant"] = {
        "name": "water-plant",
        "crafting_categories": ["water-only-cat"],
        "picture": {"filename": "__art-lib__/graphics/plant.png"},
        "fluid_boxes": [
            {"production_type": "input", "filter": "water", "pipe_covers": {}},
        ],
    }
    mod["recipe"]["needs-oil"] = {
        "name": "needs-oil",
        "category": "water-only-cat",
        "icon": "__art-lib__/graphics/r.png",
        "ingredients": [{"type": "fluid", "name": "crude-oil", "amount": 10}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }
    # Explicit fluidbox_index = 2 on a 1-box machine fails
    mod["recipe"]["bad-fb-index"] = {
        "name": "bad-fb-index",
        "category": "water-only-cat",
        "icon": "__art-lib__/graphics/r.png",
        "ingredients": [{"type": "fluid", "name": "water", "amount": 10, "fluidbox_index": 2}],
        "results": [{"type": "item", "name": "iron-plate", "amount": 1}],
    }

    findings = audit.audit_prototypes(mod, baseline_dump=base, mod_name="demo")
    by_subj = {(f.rule, f.subject) for f in findings}
    assert ("recipe-no-crafter", "recipe/blocked-by-fixed") in by_subj
    assert ("recipe-fluidbox-shortfall", "recipe/needs-oil") in by_subj
    assert ("recipe-fluidbox-shortfall", "recipe/bad-fb-index") in by_subj
    assert ("recipe-fluidbox-shortfall", "recipe/too-many-13-fluids") in by_subj
    assert ("recipe-fluidbox-shortfall", "recipe/two-water-need") in by_subj
    # Verify deep chain reachability completed cleanly
    reachable, _ = audit._tech_reachability(mod["technology"])
    assert "deep-tech-0000" in reachable and "deep-tech-1199" in reachable
    # External library art (__art-lib__/) must not be counted as vanilla placeholder art
    ph = [f for f in findings if f.rule == "placeholder-art"]
    assert ph and "0/4 entities" in ph[0].message


def test_proto_inferred_missing_locale_and_preexisting_prefix_collision(tmp_path):
    base = _base_dump()
    # Pre-existing companion prototype collides with target prefix "at-" and has no locale in target
    base["item"]["at-preexisting"] = {"name": "at-preexisting", "icon": "__comp__/p.png"}
    mod = json.loads(json.dumps(base))
    mod["item"]["at-owned"] = {"name": "at-owned", "icon": "__target__/o.png"}
    mod["item"]["comp-cond-unlocalized"] = {"name": "comp-cond-unlocalized", "icon": "__comp__/c.png"}

    mod_dir = _mk_mod(tmp_path, {
        "info.json": '{"name":"target","version":"0.1.0","title":"Target","author":"test","factorio_version":"2.1"}',
        "locale/en/locale.cfg": "[item-name]\nat-owned=Owned\n",
    })

    # 1. Inferred ownership without --prefix: missing locale on conditional companion item is qualified as INFO
    inf_findings = audit.audit_prototypes(mod, mod_dir, baseline_dump=base, has_with_mods=True)
    assert not any(f.severity in ("ERROR", "WARN") for f in inf_findings)
    loc_inf = [f for f in inf_findings if f.rule == "locale-complete"]
    assert len(loc_inf) == 1 and loc_inf[0].severity == "INFO" and "comp-cond-unlocalized" in loc_inf[0].message

    # 2. Verified prefix mode with --with: pre-existing companion prototype matching "at-" is NOT audited for locale
    vp_findings = audit.audit_prototypes(mod, mod_dir, prefix="at-", baseline_dump=base, has_with_mods=True)
    assert not any(f.rule == "locale-complete" for f in vp_findings)
    assert not any(f.severity in ("ERROR", "WARN") for f in vp_findings)


@pytest.mark.engine
def test_engine_proto_audit_base_fixtures(tmp_path, capsys):
    """Real Factorio 2.1 proto audit: shared tile layer, missing locale, unprefixed addition, recipe/tech reachability."""
    mod_dir = _mk_mod(tmp_path / "target", {
        "info.json": json.dumps({
            "name": "audit-proto-fixture",
            "version": "0.1.0",
            "title": "Audit Proto Fixture",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "data.lua": """
local tile = table.deepcopy(data.raw.tile["grass-1"])
tile.name = "apf-tile"
tile.layer = 26
tile.autoplace = nil

local item_prefixed = table.deepcopy(data.raw.item["iron-plate"])
item_prefixed.name = "apf-widget"

local item_unprefixed = table.deepcopy(data.raw.item["iron-plate"])
item_unprefixed.name = "bare-widget"

local hidden_tech = table.deepcopy(data.raw.technology["automation"])
hidden_tech.name = "apf-hidden-prereq"
hidden_tech.hidden = true
hidden_tech.effects = {}

local blocked_tech = table.deepcopy(data.raw.technology["automation"])
blocked_tech.name = "apf-blocked-tech"
blocked_tech.prerequisites = {"apf-hidden-prereq"}
blocked_tech.effects = {{type = "unlock-recipe", recipe = "apf-blocked-recipe"}}

local orphan_recipe = {
  type = "recipe",
  name = "apf-orphan-recipe",
  enabled = false,
  ingredients = {{type = "item", name = "iron-plate", amount = 1}},
  results = {{type = "item", name = "apf-widget", amount = 1}},
}
local blocked_recipe = {
  type = "recipe",
  name = "apf-blocked-recipe",
  enabled = false,
  ingredients = {{type = "item", name = "iron-plate", amount = 1}},
  results = {{type = "item", name = "apf-widget", amount = 1}},
}

-- Also modify a vanilla prototype: should be tracked as modified, not an owned addition
data.raw.item["iron-plate"].stack_size = 200

data:extend({tile, item_prefixed, item_unprefixed, hidden_tech, blocked_tech, orphan_recipe, blocked_recipe})
""",
        "locale/en/locale.cfg": (
            "[tile-name]\napf-tile=APF Tile\n"
            "[item-name]\napf-widget=APF Widget\n"
            "[technology-name]\napf-blocked-tech=Blocked Tech\n"
        ),
    })

    # Baseline-diff mode (no --prefix): catches missing locale on bare-widget, shared tile layer, unreachable recipe & tech
    rc = lab.main(["mod", "audit", str(mod_dir), "proto", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1  # missing locale for bare-widget is ERROR
    by_rule = {f["rule"] for f in out["findings"]}
    assert "locale-complete" in by_rule
    assert "shared-tile-layer" in by_rule
    assert "recipe-unreachable" in by_rule
    assert "tech-unreachable" in by_rule
    assert any("bare-widget" in f["message"] for f in out["findings"] if f["rule"] == "locale-complete")
    # Vanilla modification was separated from additions
    summary = [f for f in out["findings"] if f["rule"] == "ownership-summary"]
    assert summary and "modified" in summary[0]["message"]
    assert not any("iron-plate" in f["message"] for f in out["findings"] if f["rule"] == "locale-complete")

    # --prefix fast path (1 dump): ignores bare-widget, still catches apf-tile shared layer and apf-* reachability
    rc_fast = lab.main(["mod", "audit", str(mod_dir), "proto", "--prefix", "apf-", "--json"])
    out_fast = json.loads(capsys.readouterr().out)
    assert rc_fast == 0  # all apf-* have locale; remaining findings are WARNs
    assert "shared-tile-layer" in {f["rule"] for f in out_fast["findings"]}
    assert "locale-complete" not in {f["rule"] for f in out_fast["findings"]}

    # --prefix with --verify-prefix: flags bare-widget as unprefixed-prototype
    rc_vp = lab.main(["mod", "audit", str(mod_dir), "proto", "--prefix", "apf-", "--verify-prefix", "--json"])
    out_vp = json.loads(capsys.readouterr().out)
    assert rc_vp == 1
    unpref = [f for f in out_vp["findings"] if f["rule"] == "unprefixed-prototype"]
    assert [f["subject"] for f in unpref] == ["item/bare-widget"]


@pytest.mark.engine
def test_engine_proto_audit_conditional_dep_and_baseline_failure(tmp_path, capsys):
    """Real Factorio 2.1: conditional --with addition -> inferred ownership; hard reverse dep -> uncertain ownership."""
    target = _mk_mod(tmp_path / "t", {
        "info.json": json.dumps({
            "name": "audit-target",
            "version": "0.1.0",
            "title": "Audit Target",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "data.lua": """
local item = table.deepcopy(data.raw.item["iron-plate"])
item.name = "at-item"
data:extend({item})
""",
        "locale/en/locale.cfg": "[item-name]\nat-item=Target Item\n",
    })
    companion = _mk_mod(tmp_path / "c", {
        "info.json": json.dumps({
            "name": "audit-companion",
            "version": "0.1.0",
            "title": "Audit Companion",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1", "? audit-target"],
        }),
        "data.lua": """
if mods["audit-target"] then
  local bonus = table.deepcopy(data.raw.item["iron-plate"])
  bonus.name = "ac-cond-item"
  data:extend({bonus})
end
""",
        "locale/en/locale.cfg": "[item-name]\nac-cond-item=Conditional Item\n",
    })

    # Companion conditionally adds ac-cond-item when audit-target is present -> inferred ownership
    rc = lab.main(["mod", "audit", str(target), "proto", "--with", str(companion), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0  # companion provides locale for ac-cond-item, so no false-positive locale-complete error
    assert "ownership-inferred" in {f["rule"] for f in out["findings"]}
    assert "locale-complete" not in {f["rule"] for f in out["findings"]}
    inf = [f for f in out["findings"] if f["rule"] == "ownership-inferred"][0]
    assert "2 target-dependent addition(s)" in inf["message"]

    # Prefix verification with companion mod in --strict mode: inferred non-prefixed addition is INFO, not WARN
    rc_vp = lab.main([
        "mod", "audit", str(target), "proto",
        "--with", str(companion), "--prefix", "at-", "--verify-prefix", "--strict", "--json",
    ])
    out_vp = json.loads(capsys.readouterr().out)
    assert rc_vp == 0
    unpref_inf = [f for f in out_vp["findings"] if f["rule"] == "unprefixed-prototype"]
    assert len(unpref_inf) == 1
    assert unpref_inf[0]["subject"] == "item/ac-cond-item"
    assert unpref_inf[0]["severity"] == "INFO"

    # Baseline settings consistency: startup setting on companion mod applied identically to target & baseline
    # while target-only startup setting is ignored in baseline without failing or misattributing prototypes
    target_with_set = _mk_mod(tmp_path / "ts", {
        "info.json": json.dumps({
            "name": "audit-target-set",
            "version": "0.1.0",
            "title": "Audit Target Settings",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "settings.lua": (
            'data:extend({{type="bool-setting",name="ats-flag",setting_type="startup",default_value=false}})\n'
        ),
        "data.lua": (
            'if settings.startup["ats-flag"].value then\n'
            '  local it = table.deepcopy(data.raw.item["iron-plate"]); it.name = "ats-item"; data:extend({it})\n'
            'end\n'
        ),
        "locale/en/locale.cfg": "[item-name]\nats-item=ATS Item\n",
    })
    comp_with_set = _mk_mod(tmp_path / "cs", {
        "info.json": json.dumps({
            "name": "audit-comp-set",
            "version": "0.1.0",
            "title": "Audit Comp Settings",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "settings.lua": (
            'data:extend({{type="bool-setting",name="acs-flag",setting_type="startup",default_value=false}})\n'
        ),
        "data.lua": (
            'if settings.startup["acs-flag"].value then\n'
            '  local it = table.deepcopy(data.raw.item["iron-plate"]); it.name = "acs-item"; data:extend({it})\n'
            'end\n'
        ),
        "locale/en/locale.cfg": "[item-name]\nacs-item=ACS Item\n",
    })
    rc_set = lab.main([
        "mod", "audit", str(target_with_set), "proto",
        "--with", str(comp_with_set),
        "--setting", "acs-flag=true",
        "--setting", "ats-flag=true",
        "--json",
    ])
    out_set = json.loads(capsys.readouterr().out)
    assert rc_set == 0
    inf_set = [f for f in out_set["findings"] if f["rule"] == "ownership-inferred"]
    # acs-item appears in BOTH target and baseline (since acs-flag=true applies to both), so only ats-item is added!
    assert inf_set and "1 target-dependent addition(s)" in inf_set[0]["message"]

    # Companion conditionally adds ac-cond-item (localized) AND ac-cond-unloc (deliberately missing locale)
    companion_unloc = _mk_mod(tmp_path / "cu", {
        "info.json": json.dumps({
            "name": "audit-companion-unloc",
            "version": "0.1.0",
            "title": "Audit Companion Unloc",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1", "? audit-target"],
        }),
        "data.lua": """
if mods["audit-target"] then
  local bonus = table.deepcopy(data.raw.item["iron-plate"])
  bonus.name = "acu-unloc-item"
  data:extend({bonus})
end
""",
    })
    for extra_flags in ([], ["--strict"]):
        rc_cu = lab.main(["mod", "audit", str(target), "proto", "--with", str(companion_unloc), *extra_flags, "--json"])
        out_cu = json.loads(capsys.readouterr().out)
        assert rc_cu == 0  # inferred finding is qualified as INFO so neither normal nor --strict fails
        assert out_cu["errors"] == 0 and out_cu["warnings"] == 0
        assert any(
            f["rule"] == "locale-complete" and f["severity"] == "INFO" and "acu-unloc-item" in f["message"]
            for f in out_cu["findings"]
        )

    # Hard reverse dependency: --with mod requires audit-target so baseline without audit-target fails -> uncertain
    hard_dep = _mk_mod(tmp_path / "h", {
        "info.json": json.dumps({
            "name": "audit-hard-dep",
            "version": "0.1.0",
            "title": "Audit Hard Dep",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1", "audit-target >= 0.1.0"],
        }),
        "data.lua": "",
    })
    rc_unc = lab.main(["mod", "audit", str(target), "proto", "--with", str(hard_dep), "--json"])
    out_unc = json.loads(capsys.readouterr().out)
    assert rc_unc == 0  # WARN only (unless --strict)
    assert [f["rule"] for f in out_unc["findings"]] == ["ownership-uncertain"]
    rc_strict = lab.main(["mod", "audit", str(target), "proto", "--with", str(hard_dep), "--strict", "--json"])
    assert rc_strict == 1
    capsys.readouterr()


# ---------------------------------------------------------------------------
# 4. Engine-native Factorio 2.1 diagnostics (parse_engine_diagnostics / audit_engine)
# ---------------------------------------------------------------------------

def test_parse_engine_diagnostics_unit(tmp_path):
    # Factorio echoes log lines to stdout after STDOUT_MARK; parser must not double-count
    import test_runner

    log_body = (
        "   0.512 Warning PrototypeLoader.cpp:120: Value ROOT.item.demo-widget.bogus_field was not used.\n"
        "   0.520 Logging shared tile layers>\n"
        "Tile rendering order #67 is shared by:\n"
        "  water, deepwater\n"
        "Tile rendering order #26 is shared by:\n"
        "  grass-1, demo-tile\n"
        "   0.600 Warning IconMipmaps: Autogenerated mipmaps for __demo__/graphics/icon.png\n"
        "   0.601 Warning IconMipmaps: Autogenerated mipmaps for __other__/graphics/icon.png\n"
    )
    log_text = log_body + test_runner.STDOUT_MARK + log_body

    loc_dir = tmp_path / "script-output"
    loc_dir.mkdir()
    (loc_dir / "item-locale.json").write_text(
        json.dumps({
            "names": {
                "iron-plate": "Iron plate",
                "demo-widget": 'Unknown key: "item-name.demo-widget"',
                "demo-ok": "Demo OK",
            },
            "descriptions": {
                "demo-ok": 'Unknown key: "item-description.demo-ok"',
            },
        }),
        encoding="utf-8",
    )
    (loc_dir / "technology-locale.json").write_text(
        json.dumps({
            "names": {"demo-tech": "Demo Tech"},
            "descriptions": {},  # missing description -> WARN locale-no-description
        }),
        encoding="utf-8",
    )

    findings = audit.parse_engine_diagnostics(log_text, loc_dir, prefix="demo-", mod_name="demo")
    # Ensure no duplication from STDOUT_MARK
    unused = [f for f in findings if f.rule == "unused-prototype-data"]
    assert len(unused) == 1 and unused[0].subject == "ROOT.item.demo-widget.bogus_field"

    shared = [f for f in findings if f.rule == "shared-tile-layer"]
    assert len(shared) == 1 and shared[0].subject == "demo-tile"

    mips = [f for f in findings if f.rule == "autogenerated-mipmap"]
    assert len(mips) == 1 and "__demo__/" in mips[0].message

    unres = [f for f in findings if f.rule == "locale-unresolved"]
    assert {(f.subject, "description" in f.message) for f in unres} == {
        ("item/demo-widget", False),
        ("item/demo-ok", True),
    }

    nodesc = [f for f in findings if f.rule == "locale-no-description"]
    assert {f.subject for f in nodesc} == {"item/demo-widget", "technology/demo-tech"}

    # --prefix-only enforces prototype name ownership (rejects embedded prefix, matching property name, and mod_name==cat)
    strict_log = (
        "   0.512 Warning PrototypeLoader.cpp:120: Value ROOT.item.demo-real.bad was not used.\n"
        "   0.513 Warning PrototypeLoader.cpp:120: Value ROOT.item.other-demo-widget.bad was not used.\n"
        "   0.514 Warning PrototypeLoader.cpp:120: Value ROOT.item.iron-plate.demo_prop was not used.\n"
        "   0.515 Program arguments: factorio --report-autogenerated-icon-mipmaps\n"
    )
    scoped = audit.parse_engine_diagnostics(
        strict_log, loc_dir, prefix="demo-", mod_name="item", prefix_only_unused=True
    )
    assert [f.subject for f in scoped if f.rule == "unused-prototype-data"] == ["ROOT.item.demo-real.bad"]
    assert not any(f.rule == "autogenerated-mipmap" for f in scoped)

    # Missing, malformed, non-string-valued, or invalid-UTF-8 locale JSON fails loudly with engine-locale-output
    bad_dir = tmp_path / "bad-locale"
    bad_dir.mkdir()
    (bad_dir / "item-locale.json").write_text("{not json", encoding="utf-8")
    (bad_dir / "entity-locale.json").write_text('{"names": []}', encoding="utf-8")
    (bad_dir / "recipe-locale.json").write_text('{"names": {"demo-widget": 42}, "descriptions": {}}', encoding="utf-8")
    (bad_dir / "fluid-locale.json").write_bytes(b"\xff\xfe\x00invalid-utf8")
    bad_findings = audit.parse_engine_diagnostics(
        "", bad_dir, prefix="demo-", require_locale_files=True
    )
    loc_errs = [f for f in bad_findings if f.rule == "engine-locale-output"]
    assert {f.subject for f in loc_errs} == {
        "item-locale.json",
        "entity-locale.json",
        "recipe-locale.json",
        "fluid-locale.json",
        "tile-locale.json",
        "technology-locale.json",
    }
    # Inferred qualification must preserve infrastructure errors (never downgrade engine-locale-output to INFO)
    qualified = audit._qualify_inferred_findings(bad_findings + [
        audit.Finding("ERROR", "locale-unresolved", "item/demo-x", "unresolved"),
    ])
    assert all(f.severity == "ERROR" for f in qualified if f.rule == "engine-locale-output")
    assert all(f.severity == "INFO" for f in qualified if f.rule == "locale-unresolved")


def test_cli_engine_flag_validation(tmp_path, capsys):
    mod = _mk_mod(tmp_path, {
        "info.json": '{"name":"sample","version":"0.1.0","title":"Sample","author":"test","factorio_version":"2.1"}',
    })
    assert lab.main(["mod", "audit", str(mod), "static", "--all-mods", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "proto", "--all-mods", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "engine", "--verify-prefix", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "engine", "--all-mods", "--prefix-only", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.engine
def test_engine_audit_native_diagnostics(tmp_path, capsys):
    """Real Factorio 2.1 --check-unused-prototype-data, --log-shared-tile-layers, --dump-prototype-locale."""
    mod_dir = _mk_mod(tmp_path / "eng_mod", {
        "info.json": json.dumps({
            "name": "audit-engine-fixture",
            "version": "0.1.0",
            "title": "Audit Engine Fixture",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "data.lua": """
local item = table.deepcopy(data.raw.item["iron-plate"])
item.name = "aef-widget"
item.typo_unused_key = 42

local tile = table.deepcopy(data.raw.tile["grass-1"])
tile.name = "aef-tile"
tile.layer = 26
tile.autoplace = nil

data:extend({item, tile})
""",
        "locale/en/locale.cfg": "[tile-name]\naef-tile=AEF Tile\n",
    })

    # Fast path with --prefix
    rc = lab.main(["mod", "audit", str(mod_dir), "engine", "--prefix", "aef-", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    rules = {f["rule"] for f in out["findings"]}
    assert "unused-prototype-data" in rules
    assert "shared-tile-layer" in rules
    assert "locale-unresolved" in rules
    assert any("typo_unused_key" in f["subject"] for f in out["findings"] if f["rule"] == "unused-prototype-data")
    assert any("aef-tile" in f["subject"] for f in out["findings"] if f["rule"] == "shared-tile-layer")
    assert any(f["subject"] == "item/aef-widget" for f in out["findings"] if f["rule"] == "locale-unresolved")

    # Baseline-diff path without --prefix catches the same issues cleanly without vanilla spam
    rc_base = lab.main(["mod", "audit", str(mod_dir), "engine", "--json"])
    out_base = json.loads(capsys.readouterr().out)
    assert rc_base == 1
    rules_base = {f["rule"] for f in out_base["findings"]}
    assert {"unused-prototype-data", "shared-tile-layer", "locale-unresolved"} <= rules_base
    # Vanilla shared tile layers (water, lab-dark-1) must not leak into results
    tile_subjects = [f["subject"] for f in out_base["findings"] if f["rule"] == "shared-tile-layer"]
    assert tile_subjects == ["aef-tile"]

    # --all-mods still detects aef-widget missing from resolved locale dump
    rc_all = lab.main(["mod", "audit", str(mod_dir), "engine", "--all-mods", "--json"])
    out_all = json.loads(capsys.readouterr().out)
    assert rc_all == 1
    assert any(f["subject"] == "item/aef-widget" and f["rule"] == "locale-unresolved" for f in out_all["findings"])


# ---------------------------------------------------------------------------
# 5. Live Player-Present GUI, Translation, Consistency & Save/Load Audit
# ---------------------------------------------------------------------------

def test_parse_live_log_unit():
    import test_runner

    body = (
        '   1.050 Script @__other-mod__/control.lua:12: LAB-AUDIT MISSING-LOCALE {"item-name.spoofed"}\n'
        '   1.051 Script @__other-mod__/control.lua:13: LAB-AUDIT FAIL spoofed_fail\n'
        '   1.100 Script @__agent-lab-audit-probe__/control.lua:80: LAB-AUDIT SUMMARY gui_before=top.my-hud(2) gui_after=top.my-hud-v2(3) translations=2/2 missing=1 tick=140\n'
        '   1.101 Script @__agent-lab-audit-probe__/control.lua:84: LAB-AUDIT MISSING-LOCALE {"item-name.demo-missing"}\n'
        '   1.102 Test failed at tick 140\n'
    )
    log_text = body + test_runner.STDOUT_MARK + body
    findings = audit.parse_live_probe_log(1, log_text, "demo")
    # Spoofed lines from other mods are ignored
    untrans = [f for f in findings if f.rule == "live-untranslated"]
    assert len(untrans) == 1 and "demo-missing" in untrans[0].message
    summaries = [f for f in findings if f.rule == "live-player-gui" and f.severity == "INFO"]
    # Failed run reports neutral snapshot, not PASS
    assert len(summaries) == 1 and "snapshot" in summaries[0].message and "PASS" not in summaries[0].message
    assert not any(f.rule == "live-player-gui" and f.severity == "ERROR" for f in findings)

    # Spoofed summary from another mod cannot satisfy summary requirement
    spoof_only = (
        '   1.000 Script @__other-mod__/control.lua:5: LAB-AUDIT SUMMARY gui_before=(0) gui_after=(0) translations=0/0 missing=0 tick=10\n'
        '   1.001 Test passed at tick 10\n'
    )
    spoof_findings = audit.parse_live_probe_log(0, spoof_only, "demo")
    assert any(f.rule == "live-player-gui" and f.severity == "ERROR" for f in spoof_findings)

    # Non-zero exit without summary reports live-player-gui ERROR
    crash = audit.parse_live_probe_log(1, "Error while running event on_tick: boom", "demo")
    assert any(f.rule == "live-player-gui" and f.severity == "ERROR" for f in crash)

    # Exit 0 without Test passed line (e.g. timed out ticks) reports ERROR
    not_passed = audit.parse_live_probe_log(0, "Ran 250 ticks without the test finishing", "demo")
    assert any(f.rule == "live-player-gui" and f.severity == "ERROR" for f in not_passed)


def test_cli_live_flag_validation(tmp_path, capsys):
    mod = _mk_mod(tmp_path, {
        "info.json": '{"name":"sample","version":"0.1.0","title":"Sample","author":"test","factorio_version":"2.1"}',
    })
    assert lab.main(["mod", "audit", str(mod), "live", "--ticks", "0", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "static", "--ticks", "60", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "live", "--all-mods", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(mod), "live", "--verify-prefix", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.engine
def test_engine_live_audit_hello_mod_and_gui_fixture(tmp_path, capsys):
    """Real Factorio 2.1 live audit: Freeplay create, --benchmark-consistency, 6-root GUI walk, config_changed, and translations."""
    import common

    # 1. examples/hello-mod passes live audit cleanly
    hello_dir = os.path.join(common.ROOT, "examples", "hello-mod")
    rc_hello = lab.main(["mod", "audit", hello_dir, "live", "--ticks", "20", "--json"])
    out_hello = json.loads(capsys.readouterr().out)
    assert rc_hello == 0, out_hello
    rules_hello = {f["rule"] for f in out_hello["findings"]}
    assert "live-benchmark" in rules_hello
    assert "live-player-gui" in rules_hello

    # 2. Synthetic mod: records on_configuration_changed in storage -> exposes under p.gui.goal,
    # creates top.alf-hud on player join, swaps to top.alf-hud-v2 on tick refresh, + one untranslated item
    mod_dir = _mk_mod(tmp_path / "live_mod", {
        "info.json": json.dumps({
            "name": "audit-live-fixture",
            "version": "0.1.0",
            "title": "Audit Live Fixture",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "data.lua": """
local ok_item = table.deepcopy(data.raw.item["iron-plate"])
ok_item.name = "alf-good"
local bad_item = table.deepcopy(data.raw.item["iron-plate"])
bad_item.name = "alf-missing-loc"
data:extend({ok_item, bad_item})
""",
        "control.lua": """
script.on_init(function()
  storage.saw_cfg = false
end)
script.on_configuration_changed(function()
  storage.saw_cfg = true
end)
script.on_event(defines.events.on_player_created, function(ev)
  local p = game.get_player(ev.player_index)
  if not p then return end
  if not p.gui.top["alf-hud"] then
    local frame = p.gui.top.add{type = "frame", name = "alf-hud", caption = "HUD"}
    frame.add{type = "label", name = "alf-lbl", caption = "OK"}
  end
  if storage.saw_cfg and not p.gui.goal["alf-cfg-seen"] then
    p.gui.goal.add{type = "label", name = "alf-cfg-seen", caption = "CFG"}
  end
end)
script.on_nth_tick(10, function()
  for _, p in pairs(game.players) do
    if p.gui.top["alf-hud"] and p.gui.top["alf-hud"].valid then
      p.gui.top["alf-hud"].destroy()
      p.gui.top.add{type = "frame", name = "alf-hud-v2", caption = "HUD v2"}
    end
  end
end)
""",
        "locale/en/locale.cfg": "[item-name]\nalf-good=ALF Good\n",
    })

    rc = lab.main(["mod", "audit", str(mod_dir), "live", "--prefix", "alf-", "--ticks", "20", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1, out
    untrans = [f for f in out["findings"] if f["rule"] == "live-untranslated"]
    assert len(untrans) == 1 and "alf-missing-loc" in untrans[0]["message"]
    gui_info = [f for f in out["findings"] if f["rule"] == "live-player-gui" and f["severity"] == "INFO"]
    assert gui_info
    msg = gui_info[0]["message"]
    assert "snapshot" in msg and "PASS" not in msg
    import re as _re
    m_snap = _re.search(r"gui_before=([^\s(]*)\(\d+\)\s+gui_after=([^\s(]*)\(\d+\)", msg)
    assert m_snap, msg
    before_roots = set(filter(None, m_snap.group(1).split(",")))
    after_roots = set(filter(None, m_snap.group(2).split(",")))
    assert "top.alf-hud" in before_roots and "top.alf-hud" not in after_roots
    assert "top.alf-hud-v2" in after_roots and "top.alf-hud-v2" not in before_roots
    assert "goal.alf-cfg-seen" in before_roots and "goal.alf-cfg-seen" in after_roots
    assert "translations=2/2" in msg

    # Explicitly supplied uncertain ownership must emit ownership-uncertain WARN (not silently report PASS 0/0)
    unc_findings = audit.audit_live(
        mod_dir,
        ticks=20,
        ownership=audit.PrototypeOwnership(mode="uncertain", reason="explicit baseline failure"),
    )
    assert any(f.rule == "ownership-uncertain" and f.severity == "WARN" for f in unc_findings)

    # Add the missing locale key and re-run without --prefix (baseline-diff ownership) -> passes cleanly!
    (mod_dir / "locale" / "en" / "locale.cfg").write_text(
        "[item-name]\nalf-good=ALF Good\nalf-missing-loc=ALF Fixed\n",
        encoding="utf-8",
    )
    rc_ok = lab.main(["mod", "audit", str(mod_dir), "live", "--ticks", "20", "--json"])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0, out_ok
    assert out_ok["errors"] == 0
    gui_ok = [f for f in out_ok["findings"] if f["rule"] == "live-player-gui" and f["severity"] == "INFO"]
    assert gui_ok and "PASS" in gui_ok[0]["message"] and "goal.alf-cfg-seen" in gui_ok[0]["message"]
    assert "translations=2/2" in gui_ok[0]["message"] and "missing=0" in gui_ok[0]["message"]


# ---------------------------------------------------------------------------
# 6. Mod Portal Packaging (package_mod), all mode & ENGINE_API_VERSION = 3
# ---------------------------------------------------------------------------

def _write_png(path, width: int, height: int):
    from PIL import Image
    Image.new("RGBA", (width, height), (64, 128, 192, 255)).save(path)


def test_package_mod_clean_zip_exclusions_and_validation(tmp_path, capsys):
    import zipfile
    import common

    assert common.ENGINE_API_VERSION == 3

    mod_dir = _mk_mod(tmp_path / "pkg", {
        "info.json": json.dumps({
            "name": "clean-pkg-mod",
            "version": "1.2.3",
            "title": "Clean Package Mod",
            "author": "test",
            "factorio_version": "2.1",
            "dependencies": ["base >= 2.1"],
        }),
        "control.lua": "script.on_init(function() end)\n",
        "changelog.txt": (
            "-" * 99 + "\n"
            "Version: 1.2.3\n"
            "Date: 2026-12-18\n"
            "  Features:\n"
            "    - Initial release.\n"
        ),
        "locale/en/locale.cfg": "[mod-name]\nclean-pkg-mod=Clean Package Mod\n",
        # Dev-only & stray files that MUST be excluded from Mod Portal zip:
        "lab-tests/smoke/control.lua": "-- test only\n",
        "lab-preview/contact.png": "fake",
        "art/machine.py": "# blender script\n",
        ".DS_Store": "junk",
        ".git/HEAD": "ref: refs/heads/main\n",
        "notes.bak": "backup",
    })
    _write_png(mod_dir / "thumbnail.png", 144, 144)

    out_dir = tmp_path / "dist"
    findings, zip_path = audit.package_mod(mod_dir, out_dir=out_dir)
    assert not any(f.severity in ("ERROR", "WARN") for f in findings), findings
    assert zip_path == str(out_dir / "clean-pkg-mod_1.2.3.zip")
    assert os.path.isfile(zip_path)

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
    assert "clean-pkg-mod_1.2.3/info.json" in names
    assert "clean-pkg-mod_1.2.3/control.lua" in names
    assert "clean-pkg-mod_1.2.3/changelog.txt" in names
    assert "clean-pkg-mod_1.2.3/thumbnail.png" in names
    assert "clean-pkg-mod_1.2.3/locale/en/locale.cfg" in names
    assert not any("lab-tests" in n or "lab-preview" in n or "/art/" in n for n in names)
    assert not any(".DS_Store" in n or ".git" in n or n.endswith(".bak") for n in names)

    # CLI package mode emits zip_path in JSON
    cli_out = tmp_path / "cli_dist"
    rc = lab.main(["mod", "audit", str(mod_dir), "package", "--out", str(cli_out), "--strict", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0 and payload["ok"] is True
    assert payload["zip_path"] == str(cli_out / "clean-pkg-mod_1.2.3.zip")
    valid_bytes = (cli_out / "clean-pkg-mod_1.2.3.zip").read_bytes()

    # Consecutive releases into an output directory inside mod_dir must prune out_dir (no prior zips packed!)
    in_mod_dist = mod_dir / "dist"
    f_v1, zp_v1 = audit.package_mod(mod_dir, out_dir=in_mod_dist)
    assert zp_v1 and os.path.isfile(zp_v1)
    info_data = json.loads((mod_dir / "info.json").read_text(encoding="utf-8"))
    info_data["version"] = "1.2.4"
    (mod_dir / "info.json").write_text(json.dumps(info_data), encoding="utf-8")
    f_v2, zp_v2 = audit.package_mod(mod_dir, out_dir=in_mod_dist)
    assert zp_v2 and os.path.isfile(zp_v2)
    with zipfile.ZipFile(zp_v2, "r") as zf2:
        assert not any(n.endswith(".zip") for n in zf2.namelist())
    # Restore version 1.2.3 for subsequent strict-mode overwrite preservation test
    info_data["version"] = "1.2.3"
    (mod_dir / "info.json").write_text(json.dumps(info_data), encoding="utf-8")

    # Wrong thumbnail size + missing changelog -> WARN only; --strict preserves existing archive and returns zip_path=None
    (mod_dir / "changelog.txt").unlink()
    _write_png(mod_dir / "thumbnail.png", 64, 64)
    rc_strict = lab.main(["mod", "audit", str(mod_dir), "package", "--out", str(cli_out), "--strict", "--json"])
    payload_strict = json.loads(capsys.readouterr().out)
    assert rc_strict == 1
    assert payload_strict["zip_path"] is None
    assert (cli_out / "clean-pkg-mod_1.2.3.zip").read_bytes() == valid_bytes
    rc_warn = lab.main(["mod", "audit", str(mod_dir), "package", "--out", str(cli_out), "--json"])
    payload_warn = json.loads(capsys.readouterr().out)
    assert rc_warn == 0 and payload_warn["zip_path"] == str(cli_out / "clean-pkg-mod_1.2.3.zip")
    assert {"package-changelog", "package-thumbnail"} <= {f["rule"] for f in payload_warn["findings"]}

    # Truncated PNG with valid 24-byte 144x144 header fails thumbnail verification
    _write_png(mod_dir / "thumbnail.png", 144, 144)
    full_png = (mod_dir / "thumbnail.png").read_bytes()
    (mod_dir / "thumbnail.png").write_bytes(full_png[:32])
    trunc_findings, trunc_zip = audit.package_mod(mod_dir, out_dir=tmp_path / "trunc_dist")
    assert trunc_zip is None
    assert any(f.severity == "ERROR" and f.rule == "package-thumbnail" for f in trunc_findings)
    _write_png(mod_dir / "thumbnail.png", 144, 144)

    # Internal directory symlink is rejected explicitly (never silently omitted)
    (mod_dir / "real_dir").mkdir()
    (mod_dir / "real_dir" / "a.lua").write_text("return 1\n", encoding="utf-8")
    (mod_dir / "linked_dir").symlink_to(mod_dir / "real_dir")
    dir_sym_findings, dir_sym_zip = audit.package_mod(mod_dir, out_dir=tmp_path / "dirsym_dist")
    assert dir_sym_zip is None
    assert any(f.severity == "ERROR" and f.rule == "package-symlink" and f.subject == "linked_dir" for f in dir_sym_findings)
    (mod_dir / "linked_dir").unlink()

    # Symlink loop is caught cleanly as package-symlink (no RuntimeError escape)
    (mod_dir / "loop_a.lua").symlink_to(mod_dir / "loop_b.lua")
    (mod_dir / "loop_b.lua").symlink_to(mod_dir / "loop_a.lua")
    loop_findings, loop_zip = audit.package_mod(mod_dir, out_dir=tmp_path / "loop_dist")
    assert loop_zip is None
    assert any(f.severity == "ERROR" and f.rule == "package-symlink" for f in loop_findings)
    (mod_dir / "loop_a.lua").unlink()
    (mod_dir / "loop_b.lua").unlink()

    # Output directory equal to mod_dir is rejected cleanly (never embeds prior release zips)
    same_findings, same_zip = audit.package_mod(mod_dir, out_dir=mod_dir)
    assert same_zip is None
    assert any(f.severity == "ERROR" and f.rule == "package-out" for f in same_findings)

    # Internal file symlink pointing at an excluded hidden file (.env) is rejected
    (mod_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (mod_dir / "config.txt").symlink_to(mod_dir / ".env")
    env_findings, env_zip = audit.package_mod(mod_dir, out_dir=tmp_path / "env_dist")
    assert env_zip is None
    assert any(f.severity == "ERROR" and f.rule == "package-symlink" and f.subject == "config.txt" for f in env_findings)
    (mod_dir / "config.txt").unlink()
    (mod_dir / ".env").unlink()

    # Missing Pillow path emits WARN so --strict refuses unverified thumbnail PNG
    import builtins
    real_import = builtins.__import__

    def _no_pil(name, *a, **kw):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("no PIL")
        return real_import(name, *a, **kw)

    orig_import = builtins.__import__
    try:
        builtins.__import__ = _no_pil
        np_findings, np_zip = audit.package_mod(mod_dir, out_dir=tmp_path / "nopil_dist", strict=True)
    finally:
        builtins.__import__ = orig_import
    assert np_zip is None
    assert any(f.severity == "WARN" and f.rule == "package-thumbnail" and "Pillow" in f.message for f in np_findings)

    # Escaping symlink inside mod fails packaging loudly without writing a zip
    outside = tmp_path / "secret.txt"
    outside.write_text("outside", encoding="utf-8")
    (mod_dir / "escape.lua").symlink_to(outside)
    bad_out = tmp_path / "bad_dist"
    err_findings, bad_zip = audit.package_mod(mod_dir, out_dir=bad_out)
    assert bad_zip is None
    assert any(f.severity == "ERROR" and f.rule == "package-symlink" for f in err_findings)
    assert not bad_out.exists() or not list(bad_out.glob("*.zip"))


def test_audit_all_orchestration_shared_dump(tmp_path, monkeypatch):
    """Verify audit_all calls all 4 passes, shares a single data-stage dump, and sets need_baseline properly."""
    import test_runner

    mod_dir = _mk_mod(tmp_path / "orch", {
        "info.json": '{"name":"orch","version":"0.1.0","title":"Orch","author":"test","factorio_version":"2.1"}',
    })
    calls: list[tuple] = []
    fake_dump = {"item": {"o-a": {"name": "o-a"}}}
    fake_base = {"item": {}}

    def fake_load_dumps(mods, main_name, **kw):
        calls.append(("load", kw["need_baseline"]))
        return test_runner.Result(ok=True, dump=fake_dump), (fake_base if kw["need_baseline"] else None), ""

    monkeypatch.setattr(audit, "load_audit_dumps", fake_load_dumps)
    monkeypatch.setattr(audit, "audit_static", lambda d: (calls.append(("static",)), [audit.Finding("INFO", "s-ok", "s", "ok")])[1])
    monkeypatch.setattr(audit, "audit_prototypes", lambda dump, d, **kw: (calls.append(("proto", dump is fake_dump, kw["baseline_dump"] is fake_base)), [audit.Finding("INFO", "p-ok", "p", "ok")])[1])
    monkeypatch.setattr(audit, "audit_engine", lambda d, **kw: (calls.append(("engine", kw["dump"] is fake_dump, kw["ownership"] is not None)), [audit.Finding("INFO", "e-ok", "e", "ok")])[1])
    monkeypatch.setattr(audit, "audit_live", lambda d, **kw: (calls.append(("live", kw["ownership"] is not None)), [audit.Finding("INFO", "l-ok", "l", "ok")])[1])

    # 1. Without prefix: need_baseline=True, single load shared across proto/engine/live
    res = audit.audit_all(mod_dir)
    assert [f.rule for f in res] == ["s-ok", "p-ok", "e-ok", "l-ok"]
    assert calls == [
        ("static",),
        ("load", True),
        ("proto", True, True),
        ("engine", True, True),
        ("live", True),
    ]

    # 2. With prefix (without verify_prefix): need_baseline=False
    calls.clear()
    audit.audit_all(mod_dir, prefix="o-")
    assert ("load", False) in calls
    assert ("proto", True, False) in calls

    # 3. With prefix + verify_prefix: need_baseline=True
    calls.clear()
    audit.audit_all(mod_dir, prefix="o-", verify_prefix=True)
    assert ("load", True) in calls
    assert ("proto", True, True) in calls


def test_package_mod_invalid_info_and_cli_flag_guards(tmp_path, capsys):
    bad_mod = _mk_mod(tmp_path / "bad", {
        "info.json": json.dumps({"name": "base", "version": "0.0.0", "title": "", "author": "a", "factorio_version": "2.1"}),
    })
    findings, zp = audit.package_mod(bad_mod, out_dir=tmp_path / "d")
    assert zp is None
    errs = [f for f in findings if f.severity == "ERROR"]
    assert len(errs) >= 3  # reserved name, 0.0.0 version, missing title

    good_mod = _mk_mod(tmp_path / "good", {
        "info.json": '{"name":"sample","version":"0.1.0","title":"Sample","author":"test","factorio_version":"2.1"}',
    })
    assert lab.main(["mod", "audit", str(good_mod), "package", "--prefix", "s-", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(good_mod), "static", "--out", str(tmp_path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert lab.main(["mod", "audit", str(good_mod), "all", "--out", str(tmp_path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.engine
def test_engine_audit_all_default_mode_hello_mod(capsys, monkeypatch):
    """Real Factorio 2.1: `lab mod audit examples/hello-mod` defaults to `all` and passes all 4 passes strictly."""
    import common

    static_calls = []
    orig_static = audit.audit_static

    def _track_static(*args, **kwargs):
        static_calls.append(args)
        return orig_static(*args, **kwargs)

    monkeypatch.setattr(audit, "audit_static", _track_static)
    hello_dir = os.path.join(common.ROOT, "examples", "hello-mod")
    rc = lab.main(["mod", "audit", hello_dir, "--strict", "--ticks", "20", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["mode"] == "all"
    assert out["errors"] == 0
    assert out["warnings"] == 0
    assert len(static_calls) == 1
    rules = {f["rule"] for f in out["findings"]}
    # Static ran (tracked above) + live ran (live-benchmark, live-player-gui)
    assert "live-benchmark" in rules
    assert "live-player-gui" in rules


def test_changelog_and_package_strip_utf8_bom(tmp_path):
    cl = (
        "\ufeff"
        + "-" * 99 + "\n"
        + "Version: 1.0.0\n"
        + "Date: 2026-12-18\n"
        + "  Features:\n"
        + "    - Initial release.\n"
    )
    assert audit.audit_changelog_text(cl) == []

    mod_dir = _mk_mod(tmp_path / "bom-mod", {
        "info.json": "\ufeff" + json.dumps({
            "name": "bom-mod",
            "version": "1.0.0",
            "title": "BOM Mod",
            "author": "test",
            "factorio_version": "2.1",
        }),
        "changelog.txt": cl,
        "control.lua": "\ufeffscript.on_init(function() end)\nscript.on_configuration_changed(function() end)\n",
    })
    _write_png(mod_dir / "thumbnail.png", 144, 144)
    assert audit.audit_static(mod_dir) == []
    findings, zip_path = audit.package_mod(mod_dir, out_dir=tmp_path / "dist", strict=True)
    assert zip_path is not None and not any(f.severity in ("ERROR", "WARN") for f in findings), findings


def test_scan_event_registrations_local_tables_and_for_loops(tmp_path):
    # 1. Incomplete loop fixture MUST trigger incomplete-build-events (proves scanner actually saw the loop events)
    mod_inc = _mk_mod(tmp_path / "loop-inc", {
        "control.lua": """
local built_events = {}
table.insert(built_events, defines.events.on_built_entity)
built_events[#built_events + 1] = defines.events.on_robot_built_entity
for _, ev in pairs(built_events) do
    script.on_event(ev, function(e) end)
end
""",
    })
    assert "incomplete-build-events" in _rules(audit.audit_static(mod_inc))

    # 2. Completing the empty-initialized table (via both table.insert and index append) clears incomplete-build-events
    mod_loop = _mk_mod(tmp_path / "loop-mod", {
        "control.lua": """
local built_events = {}
table.insert(built_events, defines.events.on_built_entity)
table.insert(built_events, defines.events.on_robot_built_entity)
built_events[#built_events + 1] = defines.events.script_raised_built
built_events[#built_events + 1] = defines.events.script_raised_revive
for _, ev in pairs(built_events) do
    script.on_event(ev, function(e) end)
end
script.on_event(defines.events.on_entity_cloned, function(e) end)
""",
    })
    assert "incomplete-build-events" not in _rules(audit.audit_static(mod_loop))

    # 3. Inline ipairs({...}) loop: incomplete triggers warning, complete clears it
    mod_inline_inc = _mk_mod(tmp_path / "inline-inc", {
        "control.lua": """
for _, ev in ipairs({ defines.events.on_built_entity }) do
    script.on_event(ev, function(e) end)
end
""",
    })
    assert "incomplete-build-events" in _rules(audit.audit_static(mod_inline_inc))

    mod_inline = _mk_mod(tmp_path / "inline-loop", {
        "control.lua": """
for _, ev in ipairs({
    defines.events.on_built_entity,
    defines.events.on_robot_built_entity,
    defines.events.script_raised_built,
    defines.events.script_raised_revive,
    defines.events.on_entity_cloned,
}) do
    script.on_event(ev, function(e) end)
end
""",
    })
    assert "incomplete-build-events" not in _rules(audit.audit_static(mod_inline))

    # 4. Top-level unconditional loop + direct registration of the same event catches duplicate-on-event
    mod_dup_loop = _mk_mod(tmp_path / "dup-loop", {
        "control.lua": """
local tick_evs = { defines.events.on_tick }
for _, ev in ipairs(tick_evs) do
    script.on_event(ev, function() end)
end
script.on_event(defines.events.on_tick, function() end)
""",
    })
    assert "duplicate-on-event" in _rules(audit.audit_static(mod_dup_loop))

    # 5. Direct table pass duplicate detection
    mod_dup_tbl = _mk_mod(tmp_path / "dup-tbl", {
        "control.lua": """
local tick_evs = { defines.events.on_tick }
script.on_event(tick_evs, function() end)
script.on_event(tick_evs, function() end)
""",
    })
    assert "duplicate-on-event" in _rules(audit.audit_static(mod_dup_tbl))

    # 6. Lexical scoping: inner helper's local `events`, function params, and shadowed loop vars do NOT leak
    mod_scope = _mk_mod(tmp_path / "scope-tbl", {
        "control.lua": """
local events = { defines.events.on_player_created }
local function helper()
    local events = { defines.events.on_tick }
    return events
end
local function shadow_param(events)
    script.on_event(events, function() end)
end
local function unused_mutator()
    table.insert(events, defines.events.on_built_entity)
end
for _, ev in ipairs({ defines.events.on_built_entity }) do
    local ev = { defines.events.on_tick }
    script.on_event(ev, function() end)
end
for idx in ipairs({ defines.events.on_built_entity }) do
    script.on_event(idx, function() end)
end
script.on_event(defines.events.on_tick, function() end)
script.on_event(events, function() end)
""",
    })
    scope_rules = _rules(audit.audit_static(mod_scope))
    assert "duplicate-on-event" not in scope_rules
    assert "incomplete-build-events" not in scope_rules

    # 7. Arbitrary indexed overwrite / nil invalidates static table tracking instead of appending
    mod_inv = _mk_mod(tmp_path / "inv-tbl", {
        "control.lua": """
local evs = { defines.events.on_built_entity }
evs[1] = nil
script.on_event(evs, function() end)
""",
    })
    assert "incomplete-build-events" not in _rules(audit.audit_static(mod_inv))


def test_mutable_module_local_multi_assignment_and_per_name_rhs(tmp_path):
    mod_dir = _mk_mod(tmp_path / "multi-mut", {
        "control.lua": """
local first_var, second_var
local alias_a, alias_b
local mixed_c, mixed_d
local callback, cache = function() return 1 end, {}
local function update()
    local prev_x, prev_y
    first_var, second_var = 1, 2
    alias_a, alias_b = storage.a, storage.b
    mixed_c, mixed_d = 1, storage.d
    cache["k"] = 1
end
""",
    })
    mut = [f for f in audit.audit_static(mod_dir) if f.rule == "mutable-module-local"]
    flagged = {f.message.split("'")[1] for f in mut}
    assert flagged == {"first_var", "second_var", "mixed_c", "cache"}, [f.format() for f in mut]


def test_entity_graphics_recognises_factorio_21_picture_sets(tmp_path):
    mod_dir = _mk_mod(tmp_path / "gfx-21", {
        "locale/en/locale.cfg": "[entity-name]\ng21-sig=Signal\ng21-lamp=Lamp\n",
    })
    dump = {
        "rail-signal": {
            "g21-sig": {
                "name": "g21-sig",
                "ground_picture_set": {"structure": {"filename": "__gfx-21__/sig.png"}},
            }
        },
        "lamp": {
            "g21-lamp": {
                "name": "g21-lamp",
                "picture_off": {"filename": "__gfx-21__/lamp.png"},
            }
        },
    }
    findings = audit.audit_prototypes(dump, mod_dir, prefix="g21-")
    assert not any(f.rule == "missing-entity-graphics" for f in findings), findings


def test_live_failure_preserves_stdout_non_recoverable_traceback(tmp_path, monkeypatch):
    import test_runner

    crash_log = (
        "   0.877 Script @__crash-mod__/control.lua:1: initialized\n"
        "   0.911 Goodbye\n"
        + test_runner.STDOUT_MARK
        + "Error: The mod Crash Mod (1.0.0) caused a non-recoverable error.\n"
        + "Please report this error to the mod author.\n\n"
        + "Error while running event crash-mod::on_init()\n"
        + "attempt to index nil value\n"
        + "stack traceback:\n"
        + "\t__crash-mod__/control.lua:12: in function 'boom'\n"
        + "   0.911 Goodbye\n"
    )
    # 1. parse_live_probe_log surfaces stdout crash traceback
    probe_findings = audit.parse_live_probe_log(1, crash_log, "crash-mod")
    err_msgs = [f.message for f in probe_findings if f.rule == "live-player-gui" and f.severity == "ERROR"]
    assert err_msgs and "Error while running event crash-mod::on_init()" in err_msgs[0], probe_findings
    assert "__crash-mod__/control.lua:12" in err_msgs[0]

    # 2. audit_live --create failure surfaces stdout crash traceback
    mod_dir = _mk_mod(tmp_path / "crash-mod", {
        "info.json": json.dumps({
            "name": "crash-mod",
            "version": "1.0.0",
            "title": "Crash Mod",
            "author": "test",
            "factorio_version": "2.1",
        }),
    })

    class FakeCrashInst:
        def __init__(self, mods, factorio=None, disabled=None):
            self.work = str(tmp_path / "live-work")
            os.makedirs(self.work, exist_ok=True)

        def run(self, args, timeout=120):
            return 1, crash_log

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(test_runner, "Instance", FakeCrashInst)
    live_findings = audit.audit_live(mod_dir, prefix="cm-")
    create_errs = [f for f in live_findings if f.rule == "live-create"]
    assert len(create_errs) == 1
    assert "Error while running event crash-mod::on_init()" in create_errs[0].message
    assert "__crash-mod__/control.lua:12" in create_errs[0].message

