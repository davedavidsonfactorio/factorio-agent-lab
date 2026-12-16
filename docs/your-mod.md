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

lab mod check .        # static checks + loads the mod in headless Factorio + checks every sprite spec
lab mod test .         # runs every test scenario (lab-tests/<name>/, scenarios/<name>/test.lua)
lab mod bench .        # UPS cost over the same map without this mod (add --budget-ms 1.0 to enforce)
lab api search <term>  # the 2.1 API reference that ships with the game: check before you call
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
5. Art, optional: `lab mod render my-mod art/thing.py --footprint 2x2 --quick --emit-lua`, look at
   `my-mod/lab-preview/contact.png`, paste the printed Lua. See `skills/blender-sprites`.

When you zip the mod for the portal, leave out `lab-tests/`, `lab-preview/` and `art/`: Factorio ignores them,
but they make the download bigger.

## Options you will want

- `--with ../other-mod`: enable another mod alongside (a dependency, or a companion test mod); repeatable.
- `--space-age`: load the DLC mods too. Local only: the free headless server CI uses is base game only.
- `lab mod test my-mod --only smoke --keep`: one test, and keep the throwaway instance for its log.
- `--summary "$GITHUB_STEP_SUMMARY"` on `mod test` and `mod bench`: a markdown table for CI.

## In CI (GitHub Actions)

Copy the engine job from this repo's [ci.yml](../.github/workflows/ci.yml): it caches the free headless server
and sets `FACTORIO_BIN`. Then clone the engine and run the same commands:

```yaml
      - run: git clone --depth 1 https://github.com/davedavidsonfactorio/factorio-agent-lab "$HOME/lab"
      - run: pip install -r "$HOME/lab/requirements.txt"
      - run: |
          "$HOME/lab/bin/lab" mod check .
          "$HOME/lab/bin/lab" mod test . --summary "$GITHUB_STEP_SUMMARY"
          "$HOME/lab/bin/lab" mod bench . --budget-ms 1.0 --summary "$GITHUB_STEP_SUMMARY"
```

There is no reusable action yet. The commands may still change, so pin a commit with `git checkout <sha>`.

## What it does not do yet

- Test adding your mod to an existing save (migrations), or pass settings into a test run.
- Load a save you made in the game as a test map.
- Tell you whether the mod is fun. A human still has to play it.

Ideas and friction reports are welcome: open an issue with the "Tried it on my mod" template.
