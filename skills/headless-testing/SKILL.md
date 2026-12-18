---
name: headless-testing
description: Writing and debugging in-engine tests and UPS benchmarks with the Factorio Agent Lab headless runner, for your own mod (lab mod test/bench) or a sandbox scenario (lab test). Use when writing test.lua, when a lab test or bench fails, or when measuring performance.
---

# Headless testing

`lab` is the engine CLI: `bin/lab` in the factorio-agent-lab checkout (put that `bin/` on PATH), or
`python3 workbench/lab.py` inside the engine repo. Every run uses a throwaway Factorio instance: your saves,
mods and settings are never touched, and runs work while the game is open.

## Your own mod

```bash
lab mod check my-mod --strict --locale   # static checks, headless load, sprites, unused fields, locale
lab mod inspect my-mod                   # diff your data.raw prototypes vs vanilla (or inspect/diff a single type/name)
lab mod test my-mod                      # runs every test scenario + lab-tests/<name>/ with test.json (added-later/upgrade/save)
lab mod test my-mod --added-later        # verify adding your mod to an existing vanilla save (migrations)
lab mod test my-mod --upgrade-from OLD   # create a save with OLD version, swap in my-mod, verify upgrade migrations
lab mod bench my-mod --budget-ms 1.0     # UPS cost over vanilla (+ auto subsystem breakdown on --verbose or budget fail)
lab mod preview my-mod --quantities iron-ore,copper-ore  # headless mapgen PNG + resource/entity counts
```

- A test scenario is a folder with `control.lua` (sets up the map in `on_init`, last line
  `if script.test_arg == "test" then require("test") end`) and `test.lua` (the checks).
- `lab-tests/<name>/` holds test-only scenarios. Factorio ignores that folder, so players never see them; the
  runner wraps them in a generated `agent-lab-tests` mod inside the throwaway instance. `scenarios/<name>/`
  with a `test.lua` also runs, but players see those scenarios.
- Optional `lab-tests/<name>/test.json` configures per-test options: `{"mode": "added-later" | "upgrade" | "save" | "scenario", "from": "../old-mod", "save": "path.zip", "settings": {"my-mod-opt": 5}, "ticks": 600, "seed": 12345}`. A `mode: "added-later"`, `"upgrade"`, or `"save"` test only needs `test.lua` (no `control.lua`) and runs via `--test-save`.
- `lab doctor` and `lab mod check|inspect|test|bench|preview` accept `--json` for structured machine-readable output.
- Pass `--settings FILE` or `--setting KEY=VALUE` on `check`, `inspect`, `test`, or `bench` to override mod settings via a generated `agent-lab-settings` mod (`settings-final-fixes.lua`).
- Each mod and the scenario have their **own `storage`**: a test cannot read your mod's `storage`. Expose what
  tests need with `remote.add_interface("<mod>", {...})` and read it with `remote.call`. `lab mod new` shows it.
- `--with DIR` enables another mod alongside (a dependency, or a companion mod). `--space-age` loads the DLC
  mods; the free headless server in CI is base game only.
- `lab mod preview` uses Factorio's `--generate-map-preview`, which evaluates data-stage `autoplace` only: `control.lua` `on_init` terrain/map edits are not executed (important for skyblock or scenario mods that stamp starting zones at runtime).
- Each test runs for at most `--ticks` (default: `test.json` ticks or 3600) and stops at `t.done()`.

## Sandbox scenario (this repo's showcase)

`lab test <slug>` stages the anthology mod, loads the data stage once (and checks sprite specs), then per
scenario runs `factorio --test-scenario factorio-agent-lab/<slug> --test-arg test --test-ticks N` and benchmarks
it against an empty map. Keep `test_ticks` in scenario.json a bit above your last step.

## Writing test.lua

