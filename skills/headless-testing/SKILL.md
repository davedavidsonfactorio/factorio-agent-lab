---
name: headless-testing
description: Writing and debugging in-engine scenario tests and UPS benchmarks with the workbench's headless Factorio runner. Use when writing test.lua, when lab.py test fails, or when measuring performance.
---

# Headless testing

`python3 workbench/lab.py test <slug>` stages the mod, loads the data stage once (and checks sprite specs), then
for each scenario runs `factorio --test-scenario factorio-agent-lab/<slug> --test-arg test --test-ticks N`
in a throwaway instance and benchmarks it against an empty map.

## Writing test.lua

```lua
local t = require("__factorio-agent-lab__.lib.harness")

t.at(1, function()                       -- game tick >= 1; on_init has run by then
  t.check("chest_exists", storage.chest and storage.chest.valid)
end)

t.at(600, function()
  t.check("goal_reached", storage.won_tick ~= nil, storage.progress)   -- detail shows on failure
  t.done()                                                            -- required
end)
```

- Assert real game state (entities, inventories, tiles, production stats), not your own flags only.
- Drive the game from the test when waiting would take too long: place entities with `create_entity`,
  insert items, or add production with `get_item_production_statistics(surface).on_flow(item, n)`.
- An error inside a step becomes a failed check `step_at_tick_<n>`; a crash in your scenario fails the run.
- `t.at` chains onto your scenario's `on_tick`; it does not replace it.
- Keep `test_ticks` in scenario.json a bit above your last step.

## Reading results

| Message | Meaning |
|---|---|
| `N failed check(s)` | `LAB-TEST FAIL name detail` lines are printed under the result |
| `test never called harness.done()` | Factorio hit `--test-ticks` first (it exits 0 then; we fail it) |
| `no passing checks` | `t.done()` ran with nothing asserted |
| `factorio exited 1: ...` | Lua error or load failure; the log tail follows |
| `isolation violation in <slug>` | `prototypes.lua` changed or overlapped something; see the guard rules in AGENTS.md |
| `sprite-spec` | a sprite's frames or size do not fit the PNG; headless Factorio would not notice |
| `UPS cost ... over budget` | median of (scenario minus empty baseline) over alternating runs exceeds `ups_budget_ms` |

## Performance

- Budgets are relative to an empty map on the same machine, so CI noise mostly cancels; still, expect a few
  tenths of a ms/tick of jitter between runs (a negative delta just means "free"). Each benchmark discards
  one warm-up run and takes the median of the rest.
- The benchmark runs the map made by `--scenario2map` (your `on_init` has run, no player, `test_arg` nil).
- Cheap patterns: `on_nth_tick` instead of `on_tick`, area-bounded `find_entities_filtered`, no per-tick scans of
  whole surfaces. Measure before and after with `python3 workbench/lab.py bench <slug>`.

## Debugging

- Re-run one scenario: `python3 workbench/lab.py test <slug> --no-bench`.
- Use `log(serpent.block(x))` in Lua; output is in the printed log tail.
- Python: `test_runner.test_scenario(mod_dir, slug, ticks, keep=True)` keeps the temp dir for inspection.
