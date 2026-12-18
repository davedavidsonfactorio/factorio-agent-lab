"""Ember kiln hearth: a 3x3 steel-jacketed refractory furnace with a back-left smokestack,
copper quench-cooling tank, glowing top vent crown, and reciprocating front-right bellows.

Render + pack into ../graphics (from the repo root):
  python3 workbench/lab.py render ember-kiln art/hearth.py --name ember-kiln-hearth --footprint 3x3 [--quick] --emit-lua
Direct: blender -b -P art/hearth.py -- <out_dir> [--quick]   (with workbench/art on PYTHONPATH)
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
OUT = os.path.abspath(argv[0] if argv else "build/renders/ember-kiln-hearth")
QUICK = "--quick" in argv

TILES = 7.0           # 3x3 footprint, ~2.15 tiles tall: 448 px frame (8x2 sheet = 3584x896 <= 4096)
PX_PER_TILE = 64 * 2  # render at 2x; pack.py downscales to 64 px/tile (scale = 0.5 in game)
FRAMES = 16

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
root, _ = camera.setup(scene, TILES, PX_PER_TILE, samples=16 if QUICK else 64)


def make_copper(name="kiln_copper"):
    m, nt, b = M._principled(name)
    c0 = (0.40, 0.18, 0.07, 1.0)
    c1 = (0.74, 0.37, 0.16, 1.0)
    M._ao_noise_color(nt, b, c0, c1, scale=12.0, detail=7.0, ao_dist=0.25, ao_fac=0.75)
    M._set_in(b, "Metallic", 0.88)
    M._set_in(b, "Roughness", 0.32)
    return m


def make_brick_ceramic(name="kiln_brick"):
    m, nt, b = M._principled(name)
    c0 = (0.28, 0.21, 0.17, 1.0)
    c1 = (0.46, 0.37, 0.30, 1.0)
    n = M._ao_noise_color(nt, b, c0, c1, scale=11.0, detail=9.0, ao_dist=0.35, ao_fac=0.82)
    M._set_in(b, "Roughness", 0.72)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.28
    nt.links.new(n.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return m


STONE = M.stone()
ALLOY = M.alloy()
STEEL = M.steel()
RUST = M.rust()
BRICK = make_brick_ceramic()
COPPER = make_copper()
EMBER, EMBER_BSDF = M.glow("ember_core", M.PALETTE["hot_orange"], strength=0.3)
VENT_GLOW, VENT_BSDF = M.glow("vent_ember", (1.0, 0.32, 0.06, 1.0), strength=0.2)
COOL, COOL_BSDF = M.glow("coolant_glow", M.PALETTE["led_teal"], strength=0.35)
LED, LED_BSDF = M.glow("status_led", M.PALETTE["led_amber"], strength=0.25)

model = []


def add(op, name, mat, smooth=True, **kw):
    obj = M.mesh_obj(scene, root, op, name, mat, smooth=smooth, **kw)
    model.append(obj)
    return obj


# --- 1. Heavy stepped stone plinth & corner anchor lugs (fills 3x3 footprint) ---
plinth = add(bpy.ops.mesh.primitive_cube_add, "plinth", STONE, size=1, location=(0.0, 0.0, 0.11))
plinth.scale = (2.82, 2.82, 0.22)
M.add_mods(plinth, bevel=0.05)

deck = add(bpy.ops.mesh.primitive_cube_add, "deck", ALLOY, size=1, location=(0.0, 0.0, 0.25))
deck.scale = (2.54, 2.54, 0.10)
M.add_mods(deck, bevel=0.03)

for i, (cx, cy) in enumerate([(-1.24, -1.24), (1.24, -1.24), (-1.24, 1.24), (1.24, 1.24)]):
    lug = add(bpy.ops.mesh.primitive_cube_add, f"lug_{i}", ALLOY, size=1, location=(cx, cy, 0.18))
    lug.scale = (0.34, 0.34, 0.28)
    M.add_mods(lug, bevel=0.03)
    add(bpy.ops.mesh.primitive_cylinder_add, f"bolt_{i}", STEEL, vertices=8, radius=0.06, depth=0.08,
        location=(cx, cy, 0.34))

# --- 2. Main steel-jacketed refractory kiln chamber ---
KX, KY = -0.22, 0.05

skirt = add(bpy.ops.mesh.primitive_cylinder_add, "kiln_skirt", RUST, vertices=16, radius=0.94, depth=0.34,
            location=(KX, KY, 0.44))
M.add_mods(skirt, bevel=0.03)

body = add(bpy.ops.mesh.primitive_cylinder_add, "kiln_body", BRICK, vertices=24, radius=0.84, depth=0.78,
           location=(KX, KY, 0.95))

dome = add(bpy.ops.mesh.primitive_uv_sphere_add, "kiln_dome", BRICK, segments=24, ring_count=16,
           radius=0.83, location=(KX, KY, 1.32))
dome.scale = (1.0, 1.0, 0.46)

# Radial steel jacket straps arching across the refractory dome
for si in range(4):
    ang = math.radians(si * 45 + 22.5)
    strap = add(bpy.ops.mesh.primitive_torus_add, f"dome_strap_{si}", ALLOY, major_segments=24, minor_segments=8,
                major_radius=0.84, minor_radius=0.036, location=(KX, KY, 1.31),
                rotation=(math.radians(90), 0, ang))
    strap.scale = (1.0, 0.47, 1.0)

# Heavy alloy tension bands & vertical structural ribs around the kiln drum
for idx, bz in enumerate((0.66, 0.98, 1.28)):
    add(bpy.ops.mesh.primitive_torus_add, f"band_{idx}", ALLOY, major_segments=24, minor_segments=10,
        major_radius=0.85, minor_radius=0.045, location=(KX, KY, bz))

for idx in range(6):
    ang = math.radians(idx * 60 + 25)
    rx = KX + 0.85 * math.cos(ang)
    ry = KY + 0.85 * math.sin(ang)
    rib = add(bpy.ops.mesh.primitive_cube_add, f"rib_{idx}", ALLOY, size=1, location=(rx, ry, 0.95),
              rotation=(0, 0, ang))
    rib.scale = (0.09, 0.11, 0.78)
    M.add_mods(rib, bevel=0.015)

# Top vent collar with glowing refractory throat & animated liftable vent cap
crown_ring = add(bpy.ops.mesh.primitive_torus_add, "crown_ring", ALLOY, major_segments=24, minor_segments=12,
                 major_radius=0.39, minor_radius=0.075, location=(KX, KY, 1.64))
crown_core = add(bpy.ops.mesh.primitive_cylinder_add, "crown_core", VENT_GLOW, vertices=20, radius=0.34, depth=0.14,
                 location=(KX, KY, 1.70))
crown_lid = add(bpy.ops.mesh.primitive_cone_add, "crown_lid", ALLOY, vertices=20, radius1=0.42, radius2=0.16,
                depth=0.18, location=(KX, KY, 1.84))
crown_finial = add(bpy.ops.mesh.primitive_cylinder_add, "crown_finial", STEEL, vertices=12, radius=0.08, depth=0.10,
                   location=(KX, KY, 1.95))

crown_struts = []
for ci in range(3):
    ang = math.radians(ci * 120 + 30)
    st = add(bpy.ops.mesh.primitive_cylinder_add, f"crown_strut_{ci}", STEEL, vertices=8, radius=0.025, depth=0.22,
             location=(KX + 0.34 * math.cos(ang), KY + 0.34 * math.sin(ang), 1.74))
    crown_struts.append(st)

# --- 3. Front recessed firebox mouth & glowing ember grate (facing camera at -Y) ---
hood = add(bpy.ops.mesh.primitive_cube_add, "firebox_hood", ALLOY, size=1, location=(KX, -0.82, 0.66))
hood.scale = (0.86, 0.42, 0.66)
M.add_mods(hood, bevel=0.04)

mouth = add(bpy.ops.mesh.primitive_cube_add, "firebox_mouth", EMBER, size=1, location=(KX, -0.99, 0.62))
mouth.scale = (0.64, 0.10, 0.40)

for gi, gx in enumerate((-0.22, -0.11, 0.0, 0.11, 0.22)):
    add(bpy.ops.mesh.primitive_cylinder_add, f"grate_{gi}", STEEL, vertices=10, radius=0.022, depth=0.44,
        location=(KX + gx, -1.04, 0.62))

lip = add(bpy.ops.mesh.primitive_cube_add, "hearth_lip", STONE, size=1, location=(KX, -1.10, 0.36))
lip.scale = (0.88, 0.34, 0.14)
M.add_mods(lip, bevel=0.03)
slag = add(bpy.ops.mesh.primitive_cube_add, "slag_glow", EMBER, size=1, location=(KX, -1.12, 0.44))
slag.scale = (0.50, 0.16, 0.04)

# Left-facing secondary intake vent (catches the left sun)
intake = add(bpy.ops.mesh.primitive_cube_add, "left_intake", ALLOY, size=1, location=(-1.12, -0.12, 0.72))
intake.scale = (0.28, 0.56, 0.48)
M.add_mods(intake, bevel=0.03)
intake_glow = add(bpy.ops.mesh.primitive_cube_add, "intake_glow", EMBER, size=1, location=(-1.24, -0.12, 0.70))
intake_glow.scale = (0.06, 0.36, 0.24)

# --- 4. Signature asymmetric tall smokestack (back-left: -X, +Y) ---
SX, SY = -0.88, 0.84
stack_base = add(bpy.ops.mesh.primitive_cube_add, "stack_base", ALLOY, size=1, location=(SX, SY, 0.56))
stack_base.scale = (0.62, 0.62, 0.58)
M.add_mods(stack_base, bevel=0.04)

stack_shaft = add(bpy.ops.mesh.primitive_cone_add, "stack_shaft", ALLOY, vertices=20,
                  radius1=0.26, radius2=0.19, depth=1.22, location=(SX, SY, 1.38))

for idx, (rz, rr) in enumerate([(1.02, 0.245), (1.36, 0.225), (1.70, 0.205)]):
    add(bpy.ops.mesh.primitive_torus_add, f"stack_band_{idx}", RUST, major_segments=20, minor_segments=10,
        major_radius=rr, minor_radius=0.035, location=(SX, SY, rz))

stack_rim = add(bpy.ops.mesh.primitive_cylinder_add, "stack_rim", STEEL, vertices=20,
                radius=0.23, depth=0.07, location=(SX, SY, 1.98))
stack_glow = add(bpy.ops.mesh.primitive_cylinder_add, "stack_glow", VENT_GLOW, vertices=16,
                 radius=0.16, depth=0.06, location=(SX, SY, 2.01))
for si in range(3):
    ang = math.radians(si * 120 + 60)
    add(bpy.ops.mesh.primitive_cylinder_add, f"stack_strut_{si}", STEEL, vertices=8, radius=0.02, depth=0.18,
        location=(SX + 0.18 * math.cos(ang), SY + 0.18 * math.sin(ang), 2.08))

damper_cap = add(bpy.ops.mesh.primitive_cone_add, "damper_cap", STEEL, vertices=20,
                 radius1=0.28, radius2=0.05, depth=0.15, location=(SX, SY, 2.18))

flue = add(bpy.ops.mesh.primitive_cylinder_add, "flue_duct", ALLOY, vertices=16, radius=0.17, depth=0.95,
           location=(-0.55, 0.45, 1.05), rotation=(math.radians(90), 0, math.radians(40)))

# --- 5. Right-side copper quench-coolant tank & manifold (+X, +Y) ---
TX, TY = 0.94, 0.44
tank_base = add(bpy.ops.mesh.primitive_cylinder_add, "tank_base", ALLOY, vertices=20, radius=0.40, depth=0.22,
                location=(TX, TY, 0.38))
tank = add(bpy.ops.mesh.primitive_cylinder_add, "quench_tank", STEEL, vertices=24, radius=0.34, depth=0.88,
           location=(TX, TY, 0.90))
tank_cap = add(bpy.ops.mesh.primitive_uv_sphere_add, "tank_cap", COPPER, segments=20, ring_count=12,
               radius=0.34, location=(TX, TY, 1.34))
tank_cap.scale = (1.0, 1.0, 0.55)

for ci, cz in enumerate((0.68, 0.88, 1.08)):
    add(bpy.ops.mesh.primitive_torus_add, f"coil_{ci}", COPPER, major_segments=24, minor_segments=10,
        major_radius=0.37, minor_radius=0.042, location=(TX, TY, cz))

sight_frame = add(bpy.ops.mesh.primitive_cube_add, "sight_frame", ALLOY, size=1, location=(TX, TY - 0.34, 0.90))
sight_frame.scale = (0.16, 0.08, 0.58)
M.add_mods(sight_frame, bevel=0.015)
sight_glass = add(bpy.ops.mesh.primitive_cylinder_add, "sight_glass", COOL, vertices=12, radius=0.055, depth=0.50,
                  location=(TX, TY - 0.37, 0.90))

bridge = add(bpy.ops.mesh.primitive_cylinder_add, "quench_bridge", COPPER, vertices=16, radius=0.10, depth=0.90,
             location=(0.45, 0.30, 1.18), rotation=(0, math.radians(90), math.radians(16)))
bridge_elbow = add(bpy.ops.mesh.primitive_uv_sphere_add, "bridge_elbow", STEEL, segments=16, ring_count=10,
                   radius=0.13, location=(0.86, 0.42, 1.18))

# --- 6. Animated front-right bellows / quench piston (+X, -Y) ---
PX, PY = 0.88, -0.68
piston_housing = add(bpy.ops.mesh.primitive_cylinder_add, "piston_housing", ALLOY, vertices=16,
                     radius=0.28, depth=0.46, location=(PX, PY, 0.50))
piston_flange = add(bpy.ops.mesh.primitive_torus_add, "piston_flange", STEEL, major_segments=16, minor_segments=8,
                    major_radius=0.29, minor_radius=0.04, location=(PX, PY, 0.72))
piston_rod = add(bpy.ops.mesh.primitive_cylinder_add, "piston_rod", STEEL, vertices=16,
                 radius=0.14, depth=0.56, location=(PX, PY, 0.90))
piston_cap = add(bpy.ops.mesh.primitive_cylinder_add, "piston_cap", COPPER, vertices=16,
                 radius=0.25, depth=0.16, location=(PX, PY, 1.16))
M.add_mods(piston_cap, bevel=0.03)

piston_pipe = add(bpy.ops.mesh.primitive_cylinder_add, "piston_pipe", STEEL, vertices=12, radius=0.08, depth=0.72,
                  location=(0.42, -0.68, 0.52), rotation=(0, math.radians(90), 0))

# --- 7. Front-left thermal status beacon (-X, -Y) ---
stanchion = add(bpy.ops.mesh.primitive_cylinder_add, "beacon_post", STEEL, vertices=12, radius=0.045, depth=0.72,
                location=(-1.04, -0.92, 0.62))
beacon_collar = add(bpy.ops.mesh.primitive_cylinder_add, "beacon_collar", ALLOY, vertices=12, radius=0.09, depth=0.08,
                    location=(-1.04, -0.92, 0.98))
beacon = add(bpy.ops.mesh.primitive_uv_sphere_add, "beacon_led", LED, segments=16, ring_count=12,
             radius=0.09, location=(-1.04, -0.92, 1.07))

ground = M.shadow_catcher(scene, root, STONE)

ROD_Z = piston_rod.location.z
CAP_Z = piston_cap.location.z
DAMPER_Z = damper_cap.location.z
LID_Z = crown_lid.location.z
FINIAL_Z = crown_finial.location.z


def set_frame(t: float, working: bool) -> None:
    if working:
        phase = 2.0 * math.pi * t
        # Seamless cycle: stroke peaks at t=0.25 (shown in contact.png slot 3) and bottoms at t=0.75.
        stroke = 0.5 + 0.5 * math.sin(phase)
        pulse = 0.5 + 0.5 * math.sin(phase)
        breath = 0.5 + 0.5 * math.sin(phase - 0.5)
    else:
        stroke = 0.0
        pulse = 0.0
        breath = 0.0

    piston_rod.location.z = ROD_Z + 0.30 * stroke
    piston_cap.location.z = CAP_Z + 0.30 * stroke
    damper_cap.location.z = DAMPER_Z + 0.08 * breath
    crown_lid.location.z = LID_Z + 0.14 * pulse
    crown_finial.location.z = FINIAL_Z + 0.14 * pulse

    EMBER_BSDF.inputs["Emission Strength"].default_value = (2.8 + 3.6 * pulse) if working else 0.30
    VENT_BSDF.inputs["Emission Strength"].default_value = (2.0 + 4.0 * pulse) if working else 0.15
    COOL_BSDF.inputs["Emission Strength"].default_value = (2.2 + 1.2 * stroke) if working else 0.35
    LED_BSDF.inputs["Emission Strength"].default_value = (3.0 + 1.5 * pulse) if working else 0.25


R.render_machine(scene, OUT, model, ground, set_frame=set_frame, frames=FRAMES, quick=QUICK)
print("DONE", OUT)
