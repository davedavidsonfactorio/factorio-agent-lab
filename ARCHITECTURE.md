# Architecture

One page for people who want to change the engine. The engine is plain Python 3.11+ (stdlib plus Pillow)
driving a real Factorio binary, plus a little Lua that runs inside the game.

## The two clients

The engine has two clients, and most code serves both:

- **Your own mod** (`lab mod ...`): any folder with an info.json.
- **The sandbox anthology** (`lab test`, `lab lint`, ...): `sandbox/`, many small scenarios staged into one
  mod, `factorio-agent-lab`. It adds rules of its own on top (prototype isolation, PR scope, scenario
  contract), because strangers' scenarios share one mod.

If a feature is useful to a mod author, put it in the engine and let the anthology call it with its own
arguments, not the other way round.

## Module map

| Path | What | Client |
|---|---|---|
| `pyproject.toml` | Hatchling PEP 621 package (`lab` console script, bundles `skills/`, `harness/`, `baseline/`, `art/`) | both |
| `bin/lab` | repo-checkout launcher: runs `factorio_agent_lab.lab:main` from anywhere (resolves symlinks) | both |
| `workbench/*.py` | thin 6-line `sys.modules` alias shims preserving sibling-clone imports (`PYTHONPATH=workbench`, `python3 workbench/lab.py`) | both |
| `action.yml` | composite GitHub Action: caches Factorio headless and runs `lab mod check/audit/test/bench` | own mod |
| `src/factorio_agent_lab/lab.py` + `cli/` | modular CLI facade (`doctor`, `skills`, `sandbox`, `mod_core`, `mod_audit`, `mod_test`, `mod_art`) | both |
| `src/factorio_agent_lab/test_runner.py` | throwaway instances (`Instance`, folder & `.zip` staging with rollback-safe `swap_mod`), `test_scenario`, `test_save`, `benchmark_mod`, `benchmark_paired`, `benchmark_configs`, `generate_map_preview`, `load_data_stage`, `run_mod`, verbose timing & log parsing | both |
| `src/factorio_agent_lab/deps.py` | `info.json` dependency parser (`parse_dependency`), local folder/`.zip` indexer (`index_mods_dir`), built-in version reader (`read_builtin_mod_versions`), and deterministic backtracking resolver (`resolve_mod_dependencies`) for `--mods-dir` / `--resolve-deps` | own mod |
| `src/factorio_agent_lab/validator.py` | static checks: `read_info` & `parse_locale_dir` (folder & `.zip`), `lint_lua`, `lint_mod`, `check_sprite_specs`, `check_unused_prototype_data`; sandbox contract `lint_scenario`, `check_scope` | both / sandbox |
| `src/factorio_agent_lab/audit/` | modular 5-pass best-practices audit & Mod Portal packager (`core`, `ownership`, `changelog`, `static` with `control.lua` `require()` graph discovery, `proto`, `proto_helpers`, `engine`, `live`, `package`) | own mod |
| `src/factorio_agent_lab/own_mod.py` | your-mod helpers: test discovery (`test.json`), generated `agent-lab-tests` & `agent-lab-settings` mods, prototype inspection/diffing, `lab mod new` scaffold | own mod |
| `src/factorio_agent_lab/harness/` | the in-game test kit, as its own mod `agent-lab-harness`; enabled in every test instance | both |
| `src/factorio_agent_lab/api.py` | `lab api`: queries the API reference (`doc-html/`, JSON) and vanilla Lua that ship with the game | both |
| `src/factorio_agent_lab/art/` | Blender pipeline: `camera`, `materials`, `cycles_gpu`, `render` (multi-pass), `pack` (sheets, auxiliary glow/tint passes, shadow, icon, `info.lua`, previews), `validate` (sprite checks, vanilla discovery, 64+32 px/tile comparison sheets), `compare` (pixel-level regression diff & heatmaps), `wear` (procedural wear/grime hooks), `parts` (reusable industrial primitives) | both |
| `src/factorio_agent_lab/common.py` | paths, `user_mods_dir()`, ownership-verified `is_repo_checkout()`, `skills_dir()`, `install_mode()`, `get_engine_info()`, Factorio/Blender discovery | both |
| `src/factorio_agent_lab/mod_builder.py` | stages `sandbox/` into the anthology mod, packages the release zip | sandbox |
| `src/factorio_agent_lab/baseline/` | the empty `lab-baseline` scenario, the anthology's UPS reference | sandbox |
| `sandbox/mod/` | the anthology host mod: `data.lua`, `lib/guard.lua` (isolation guard), `lib/harness.lua` (re-export) | sandbox |
| `examples/hello-mod/` | the smallest mod using the engine; CI runs `lab mod check/audit/test/bench` on it | own mod |
| `skills/` | agent skills (also bundled into wheels as `factorio_agent_lab/_skills/`, managed via `lab skills`) | both |
| `tests/` | pytest; `engine`-marked tests need Factorio, `blender`-marked tests run headless CPU Cycles; `tests/lua/` runs the guard in plain Lua | |

