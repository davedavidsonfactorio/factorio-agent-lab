---
name: factorio-2-1-api
description: Factorio 2.1 Lua API traps, Lua 5.2 rules, storage, determinism and prototype patterns. Use before writing or changing any Factorio control.lua, prototypes.lua or data-stage code, and whenever an API call fails.
---

# Factorio 2.1 API

Your training data is mostly Factorio 1.1 and 2.0. Assume it is wrong until the shipped reference agrees.

## Check before you call

```bash
python3 workbench/lab.py api class LuaEntity                 # every member of a class
python3 workbench/lab.py api class LuaEntity products_finished
python3 workbench/lab.py api proto assembling-machine --filter energy
python3 workbench/lab.py api type WorkingVisualisations
python3 workbench/lab.py api concept MapGenSettings
python3 workbench/lab.py api event on_player_mined_entity
python3 workbench/lab.py api vanilla assembling-machine-2 --lines 80   # vanilla Lua source
python3 workbench/lab.py api search finish_test
```

## Verified on 2.1.25

- `global` is now `storage`. Keep all mutable state there as plain data; no functions or metatables.
- `LuaEntity.active` is read-only. Pause machines with `entity.disabled_by_script = true`.
- `LuaEntity.fluidbox` is gone for pumps and pipes: use `get_fluid_count`, `clear_fluid_inside`.
- `game.players` and `game.surfaces` are custom tables: iterate them with `pairs`, not `ipairs`.
  `game.connected_players` is a plain array.
- Production numbers: `force.get_item_production_statistics(surface).get_input_count(name)`; `on_flow` adds to it.
- `game.set_game_state{game_finished = true, player_won = true, can_continue = true}` shows victory and lets
  players keep going.
- Offshore pumps keep pumping after their water tile turns to land: disable them yourself if that matters.
- Spoilage without the Space Age content needs `"spoiling_required": true` in a mod's info.json (host mod only).

## Lua 5.2 and determinism

- Factorio runs Lua 5.2 with doubles only: no `//`, no bitwise operators (use `bit32`), no `goto`, no `utf8`.
- No `math.random`: use `game.create_random_generator()` and keep the generator in `storage`.
  Hand-rolled LCGs lose low bits in doubles and roll badly.
- No `os` or `io`, and no game-state access at file load: `game` is only usable inside events.
- Register event handlers at file load (top level), never inside other handlers, or they vanish after save/load.
- `script.on_event` replaces the previous handler for that event; combine your logic in one handler per event.

## Scenario script patterns (this repo)

- `script.on_init` builds the world; `on_player_created` equips players and fires for joiners too.
  Also loop over `game.players` in `on_init` and make equipping idempotent (a `storage` flag per player), so
  players who exist before `on_init` are covered whichever way the engine orders it.
- Before reading or building away from spawn: `surface.request_to_generate_chunks(pos, r)` then
  `surface.force_generate_chunk_requests()`.
- `surface.set_tiles(tiles, true, false)`: the third argument keeps player buildings when tiles change.
- Small custom maps: `game.create_surface(name, {width = 32, height = 32, ...})`; outside is `out-of-map`.

## Prototypes (sandbox rules)

- `table.deepcopy(data.raw[type][name])` a vanilla prototype of the **same type**, rename it `<slug>-...`, then
  clear what does not apply: `next_upgrade`, `fast_replaceable_group`, `fluid_boxes`, `minable.result`, `icons`.
- `energy_source = {type = "void"}` makes a machine that needs no power.
- Recipes start `enabled = false`; enable them in `on_init` with `force.recipes[name].enabled = true`.
- `WorkingVisualisations.idle_animation` must have as many frames as `animation`: give idle layers
  `repeat_count = <frames>`.
- Prototype changes need a full game restart; `game.reload_mods()` is not enough.
