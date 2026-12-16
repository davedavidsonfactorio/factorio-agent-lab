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
import os
import shutil

from common import TESTS_MOD_NAME

TESTS_DIR = "lab-tests"


def is_test_scenario(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "control.lua")) and os.path.isfile(os.path.join(path, "test.lua"))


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
    return [d for d in _subdirs(tests_dir) if is_test_scenario(os.path.join(tests_dir, d))]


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
    for name in names if names is not None else extra_tests(tests_dir):
        shutil.copytree(os.path.join(tests_dir, name), os.path.join(mod_dir, "scenarios", name),
                        ignore=shutil.ignore_patterns(".*", "__pycache__"))
    return mod_dir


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
(https://github.com/davedavidsonfactorio/factorio-agent-lab). `lab` is `bin/lab` in that checkout.

```bash
lab mod check .        # static checks + loads the mod in headless Factorio + checks every sprite spec
lab mod test .         # runs every test scenario (lab-tests/<name>/, scenarios/<name>/test.lua)
lab mod bench .        # UPS cost over the same map without this mod (add --budget-ms 1.0 to enforce)
lab api search <term>  # the 2.1 API reference that ships with the game: check before you call
```

Skills in the engine checkout's `skills/`: factorio-2-1-api, headless-testing, blender-sprites. Do not trust
memory of Factorio 1.1/2.0 APIs. Done means `lab mod check .` and `lab mod test .` pass; never claim a pass you
did not see in the output.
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
