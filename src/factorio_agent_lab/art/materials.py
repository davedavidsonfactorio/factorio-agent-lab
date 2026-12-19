"""Shared Blender material palette and geometry helpers for scripted machine sprites.

An industrial family that sits well next to vanilla Factorio: ceramic housings, dark alloy frames, steel
pipes, stone footings, rust, glass and emissive status lights. Add your own materials in your scenario's
art/ script; promote them here when several scenarios want them.

PALETTE is pure Python (importable outside Blender for tests). All bpy helpers import bpy lazily.
"""
from __future__ import annotations

PALETTE = {
    "ceramic": (0.62, 0.61, 0.56, 1.0),
    "alloy": (0.14, 0.16, 0.18, 1.0),
    "steel": (0.48, 0.51, 0.54, 1.0),
    "stone": (0.09, 0.09, 0.10, 1.0),
    "rust": (0.34, 0.13, 0.05, 1.0),
    "glass": (0.72, 0.84, 0.82, 1.0),
    "led_teal": (0.20, 0.90, 0.80, 1.0),
    "led_amber": (1.00, 0.68, 0.18, 1.0),
    "hot_orange": (1.00, 0.42, 0.10, 1.0),
}


def _principled(name: str):
    import bpy
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    return m, nt, nt.nodes["Principled BSDF"]


def _set_in(bsdf, key: str, val) -> None:
    if key in bsdf.inputs:
        bsdf.inputs[key].default_value = val


def _ao_noise_color(nt, bsdf, c0, c1, scale=6.0, detail=8.0, ao_dist=0.25, ao_fac=0.8):
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = detail
    cr = nt.nodes.new("ShaderNodeValToRGB")
    cr.color_ramp.elements[0].color = c0
    cr.color_ramp.elements[1].color = c1
    nt.links.new(n.outputs["Fac"], cr.inputs["Fac"])
    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.inputs["Distance"].default_value = ao_dist
    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type = "RGBA"
    mul.blend_type = "MULTIPLY"
    mul.inputs["Factor"].default_value = ao_fac
    nt.links.new(cr.outputs["Color"], mul.inputs["A"])
    nt.links.new(ao.outputs["AO"], mul.inputs["B"])
    nt.links.new(mul.outputs["Result"], bsdf.inputs["Base Color"])
    return n


def _maybe_wear(mat, wear):
    if wear is None:
        return mat
    if __package__:
        from .wear import apply_wear
    else:
        from wear import apply_wear  # type: ignore[no-redef]
    return apply_wear(mat, wear)


def ceramic(name="lab_ceramic", *, wear=None):
    m, nt, b = _principled(name)
    c = PALETTE["ceramic"]
    dark = (c[0] * 0.78, c[1] * 0.78, c[2] * 0.75, 1.0)
    n = _ao_noise_color(nt, b, dark, c, scale=8.0, detail=6.0, ao_dist=0.35, ao_fac=0.7)
    _set_in(b, "Roughness", 0.42)
    _set_in(b, "Coat Weight", 0.15)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.08
    nt.links.new(n.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return _maybe_wear(m, wear)


def alloy(name="lab_alloy", *, wear=None):
    m, nt, b = _principled(name)
    c = PALETTE["alloy"]
    dark = (c[0] * 0.65, c[1] * 0.65, c[2] * 0.68, 1.0)
    n = _ao_noise_color(nt, b, dark, c, scale=10.0, detail=8.0, ao_dist=0.3, ao_fac=0.85)
    _set_in(b, "Metallic", 0.75)
    _set_in(b, "Roughness", 0.48)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.15
    nt.links.new(n.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return _maybe_wear(m, wear)


def steel(name="lab_steel", *, wear=None):
    m, nt, b = _principled(name)
    c = PALETTE["steel"]
    dark = (c[0] * 0.75, c[1] * 0.75, c[2] * 0.78, 1.0)
    _ao_noise_color(nt, b, dark, c, scale=14.0, detail=6.0, ao_dist=0.25, ao_fac=0.75)
    _set_in(b, "Metallic", 0.9)
    _set_in(b, "Roughness", 0.3)
    return _maybe_wear(m, wear)


def stone(name="lab_stone", *, wear=None):
    m, nt, b = _principled(name)
    c = PALETTE["stone"]
    dark = (c[0] * 0.5, c[1] * 0.5, c[2] * 0.55, 1.0)
    n = _ao_noise_color(nt, b, dark, c, scale=7.0, detail=10.0, ao_dist=0.3, ao_fac=0.9)
    _set_in(b, "Roughness", 0.85)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.5
    nt.links.new(n.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return _maybe_wear(m, wear)


def rust(name="lab_rust", *, wear=None):
    m, nt, b = _principled(name)
    c = PALETTE["rust"]
    dark = (c[0] * 0.45, c[1] * 0.4, c[2] * 0.4, 1.0)
    n = _ao_noise_color(nt, b, dark, c, scale=9.0, detail=10.0, ao_dist=0.25, ao_fac=0.8)
    _set_in(b, "Roughness", 0.78)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.45
    nt.links.new(n.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return _maybe_wear(m, wear)


def glass(name="lab_glass", tint=None):
    m, _, b = _principled(name)
    _set_in(b, "Base Color", tint or PALETTE["glass"])
    _set_in(b, "Roughness", 0.08)
    _set_in(b, "Transmission Weight", 0.82)
    _set_in(b, "IOR", 1.45)
    _set_in(b, "Coat Weight", 0.5)
    return m


def glow(name: str, color, strength: float = 1.0):
    """Returns (material, bsdf) so animation loops can modulate Emission Strength."""
    m, _, b = _principled(name)
    _set_in(b, "Base Color", color)
    _set_in(b, "Emission Color", color)
    _set_in(b, "Emission Strength", strength)
    _set_in(b, "Roughness", 0.3)
    return m, b


# ---------------------------------------------------------------- geometry helpers


def link(scene, root, obj):
    if obj.name not in scene.collection.objects:
        scene.collection.objects.link(obj)
    obj.parent = root
    return obj


def mesh_obj(scene, root, op, name: str, mat, smooth: bool = True, **kw):
    import bpy
    op(**kw)
    obj = bpy.context.active_object
    obj.name = name
    link(scene, root, obj)
    obj.data.materials.append(mat)
    if smooth:
        for p in obj.data.polygons:
            p.use_smooth = True
    return obj


def add_mods(obj, subsurf: int = 0, bevel: float | None = None):
    if bevel:
        bv = obj.modifiers.new("bevel", "BEVEL")
        bv.width = bevel
        bv.segments = 3
    if subsurf:
        ss = obj.modifiers.new("subsurf", "SUBSURF")
        ss.levels = ss.render_levels = subsurf
    return obj


def shadow_catcher(scene, root, mat, size: float = 20.0):
    import bpy
    g = mesh_obj(scene, root, bpy.ops.mesh.primitive_plane_add, "ground", mat, smooth=False, size=size)
    g.is_shadow_catcher = True
    return g
