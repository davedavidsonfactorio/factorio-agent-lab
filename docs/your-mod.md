# Building your own mod on the engine

The engine checks your mod in a real, throwaway Factorio 2.1 and tells your agent what broke. This page is the
whole setup. Point your agent at it, or at the AGENTS.md block below.

## Setup (once)

```bash
git clone https://github.com/davedavidsonfactorio/factorio-agent-lab ~/factorio-agent-lab
python3 -m pip install -r ~/factorio-agent-lab/requirements.txt
export PATH="$HOME/factorio-agent-lab/bin:$PATH"     # add to your shell profile
lab doctor
```

`lab` is `bin/lab`, a small launcher for `workbench/lab.py` (symlinking it into a PATH folder also works).
Update the engine with `git pull` in the checkout. Keep the checkout next to your mods, not inside them: your
mod repo stays free of engine code.

## Point your agent at it

`lab mod new my-mod` writes this block into the new mod's AGENTS.md. For an existing mod,
`lab mod agents >> my-mod/AGENTS.md` appends it:

```markdown
## Factorio Agent Lab engine

This mod is built and checked with the Factorio Agent Lab engine
(https://github.com/davedavidsonfactorio/factorio-agent-lab). `lab` is `bin/lab` in that checkout.

lab mod check . --strict --locale  # static lint + headless load + sprites + unused data + locale coverage
lab mod audit .                    # best-practices audit (all|static|proto|engine|live|package)
lab mod inspect .                  # diff your data.raw prototypes against vanilla (or inspect a single type/name)
lab mod test .                     # runs test scenarios + migration/upgrade tests (--added-later, --upgrade-from DIR)
lab mod bench . --budget-ms 1.0    # UPS cost over vanilla (+ automatic subsystem breakdown when over budget)
lab mod preview . --quantities iron-ore,copper-ore  # headless mapgen PNG preview + resource/entity counts
lab api search <term>              # the 2.1 API reference that ships with the game: check before you call
```

Skills: link or copy the engine checkout's `skills/` folders into your agent's skills directory
(`~/.claude/skills/` for Claude Code; other agents: wherever they load skills or instructions from).
Linking keeps them current with `git pull`:

```bash
for s in ~/factorio-agent-lab/skills/*/; do ln -s "$s" ~/.claude/skills/; done
```

## The loop

1. `lab mod check my-mod`: fix every ERROR. WARNs are advice (for example `math.random` and `goto` are legal
   Factorio Lua; the sandbox scenarios just do not use them).
2. Write a test scenario in `my-mod/lab-tests/<name>/`:
   - `control.lua` sets up the map in `on_init` and ends with
     `if script.test_arg == "test" then require("test") end`
   - `test.lua` checks real game state with the harness:

   ```lua
   local t = require("__agent-lab-harness__.harness")
   t.at(60, function()
     t.check("chest_placed", game.surfaces[1].count_entities_filtered({ name = "wooden-chest" }) == 1)
     t.check("mod_started", remote.call("my-mod", "started"))   -- your mod's state via a remote interface
     t.done()
   end)
   ```

   Factorio ignores `lab-tests/`, so players never see these scenarios. Scenarios your mod ships in
   `scenarios/<name>/` run too when they have a `test.lua`. Only your mod's tests run, not those of `--with`
   mods.
3. `lab mod test my-mod`. A test passes when it ran at least one check, none failed, and it called `t.done()`
   before `--ticks` (default 3600) ran out.
4. `lab mod bench my-mod --budget-ms 1.0`: fails when your mod costs more than 1 ms/tick over vanilla on the
   same fixed-seed fresh map. `--with` mods are off in the vanilla runs too, so their cost counts in the delta.
5. Art, optional: `lab mod render my-mod art/thing.py --footprint 2x2 --quick --validate --emit-lua`, look at
   `my-mod/lab-preview/contact.png`, paste the printed Lua, or use `lab mod art pack|validate|compare` for
   multi-pass packing (`glow`, `glow-working`, `tint`, `info.lua`), sprite validation, and 64+32 px/tile
   vanilla comparison sheets. See `skills/blender-sprites`.

When you zip the mod for the portal, run `lab mod audit my-mod package` to validate release metadata and
build a clean `<name>_<version>.zip` automatically without `lab-tests/`, `lab-preview/`, `art/`, or dotfiles.

