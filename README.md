# Factorio Agent Lab

[![CI](https://github.com/davedavidsonfactorio/factorio-agent-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/davedavidsonfactorio/factorio-agent-lab/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/davedavidsonfactorio/factorio-agent-lab)](https://github.com/davedavidsonfactorio/factorio-agent-lab/releases/latest)

**An engine for building Factorio 2.1 mods with your coding agent.** Your agent writes the mod; the real game
checks it: the mod loads, its in-game tests pass, its UPS cost stays in budget, its sprites match their
sheets. Plus the 2.1 API reference and agent skills, so the agent stops writing 1.1 code.

```bash
# Install via pipx / uv / pip (or clone + add bin/ to PATH)
pipx install git+https://github.com/davedavidsonfactorio/factorio-agent-lab.git
lab skills install                     # installs bundled 2.1 agent skills (~/.agents/skills)

lab doctor                             # which Factorio, luac, skills, and Blender it found
lab mod new my-mod                     # or point it at your existing mod folder
lab mod check my-mod --strict --locale # lints Lua, loads headless, checks sprites, unused fields, locale
lab mod audit my-mod                   # best-practices audit (static, proto, engine, live GUI; --summary/--sarif)
lab mod audit my-mod package           # validates release metadata and builds a clean Mod Portal zip
lab mod inspect my-mod                 # diff your data.raw prototypes against vanilla (or inspect one type/name)
lab mod test my-mod                    # runs in-game test scenarios and migration/upgrade/save tests
lab mod bench my-mod --budget-ms 1.0   # UPS cost over vanilla (+ subsystem breakdown on --verbose or budget fail)
lab mod preview my-mod --quantities iron-ore,copper-ore  # headless mapgen PNG preview + resource counts
```

Runs never touch your saves or mods. Needs Python 3.11+ and Factorio 2.1: the Steam/standalone game, or the
free [Linux headless server](https://factorio.com/get-download/stable/headless/linux64) (base game only).
Factorio is found automatically (Steam on macOS/Linux/Windows, `/opt/factorio`, `factorio` on PATH); otherwise
set `FACTORIO_BIN`. Blender 4.2+ only for custom art. Same checks in GitHub Actions:
`uses: davedavidsonfactorio/factorio-agent-lab@main` ([docs/your-mod.md](docs/your-mod.md#in-ci-github-actions)).

## Two ways in

- **Build your mod on it.** Start at [docs/your-mod.md](docs/your-mod.md), and paste the block from
  `lab mod new` into your mod's AGENTS.md so your agent knows the loop. [examples/hello-mod](examples/hello-mod)
  is the smallest mod that uses it.
- **Improve the engine.** [ARCHITECTURE.md](ARCHITECTURE.md) maps the code;
  [CONTRIBUTING.md](CONTRIBUTING.md#improving-the-engine) lists good first changes. Ideas for checks, skills,
  the art pipeline or integrations (live game state, other agents) are welcome in Discussions.

## What the engine does

- **`lab mod check`**: info.json, Lua 5.2 and 2.x API traps in every file, locale syntax, then a headless
  data-stage load with `--check-unused-prototype-data` (catches misspelled or removed 1.1/2.0 prototype keys)
  and a sprite spec check against every PNG (missing files, frame counts, sheet sizes).
- **`lab mod audit`**: deep Factorio 2.1 best-practices audit (`all|static|proto|engine|live`) covering
  desync/lifecycle checks, `changelog.txt`, resolved prototypes (locale, shared tile layers, icons, recipes,
  fluid boxes, spoilage, tech reachability), engine-native diagnostics, live headless player GUI +
  `on_configuration_changed` + `request_translations()`, plus clean Mod Portal zip packaging (`package`).
- **`lab mod inspect`**: dumps resolved `data.raw` after all data stages; lists every prototype your mod added,
  modified or removed vs vanilla, inspects any `type/name`, or diffs one prototype against another (`--diff`).
- **`lab mod test`**: runs test scenarios (`--test-scenario`) and migration/upgrade/save tests (`--test-save`,
  `--added-later`, `--upgrade-from DIR`, `--save FILE`) with `--settings` overrides and the in-game harness
  (`t.at`, `t.after`, `t.wait_until`, `t.check`, `t.eq`, `t.near`, `t.done`). A test that never finishes or
  asserts nothing fails.
- **`lab mod bench`**: the same fixed-seed fresh map (or an existing `--save`) with and without your mod,
  benchmarked in alternating rounds, so the ms/tick delta survives a busy machine. Pass `--verbose` (or hit
  `--budget-ms`) for per-subsystem timing deltas (`scriptUpdate`, `entityUpdate`, etc.).
- **`lab mod preview`**: renders a deterministic headless mapgen PNG (`--generate-map-preview`, data-stage
  `autoplace` only; `control.lua` `on_init` terrain/map edits are not run) and reports entity/resource
  quantities (`--quantities`). `lab doctor` and `lab mod check|audit|inspect|test|bench|preview` support `--json`.
- **`lab mod render` & `lab mod art`**: runs your Blender script with a camera calibrated against vanilla
  sprites (45 degree ortho, sun from the left) on Cycles with the best GPU backend it finds, then packs
  sprite sheets, shadow, icon and previews; `lab mod art validate|compare|diff` validates sprite hygiene,
  composites vanilla comparisons, and gates pixel-level visual regressions.
- **`lab skills`**: discovers, inspects, and crash-safely installs bundled agent skills (`lab skills path|list|install`).
- **`lab api`**: queries the 2.1 API reference that ships with the game, so agents stop guessing.
- **GitHub Action (`action.yml`)**: drop-in CI for any base-game mod (caches headless Factorio, runs check,
  optional audit, test, optional migration check and UPS budget, posts `$GITHUB_STEP_SUMMARY`).
- **[skills/](skills/)**: agent skills for the 2.1 API, headless testing, mod auditing, and Blender sprites.

## The showcase: playable scenarios

Small scenarios built on the engine, shipped together as one mod. Each `NOTES.md` records the agent and model
used, what worked and what the agent got wrong. They are also the engine's proving ground: every change to the
engine re-tests all of them in CI against the real Factorio 2.1 headless server.

| Scenario | What it is | Kind |
|---|---|---|
| [One-chunk rush](sandbox/scenarios/one-chunk-rush/) | Your whole factory fits inside one 32x32 chunk. Make 100 electronic circuits, fast. | pure script |
| [Pulse forge](sandbox/scenarios/pulse-forge/) | Anvils that need no power but only work while the pulse is on. Forge 200 items. | custom entity + Blender sprites |
| [Ember kiln](sandbox/scenarios/ember-kiln/) | Burner kilns that gain speed and productivity as they heat up, or lock out at 100%. Place beside water to hold the sweet spot. Smelt 250 items. | custom entity + Blender sprites |

![Pulse forge anvil](sandbox/scenarios/pulse-forge/preview/preview-working.gif)
![Ember kiln hearth](sandbox/scenarios/ember-kiln/preview/preview-working.gif)

**Play:** download `factorio-agent-lab_<version>.zip` from [Releases](https://github.com/davedavidsonfactorio/factorio-agent-lab/releases), drop it in your
Factorio `mods` folder (or run `lab install`), then **Play > Scenarios**. Needs Factorio 2.1, base game only.
A scenario's custom entities exist in every game while the mod is enabled; their recipes stay locked outside
their scenario.

**Add one:** `lab new-scenario my-idea`, then point your agent at [AGENTS.md](AGENTS.md). Scenario PRs are
checked by CI (load, in-game test, UPS budget, prototype isolation), and a human still reads the Lua and plays
it before merge.

## Why

To see what humans and agents can invent together when the feedback loop is a real engine instead of vibes.
If a crew forms around this, maybe a bigger community mod comes out of it. If not, it is a fun lab.

Questions and ideas: [Discussions](https://github.com/davedavidsonfactorio/factorio-agent-lab/discussions). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).
Security: [SECURITY.md](SECURITY.md). MIT licensed.

Unofficial community project, not affiliated with or endorsed by Wube Software. Factorio is a trademark of
Wube Software Ltd.
