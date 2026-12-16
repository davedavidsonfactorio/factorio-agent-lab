---
name: factorio-2-1-api
description: Factorio 2.1 Lua API traps, Lua 5.2 rules, storage, determinism and prototype patterns. Use before writing or changing any Factorio control.lua, prototypes.lua or data-stage code, and whenever an API call fails.
---

# Factorio 2.1 API

Your training data is mostly Factorio 1.1 and 2.0. Assume it is wrong until the shipped reference agrees.

## Check before you call

`lab` is the engine CLI (`bin/lab` in the factorio-agent-lab checkout, or `python3 workbench/lab.py` inside it).
It reads the API reference that ships with your installed game.

```bash
lab api class LuaEntity                 # every member of a class
lab api class LuaEntity products_finished
lab api proto assembling-machine --filter energy
lab api type WorkingVisualisations
lab api concept MapGenSettings
lab api event on_player_mined_entity
lab api vanilla assembling-machine-2 --lines 80   # vanilla Lua source
lab api search finish_test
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
- Spoilage without the Space Age content needs `"spoiling_required": true` in the mod's info.json.

## Lua 5.2 and determinism

- Factorio runs Lua 5.2 with doubles only: no `//`, no bitwise operators (use `bit32`), no `utf8`.
  `goto` and labels are Lua 5.2 and work (verified on 2.1.25).
- `math.random` works and is seeded from the map, but every mod shares that generator. Prefer
  `game.create_random_generator()` kept in `storage` for your own stream. The sandbox requires it.
  Hand-rolled LCGs lose low bits in doubles and roll badly.
- No `os` or `io`, and no game-state access at file load: `game` is only usable inside events.
- Register event handlers at file load (top level), never inside other handlers, or they vanish after save/load.
- `script.on_event` replaces the previous handler for that event; combine your logic in one handler per event.

## Scenario and map script patterns

- `script.on_init` builds the world; `on_player_created` equips players and fires for joiners too.
  Also loop over `game.players` in `on_init` and make equipping idempotent (a `storage` flag per player), so
  players who exist before `on_init` are covered whichever way the engine orders it.
- Before reading or building away from spawn: `surface.request_to_generate_chunks(pos, r)` then
  `surface.force_generate_chunk_requests()`.
- `surface.set_tiles(tiles, true, false)`: the third argument keeps player buildings when tiles change.
- Small custom maps: `game.create_surface(name, {width = 32, height = 32, ...})`; outside is `out-of-map`.

## Prototypes

- `table.deepcopy(data.raw[type][name])` a vanilla prototype of the **same type** (`data.raw.container`, not
  `data.raw["wooden-chest"]`), rename it, then clear what does not apply: `next_upgrade`,
  `fast_replaceable_group`, `fluid_boxes`, `minable.result`, `icons`.
- Prefix every new prototype name with your mod's name so it cannot collide with other mods.
- `energy_source = {type = "void"}` makes a machine that needs no power.
- `WorkingVisualisations.idle_animation` must have as many frames as `animation`: give idle layers
  `repeat_count = <frames>`.
- Prototype changes need a full game restart; `game.reload_mods()` is not enough.

### Extra rules in this repo's sandbox

Scenario prototypes load in every game while the anthology mod is enabled, so they are additive only: names
start with `<slug>-`, recipes start `enabled = false` (enable them in `on_init` with
`force.recipes[name].enabled = true`), no technologies or autoplace. The full list is in AGENTS.md.
