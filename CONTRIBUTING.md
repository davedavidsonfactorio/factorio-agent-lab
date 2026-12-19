# Contributing

Two ways to help: improve the engine, or build things on it (your own mod, or a sandbox scenario). Using it
on your own mod and telling us what it missed is a contribution too: open an issue with the "Tried it on my
mod" template.

## Adding a scenario

1. `lab new-scenario <slug>` (lowercase kebab-case, max 32 chars).
2. Build it with your agent of choice; point it at [AGENTS.md](AGENTS.md).
3. Aim for something playable in 10 to 30 minutes with one clear twist.
4. `lab lint <slug>` and `lab test <slug>` must pass locally.
5. Fill in `NOTES.md` honestly: agent and model, how you worked, what broke, what surprised you.
6. Open a PR that touches only `sandbox/scenarios/<slug>/`. CI runs the same checks on Linux headless
   Factorio and posts results (and UPS numbers) in the run summary.

### scenario.json

```json
{
  "title": "Shown in Play > Scenarios (max 60 chars)",
  "author": "your GitHub handle",
  "summary": "One or two sentences players see.",
  "test_ticks": 600,
  "ups_budget_ms": 2.0,
  "agent": "agent and model used",
  "multiplayer": false
}
```

`test_ticks` (max 18000) is how long the test may run before it counts as never finishing.
`ups_budget_ms` (max 5.0) is the allowed ms/tick over an empty map.

### Custom entities and art

Optional. Put prototypes in `prototypes.lua` (additive only, `<slug>-` names, recipes `enabled = false`),
the Blender script in `art/`, and render with `lab render <slug> art/<thing>.py`.
Commit the packed PNGs in `graphics/` and small previews (< 1 MB each) in `preview/`. CI does not run Blender.
Prototype locale goes in `locale/<lang>/prototypes.cfg`; scenario strings in any other `.cfg`.

## Improving the engine

Start with [ARCHITECTURE.md](ARCHITECTURE.md). Engine PRs are separate from scenario PRs. Run
`python3 -m pytest -q` (engine tests need Factorio) and `lua5.2 tests/lua/test_guard.lua`. Changes to
`src/`, `workbench/`, `sandbox/mod/`, `examples/`, `bin/`, `.github/workflows/`, `tests/`, `pyproject.toml`,
or `action.yml` re-test every scenario and run the composite action (check, audit, test, migration smoke
check, UPS budget) on `examples/hello-mod` in CI.

Rules of thumb:

- A feature that helps a mod author belongs in the engine (`lab mod ...`); the sandbox calls it with its own
  arguments.
- Verify Factorio behaviour against the real binary and write down the version, like the notes at the top of
  `src/factorio_agent_lab/test_runner.py`. Training data about Factorio is mostly 1.1 and 2.0.
- Every new check gets a test that fails without it.

Good first changes (check open [`engine` issues](https://github.com/davedavidsonfactorio/factorio-agent-lab/labels/engine) and comment before you start, so two people do not build the same one):

- Windows CI & runtime verification (`windows-latest` unit-test job, `lab.exe`, `luac5.2`, symlink fallback, Steam/Blender discovery).
- Follow the `require()` graph in `audit static` so control-stage Lua outside `scripts/` is checked without scanning `prototypes/` or test harnesses.
- Auto-resolve local mod dependencies from `info.json` for `lab mod check|test|audit`.
- Live game-state companion hook (RCON or `flma`-style integration) to pair live inspection with headless verification.
- Expand `lab mod audit` edge-case coverage from real-world Factorio 2.1 mods (generic synthetic tests for every new rule or false-positive fix).

### The sandbox host mod

What the guard does and does not promise: all scenarios' `prototypes.lua` run in one Lua state, so the
guard catches mistakes and casual bypasses (edits to existing prototypes, metatables, a swapped `data.raw`,
shadowed globals), not a determined attacker. Maintainers still read every contributed Lua file before merging.

## Conduct

Be kind, credit others' work, and keep scenarios free of other people's IP. Agent-written code is welcome;
untested code is not.
