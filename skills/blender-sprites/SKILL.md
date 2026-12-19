---
name: blender-sprites
description: Scripted Blender sprite pipeline for Factorio entities (calibrated camera, lighting, materials, packing, previews, GPU backends). Use when creating or changing art/*.py scripts, rendering, or wiring sprites into prototypes.
---

# Blender sprites

Art is a Python script run by Blender, so anyone can re-render or remix it. Start from
`sandbox/scenarios/pulse-forge/art/anvil.py` in the engine checkout. `lab` is the engine CLI (`bin/lab` there).

## Render and pack

```bash
# your own mod: sheets into my-mod/graphics/, previews into my-mod/lab-preview/
lab mod render my-mod art/<thing>.py --footprint 2x2 --quick --validate --emit-lua
# pack, validate, or compare an existing render/graphics folder against vanilla (64 + 32 px/tile)
lab mod art pack <render_dir> <gfx_dir> <preview_dir> --name <thing> --footprint 3x3 --sharpen 0.6 --validate
lab mod art validate <gfx_dir> <thing>
lab mod art compare <gfx_dir> <thing> --out <preview_dir>/<thing>-compare.png --footprint 3x3
lab mod art diff <before> <after> --out <diff_dir> --max-rmse 0.5   # pixel-level visual regression gate (also: lab mod art-compare)
# a sandbox scenario: sheets into sandbox/scenarios/<slug>/graphics/, previews into .../preview/
lab render <slug> art/<thing>.py --name <slug>-<thing> --footprint 2x2 --quick --validate --emit-lua
# look at contact.png in the preview folder, iterate, then the full render without --quick
```

It runs `blender -b -P art/<thing>.py -- <out_dir> [--quick]`, which writes `idle.png`, `working_NN.png`,
`shadow.png`, and optional synchronized `glow.png` / `glow_NN.png` / `glow_working_NN.png` / `tint.png` /
`tint_NN.png` passes at 2x, then packs `graphics/<name>-{idle,working,shadow,icon,...}.png`, `info.lua`
(for own mods; omitted for sandbox scenarios where `graphics/` is PNG-only), and
`preview/{preview-idle.png,preview-working.gif,contact.png}`. Pass `--sharpen [AMT]` for alpha-aware post-downscale
sharpening, `--shadow-boost F` to scale shadow opacity, `--validate` to enforce RGBA/even-dim/edge-clip/grid rules,
and `--emit-lua` to print a `graphics_set` snippet.

## Camera and light contract (workbench/art/camera.json)

- Plain 45 degree orthographic camera, no depth stretch (`square_ground: false`). Calibrated against vanilla
  assembling-machine-2 and wooden chest; `python3 workbench/art/calibrate.py` redoes the comparison sheet.
- Sun `[1, 0, -1.1]`, energy 3.2: light from the left, shadows fall straight right, about 0.9x object height.
- 1 Blender unit = 1 tile. Render at 128 px/tile; packing halves it to 64 px/tile, drawn with `scale = 0.5`.
- Canvas (`TILES`) must hold the shadow: about `footprint + 2 * ceil(0.91 * height) + 1` tiles.
- Model centred on the origin, sitting on z = 0; parent everything to the `root` from `camera.setup`.

## Making it read well at 64 px/tile

- Fill the footprint and stand tall (vanilla machines are 1.3 to 2.2 tiles high). Flat models look tiny.
- One asymmetric feature (chimney, pipe, arm) so the silhouette is recognisable.
- Working animation: 16 frames, seamless loop over `t in [0, 1)`; visible motion or a pulsing glow.
- Materials: `art/materials.py` (ceramic, alloy, steel, stone, rust, glass, glow), optional procedural wear/grime
  via `art/wear.py` (`WearProfile`, `apply_wear`, `M.alloy(..., wear=WearProfile(...))`), and reusable mechanical
  primitives in `art/parts.py` (`beveled_housing`, `flanged_pipe`, `pipe_stub`, `vent_grille`, `bolted_plate`, `footing_pad`).

## GPU

`workbench/art/cycles_gpu.py` picks OptiX, then CUDA, HIP, oneAPI on Linux/Windows and Metal on macOS, with only
GPU devices enabled; otherwise CPU. `camera.setup()` enables `persistent_data=True` (keeps BVH/textures in VRAM
across animation frames), `RGB_ALBEDO_NORMAL` denoising, and trimmed diffuse/glossy bounces (`diffuse_bounces = 2`,
`glossy_bounces = 2`, keeping `max_bounces = 8`, `transmission_bounces = 8`, `transparent_max_bounces = 8` for
glass/alpha). The render log prints `cycles device: <name>` and elapsed time. Force one with
`LAB_CYCLES_DEVICE=CPU` (or `OPTIX`, `CUDA`, ...).

## Wiring into prototypes

- Paths: `__<your-mod>__/graphics/...` (what `--emit-lua` prints). Sandbox scenarios:
  `__factorio-agent-lab__/scenarios/<slug>/graphics/...` only.
- Idle layers need `repeat_count = <frames>` to match the working animation.
- Shadow layers get `draw_as_shadow = true`.
- `lab mod art validate <gfx_dir> <name>` checks RGBA mode, even dimensions (`scale = 0.5`), non-empty alpha,
  canvas-edge clipping on idle/shadow/working/auxiliary frames, 64x64 RGBA icon, and exact sheet grid alignment.
- `lab mod art compare <gfx_dir> <name> --out compare.png` composites `<name>` next to vanilla reference entities
  at both 64 px/tile (HR) and 32 px/tile (in-game 1x). Vanilla discovery (`validate.find_vanilla_entities`) skips
  headless Factorio's empty `data/base/graphics/entity` directory and falls through to Steam installs or
  `$FACTORIO_VANILLA_ENT`.
- `lab mod check` (and `lab test` for scenarios) checks every sprite spec against its PNG via a data dump;
  headless Factorio itself never does.
