"""Cross-platform Blender Cycles GPU configuration.

Used by camera.setup(); call directly from a Blender script (`blender -b -P script.py`) if you need it:
    backend = cycles_gpu.configure_cycles(bpy.context.scene, samples=64, sprite_bounces=True)
Set LAB_CYCLES_DEVICE=CPU (or OPTIX, CUDA, METAL, ...) to force a backend.

Backend order:
  - Linux/Windows: OPTIX (RTX hardware RT + OptiX denoiser) -> CUDA -> HIP -> ONEAPI -> CPU
  - macOS: METAL -> CPU
Only GPU devices are enabled when a GPU backend is found (mixing CPU + RTX often slows Cycles down).
"""
from __future__ import annotations

import os
import platform
from typing import List, Tuple

LINUX_ORDER = ("OPTIX", "CUDA", "HIP", "ONEAPI")
MAC_ORDER = ("METAL",)


def preferred_backends(system: str | None = None) -> Tuple[str, ...]:
    sys_name = system or platform.system()
    if sys_name == "Darwin":
        return MAC_ORDER
    return LINUX_ORDER


def configure_cycles(
    scene,
    samples: int = 64,
    adaptive_threshold: float = 0.02,
    prefer: Tuple[str, ...] | None = None,
    persistent_data: bool = True,
    sprite_bounces: bool = False,
) -> str:
    """Configure `scene` for fast Cycles rendering. Returns chosen backend name (e.g. 'OPTIX', 'CUDA', 'CPU').

    - `persistent_data=True`: keeps BVH & textures in VRAM across multi-frame / multi-direction renders.
    - `sprite_bounces=True`: enables transparent film and trims diffuse/glossy bounces (2/2) while keeping
      max/transmission/transparent bounces at 8 so glass and stacked alpha layers render accurately.
    """
    import bpy

    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = adaptive_threshold
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
    except Exception:
        pass
    try:
        scene.render.use_persistent_data = persistent_data
    except Exception:
        pass

    if sprite_bounces:
        scene.render.film_transparent = True
        scene.cycles.max_bounces = 8
        scene.cycles.diffuse_bounces = 2
        scene.cycles.glossy_bounces = 2
        scene.cycles.transmission_bounces = 8
        scene.cycles.transparent_max_bounces = 8
        scene.cycles.volume_bounces = 0

    prefs = bpy.context.preferences.addons["cycles"].preferences
    forced = os.environ.get("LAB_CYCLES_DEVICE", "").upper()
    if forced == "CPU":
        backends: Tuple[str, ...] = ()
    elif prefer is not None:
        backends = prefer
    elif forced:
        backends = (forced,)
    else:
        backends = preferred_backends()

    for backend in backends:
        try:
            prefs.compute_device_type = backend
            prefs.get_devices()
            gpu_devices = [d for d in prefs.devices if d.type == backend]
            if not gpu_devices:
                continue
            for d in prefs.devices:
                # Enable only the GPU device(s); hybrid CPU+GPU frequently bottlenecks RTX laptops.
                d.use = d.type == backend
            scene.cycles.device = "GPU"
            if backend == "OPTIX":
                try:
                    scene.cycles.denoiser = "OPTIX"
                except Exception:
                    scene.cycles.denoiser = "OPENIMAGEDENOISE"
            else:
                try:
                    scene.cycles.denoiser = "OPENIMAGEDENOISE"
                except Exception:
                    pass
            return backend
        except Exception:
            continue

    scene.cycles.device = "CPU"
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
    except Exception:
        pass
    return "CPU"


def probe_devices() -> List[Tuple[str, List[str]]]:
    """Return [(backend, [device_names...])] for every backend with at least one GPU device (requires bpy)."""
    import bpy

    prefs = bpy.context.preferences.addons["cycles"].preferences
    found: List[Tuple[str, List[str]]] = []
    for backend in preferred_backends():
        try:
            prefs.compute_device_type = backend
            prefs.get_devices()
            names = [d.name for d in prefs.devices if d.type == backend]
            if names:
                found.append((backend, names))
        except Exception:
            continue
    return found
