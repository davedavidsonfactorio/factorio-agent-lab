"""Pulse forge anvil: a 2x2 forge whose hot core glows and whose hammer drops on each pulse.

Render + pack into ../graphics (from the repo root):
  python3 workbench/lab.py render pulse-forge art/anvil.py --footprint 2x2 [--quick]
Direct: blender -b -P art/anvil.py -- <out_dir> [--quick]   (with workbench/art on PYTHONPATH)
"""
import math
import os
import sys

import bpy

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "workbench", "art"))
import camera  # noqa: E402
import materials as M  # noqa: E402
import render as R  # noqa: E402

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = os.path.abspath(argv[0] if argv else "build/renders/pulse-forge-anvil")
QUICK = "--quick" in argv

TILES = 6.0           # 2x2 footprint, ~1.5 tiles tall: shadow (~0.9 x height) stays inside the canvas
PX_PER_TILE = 64 * 2  # render at 2x; pack.py downscales to 64 px/tile (scale = 0.5 in game)
FRAMES = 16

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
root, _ = camera.setup(scene, TILES, PX_PER_TILE, samples=16 if QUICK else 64)

ALLOY = M.alloy()
STEEL = M.steel()
STONE = M.stone()
RUST = M.rust()
CORE, CORE_BSDF = M.glow("core", M.PALETTE["hot_orange"], strength=0.3)
LED, LED_BSDF = M.glow("led", M.PALETTE["led_amber"], strength=0.2)

model = []


def add(op, name, mat, **kw):
    obj = M.mesh_obj(scene, root, op, name, mat, **kw)
    model.append(obj)
    return obj


# Stone plinth filling the 2x2 footprint.
plinth = add(bpy.ops.mesh.primitive_cube_add, "plinth", STONE, size=1, location=(0, 0, 0.18))
plinth.scale = (1.85, 1.85, 0.36)
M.add_mods(plinth, bevel=0.05)

# Alloy firebox with a glowing mouth facing the camera.
box = add(bpy.ops.mesh.primitive_cube_add, "firebox", ALLOY, size=1, location=(-0.25, 0.15, 0.62))
box.scale = (1.0, 1.0, 0.55)
M.add_mods(box, bevel=0.06)
mouth = add(bpy.ops.mesh.primitive_cube_add, "mouth", CORE, size=1, location=(-0.25, -0.36, 0.58))
mouth.scale = (0.55, 0.04, 0.25)

# Anvil block on the right with a horn.
anvil = add(bpy.ops.mesh.primitive_cube_add, "anvil", STEEL, size=1, location=(0.55, -0.2, 0.55))
anvil.scale = (0.5, 0.35, 0.38)
M.add_mods(anvil, bevel=0.04)
horn = add(bpy.ops.mesh.primitive_cone_add, "horn", STEEL, vertices=24, radius1=0.16, radius2=0.02, depth=0.45,
           location=(0.55, -0.55, 0.62), rotation=(math.radians(90), 0, 0))
billet = add(bpy.ops.mesh.primitive_cube_add, "billet", CORE, size=1, location=(0.55, -0.2, 0.78))
billet.scale = (0.3, 0.12, 0.08)

# Chimney with rust bands, the asymmetric silhouette cue.
chimney = add(bpy.ops.mesh.primitive_cylinder_add, "chimney", ALLOY, vertices=24, radius=0.17, depth=1.0,
              location=(-0.55, 0.55, 1.25))
band = add(bpy.ops.mesh.primitive_cylinder_add, "band", RUST, vertices=24, radius=0.19, depth=0.08,
           location=(-0.55, 0.55, 1.55))

# Hammer: a post on the back with an arm reaching over the anvil.
post = add(bpy.ops.mesh.primitive_cylinder_add, "post", STEEL, vertices=16, radius=0.07, depth=1.2,
           location=(0.55, 0.55, 0.95))
arm = add(bpy.ops.mesh.primitive_cube_add, "arm", ALLOY, size=1, location=(0.55, 0.17, 1.45))
arm.scale = (0.12, 0.8, 0.1)
head = add(bpy.ops.mesh.primitive_cube_add, "head", STEEL, size=1, location=(0.55, -0.2, 1.3))
head.scale = (0.26, 0.26, 0.22)
M.add_mods(head, bevel=0.03)

led = add(bpy.ops.mesh.primitive_uv_sphere_add, "led", LED, radius=0.06, location=(-0.75, -0.36, 0.95))

ground = M.shadow_catcher(scene, root, STONE)
HEAD_Z, ARM_Z = head.location.z, arm.location.z


def set_frame(t: float, working: bool) -> None:
    # One hammer blow per loop: lifted, then a quick drop at t ~ 0.5, glow peaking on impact.
    if working:
        lift = 0.5 + 0.5 * math.cos(2 * math.pi * t)
        heat = 0.5 + 0.5 * math.cos(2 * math.pi * (t - 0.5))
    else:
        lift, heat = 1.0, 0.0
    drop = 0.3 * (1.0 - lift)
    head.location.z = HEAD_Z - drop
    arm.location.z = ARM_Z - drop
    CORE_BSDF.inputs["Emission Strength"].default_value = (1.5 + 4.0 * heat) if working else 0.3
    LED_BSDF.inputs["Emission Strength"].default_value = 3.0 if working else 0.2


R.render_machine(scene, OUT, model, ground, set_frame=set_frame, frames=FRAMES, quick=QUICK)
print("DONE", OUT)
