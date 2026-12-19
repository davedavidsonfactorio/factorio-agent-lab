"""Minimal deterministic headless Blender smoke fixture for CPU Cycles CI."""
import os
import sys

import bpy

import camera
import materials as M
import parts
import render
from wear import WearProfile

out_dir = sys.argv[sys.argv.index("--") + 1]
quick = "--quick" in sys.argv

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
root, _ = camera.setup(scene, tiles=3.0, px_per_tile=64, samples=4, gpu=False)

body_mat = M.alloy("smoke_alloy", wear=WearProfile(edge_wear=0.3, grime=0.2, seed=7))
glow_mat, glow_bsdf = M.glow("smoke_glow", M.PALETTE["led_teal"], strength=0.0)
ground_mat = M.stone("smoke_ground")

body = parts.beveled_housing(scene, root, "body", body_mat, size=(1.1, 1.1, 0.8), location=(0.0, 0.0, 0.45), bevel=0.04)
plinth = parts.footing_pad(scene, root, "plinth", M.steel("smoke_steel"), footprint=(1.4, 1.4), height=0.1, margin=0.05)
strip = M.mesh_obj(
    scene, root, bpy.ops.mesh.primitive_cube_add, "strip", glow_mat,
    smooth=False, size=1.0, location=(0.0, -0.56, 0.48),
)
strip.scale = (0.55, 0.06, 0.14)
ground = M.shadow_catcher(scene, root, ground_mat, size=12.0)

model = [body, plinth, strip]


def set_frame(phase, working=False):
    glow_bsdf.inputs["Emission Strength"].default_value = (2.0 + 3.0 * phase) if working else 0.0


os.makedirs(out_dir, exist_ok=True)
render.render_machine(
    scene,
    out_dir,
    model,
    ground,
    set_frame=set_frame,
    frames=2,
    quick=quick,
)