## How a run works

Every Factorio call gets its own temp dir with a `config.ini` (write-data inside it), a `mods/` folder of
symlinks (copies on Windows without symlink rights) and a `mod-list.json` that switches the DLC mods off unless
asked. So runs never touch the user's saves or mods, and work while the game is open.

- **check**: `--dump-data --check-unused-prototype-data` loads the data stage only; the dump is `data.raw` as
  JSON. `check_sprite_specs` walks it for files under `__<mod>__/` and compares each spec with the PNG;
  `check_unused_prototype_data` flags unread prototype keys (typos or removed 1.1/2.0 fields) as warnings.
- **inspect**: dumps `data.raw` (and vanilla `data.raw` when diffing) to list added/modified/removed prototypes,
  print any resolved `type/name`, or structurally diff two prototypes.
- **test**: `--test-scenario <mod>/<scenario> --test-arg test --test-ticks N` for scenarios, or
  `--test-save <save> --test-arg test --test-ticks N` for `--added-later` / `--upgrade-from` / `--save`
  migration tests. Optional `--settings` / `--setting` overrides are injected via a generated
  `agent-lab-settings` mod (`settings-final-fixes.lua`). The harness logs `LAB-TEST PASS/FAIL` lines and
  calls `script.finish_test`. `parse_test` needs exit 0, the "Test passed" line, at least one pass and no
  fails, because Factorio exits 0 when the ticks run out without a finish.
- **bench**: `--create` a fixed-seed map (or use `--save`) with the mods off and on, then `--benchmark` both in
  alternating rounds, discarding a warm-up run each time; the delta is the median per-round difference. Pass
  `--verbose` (or hit `--budget-ms`) for per-subsystem breakdowns via `--benchmark-verbose all`. Python callers
  comparing two configs use `benchmark_configs` (balanced AB/BA blocks with dispersion metrics). The anthology
  does the same with `--scenario2map` saves of a scenario and the empty baseline scenario.
- **preview**: `--generate-map-preview` + `--report-quantities` renders a deterministic headless mapgen PNG
  and parses per-prototype entity/resource counts and richness.

The Factorio behaviours this relies on are listed, with the version they were verified on, at the top of
`workbench/test_runner.py`. Re-verify them when bumping `FACTORIO_VERSION` in CI.

## Stable and experimental

| Piece | Status |
|---|---|
| `lab test`, `lab lint`, `lab render`, `lab api`, the harness API (`at`, `check`, `done`, `player`) | stable |
| `lab mod check/audit/inspect/test/bench/preview/new/render/art/agents`, `agent-lab-harness` mod name, `lab-tests/` convention | new in 0.2, may still change |
| `run_mod`, `benchmark_scenario` (Python only) | kept for scripts and overhaul pytest suites |
| Documented Python surface (`common.{ENGINE_API_VERSION,ENGINE_VERSION,PKG_DIR,ART_DIR,is_repo_checkout,skills_dir,install_mode,get_engine_info}`, `test_runner.{Instance,Result,PairedResult,PreviewResult,load_data_stage,run_mod,test_scenario,test_save,benchmark_mod,benchmark_paired,benchmark_configs,generate_map_preview,parse_verbose_timings,top_subsystem_deltas,parse_quantities}`, `validator.{lint_mod,check_sprite_specs,derive_proto_categories,lint_locale_against_dump}`, `audit.{Finding,PrototypeOwnership,resolve_prototype_ownership,audit_static,audit_prototypes,audit_engine,audit_live,audit_all,package_mod}`, `art.pack.{TILE,SHADOW_FLOOR,SHARPEN,parse_footprint,ground_shift,crisp,lua_snippet,lua_snippet_from_info,pack}`, `art.validate.{_has_vanilla_sprites,find_vanilla_entities,validate_sprite_dir,compare_against_vanilla}`, `art.compare.{CompareResult,compare_images,compare_dirs,evaluate_regression_gates}`, `art.wear.{WearProfile,apply_wear}`, `art.parts.{beveled_housing,flanged_pipe,pipe_stub,pipe_stub_transform,vent_grille,bolted_plate,footing_pad}`, `art.render.{render_machine}`) | versioned via `ENGINE_API_VERSION` (currently `4`) for external pytest suites |
| Other `validator`/`test_runner` helpers | internal: callable, but no promise yet |

## Tests

```bash
python3 -m pytest -q                       # everything; engine tests skip without Factorio
python3 -m pytest -q -m "not engine"       # fast, no Factorio
lua5.2 tests/lua/test_guard.lua            # the isolation guard in plain Lua
```

CI runs the fast tests and lint on every push, then the engine tests, every sandbox scenario and the example
mod on the pinned Linux headless server.
