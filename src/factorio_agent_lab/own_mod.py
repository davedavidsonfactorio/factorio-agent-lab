"""Your own mod on the engine: find its test scenarios, wrap out-of-mod tests in a throwaway mod, scaffold.

Test scenarios come from two places, and `lab.py mod test` runs both:

  <mod>/scenarios/<name>/test.lua      scenarios your mod ships anyway (players see them)
  <mod>/lab-tests/<name>/              test-only scenarios: Factorio ignores this folder, so they never show
                                       up for players; the runner copies them into a generated mod
                                       (agent-lab-tests) that exists only inside the throwaway instance

Either way a test scenario is a control.lua whose last line is
`if script.test_arg == "test" then require("test") end`, plus a test.lua that uses the harness:
`local t = require("__agent-lab-harness__.harness")`.
"""
from __future__ import annotations

import json
import math
import os
import shutil

from .common import SETTINGS_MOD_NAME, TESTS_MOD_NAME

TESTS_DIR = "lab-tests"
VALID_TEST_MODES = ("scenario", "added-later", "save", "upgrade")


def is_test_scenario(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "control.lua")) and os.path.isfile(os.path.join(path, "test.lua"))


def load_test_config(path: str) -> dict:
    """Optional test.json inside a test folder: mode (scenario|added-later|save), settings, ticks, seed, save."""
    cfg_path = os.path.join(path, "test.json")
    if not os.path.isfile(cfg_path):
        return {}
    try:
        cfg = json.load(open(cfg_path, encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{cfg_path}: invalid JSON: {e}") from e
    if not isinstance(cfg, dict):
        raise ValueError(f"{cfg_path}: must be a JSON object")
    mode = cfg.get("mode", "scenario")
    if mode not in VALID_TEST_MODES:
        raise ValueError(f"{cfg_path}: mode must be one of {', '.join(VALID_TEST_MODES)}")
    if "settings" in cfg:
        if not isinstance(cfg["settings"], dict):
            raise ValueError(f"{cfg_path}: 'settings' must be a JSON object")
        validate_settings(cfg["settings"], cfg_path)
    if "ticks" in cfg and (not isinstance(cfg["ticks"], int) or isinstance(cfg["ticks"], bool) or cfg["ticks"] < 1):
        raise ValueError(f"{cfg_path}: 'ticks' must be a positive integer")
    if "seed" in cfg and (not isinstance(cfg["seed"], int) or isinstance(cfg["seed"], bool)):
        raise ValueError(f"{cfg_path}: 'seed' must be an integer")
    if "map_gen_settings" in cfg and not isinstance(cfg["map_gen_settings"], dict):
        raise ValueError(f"{cfg_path}: 'map_gen_settings' must be a JSON object")
    if mode == "save" and not isinstance(cfg.get("save"), str):
        raise ValueError(f"{cfg_path}: mode 'save' requires a string 'save' path")
    if mode == "upgrade" and not isinstance(cfg.get("from"), str):
        raise ValueError(f"{cfg_path}: mode 'upgrade' requires a string 'from' path to the older mod folder")
    return cfg


def is_save_test(path: str) -> bool:
    """A test-only folder with test.lua + test.json declaring mode 'added-later', 'save', or 'upgrade'."""
    if not os.path.isfile(os.path.join(path, "test.lua")):
        return False
    cfg_path = os.path.join(path, "test.json")
    if not os.path.isfile(cfg_path):
        return False
    return load_test_config(path).get("mode") in ("added-later", "save", "upgrade")


def _subdirs(path: str) -> list[str]:
    if not os.path.isdir(path):
        return []
    return sorted(d for d in os.listdir(path) if not d.startswith((".", "_")) and os.path.isdir(os.path.join(path, d)))


def shipped_tests(mod_dir: str) -> list[str]:
    """Scenarios inside the mod's scenarios/ folder that have a test.lua."""
    root = os.path.join(mod_dir, "scenarios")
    return [d for d in _subdirs(root) if is_test_scenario(os.path.join(root, d))]


def tests_dir_for(mod_dir: str, explicit: str | None = None) -> str | None:
    """The out-of-mod tests folder: --tests DIR, else <mod>/lab-tests when it exists."""
    if explicit:
        return explicit
    default = os.path.join(mod_dir, TESTS_DIR)
    return default if os.path.isdir(default) else None


def extra_tests(tests_dir: str | None) -> list[str]:
    if not tests_dir:
        return []
    return [d for d in _subdirs(tests_dir)
            if is_test_scenario(os.path.join(tests_dir, d)) or is_save_test(os.path.join(tests_dir, d))]


def make_tests_mod(tests_dir: str, out_root: str, depends: list[str], names: list[str] | None = None) -> str:
    """Copy test scenarios from tests_dir into <out_root>/agent-lab-tests/scenarios/ and return that mod's path.
    It depends on the mods under test, so it loads after them."""
    mod_dir = os.path.join(out_root, TESTS_MOD_NAME)
    if os.path.exists(mod_dir):
        shutil.rmtree(mod_dir)
    os.makedirs(os.path.join(mod_dir, "scenarios"))
    with open(os.path.join(mod_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump({"name": TESTS_MOD_NAME, "version": "0.0.1", "title": "Factorio Agent Lab: generated tests",
                   "author": "factorio-agent-lab", "factorio_version": "2.1",
                   "dependencies": ["base >= 2.1", *depends]}, f, indent=2)
    selected = names if names is not None else [
        d for d in _subdirs(tests_dir) if is_test_scenario(os.path.join(tests_dir, d))
    ]
    for name in selected:
        shutil.copytree(os.path.join(tests_dir, name), os.path.join(mod_dir, "scenarios", name),
                        ignore=shutil.ignore_patterns(".*", "__pycache__"))
    return mod_dir


def make_save_test_mod(out_root: str, depends: list[str], test_dir: str | None = None,
                       builtin_mod_name: str | None = None, require_cfg_change: bool = True,
                       require_upgrade: bool = False,
                       expected_old_version: str | None = None,
                       expected_new_version: str | None = None) -> str:
    """Build a throwaway agent-lab-tests mod whose root control.lua runs a --test-save test.

    If test_dir is given, copies its files into the mod root (writing a thin control.lua if absent).
    If test_dir is None, writes a built-in smoke test using save-relative scheduling (`t.after`), so it
    works on both fresh saves and saves that have already advanced thousands of ticks. `require_cfg_change`
    asserts `on_configuration_changed` saw `builtin_mod_name`; `require_upgrade` also asserts `old_version`
    and `new_version` matched the expected upgrade pair."""
    mod_dir = os.path.join(out_root, TESTS_MOD_NAME)
    if os.path.exists(mod_dir):
        shutil.rmtree(mod_dir)
    if test_dir is not None:
        shutil.copytree(test_dir, mod_dir, ignore=shutil.ignore_patterns(".*", "__pycache__", "test.json"))
        if not os.path.isfile(os.path.join(mod_dir, "control.lua")):
            with open(os.path.join(mod_dir, "control.lua"), "w", encoding="utf-8", newline="\n") as f:
                f.write('if script.test_arg == "test" then require("test") end\n')
    else:
        os.makedirs(mod_dir)
        mod_lit = to_lua(builtin_mod_name or "")
        cfg_check = '  t.check("on_configuration_changed_fired", saw_cfg)\n' if (require_cfg_change or require_upgrade) else ""
        if require_upgrade:
            if expected_old_version and expected_new_version:
                old_lit = to_lua(expected_old_version)
                new_lit = to_lua(expected_new_version)
                upg_check = (
                    f'  t.eq("upgrade_old_version", saw_old_version, {old_lit})\n'
                    f'  t.eq("upgrade_new_version", saw_new_version, {new_lit})\n'
                )
            else:
                upg_check = '  t.check("upgrade_old_and_new_version_seen", saw_old_version ~= nil and saw_new_version ~= nil)\n'
        else:
            upg_check = ""
        with open(os.path.join(mod_dir, "control.lua"), "w", encoding="utf-8", newline="\n") as f:
            f.write('if script.test_arg == "test" then require("test") end\n')
        with open(os.path.join(mod_dir, "test.lua"), "w", encoding="utf-8", newline="\n") as f:
            f.write(
                'local t = require("__agent-lab-harness__.harness")\n'
                'local saw_cfg = false\n'
                'local saw_old_version = nil\n'
                'local saw_new_version = nil\n'
                'local start_tick = nil\n'
                'script.on_configuration_changed(function(ev)\n'
                f'  local mc = ev.mod_changes and ev.mod_changes[{mod_lit}] or nil\n'
                '  saw_cfg = mc ~= nil\n'
                '  if mc then\n'
                '    saw_old_version = mc.old_version\n'
                '    saw_new_version = mc.new_version\n'
                '  end\n'
                'end)\n'
                't.after(1, function()\n'
                '  start_tick = game.tick\n'
                f'  t.check("mod_active", script.active_mods[{mod_lit}] ~= nil)\n'
                + cfg_check + upg_check +
                'end)\n'
                't.after(60, function()\n'
                '  t.check("survived_60_ticks", start_tick ~= nil and (game.tick - start_tick) >= 59)\n'
                '  t.done()\n'
                'end)\n'
            )
    with open(os.path.join(mod_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump({"name": TESTS_MOD_NAME, "version": "0.0.1", "title": "Factorio Agent Lab: save test",
                   "author": "factorio-agent-lab", "factorio_version": "2.1",
                   "dependencies": ["base >= 2.1", *depends]}, f, indent=2)
    return mod_dir


# ---------------------------------------------------------------- mod settings overrides


def _lua_string(s: str) -> str:
    """Lua 5.2 double-quoted string literal (UTF-8 preserved directly; no Lua 5.3 \\u escapes)."""
    out = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\{code:03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def to_lua(value) -> str:
    """Serialize a Python primitive/dict/list to a Lua 5.2 literal."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"non-finite numeric value not allowed in Lua literal: {value!r}")
        return repr(value)
    if isinstance(value, str):
        return _lua_string(value)
    if isinstance(value, list):
        return "{" + ", ".join(to_lua(v) for v in value) + "}"
    if isinstance(value, dict):
        parts = [f"[{to_lua(k)}] = {to_lua(v)}" for k, v in value.items()]
        return "{" + ", ".join(parts) + "}"
    raise TypeError(f"unsupported Lua literal value: {value!r}")


def _validate_setting_value(key: str, val, source: str) -> None:
    if val is None:
        raise ValueError(f"{source}: setting '{key}' cannot be null")
    if isinstance(val, bool) or isinstance(val, str):
        return
    if isinstance(val, (int, float)):
        if isinstance(val, float) and not math.isfinite(val):
            raise ValueError(f"{source}: setting '{key}' must be a finite number, got {val!r}")
        return
    if isinstance(val, dict):
        for ck, cv in val.items():
            if not isinstance(ck, str) or isinstance(cv, bool) or not isinstance(cv, (int, float)) or not math.isfinite(cv):
                raise ValueError(f"{source}: color setting '{key}' field {ck!r} must be a finite number")
        return
    raise ValueError(f"{source}: setting '{key}' has unsupported type {type(val).__name__}")


def validate_settings(overrides: dict, source: str = "settings") -> dict:
    for k, v in overrides.items():
        if not isinstance(k, str) or not k:
            raise ValueError(f"{source}: setting names must be non-empty strings")
        _validate_setting_value(k, v, source)
    return overrides


def parse_settings(settings_file: str | None = None, pairs: list[str] | None = None) -> dict:
    """Load mod setting overrides from a JSON file and/or KEY=VALUE CLI pairs."""
    out: dict = {}
    if settings_file:
        try:
            data = json.load(open(settings_file, encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ValueError(f"settings file {settings_file}: {e}") from e
        if not isinstance(data, dict):
            raise ValueError(f"settings file {settings_file}: must be a JSON object")
        validate_settings(data, f"settings file {settings_file}")
        out.update(data)
    for item in pairs or []:
        if "=" not in item:
            raise ValueError(f"--setting expects KEY=VALUE, got {item!r}")
        k, raw = item.split("=", 1)
        k = k.strip()
        if not k:
            raise ValueError(f"--setting has empty key in {item!r}")
        try:
            val = json.loads(raw)
        except json.JSONDecodeError:
            val = raw
        _validate_setting_value(k, val, "--setting")
        out[k] = val
    return out


def make_settings_mod(overrides: dict, out_root: str, depends: list[str], ignore_unknown: bool = False) -> str:
    """Create a tiny agent-lab-settings mod that overrides setting default_values in settings-final-fixes.lua.

    Factorio applies default_value to every startup, runtime-global and runtime-per-user setting when no
    mod-settings.dat exists, and validates types/bounds automatically. Its control.lua also verifies that
    runtime-global / runtime-per-user overrides took effect on loaded saves (Factorio only lets the owning
    mod mutate persisted runtime settings on an existing save, so conflicting overrides fail loudly)."""
    validate_settings(overrides, "settings")
    mod_dir = os.path.join(out_root, SETTINGS_MOD_NAME)
    if os.path.exists(mod_dir):
        shutil.rmtree(mod_dir)
    os.makedirs(mod_dir)
    with open(os.path.join(mod_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump({"name": SETTINGS_MOD_NAME, "version": "0.0.1", "title": "Factorio Agent Lab: settings overrides",
                   "author": "factorio-agent-lab", "factorio_version": "2.1",
                   "dependencies": ["base >= 2.1", *depends]}, f, indent=2)
    overrides_lua = to_lua(overrides)
    unknown_line = (
        ""
        if ignore_unknown
        else '  if not found then error("agent-lab-settings: unknown mod setting: " .. tostring(name)) end\n'
    )
    lua = (
        f"local overrides = {overrides_lua}\n"
        'local setting_types = {"bool-setting", "int-setting", "double-setting", "string-setting", "color-setting"}\n'
        "for name, val in pairs(overrides) do\n"
        "  local found = false\n"
        "  for _, stype in ipairs(setting_types) do\n"
        "    local proto = data.raw[stype] and data.raw[stype][name]\n"
        "    if proto then\n"
        "      proto.default_value = val\n"
        "      found = true\n"
        "      break\n"
        "    end\n"
        "  end\n"
        + unknown_line
        + "end\n"
    )
    with open(os.path.join(mod_dir, "settings-final-fixes.lua"), "w", encoding="utf-8", newline="\n") as f:
        f.write(lua)
    ctrl = (
        f"local overrides = {overrides_lua}\n"
        "local function eq(a, b)\n"
        "  if a == b then return true end\n"
        '  if type(a) == "number" and type(b) == "number" then return math.abs(a - b) <= 1e-6 end\n'
        '  if type(a) ~= "table" or type(b) ~= "table" then return false end\n'
        "  for k, v in pairs(b) do if not eq(a[k], v) then return false end end\n"
        "  return true\n"
        "end\n"
        "local function verify()\n"
        "  for name, want in pairs(overrides) do\n"
        "    local cur = settings.global[name]\n"
        "    if cur ~= nil and not eq(cur.value, want) then\n"
        '      error("agent-lab-settings: runtime-global setting \'" .. name .. "\' is persisted in the save as " ..\n'
        '        tostring(cur.value) .. " (requested " .. tostring(want) .. "); Factorio only allows the owning mod " ..\n'
        '        "to change persisted runtime settings on an existing save")\n'
        "    end\n"
        "    for _, p in pairs(game.players) do\n"
        "      local pcur = p.mod_settings[name]\n"
        "      if pcur ~= nil and not eq(pcur.value, want) then\n"
        '        error("agent-lab-settings: runtime-per-user setting \'" .. name .. "\' is persisted in the save as " ..\n'
        '          tostring(pcur.value) .. " (requested " .. tostring(want) .. ")")\n'
        "      end\n"
        "    end\n"
        "  end\n"
        "end\n"
        "script.on_init(verify)\n"
        "script.on_configuration_changed(verify)\n"
    )
    with open(os.path.join(mod_dir, "control.lua"), "w", encoding="utf-8", newline="\n") as f:
        f.write(ctrl)
    return mod_dir


# ---------------------------------------------------------------- prototype inspection & diffing


def resolve_prototype(dump: dict, target: str) -> tuple[str | None, dict | None, list[str]]:
    """Look up `type/name` (or bare `name` when unambiguous) in a data.raw dump.
    Returns (full_key, prototype_dict, ambiguous_matches)."""
    if "/" in target:
        ptype, pname = target.split("/", 1)
        proto = (dump.get(ptype) or {}).get(pname)
        return (f"{ptype}/{pname}", proto, []) if proto is not None else (None, None, [])
    matches = []
    for ptype in sorted(dump):
        protos = dump.get(ptype)
        if isinstance(protos, dict) and target in protos:
            matches.append((f"{ptype}/{target}", protos[target]))
    if len(matches) == 1:
        return matches[0][0], matches[0][1], []
    if len(matches) > 1:
        return None, None, [m[0] for m in matches]
    return None, None, []


def _json_eq(a, b) -> bool:
    """JSON-aware equality that does not conflate bool with int/float (Python has True == 1, False == 0)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    return a == b


def diff_dumps(base_dump: dict, mod_dump: dict) -> dict:
    """Compare vanilla and modded data.raw dumps: added, removed, and modified prototypes (with top-level keys)."""
    added: list[str] = []
    removed: list[str] = []
    modified: dict[str, list[str]] = {}
    all_types = sorted(set(base_dump) | set(mod_dump))
    for ptype in all_types:
        base_t = base_dump.get(ptype) if isinstance(base_dump.get(ptype), dict) else {}
        mod_t = mod_dump.get(ptype) if isinstance(mod_dump.get(ptype), dict) else {}
        for name in sorted(set(base_t) | set(mod_t)):
            key = f"{ptype}/{name}"
            if name not in base_t:
                added.append(key)
            elif name not in mod_t:
                removed.append(key)
            elif not _json_eq(base_t[name], mod_t[name]):
                b, m = base_t[name], mod_t[name]
                if isinstance(b, dict) and isinstance(m, dict):
                    keys = sorted(k for k in (set(b) | set(m))
                                  if (k in b) != (k in m) or not _json_eq(b.get(k), m.get(k)))
                else:
                    keys = ["<value>"]
                modified[key] = keys
    return {"added": added, "removed": removed, "modified": modified}


def diff_prototypes(mod_proto: dict, base_proto: dict, prefix: str = "") -> list[tuple[str, str, object, object]]:
    """Recursive structural diff between two prototype dicts: list of (op, dotted_path, base_val, mod_val)."""
    changes: list[tuple[str, str, object, object]] = []
    for k in sorted(set(base_proto) | set(mod_proto)):
        path = f"{prefix}.{k}" if prefix else k
        if k not in base_proto:
            changes.append(("+", path, None, mod_proto[k]))
        elif k not in mod_proto:
            changes.append(("-", path, base_proto[k], None))
        else:
            bv, mv = base_proto[k], mod_proto[k]
            if _json_eq(bv, mv):
                continue
            if isinstance(bv, dict) and isinstance(mv, dict):
                changes.extend(diff_prototypes(mv, bv, path))
            else:
                changes.append(("~", path, bv, mv))
    return changes


# ---------------------------------------------------------------- scaffold (lab.py mod new)

_INFO = {
    "version": "0.1.0",
    "factorio_version": "2.1",
    "dependencies": ["base >= 2.1"],
}

_CONTROL = '''-- Runtime script. Keep mutable state in `storage` (not `global`): it is saved with the map.
script.on_init(function()
  storage.started = true
end)

-- Each mod and the scenario have their own `storage`: tests read yours through a remote interface.
remote.add_interface("<name>", {
  started = function() return storage.started == true end,
})
'''

_DATA = '''-- Data stage: add prototypes here. Check the 2.1 reference before you trust memory:
--   lab api proto container --filter picture
'''

_TEST_CONTROL = '''-- Test scenario: your mod is loaded, then this scenario starts a fresh map. Set up what the test needs in
-- on_init; the harness runs the checks in test.lua. Keep the last line as is.
script.on_init(function()
  game.surfaces[1].create_entity({ name = "wooden-chest", position = { 0, 0 }, force = "player" })
end)

if script.test_arg == "test" then require("test") end
'''

_TEST = '''-- Loaded only under `lab mod test`. Assert real game state, then call t.done().
local t = require("__agent-lab-harness__.harness")

t.at(1, function()
  t.check("mod_on_init_ran", remote.call("<name>", "started"))
  t.check("chest_placed", game.surfaces[1].count_entities_filtered({ name = "wooden-chest" }) == 1)
end)

t.at(60, function()
  t.check("still_running", game.tick >= 60)
  t.done()
end)
'''

AGENTS_BLOCK = '''## Factorio Agent Lab engine

This mod is built and checked with the Factorio Agent Lab engine
(https://github.com/davedavidsonfactorio/factorio-agent-lab). `lab` comes from `factorio-agent-lab` (`pipx`/`uvx`/`pip install` or `bin/lab` in a checkout).

```bash
lab mod check . --strict --locale  # static lint + headless load + sprites + unused data + locale coverage
lab mod audit .                    # best-practices audit (all|static|proto|engine|live|package)
lab mod inspect .                  # diff your data.raw prototypes against vanilla (or inspect a single type/name)
lab mod test .                     # runs test scenarios + migration/upgrade tests (--added-later, --upgrade-from DIR)
lab mod bench . --budget-ms 1.0    # UPS cost over vanilla (+ automatic subsystem breakdown when over budget)
lab mod preview . --quantities iron-ore,copper-ore  # headless mapgen PNG preview + resource/entity counts
lab api search <term>              # the 2.1 API reference that ships with the game: check before you call
```

`lab doctor` and `lab mod check|audit|inspect|test|bench|preview` accept `--json` for structured output. Install or locate bundled skills (`factorio-2-1-api`, `headless-testing`, `mod-audit`, `blender-sprites`) with `lab skills install` or `lab skills path`. Do not trust memory of
Factorio 1.1/2.0 APIs. Done means `lab mod check .`, `lab mod audit .`, and `lab mod test .` pass; never claim a pass
you did not see in the output.
'''


def scaffold(mod_dir: str, name: str, title: str | None = None, author: str = "you") -> list[str]:
    """Create a minimal 2.1 mod with one test scenario and an AGENTS.md block. Returns the files written."""
    if os.path.exists(mod_dir) and os.listdir(mod_dir):
        raise FileExistsError(f"{mod_dir} exists and is not empty")
    files = {
        "info.json": json.dumps({"name": name, "title": title or name.replace("-", " ").capitalize(),
                                 "author": author, **_INFO,
                                 "description": "Built with a coding agent on Factorio Agent Lab."}, indent=2) + "\n",
        "control.lua": _CONTROL.replace("<name>", name),
        "data.lua": _DATA,
        os.path.join("locale", "en", "locale.cfg"): f"[mod-name]\n{name}={title or name}\n",
        os.path.join(TESTS_DIR, "smoke", "control.lua"): _TEST_CONTROL,
        os.path.join(TESTS_DIR, "smoke", "test.lua"): _TEST.replace("<name>", name),
        "AGENTS.md": f"# {title or name}\n\n" + AGENTS_BLOCK,
    }
    written = []
    for rel, text in files.items():
        path = os.path.join(mod_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        written.append(rel)
    return written
