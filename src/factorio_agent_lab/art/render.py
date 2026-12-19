"""Standard multi-pass Blender render loop for machine sprites (idle + working_XX + shadow + optional glow/tint)."""
from __future__ import annotations

import json
import os
import re

_RAW_STATIC_FILES = ("idle.png", "shadow.png", "glow.png", "tint.png", "render_meta.json")
_RAW_SEQ_RE = re.compile(r"^(?:working|glow|glow_working|tint)_\d+\.png$")


def _clear_stale_raw_outputs(out_dir: str) -> None:
    """Remove pipeline-owned raw outputs before rendering into a reused directory."""
    if not os.path.isdir(out_dir):
        return
    for fn in os.listdir(out_dir):
        if fn in _RAW_STATIC_FILES or _RAW_SEQ_RE.match(fn):
            path = os.path.join(out_dir, fn)
            if os.path.isfile(path):
                os.remove(path)


def _light_data_key(light_data) -> int:
    """Identify underlying Blender datablock stably across distinct Python wrappers."""
    ptr = getattr(light_data, "as_pointer", None)
    if callable(ptr):
        return int(ptr())
    return id(light_data)


def _mute_scene_lights(scene):
    """Zero out lights, world background, and indirect bounces so emission-only masks render cleanly."""
    import bpy

    saved_lights = []
    seen_data: set[int] = set()
    for obj in bpy.data.objects:
        if obj.type == "LIGHT" and obj.data is not None:
            key = _light_data_key(obj.data)
            if key in seen_data:
                continue
            seen_data.add(key)
            saved_lights.append((obj.data, obj.data.energy))
            obj.data.energy = 0.0

    saved_world = scene.world
    scene.world = None

    saved_bounces = (scene.cycles.diffuse_bounces, scene.cycles.glossy_bounces)
    scene.cycles.diffuse_bounces = 0
    scene.cycles.glossy_bounces = 0

    return saved_lights, saved_world, saved_bounces


def _restore_scene_lights(scene, saved_lights, saved_world, saved_bounces):
    for light_data, energy in saved_lights:
        light_data.energy = energy
    scene.world = saved_world
    scene.cycles.diffuse_bounces, scene.cycles.glossy_bounces = saved_bounces


def render_machine(
    scene,
    out_dir: str,
    model: list,
    ground,
    set_frame=None,
    frames: int = 16,
    quick: bool = False,
    glow_mode: str | None = None,
    glow_animated: bool = False,
    set_tint_pass=None,
) -> None:
    """Render idle.png, working_00..NN.png (when frames > 0), shadow.png, and optional glow / tint passes.

    Clears pipeline-owned raw files in `out_dir` before rendering so reusing a directory never mixes old
    frames or stale `render_meta.json`.
    glow_mode: None (skip), "always" (renders idle glow.png + optional synchronized glow_working_00..NN.png
               when glow_animated=True), or "working" (renders working glow.png or glow_00..NN.png).
    set_tint_pass: optional callable(enabled: bool) to toggle a white emissive mask for recipe-tinted overlays.
    """
    import bpy

    if glow_mode not in (None, "always", "working"):
        raise ValueError(f"glow_mode must be None, 'always', or 'working', got {glow_mode!r}")

    os.makedirs(out_dir, exist_ok=True)
    _clear_stale_raw_outputs(out_dir)

    def _render(filename: str) -> None:
        scene.render.filepath = os.path.join(out_dir, filename)
        bpy.ops.render.render(write_still=True)

    ground.hide_render = True
    if set_frame:
        set_frame(0.0, working=False)
    _render("idle.png")

    count = min(4, frames) if quick else frames
    for f in range(count):
        if set_frame:
            set_frame(f / count, working=True)
        _render(f"working_{f:02d}.png")

    meta: dict = {}
    if glow_mode in ("always", "working"):
        saved = _mute_scene_lights(scene)
        try:
            if glow_mode == "always":
                if set_frame:
                    set_frame(0.0, working=False)
                _render("glow.png")
                meta["glow"] = True
                meta["glow_always"] = True
                if glow_animated and count > 0:
                    for f in range(count):
                        if set_frame:
                            set_frame(f / count, working=True)
                        _render(f"glow_working_{f:02d}.png")
            else:
                if glow_animated and count > 0:
                    for f in range(count):
                        if set_frame:
                            set_frame(f / count, working=True)
                        _render(f"glow_{f:02d}.png")
                else:
                    if set_frame:
                        set_frame(0.25, working=True)
                    _render("glow.png")
                meta["glow"] = True
                meta["glow_always"] = False
        finally:
            _restore_scene_lights(scene, *saved)

    if set_tint_pass is not None:
        saved = _mute_scene_lights(scene)
        try:
            try:
                set_tint_pass(True)
                if count > 0:
                    for f in range(count):
                        if set_frame:
                            set_frame(f / count, working=True)
                        _render(f"tint_{f:02d}.png")
                else:
                    if set_frame:
                        set_frame(0.25, working=True)
                    _render("tint.png")
                meta["recipe_tint"] = True
            finally:
                set_tint_pass(False)
        finally:
            _restore_scene_lights(scene, *saved)

    if meta:
        with open(os.path.join(out_dir, "render_meta.json"), "w", encoding="utf-8") as mf:
            json.dump(meta, mf)

    if set_frame:
        set_frame(0.0, working=False)
    ground.hide_render = False
    for o in model:
        o.visible_camera = False
    _render("shadow.png")
    for o in model:
        o.visible_camera = True
