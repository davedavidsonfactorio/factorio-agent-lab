"""Camera calibration: plain boxes rendered at several tilts, next to vanilla sprites at the same scale.

Run: python3 workbench/art/calibrate.py [out.png]      (default build/calibration/calibration.png)
It calls Blender for the renders (this file again, in render mode) and composites with Pillow.
Rows: one per camera variant. Columns: 3x3x1 box | vanilla assembling-machine-2 | 1x1x1 box | vanilla wooden chest.
All at 64 px per tile (vanilla HR sprites drawn at scale 0.5), shadows included.
"""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
# (tilt_deg, square_ground): square_ground stretches depth by 1/cos(tilt); False is a plain ortho camera
VARIANTS = [(45.0, True), (45.0, False), (37.5, False), (30.0, False)]
PX = 64          # px per tile, = vanilla HR at scale 0.5
CELL = 5         # tiles per composite cell
if __package__:
    from .. import common as _common
else:
    _src = os.path.dirname(os.path.dirname(HERE))
    if _src not in sys.path:
        sys.path.insert(0, _src)
    from factorio_agent_lab import common as _common  # type: ignore[no-redef]
ROOT = _common.ROOT


def vanilla_dir():
    if __package__:
        from . import validate
    else:
        sys.path.insert(0, HERE)
        import validate
    found, searched = validate.find_vanilla_entities()
    if not found:
        raise FileNotFoundError(
            "Vanilla entity sprites not found (headless installs omit graphics). "
            f"Set FACTORIO_VANILLA_ENT or install the graphical client. Searched: {', '.join(searched)}"
        )
    return found


def render_mode(out_dir, tilt, square, size):
    import bpy
    sys.path.insert(0, HERE)
    import camera
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    root, cfg = camera.setup(scene, CELL, PX, cfg=camera.load(tilt_deg=tilt, square_ground=square), samples=32)
    mat = bpy.data.materials.new("grey")
    mat.use_nodes = True
    mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.5, 0.5, 0.5, 1)
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0.5))
    box = bpy.context.object
    box.scale = (size, size, 1)
    box.data.materials.append(mat)
    box.parent = root
    bpy.ops.mesh.primitive_plane_add(size=40)
    ground = bpy.context.object
    ground.is_shadow_catcher = True
    ground.parent = root
    ground.hide_render = True
    scene.render.filepath = os.path.join(out_dir, f"box{size}_{tilt}_{square}.png")
    bpy.ops.render.render(write_still=True)
    ground.hide_render = False
    box.visible_camera = False
    scene.render.filepath = os.path.join(out_dir, f"box{size}_{tilt}_{square}_shadow.png")
    bpy.ops.render.render(write_still=True)


def black_shadow(im):
    from PIL import Image
    a = im.convert("RGBA").getchannel("A") if im.mode != "LA" else im.getchannel("A")
    s = Image.new("RGBA", im.size, (0, 0, 0, 0))
    s.putalpha(a.point(lambda v: v // 2))  # comparison only: same partial opacity for vanilla and ours
    return s


def composite(render_dir, out):
    VANILLA = vanilla_dir()
    from PIL import Image, ImageDraw
    W = CELL * PX

    def cell():
        g = Image.new("RGBA", (W, W), (128, 124, 112, 255))
        d = ImageDraw.Draw(g)
        for i in range(CELL + 1):
            d.line([(i * PX, 0), (i * PX, W)], fill=(110, 106, 96, 255))
            d.line([(0, i * PX), (W, i * PX)], fill=(110, 106, 96, 255))
        return g

    def place(g, im, shift_px=(0, 0)):  # shift in vanilla util.by_pixel units (1/32 tile)
        x = W // 2 - im.width // 2 + round(shift_px[0] * 2)
        y = W // 2 - im.height // 2 + round(shift_px[1] * 2)
        g.alpha_composite(im, (x, y))

    def vanilla_assembler():
        g = cell()
        d = f"{VANILLA}/assembling-machine-2"
        place(g, black_shadow(Image.open(f"{d}/assembling-machine-2-shadow.png")), (45.5, 0.5))
        place(g, Image.open(f"{d}/assembling-machine-2-base.png").convert("RGBA"), (0, 2.5))
        place(g, Image.open(f"{d}/assembling-machine-2-anim.png").convert("RGBA").crop((0, 0, 148, 158)), (1.5, -15.5))
        return g

    def vanilla_chest():
        g = cell()
        d = f"{VANILLA}/wooden-chest"
        place(g, black_shadow(Image.open(f"{d}/wooden-chest-shadow.png")), (10, 6.5))
        place(g, Image.open(f"{d}/wooden-chest.png").convert("RGBA"), (0.5, -2))
        return g

    def mine(size, tilt, square):
        g = cell()
        place(g, black_shadow(Image.open(os.path.join(render_dir, f"box{size}_{tilt}_{square}_shadow.png"))))
        place(g, Image.open(os.path.join(render_dir, f"box{size}_{tilt}_{square}.png")).convert("RGBA"))
        return g

    LABEL = 22
    sheet = Image.new("RGBA", (4 * W, len(VARIANTS) * (W + LABEL)), (40, 40, 40, 255))
    d = ImageDraw.Draw(sheet)
    for r, (tilt, square) in enumerate(VARIANTS):
        y = r * (W + LABEL)
        mode = "square ground (stretch 1/cos)" if square else "plain ortho"
        d.text((6, y + 4), f"tilt {tilt} deg, {mode}   |   vanilla assembler-2   |   1x1x1   |   vanilla wooden chest",
               fill=(230, 230, 230, 255))
        for c, im in enumerate([mine(3, tilt, square), vanilla_assembler(), mine(1, tilt, square), vanilla_chest()]):
            sheet.paste(im, (c * W, y + LABEL))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sheet.save(out)
    print("wrote", out, sheet.size)


if __name__ == "__main__":
    try:
        import bpy  # noqa: F401
        a = sys.argv[sys.argv.index("--") + 1:]
        render_mode(a[0], float(a[1]), a[2] == "True", int(a[3]))
    except ImportError:
        out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "calibration", "calibration.png"))
        rdir = os.path.join(os.path.dirname(out), "calibration-renders")
        vanilla_dir()  # fail early when Factorio is missing
        blender_bin = _common.find_blender()
        for tilt, square in VARIANTS:
            for size in (3, 1):
                subprocess.run(
                    [blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                     "-P", os.path.abspath(__file__), "--", rdir, str(tilt), str(square), str(size)],
                    check=True,
                    capture_output=True,
                )
        composite(rdir, out)
