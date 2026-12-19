"""Optional, mod-agnostic procedural Cycles wear & grime hooks for Blender materials.

`WearProfile` is pure Python (importable without Blender). `apply_wear` imports `bpy` lazily.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class WearProfile:
    edge_wear: float = 0.0     # 0..1: Geometry.Pointiness -> brighter worn edges
    grime: float = 0.0         # 0..1: AmbientOcclusion -> crevice darkening + roughness boost
    scratch_scale: float = 18.0
    roughness_var: float = 0.08
    seed: int = 0              # deterministic noise offset

    def __post_init__(self) -> None:
        if not (0.0 <= self.edge_wear <= 1.0):
            raise ValueError(f"edge_wear must be in [0, 1], got {self.edge_wear}")
        if not (0.0 <= self.grime <= 1.0):
            raise ValueError(f"grime must be in [0, 1], got {self.grime}")
        if self.scratch_scale <= 0.0:
            raise ValueError(f"scratch_scale must be > 0, got {self.scratch_scale}")
        if not (0.0 <= self.roughness_var <= 1.0):
            raise ValueError(f"roughness_var must be in [0, 1], got {self.roughness_var}")


def apply_wear(
    mat,
    profile: WearProfile | None = None,
    *,
    hook: Callable | None = None,
):
    """Attach deterministic Cycles procedural wear nodes to a Principled BSDF material.

    Optional `hook(mat, node_tree, bsdf, profile)` lets mod scripts inject custom shader stages.
    """
    if profile is None and hook is None:
        return mat
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return mat

    if profile is not None and (profile.edge_wear > 0.0 or profile.grime > 0.0 or profile.roughness_var > 0.0):
        base_in = bsdf.inputs["Base Color"]
        prev_color_out = base_in.links[0].from_socket if base_in.is_linked else None
        base_color_val = tuple(base_in.default_value)

        # Deterministic noise for micro-scratches and roughness breakup
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        mapping = nt.nodes.new("ShaderNodeMapping")
        mapping.inputs["Location"].default_value = (
            float(profile.seed) * 1.37,
            float(profile.seed) * 2.19,
            float(profile.seed) * 0.73,
        )
        nt.links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])

        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = profile.scratch_scale
        noise.inputs["Detail"].default_value = 6.0
        nt.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])

        cur_color_socket = prev_color_out

        # Edge wear via Geometry.Pointiness
        if profile.edge_wear > 0.0:
            geom = nt.nodes.new("ShaderNodeNewGeometry")
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.51
            ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
            ramp.color_ramp.elements[1].position = 0.62
            ramp.color_ramp.elements[1].color = (profile.edge_wear, profile.edge_wear, profile.edge_wear, 1.0)
            nt.links.new(geom.outputs["Pointiness"], ramp.inputs["Fac"])

            edge_mix = nt.nodes.new("ShaderNodeMix")
            edge_mix.data_type = "RGBA"
            edge_mix.blend_type = "MIX"
            nt.links.new(ramp.outputs["Color"], edge_mix.inputs["Factor"])
            if cur_color_socket is not None:
                nt.links.new(cur_color_socket, edge_mix.inputs["A"])
            else:
                edge_mix.inputs["A"].default_value = base_color_val
            edge_mix.inputs["B"].default_value = (0.72, 0.74, 0.76, 1.0)
            cur_color_socket = edge_mix.outputs["Result"]

        # Crevice grime via AmbientOcclusion
        if profile.grime > 0.0:
            ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
            ao.inputs["Distance"].default_value = 0.35
            grime_mix = nt.nodes.new("ShaderNodeMix")
            grime_mix.data_type = "RGBA"
            grime_mix.blend_type = "MULTIPLY"
            grime_mix.inputs["Factor"].default_value = profile.grime
            if cur_color_socket is not None:
                nt.links.new(cur_color_socket, grime_mix.inputs["A"])
            else:
                grime_mix.inputs["A"].default_value = base_color_val
            nt.links.new(ao.outputs["AO"], grime_mix.inputs["B"])
            cur_color_socket = grime_mix.outputs["Result"]

        if cur_color_socket is not None:
            nt.links.new(cur_color_socket, base_in)

        # Roughness variation
        if profile.roughness_var > 0.0 and "Roughness" in bsdf.inputs:
            r_in = bsdf.inputs["Roughness"]
            base_r = float(r_in.default_value)
            map_r = nt.nodes.new("ShaderNodeMapRange")
            map_r.clamp = True
            map_r.inputs["From Min"].default_value = 0.0
            map_r.inputs["From Max"].default_value = 1.0
            map_r.inputs["To Min"].default_value = max(0.02, base_r - profile.roughness_var)
            map_r.inputs["To Max"].default_value = min(0.98, base_r + profile.roughness_var + 0.15 * profile.grime)
            nt.links.new(noise.outputs["Fac"], map_r.inputs["Value"])
            nt.links.new(map_r.outputs["Result"], r_in)

    if hook is not None:
        hook(mat, nt, bsdf, profile)

    return mat
