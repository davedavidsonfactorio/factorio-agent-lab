"""Standard multi-pass Blender render loop for machine sprites (idle + working_XX + shadow)."""
from __future__ import annotations

import os


def render_machine(
    scene,
    out_dir: str,
    model: list,
    ground,
    set_frame=None,
    frames: int = 16,
    quick: bool = False,
) -> None:
    """Render idle.png, working_00..NN.png (when frames > 0), and shadow.png into out_dir."""
    import bpy

    os.makedirs(out_dir, exist_ok=True)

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

    if set_frame:
        set_frame(0.0, working=False)
    ground.hide_render = False
    for o in model:
        o.visible_camera = False
    _render("shadow.png")
    for o in model:
        o.visible_camera = True
