---
name: mod-audit
description: Factorio 2.1 best-practices, prototype, engine-diagnostics, live headless player-GUI, and Mod Portal packaging audit (`lab mod audit`). Use before merging a milestone, after GUI or prototype changes, when auditing tile layers, spoilage, fluid boxes, tech reachability, or desync risks, or when packaging a Mod Portal zip.
---

# Factorio 2.1 Mod Audit (`lab mod audit`)

`lab mod audit` complements `lab mod check` (syntax, 2.1 API traps, sprite specs) and `lab mod test` (scenario
and migration tests) with overhaul-grade static desync/lifecycle checks, resolved prototype validation,
Factorio 2.1 engine-native diagnostics, a live headless player-GUI and translation probe, and clean Mod Portal
zip packaging.

## Commands

```bash
lab mod audit my-mod                         # all = static + proto + engine + live (shared data dump)
lab mod audit my-mod all --strict --json     # fail on warnings too, machine-readable JSON output
lab mod audit my-mod static                  # no Factorio needed: lifecycle/desync, changelog.txt, stray files
lab mod audit my-mod proto [--prefix P]      # resolved data.raw audit (add --verify-prefix to catch unprefixed)
lab mod audit my-mod engine [--prefix P]     # native 2.1 flags: unused data, shared tile layers, locale dump
lab mod audit my-mod live [--ticks 130]      # Freeplay --create -> --benchmark-consistency -> player GUI probe
lab mod audit my-mod package [--out dist]    # validate info.json/changelog/thumbnail + clean <name>_<ver>.zip
```

Common options for `all`, `proto`, `engine`, and `live`:
- `--with PATH` (repeatable): enable companion/dependency mod folders or `.zip` archives alongside the target mod.
- `--mods-dir DIR` (repeatable): search local directories for folder and `.zip` dependencies declared in `info.json`
  and resolve them transitively (enables auto-resolution).
- `--resolve-deps`: auto-resolve `info.json` dependencies from `--mods-dir` (or the local Factorio mods directory
  when `--mods-dir` is omitted). Not supported in `static` or `package` modes.
- `--space-age`: enable Space Age DLC mods locally (free Linux headless CI is base game only).
- `--settings FILE` / `--setting KEY=VALUE`: apply mod setting overrides identically to target and baseline dumps.
- `--prefix P`: fast single-dump ownership path selecting prototypes starting with `P`. Omit `--prefix` to diff
  against a matching baseline without the target mod (separating additions from modifications, qualifying
  companion `--with` conditional additions as inferred ownership, and reporting uncertainty if the baseline fails).
- `--strict`: exit non-zero on warnings as well as errors.
- `--json`: emit structured JSON (`ok`, `mode`, `errors`, `warnings`, `infos`, `findings`, plus `zip_path` for `package`).

## What each pass catches

1. **`static`** (no Factorio install)
   - Discovers control-stage files by walking static `require()` calls from `control.lua` (supporting arbitrary
     folder layouts such as `script/`, `backend/`, `ui/`, and self-prefixed `__<mod>__/` requires while excluding
     data/settings/unreferenced files and escaping symlinks).
   - Duplicate top-level `script.on_event` / `script.on_nth_tick` registrations (later calls silently overwrite).
   - Unsafe `script.on_load` handlers (`game.`, `rendering.`, `storage` writes, `table.insert/remove/sort` on
     `storage` or local aliases of `storage`).
   - Module-level locals and tables mutated inside functions (save/load and multiplayer desync risk).
   - Incomplete build-event coverage (`on_built_entity`, `on_robot_built_entity`, `script_raised_built`,
     `script_raised_revive`, `on_entity_cloned`) and `on_init` without `on_configuration_changed`.
   - Strict Factorio `changelog.txt` format validation and stray files (`.DS_Store`, `*.bak`, `*.swp`).
   - Suppress an intentional static line with `-- lab:allow-<rule>` (or `-- lab:allow-all`).

2. **`proto`** (resolved `data.raw` dump)
   - Prototype ownership resolution (`--prefix` fast path, exact baseline diff, inferred `--with` diff, or
     explicit `ownership-uncertain` when a baseline cannot load). Add `--verify-prefix` with `--prefix` to also
     diff against a baseline and flag accidentally unprefixed additions.
   - English locale completeness (`locale/en/*.cfg`), shared tile `(layer_group, layer)` collisions, and missing
     icons on items, fluids, recipes, and technologies.
   - Recipe craftability (`crafting_categories`, `fixed_recipe`, bipartite fluid-box matching with `filter` and
     `fluidbox_index`), recipe/technology reachability, spoilage decay loops/cycles, entity collision vs selection
     boxes, pipe connection overlap/bounds/covers, `minable` <-> `place_result` round-trips, burner fuel coverage,
     subgroups, UI ordering, and technology prerequisite DAG cycles / dangling unlocks / triggers / science packs.

3. **`engine`** (Factorio 2.1 native diagnostic flags)
   - Runs `--check-unused-prototype-data`, `--log-shared-tile-layers`, `--report-autogenerated-icon-mipmaps`, and
     `--dump-prototype-locale` in a throwaway instance.
   - Catches silently ignored prototype typos (`unused-prototype-data`), engine-computed tile layer collisions,
     missing or unresolved prototype names (`locale-unresolved`), and missing tooltip descriptions
     (`locale-no-description`). Pass `--prefix-only` to scope unused properties to owned/prefixed prototypes, or
     `--all-mods` to inspect all loaded mods.
   - Note: Factorio's free Linux headless server skips image/icon loading, so autogenerated mipmap warnings only
     apply on graphical Factorio binaries.

4. **`live`** (save/load, consistency, player GUI, runtime translations)
   - Runs `--create` (clean Freeplay `on_init` + save serialization), then `--benchmark --benchmark-consistency`
     (`on_load` + C++ consistency + baseline ms/tick).
   - Enables an ephemeral `agent-lab-audit-probe` mod and runs `--test-save` so `on_configuration_changed` fires
     and `game.players[1]` joins headlessly.
   - Walks all six `LuaGui` roots (`top`, `left`, `center`, `goal`, `screen`, `relative`) before and after tick
     refreshes, runs `game.check_consistency()`, and calls `player.request_translations()` for owned non-hidden
     `localised_name` strings across `item`, `fluid`, `entity`, `recipe`, `technology`, and `tile`.

5. **`package`** (Mod Portal zip)
   - Validates `info.json` fields/semver, `changelog.txt`, `thumbnail.png` (recommends 144x144 PNG), and symlink
     containment inside the mod folder.
   - Atomically writes `<name>_<version>.zip` excluding `lab-tests/`, `lab-preview/`, `art/`, dotfiles/dotdirs,
     and stray backup files.

## When to run

- **After any GUI or `on_player_created` / `on_configuration_changed` edit:** run `lab mod audit my-mod live`.
- **After adding or changing prototypes, tiles, recipes, spoilage, or technologies:** run `lab mod audit my-mod proto`
  and `lab mod audit my-mod engine` (use `--prefix P` for fast iteration, and omit `--prefix` or pass
  `--verify-prefix` before release to catch unprefixed prototypes).
- **Before merging a milestone or releasing:** run `lab mod audit my-mod all` and `lab mod audit my-mod package`;
  fix every `ERROR` and triage every `WARN`.
