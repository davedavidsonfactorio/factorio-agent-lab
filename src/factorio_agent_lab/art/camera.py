"""Shared Blender scene setup for Factorio sprites: render settings, ortho camera, sun.

Conventions: 1 Blender unit = 1 Factorio tile. The camera is tilted `tilt_deg` from straight down.
Calibrated against vanilla assembling-machine-2 and wooden-chest (see calibrate.py): a plain 45 deg ortho camera, square_ground false, so depth
is foreshortened like vanilla. With square_ground true everything under the returned root is stretched
by 1/cos(tilt) along Y. depth_stretch is always derived, never read from the JSON.
load() and normalise() work without Blender; setup() needs bpy.
"""
import json, math, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CAMERA_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "camera.json")


def normalise(cfg):
    """square_ground=True derives depth_stretch = 1/cos(tilt); False is a plain ortho camera (stretch 1)."""
    cfg = dict(cfg)
    square = cfg.get("square_ground", True)
    cfg["square_ground"] = square
    cfg["depth_stretch"] = 1 / math.cos(math.radians(cfg["tilt_deg"])) if square else 1.0
    return cfg


def load(path=CAMERA_JSON, **overrides):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.update(overrides)
    return normalise(cfg)


def setup(scene, tiles, px_per_tile, cfg=None, samples=96, gpu=True):
    """Configure render + world + camera + sun on `scene`. Returns (root, cfg); parent models to root."""
    import bpy
    from mathutils import Vector
    cfg = cfg or load()
    if __package__:
        from . import cycles_gpu as lab_gpu
    else:
        import cycles_gpu as lab_gpu
    backend = lab_gpu.configure_cycles(
        scene,
        samples=samples,
        prefer=None if gpu else (),
        persistent_data=True,
        sprite_bounces=True,
    )
    print("cycles device:", backend)
    scene.render.film_transparent = True
    scene.render.resolution_x = scene.render.resolution_y = int(tiles * px_per_tile)
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.use_stamp = False  # stamps can burn local paths/dates into the PNG
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    world = bpy.data.worlds.new("w")
    scene.world = world
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.55, 0.6, 0.7, 1)
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.45

    root = bpy.data.objects.new("root", None)
    scene.collection.objects.link(root)
    root.scale = (1, cfg["depth_stretch"], 1)

    sun_data = bpy.data.lights.new("sun", "SUN")
    sun_data.energy = cfg["sun_energy"]
    sun_data.angle = math.radians(4)
    sun = bpy.data.objects.new("sun", sun_data)
    scene.collection.objects.link(sun)
    sun.rotation_euler = Vector(cfg["sun_dir"]).normalized().to_track_quat("-Z", "Y").to_euler()

    cam_data = bpy.data.cameras.new("cam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = tiles
    cam = bpy.data.objects.new("cam", cam_data)
    scene.collection.objects.link(cam)
    t = math.radians(cfg["tilt_deg"])
    cam.rotation_euler = (t, 0, 0)
    cam.location = (0, -30 * math.sin(t), 30 * math.cos(t))
    cam_data.clip_end = 200
    scene.camera = cam
    return root, cfg
