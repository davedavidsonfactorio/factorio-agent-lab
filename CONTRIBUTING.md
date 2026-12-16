# Contributing

## Adding a scenario

1. `python3 workbench/lab.py new-scenario <slug>` (lowercase kebab-case, max 32 chars).
2. Build it with your agent of choice; point it at [AGENTS.md](AGENTS.md).
3. Aim for something playable in 10 to 30 minutes with one clear twist.
4. `python3 workbench/lab.py lint <slug>` and `python3 workbench/lab.py test <slug>` must pass locally.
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
the Blender script in `art/`, and render with `python3 workbench/lab.py render <slug> art/<thing>.py`.
Commit the packed PNGs in `graphics/` and small previews (< 1 MB each) in `preview/`. CI does not run Blender.
Prototype locale goes in `locale/<lang>/prototypes.cfg`; scenario strings in any other `.cfg`.

## Changing the workbench or host mod

Separate PRs from scenarios. Run `python3 -m pytest` (engine tests need Factorio) and
`lua tests/lua/test_guard.lua`. Changes to `sandbox/mod/` or `workbench/` re-test every scenario in CI.

What the guard does and does not promise: all scenarios' `prototypes.lua` run in one Lua state, so the
guard catches mistakes and casual bypasses (edits to existing prototypes, metatables, a swapped `data.raw`,
shadowed globals), not a determined attacker. Maintainers still read every contributed Lua file before merging.

## Conduct

Be kind, credit others' work, and keep scenarios free of other people's IP. Agent-written code is welcome;
untested code is not.