## Options you will want

- **`lab mod inspect my-mod`**: list every prototype your mod added, modified or removed vs vanilla. Pass a
  prototype (`lab mod inspect my-mod container/my-chest`) to dump its resolved `data.raw` fields after
  `data-final-fixes`, or `--diff wooden-chest` / `--diff vanilla` for a field-level diff (`--filter PAT`,
  `--json`).
- **Mod settings (`--settings FILE`, `--setting KEY=VALUE`)**: works on `check`, `audit` (`proto`/`engine`/`live`/`all`), `inspect`, `test`, and `bench`.
  Overrides setting defaults via a throwaway `agent-lab-settings` mod (`settings-final-fixes.lua`), so startup,
  runtime-global and runtime-per-user settings are all tested with Factorio's own validation on fresh maps and
  `--added-later` runs. On an existing `--save`, `startup` overrides apply as usual; Factorio only allows the
  owning mod to mutate runtime settings already persisted in the save, so a conflicting `runtime-global` or
  `runtime-per-user` override fails loudly instead of silently using the saved value.
- **Migrations, upgrades & existing saves (`--added-later`, `--upgrade-from DIR`, `--save FILE`, `test.json`)**:
  - `lab mod test my-mod --added-later` creates a vanilla save with your mod off, then enables your mod and runs
    `--test-save` to verify `migrations/` and `on_configuration_changed` don't crash.
  - `lab mod test my-mod --upgrade-from /path/to/my-mod-v0.1` creates a save with the older version enabled,
    swaps in your current mod, and runs `--test-save` to test real `old_version -> new_version` migrations.
  - For custom migration or upgrade assertions that run automatically under `lab mod test my-mod`, add
    `lab-tests/migration/test.lua` plus `lab-tests/migration/test.json`:
    ```json
    { "mode": "added-later", "settings": { "my-mod-rate": 5 }, "ticks": 600 }
    ```
    (or `{ "mode": "upgrade", "from": "../old-version", "ticks": 600 }`).
  - Pass `--save path/to/factory.zip` on `lab mod test` or `lab mod bench` (add `--no-baseline` on `bench` if
    the save depends on your mod's entities). In tests loaded against an existing save, use `t.after(1, fn)`
    rather than `t.at(1, fn)` so steps schedule relative to the save's current tick.
- **UPS profiling (`lab mod bench --verbose`)**: passes `--benchmark-verbose all` and reports per-subsystem
  ms/tick deltas (`scriptUpdate`, `entityUpdate`, `transportLinesUpdate`, `mapGenerator`, etc.). Paired runs
  also display dispersion (`IQR`) alongside `delta` and emit a warning when dispersion is high (above 50% of
  a positive `--budget-ms`, or above `0.10 ms` otherwise), since host CPU load or hybrid P-core/E-core scheduling
  can skew timings. When `--budget-ms` is exceeded, `lab mod bench` automatically runs a diagnostic verbose
  round and prints the top subsystem culprits.
- **Mapgen previews (`lab mod preview my-mod`)**: renders a headless PNG via `--generate-map-preview` (`--out`,
  `--size`, `--offset X,Y`, `--planet`, `--seed`, `--map-gen-settings`) and parses `--quantities PROTO,...`
  resource/entity counts and richness. Note: `--generate-map-preview` evaluates data-stage `autoplace` only;
  `control.lua` `on_init` terrain/map edits are not executed (important for skyblock or scenario mods that
  stamp starting zones at runtime).
- **Machine-readable output (`--json`)**: supported on `lab doctor`, `lab mod check`, `lab mod audit`, `lab mod inspect`,
  `lab mod test`, `lab mod bench`, `lab mod preview`, and `lab mod art pack|validate|compare` for automated agent loops and workflows.
- `--with ../other-mod` (or `--with path/to/dep_1.0.0.zip`): enable another mod folder or `.zip` alongside (a
  dependency, or a companion test mod); repeatable.
- **Local dependency auto-resolution (`--mods-dir DIR`, `--resolve-deps`)**: works on `check`, `audit`
  (`proto`/`engine`/`live`/`all`), `inspect`, `test`, `bench`, and `preview`. Walks `info.json` dependencies
  transitively using a deterministic backtracking solver (supporting folders and `.zip` archives, all Factorio
  prefixes `""`/`~`/`?`/`(?)`/`!`, `factorio_version` and built-in version checks, and separate presence vs
  load-order cycle detection). Pass `--mods-dir DIR` (repeatable) to search specific local directories, or
  `--resolve-deps` alone to search your local Factorio mods directory (`common.user_mods_dir()`). Explicit
  `--with` entries remain pinned.
- `--space-age`: load the DLC mods too. Local only: the free headless server CI uses is base game only.
- `lab mod test my-mod --only smoke --keep`: one test, and keep the throwaway instance for its log.
- `--summary "$GITHUB_STEP_SUMMARY"` on `mod test` and `mod bench`: a markdown table for CI.

## Advanced: Python / pytest suites for overhaul mods

Large mods with Python-level assertions can import `workbench.test_runner`, `workbench.audit`, and `workbench.art` directly (versioned via
`common.ENGINE_API_VERSION`, currently `4`):

- `test_runner.run_mod(mod_dirs, ticks=..., player=True, require_finish=None, added_later=[...], phase2_mods={...}, mod_files={...}, result_prefix="LAB-TEST")`:
  - `player=True` runs Phase 2 via `--test-save` so `game.players[1]` joins (`on_player_created`, GUI, translations). Requires `script.finish_test(true)` by default so timed-out tests cannot falsely pass; pass `require_finish=False` for fixed-duration runs that do not call `script.finish_test`.
  - `phase2_mods` swaps mod folders between `--create` and Phase 2 inside the throwaway instance (v1 -> v2 upgrades).
  - `mod_files` copies a mod safely (rejecting path traversal and escaping symlinks) and writes generated Lua/config files into the throwaway copy without touching your checkout.
- `test_runner.benchmark_configs(mod_dirs, config_a=..., config_b=..., ticks=600, blocks=2, verbose=False)`:
  - Balanced **AB / BA** paired benchmark (`2 * blocks` pairs) comparing two configs (`settings`, `mod_files`, `mod_dirs`, or `save`), returning median `delta_ms`, `iqr_ms`, `min_delta_ms`, `max_delta_ms`, and optional `subsystem_deltas_ms`.
- `test_runner.generate_map_preview(mod_dirs, out_path, size=512, seed=..., planet=..., quantities=[...])`:
  - Returns `PreviewResult(ok, out_path, quantities)`.
- `art.pack.pack(src, gfx, prev, name=..., footprint=..., line_length=8, shadow_boost=1.0, sharpen=0.0, emit_info_lua=True)`:
  - Synchronized multi-frame packing for `idle`, `working`, `shadow`, `icon`, and optional `glow`, `glow-working`, `tint` sheets with strict frame-sequence gap & dimension checks (`ValueError`), shadow alpha noise flooring, optional alpha-aware `--sharpen` (`crisp`), and `info.lua` emission.
- `art.validate.{find_vanilla_entities, _has_vanilla_sprites, validate_sprite_dir, compare_against_vanilla}`:
  - Discovers graphical vanilla entity sprites (skipping headless Factorio's empty `data/base/graphics/entity` dir cleanly), validates packed sheets (RGBA, even dims, non-empty alpha, canvas-edge clipping, 64x64 icon, grid alignment), and renders 64 px/tile + 32 px/tile side-by-side comparison contact sheets.

## In CI (GitHub Actions)

Use the composite action at the root of this repo (caches the free Linux headless server, base game only; default Factorio `2.1.28`):

```yaml
jobs:
  factorio:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: davedavidsonfactorio/factorio-agent-lab@main
        with:
          mod-path: .
          check-strict: "true"
          check-locale: "true"
          audit: "all"
          # audit-strict: "true"  # enable after inspecting/resolving warnings
          added-later: "true"
          budget-ms: "1.0"
```

Pin to a commit SHA or release tag when you want reproducible CI. Enable `audit-strict: "true"` once you have reviewed
or suppressed heuristic warnings (`-- lab:allow-<rule>`). When `summary: "true"` (the default), the action
appends markdown tables for `lab mod audit` (mode, error/warning/info counts, and findings), `lab mod test`, and
`lab mod bench` to `$GITHUB_STEP_SUMMARY`.

Action inputs:

- Core: `mod-path` (default `.`), `with-mods`, `factorio-version` (default `2.1.28`), `settings`, `summary` (default `true`).
- Check: `check` (default `true`), `check-strict` (`--strict`), `check-locale` (`--locale`), `check-prefix` (`--prefix`, requires `check-locale: "true"`).
- Audit: `audit` (default `""`; `"false"` skips, `"true"` runs `"all"`, or one of `all|static|proto|engine|live|package`), `audit-strict` (`--strict`), `audit-prefix` (`--prefix`), `audit-verify-prefix` (`--verify-prefix`, requires `audit-prefix` in `proto`/`all` mode), `audit-ticks` (`--ticks` for `live`/`all` mode).
- Test & bench: `test` (default `true`), `added-later`, `ticks`, `only`, `bench` (auto-enabled when `budget-ms` is set), `budget-ms`, `bench-ticks` (default `600`), `bench-runs` (default `3`).

## What it does not do yet

- Space Age in free GitHub Actions CI (Wube's free headless download is base game only; `--space-age` works locally).
- Tell you whether the mod is fun. A human still has to play it.

Ideas and friction reports are welcome: open an issue with the "Tried it on my mod" template.

## Mod audit (`all`, `static`, `proto`, `engine`, `live`, and `package`)

Run `lab mod audit path/to/mod` (defaults to `all`, running `static` + `proto` + `engine` + `live` with a shared data-stage dump) or select an individual pass:

- `lab mod audit path/to/mod static` runs without a Factorio install. It checks
  `changelog.txt` when present and discovers control-stage Lua files by walking
  static `require()` calls starting from `control.lua` (so layouts using `script/`,
  `backend/`, `ui/`, or root-level helpers are audited alongside `scripts/`),
  checking for unsafe load handlers, duplicate event registrations and mutable
  state outside storage. It also warns about missing migration and build event
  handlers.
- `lab mod audit path/to/mod proto` loads the data stage in headless Factorio and
  checks owned prototypes for English locale coverage, shared tile layers, missing
  icons, recipe crafter/fluid-box/spoilage/reachability issues, entity collision
  and pipe geometry, burner fuel coverage, and technology DAG/reachability rules.
  Pass `--prefix P` for a single-dump fast path (add `--verify-prefix` to also diff
  against a baseline and flag unprefixed additions). Omit `--prefix` to diff against
  a matching baseline without your mod (separating additions from modifications,
  marking companion `--with` additions as inferred ownership, and reporting
  uncertainty if the baseline cannot load).
- `lab mod audit path/to/mod engine` runs Factorio 2.1's native diagnostic flags in a
  throwaway instance (`--check-unused-prototype-data`, `--log-shared-tile-layers`,
  `--report-autogenerated-icon-mipmaps`, `--dump-prototype-locale`) and checks
  resolved prototype names and tooltip descriptions (supports `--prefix`,
  `--all-mods`, `--prefix-only`). Note: Factorio's free Linux headless server skips
  image/icon loading, so autogenerated mipmap detection is best-effort and only
  applies on graphical Factorio binaries (unverified on headless CI).
- `lab mod audit path/to/mod live` runs a Freeplay `--create` save, a save/load
  `--benchmark-consistency` run (`--ticks N`, default 130), and an ephemeral
  `agent-lab-audit-probe` `--test-save` run that triggers `on_configuration_changed`,
  walks all six player GUI roots (`top`, `left`, `center`, `goal`, `screen`, `relative`)
  before and after tick refreshes, calls `game.check_consistency()`, and verifies
  runtime `request_translations()` for owned non-hidden `localised_name` strings
  across `item`, `fluid`, `entity`, `recipe`, `technology`, and `tile`.
- `lab mod audit path/to/mod package [--out DIR]` validates `info.json`,
  `changelog.txt`, `thumbnail.png` (recommends 144x144 PNG), and symlink containment,
  then atomically builds a clean `<name>_<version>.zip` excluding `lab-tests/`,
  `lab-preview/`, `art/`, dotfiles/dotdirs, and stray backup files. See
  `skills/mod-audit/SKILL.md`.

These are heuristics. For example, a mod that needs no migrations can safely
omit a configuration change handler. Inspect findings before using `--strict`
to fail on warnings. Use `--json` for machine-readable findings. For a false
positive on a registration or mutable local, put `-- lab:allow-<rule>` on the
reported line, for example `-- lab:allow-duplicate-on-event`.
