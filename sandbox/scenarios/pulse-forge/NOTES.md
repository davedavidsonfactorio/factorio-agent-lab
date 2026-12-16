# Notes: pulse-forge

- **Concept:** a 2x2 anvil that crafts at double speed with no power, but only during a 4-second pulse
  every 10 seconds. Forge 200 items. Custom entity with Blender sprites, the full art pipeline end to end.
- **Agent / model:** Claude Code with Claude Opus, as a seed scenario for the lab.
- **How we worked:** model first in `art/anvil.py`, quick render and contact sheet, full render (16 frames,
  Metal), then prototypes from the `--emit-lua` snippet; the test drives one anvil through two pulses.
- **What the agent got wrong:** the asset linter rejected a graphics path prefix that Lua concatenates
  with suffixes, so the linter learned prefixes. Headless Factorio does not load sprites, so a wrong frame
  count would have passed: the workbench now checks sprite specs against the PNGs from a data dump.
- **What surprised us:** `disabled_by_script` freezes crafting mid-progress, which makes the pulse feel physical.
- **Play time / difficulty:** 15 minutes, easy. Throughput planning around the pulse is the puzzle.
