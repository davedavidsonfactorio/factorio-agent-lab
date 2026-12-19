"""Reusable, mod-agnostic industrial mechanical geometry primitives for Blender sprite scripts.

`pipe_stub_transform` is pure Python (importable outside Blender). All mesh constructors import `bpy` lazily.
"""
from __future__ import annotations

import math


def pipe_stub_transform(
    side: str,
    footprint: tuple[float, float] = (3.0, 3.0),
    offset: float = 0.0,
    z: float = 0.35,
    inset: float = 0.08,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Return ((x, y, z), (rx, ry, rz)) in radians aligning a pipe stub to a Factorio tile-edge port.

    Factorio +Y points south (down on screen) while Blender +Y points north (away from camera).
    """
    fw, fh = float(footprint[0]), float(footprint[1])
    half_x = fw / 2.0 - inset
    half_y = fh / 2.0 - inset
    side_l = side.lower()
    if side_l in ("north", "n"):
        return (offset, half_y, z), (math.pi / 2.0, 0.0, 0.0)
    if side_l in ("south", "s"):
        return (offset, -half_y, z), (math.pi / 2.0, 0.0, 0.0)
    if side_l in ("east", "e"):
        return (half_x, offset, z), (0.0, math.pi / 2.0, 0.0)
    if side_l in ("west", "w"):
        return (-half_x, offset, z), (0.0, math.pi / 2.0, 0.0)
    raise ValueError(f"unknown pipe side {side!r}; expected north|south|east|west")


def _materials():
    if __package__:
        from . import materials
    else:
        import materials  # type: ignore[no-redef]
    return materials


def beveled_housing(
    scene,
    root,
    name: str,
    mat,
    size: tuple[float, float, float] = (2.0, 2.0, 1.2),
    location: tuple[float, float, float] = (0.0, 0.0, 0.6),
    bevel: float = 0.06,
):
    """Add a beveled box housing aligned to `location` with dimensions `(sx, sy, sz)`."""
    import bpy
    M = _materials()
    obj = M.mesh_obj(scene, root, bpy.ops.mesh.primitive_cube_add, name, mat, smooth=False, size=1.0, location=location)
    obj.scale = (size[0], size[1], size[2])
    M.add_mods(obj, bevel=bevel)
    return obj


def flanged_pipe(
    scene,
    root,
    name: str,
    mat,
    radius: float = 0.14,
    length: float = 0.8,
    location: tuple[float, float, float] = (0.0, 0.0, 0.4),
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    flange_mat=None,
) -> list:
    """Add a cylinder pipe segment with collared end flanges. Returns list of created objects."""
    import bpy
    M = _materials()
    pipe = M.mesh_obj(
        scene,
        root,
        bpy.ops.mesh.primitive_cylinder_add,
        name,
        mat,
        vertices=20,
        radius=radius,
        depth=length,
        location=location,
        rotation=rotation,
    )
    objs = [pipe]
    fmat = flange_mat or mat
    for idx, sign in enumerate((-1.0, 1.0)):
        collar = M.mesh_obj(
            scene,
            root,
            bpy.ops.mesh.primitive_cylinder_add,
            f"{name}_flange_{idx}",
            fmat,
            vertices=20,
            radius=radius * 1.32,
            depth=min(0.08, length * 0.25),
            location=(0.0, 0.0, sign * (length * 0.42)),
        )
        collar.parent = pipe
        objs.append(collar)
    return objs


def pipe_stub(
    scene,
    root,
    name: str,
    mat,
    side: str,
    footprint: tuple[float, float] = (3.0, 3.0),
    offset: float = 0.0,
    z: float = 0.35,
    radius: float = 0.14,
    length: float = 0.36,
    flange_mat=None,
) -> list:
    """Add a flanged pipe stub aligned to a Factorio tile-edge fluid connection port."""
    loc, rot = pipe_stub_transform(side, footprint=footprint, offset=offset, z=z)
    return flanged_pipe(scene, root, name, mat, radius=radius, length=length, location=loc, rotation=rot, flange_mat=flange_mat)


def vent_grille(
    scene,
    root,
    name: str,
    mat,
    width: float = 0.7,
    height: float = 0.35,
    slats: int = 4,
    location: tuple[float, float, float] = (0.0, -1.0, 0.6),
) -> list:
    """Add a louvered industrial vent grille centered at `location`."""
    import bpy
    M = _materials()
    objs = []
    step = height / max(1, slats)
    z0 = location[2] - height / 2.0 + step / 2.0
    for i in range(max(1, slats)):
        slat = M.mesh_obj(
            scene,
            root,
            bpy.ops.mesh.primitive_cube_add,
            f"{name}_slat_{i}",
            mat,
            smooth=False,
            size=1.0,
            location=(location[0], location[1], z0 + i * step),
            rotation=(0.35, 0.0, 0.0),
        )
        slat.scale = (width, 0.05, step * 0.45)
        objs.append(slat)
    return objs


def bolted_plate(
    scene,
    root,
    name: str,
    plate_mat,
    bolt_mat=None,
    size: tuple[float, float, float] = (1.2, 1.2, 0.06),
    location: tuple[float, float, float] = (0.0, 0.0, 0.03),
    bolt_radius: float = 0.035,
) -> list:
    """Add a rectangular mounting plate with four corner bolts."""
    import bpy
    M = _materials()
    plate = beveled_housing(scene, root, name, plate_mat, size=size, location=location, bevel=0.015)
    objs = [plate]
    bmat = bolt_mat or plate_mat
    bx = max(0.05, size[0] / 2.0 - bolt_radius * 2.5)
    by = max(0.05, size[1] / 2.0 - bolt_radius * 2.5)
    bz = location[2] + size[2] / 2.0 + bolt_radius * 0.5
    for idx, (sx, sy) in enumerate(((-1, -1), (1, -1), (-1, 1), (1, 1))):
        bolt = M.mesh_obj(
            scene,
            root,
            bpy.ops.mesh.primitive_cylinder_add,
            f"{name}_bolt_{idx}",
            bmat,
            vertices=6,
            radius=bolt_radius,
            depth=bolt_radius,
            location=(location[0] + sx * bx, location[1] + sy * by, bz),
        )
        objs.append(bolt)
    return objs


def footing_pad(
    scene,
    root,
    name: str,
    mat,
    footprint: tuple[float, float] = (3.0, 3.0),
    height: float = 0.14,
    margin: float = 0.15,
):
    """Add a grounded industrial plinth/footing sized inside `footprint`."""
    sx = max(0.2, float(footprint[0]) - 2.0 * margin)
    sy = max(0.2, float(footprint[1]) - 2.0 * margin)
    return beveled_housing(scene, root, name, mat, size=(sx, sy, height), location=(0.0, 0.0, height / 2.0), bevel=0.03)
