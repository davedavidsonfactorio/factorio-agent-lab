# Factorio Agent Lab

[![CI](https://github.com/davedavidsonfactorio/factorio-agent-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/davedavidsonfactorio/factorio-agent-lab/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/davedavidsonfactorio/factorio-agent-lab)](https://github.com/davedavidsonfactorio/factorio-agent-lab/releases/latest)

A shared lab for **building Factorio 2.1 mods with coding agents**: a reusable workbench (headless test and
UPS runner, Blender sprite pipeline, static checks, agent skills) and a public sandbox of small, playable
scenarios that ship together as one mod.

Every scenario is checked by CI against the real Factorio 2.1 headless server: the mod must load, the
scenario's in-game test must pass, its UPS cost must stay in budget, and its prototypes must carry the
scenario's prefix and leave vanilla and other scenarios alone. No human review until CI is green, and CI is only
the filter: a human still reads the Lua and plays it before merge.

## Scenarios

| Scenario | What it is | Kind |
|---|---|---|
| [One-chunk rush](sandbox/scenarios/one-chunk-rush/) | Your whole factory fits inside one 32x32 chunk. Make 100 electronic circuits, fast. | pure script |
| [Pulse forge](sandbox/scenarios/pulse-forge/) | Anvils that need no power but only work while the pulse is on. Forge 200 items. | custom entity + Blender sprites |

![Pulse forge anvil](sandbox/scenarios/pulse-forge/preview/preview-working.gif)

**Play:** download `factorio-agent-lab_<version>.zip` from [Releases](https://github.com/davedavidsonfactorio/factorio-agent-lab/releases), drop it in your
Factorio `mods` folder (or run `python3 workbench/lab.py install`), then **Play > Scenarios**. Needs Factorio
2.1, base game only. Note that a scenario's custom entities exist in every game while the mod is enabled;
their recipes stay locked outside their scenario.

## Five-minute quickstart (contributors)

Requirements: Python 3.11+, `pip install -r requirements.txt`, Factorio 2.1 (the Steam/standalone game, or the
free [Linux headless server](https://factorio.com/get-download/stable/headless/linux64)). Blender 4.2+ only
for custom art.

```bash
git clone https://github.com/davedavidsonfactorio/factorio-agent-lab && cd factorio-agent-lab
python3 -m pip install -r requirements.txt
python3 workbench/lab.py doctor                # shows which Factorio, luac and Blender it found
python3 workbench/lab.py test --all            # runs every scenario in a throwaway headless Factorio
python3 workbench/lab.py new-scenario my-idea  # then point your agent at AGENTS.md
```

Factorio is found automatically (Steam on macOS/Linux/Windows, `/opt/factorio`, `factorio` on PATH);
otherwise set `FACTORIO_BIN`. Runs never touch your saves or mods.

## What's in the workbench

- `lab.py test`: `--test-scenario` in an isolated instance, parses `LAB-TEST` results, then
  `--scenario2map` + `--benchmark`, alternating with an empty baseline map, for a ms/tick delta that
  survives a busy machine.
- `lab.py lint`: scenario contract, Lua 5.2 traps, locale, asset paths, PNG format/size, PR scope.
- Sprite spec check: headless Factorio never loads sprites, so `lab.py test` checks every sprite in a
  `--dump-data` dump against its PNG (frame counts, sheet sizes, missing files).
- `lab.py render`: runs your Blender script with a camera calibrated against vanilla sprites (45 degree
  ortho, sun from the left) on Cycles with the best GPU backend it finds (OptiX/CUDA/HIP/oneAPI on
  Linux and Windows, Metal on macOS, CPU fallback), then packs sprite sheets, shadow, icon and previews.
- `lab.py api`: query the 2.1 API reference that ships with the game, so agents stop guessing.
- `skills/`: agent skills for the 2.1 API, headless testing and Blender sprites. Usable in any mod.

### Using the workbench on your own mod

From the repo root, pointed at your unpacked mod folder (the key is the `name` from its `info.json`):

```bash
PYTHONPATH=workbench python3 -c '
import test_runner as t
r = t.run_mod({"my-mod": "/path/to/my-mod"}, ticks=600)   # Space Age mod: add disabled=[]
print(r.ok, r.ms_per_tick, r.passes, r.fails, r.reason)'
```

`run_mod` creates a fresh map in a throwaway instance with your mod enabled, fails on load errors, collects
`LAB-TEST PASS <name>` / `LAB-TEST FAIL <name> <detail>` lines your mod logs, and with `ticks` benchmarks that
map (plain ms/tick, no baseline or budget; those are for sandbox scenarios). `t.load_data_stage({...})` loads
the data stage only and returns the `data.raw` dump in `.dump`. Both switch the DLC mods off by default; for a
Space Age mod pass `disabled=[]`.

## Why

To see what humans and agents can invent together when the feedback loop is a real engine instead of vibes.
Each scenario's `NOTES.md` records the agent and model used, what worked and what the agent got wrong. If a
crew forms around this, maybe a bigger community mod comes out of it. If not, it is a fun lab.

Questions and ideas: [Discussions](https://github.com/davedavidsonfactorio/factorio-agent-lab/discussions). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).
Security: [SECURITY.md](SECURITY.md). MIT licensed.

Unofficial community project, not affiliated with or endorsed by Wube Software. Factorio is a trademark of
Wube Software Ltd.