```lua
local t = require("__agent-lab-harness__.harness")   -- enabled by the runner; no dependency to declare

t.at(1, function()                       -- game tick >= 1; on_init has run by then
  t.check("chest_exists", storage.chest and storage.chest.valid)
  t.eq("chest_count", game.surfaces[1].count_entities_filtered({ name = "wooden-chest" }), 1)
end)

-- Poll until condition holds (up to 600 ticks), then run callback; times out as a failed check
t.wait_until("goal_reached", function() return storage.won_tick ~= nil end, 600, function()
  t.near("progress", storage.progress, 1.0, 0.01)
  t.done()                               -- required
end)
```

- Harness API: `t.at(tick, fn)`, `t.after(delay, fn)` (works both inside handlers and at module scope, relative to the first tick after load — use this for `--save` tests on saves at arbitrary ticks), `t.wait_until(name, cond, max_ticks, fn?)`, `t.check(name, cond, detail?)`, `t.eq(name, actual, expected, detail?)` (deep-compares tables and prints expected vs got), `t.near(name, actual, expected, tol?, detail?)`, `t.fail(name, detail?)`, `t.done()`, `t.player()`.
- Assert real game state (entities, inventories, tiles, production stats), not your own flags only.
- Drive the game from the test when waiting would take too long: place entities with `create_entity`,
  insert items, or add production with `get_item_production_statistics(surface).on_flow(item, n)`.
- An error inside a step becomes a failed check `step_at_tick_<n>`; a crash fails the run.
- `t.at` / `t.after` / `t.wait_until` chain onto the scenario's `on_tick`; they do not replace it.
- Check names are one word (spaces become `_`). Results go to the log as `LAB-TEST PASS/FAIL` lines.
- Older sandbox tests require `__factorio-agent-lab__.lib.harness`; that still works (it re-exports this one).

## Reading results

| Message | Meaning |
|---|---|
| `N failed check(s)` | `LAB-TEST FAIL name detail` lines are printed under the result |
| `test never called harness.done()` | Factorio hit `--test-ticks` first (it exits 0 then; we fail it) |
| `no passing checks` | `t.done()` ran with nothing asserted |
| `factorio exited 1: ...` | Lua error or load failure; the log tail follows |
| `no test scenarios found` | `lab mod test` found no `lab-tests/<name>/` or `scenarios/<name>/test.lua` |
| `isolation violation in <slug>` | sandbox only: `prototypes.lua` changed or overlapped something (AGENTS.md) |
| `sprite-spec` / `sprite-missing` | a sprite's frames or size do not fit the PNG, or the file is missing; headless Factorio would not notice |
| `unused-prototype-data` | Factorio never read a field on a prototype (typo or removed 1.1/2.0 property like `hr_version`) |
| `UPS cost ... over budget` / `OVER budget` | median of (with minus without) over alternating runs exceeds the budget |

## Performance

- Deltas are relative to a run without your code on the same machine, alternating rounds, so machine noise
  mostly cancels; expect a few hundredths to tenths of a ms/tick of jitter (a negative delta just means
  "free"). Each benchmark discards one warm-up run and takes the median. `lab mod bench` displays `IQR`
  alongside `delta` and warns when dispersion is high (> 50% of a positive `--budget-ms`, or > 0.10 ms otherwise)
  so you can re-run on an idle machine.
- `lab mod bench` creates the same fixed-seed fresh map with and without your mod (and without `--with`
  mods, so their cost counts in the delta). A mod that changes map
  generation is measured against the vanilla world. Nothing is built on it: if your cost only shows with a
  factory, build one in `on_init` behind a setting, or benchmark a scenario.
- Sandbox: the benchmark runs the map made by `--scenario2map` (your `on_init` has run, no player).
- Cheap patterns: `on_nth_tick` instead of `on_tick`, area-bounded `find_entities_filtered`, no per-tick scans of
  whole surfaces. Measure before and after.

## Debugging

- One test: `lab mod test my-mod --only smoke --keep` (keeps the throwaway instance: a `lab-*` folder in your temp dir), or
  `lab test <slug> --no-bench` for a scenario.
- Use `log(serpent.block(x))` in Lua; output is in the printed log tail.
- Python: `test_runner.test_scenario(mod_dir, slug, ticks, keep=True, mod_name="my-mod")`.
