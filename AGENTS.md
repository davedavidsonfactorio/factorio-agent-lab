# AGENTS.md

You are working in **Factorio Agent Lab**: an engine for building Factorio 2.1 mods with coding agents
(`workbench/`, `bin/lab`), plus a sandbox of small scenarios that ship together as one mod and serve as its
showcase and proving ground. Humans and agents both read this file. Keep it short.

Three kinds of work happen here; pick the one you are doing:

- **Building someone's own mod with the engine**: that mod's repo is the place, not this one. Follow
  [docs/your-mod.md](docs/your-mod.md): `lab mod check|audit|inspect|test|bench|preview <dir>`.
- **Adding a sandbox scenario**: the loop below.
- **Changing the engine**: read [ARCHITECTURE.md](ARCHITECTURE.md); run `python3 -m pytest -q` and
  `lab test --all`; keep `examples/hello-mod` passing.

## The scenario loop

```bash
python3 workbench/lab.py new-scenario my-idea          # copy the template
# edit sandbox/scenarios/my-idea/{scenario.json,control.lua,test.lua,NOTES.md}
python3 workbench/lab.py lint my-idea                  # static checks, < 1 s
python3 workbench/lab.py test my-idea                  # real headless Factorio: tests + UPS delta
python3 workbench/lab.py install                       # play it: Play > Scenarios
```

Optional custom entity with Blender art: `prototypes.lua` + `art/<thing>.py`, then
`python3 workbench/lab.py render my-idea art/<thing>.py --footprint 2x2 --emit-lua` (see `skills/blender-sprites`).

## Rules that CI enforces

- A scenario PR touches **only** `sandbox/scenarios/<slug>/`. One scenario per PR.
- Slug: `^[a-z0-9][a-z0-9-]{1,31}$`. Required: `scenario.json`, `control.lua`, `test.lua`, `NOTES.md`.
- `control.lua` ends with `if script.test_arg == "test" then require("test") end`.
- `test.lua` asserts real game state with `t.check(...)` and calls `t.done()`; a test that never finishes fails.
- `prototypes.lua` may only **add**: names start with `<slug>-`, graphics stay in your folder, recipes start
  `enabled = false` (enable them in `control.lua`), no technologies, no autoplace, no global UI or audio
  types (shortcuts, custom inputs, tips, item groups, ambient sounds, achievements, fonts, controllers,
  qualities), no metatables, no edits to anything existing. Each prototype's `name` matches its key.
  The host mod's guard refuses to load otherwise. Every scenario's prototypes load in every game, so stay small.
- `locale/<lang>/prototypes.cfg` is merged mod-wide: every key starts with `<slug>-`, no `[mod-name]` sections.
- Fill in `scenario.json` `author`, `agent` and `summary`; lint rejects the template's placeholders.
- Files outside `graphics/` stay under 1 MB each (no `.blend` files or saves in git).
- UPS: cost over an empty map must stay under `ups_budget_ms` (default 2.0 ms/tick), measured as the median
  difference over alternating baseline and scenario runs.
- `graphics/` holds packed RGBA PNGs (<= 4096 px, 10 MB per scenario) and needs the `art/*.py` that made them.
- Factorio runs Lua 5.2: no `//`, bitwise operators, `os`/`io`, `global` (it is `storage`). Sandbox style on top:
  no `goto`, and `game.create_random_generator()` instead of `math.random`.

## Before you write Factorio code

Do not trust memory of Factorio 1.1/2.0 APIs. Check the 2.1 reference that ships with the game:

```bash
python3 workbench/lab.py api class LuaEntity disabled_by_script
python3 workbench/lab.py api proto assembling-machine --filter graphics
python3 workbench/lab.py api vanilla assembling-machine-2 --lines 60
python3 workbench/lab.py api search finish_test
```

Skills: `skills/factorio-2-1-api` (API traps), `skills/headless-testing` (writing tests, reading failures),
`skills/mod-audit` (best-practices audit and Mod Portal packaging), `skills/blender-sprites` (camera, lighting, packing).

## Done means

`lab.py lint` and `lab.py test <slug>` pass, `NOTES.md` says what the agent did well and badly, and for art you
looked at `preview/contact.png`. Never claim a pass you did not see in the output. Then open a pull request
from a fork or branch, never a push to `main`. A scenario PR touches only `sandbox/scenarios/<slug>/`; CI must
be green before a maintainer reviews it.

## Repo map

- `src/factorio_agent_lab/`: the installable engine package (`lab.py` + `cli/`, `audit/`, `test_runner.py`,
  `validator.py`, `own_mod.py`, `api.py`, `art/`, `harness/`, `baseline/`). Details in ARCHITECTURE.md.
- `workbench/`: thin compatibility shims forwarding to `src/factorio_agent_lab/` for sibling-clone callers.
- `pyproject.toml`: Hatchling package metadata (`lab` console script, bundles `skills/`).
- `bin/lab`: runs the engine CLI from a repo checkout.
- `examples/hello-mod/`: the smallest mod built on the engine.
- `sandbox/mod/`: anthology host mod (`data.lua`, `lib/guard.lua`). Changes here affect every scenario.
- `sandbox/scenarios/`: one folder per scenario; `_template` is the starter.
- `tests/`: `python3 -m pytest` (engine tests skip without Factorio; `lua tests/lua/test_guard.lua`).
