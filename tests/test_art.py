import os
import shutil
import subprocess
import sys

import pytest
from PIL import Image

import camera
import cycles_gpu
import pack
from conftest import ROOT


def test_backend_order():
    assert cycles_gpu.preferred_backends("Darwin") == ("METAL",)
    assert cycles_gpu.preferred_backends("Linux")[:2] == ("OPTIX", "CUDA")


def test_camera_defaults_are_calibrated():
    cfg = camera.load()
    assert cfg["tilt_deg"] == 45.0 and cfg["square_ground"] is False and cfg["depth_stretch"] == 1.0
    assert cfg["sun_dir"] == [1.0, 0.0, -1.1]
    assert abs(camera.load(square_ground=True)["depth_stretch"] - 2 ** 0.5) < 1e-9


def _fake_renders(d, frames=4, size=256):
    os.makedirs(d, exist_ok=True)
    for name in ["idle.png", "shadow.png"] + [f"working_{i:02d}.png" for i in range(frames)]:
        im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        im.paste((200, 100, 50, 255), (96, 96, 160, 160))
        im.save(os.path.join(d, name))


def test_pack_outputs(tmp_path):
    _fake_renders(tmp_path / "r", frames=10)
    info = pack.pack(str(tmp_path / "r"), str(tmp_path / "g"), str(tmp_path / "p"), name="demo-x",
                     footprint=(2, 2), line_length=4)
    assert info["frame"] == (128, 128) and info["frames"] == 10 and info["sheet"] == (512, 384)
    assert Image.open(tmp_path / "g" / "demo-x-icon.png").size == (64, 64)
    for f in ("preview-idle.png", "preview-working.gif", "contact.png"):
        assert (tmp_path / "p" / f).is_file()
    lua = pack.lua_snippet("demo-x", 128, 128, 10, 4, "__factorio-agent-lab__/scenarios/demo/graphics")
    assert "frame_count = 10" in lua and "repeat_count = 10" in lua


def test_pack_keeps_old_art_when_render_missing(tmp_path):
    _fake_renders(tmp_path / "r")
    pack.pack(str(tmp_path / "r"), str(tmp_path / "g"), str(tmp_path / "p"), name="demo-x")
    os.remove(tmp_path / "r" / "idle.png")
    with pytest.raises(FileNotFoundError):
        pack.pack(str(tmp_path / "r"), str(tmp_path / "g"), str(tmp_path / "p"), name="demo-x")
    assert (tmp_path / "g" / "demo-x-idle.png").is_file()


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("blender") is None, reason="blender not installed")
def test_quick_render_seed(tmp_path):
    graphics = os.path.join(ROOT, "sandbox", "scenarios", "pulse-forge", "graphics")
    backup = tmp_path / "backup"
    shutil.copytree(graphics, backup)
    preview = os.path.join(ROOT, "sandbox", "scenarios", "pulse-forge", "preview")
    pbackup = tmp_path / "pbackup"
    shutil.copytree(preview, pbackup)
    try:
        p = subprocess.run([sys.executable, os.path.join(ROOT, "workbench", "lab.py"), "render", "pulse-forge",
                            "art/anvil.py", "--footprint", "2x2", "--name", "pulse-forge-anvil", "--quick"],
                           capture_output=True, text=True)
        assert p.returncode == 0, p.stdout + p.stderr
        assert "packed 4 frames" in p.stdout
    finally:
        shutil.rmtree(graphics)
        shutil.copytree(backup, graphics)
        shutil.rmtree(preview)
        shutil.copytree(pbackup, preview)


def test_pack_tall_sprite_fits_preview(tmp_path):
    d = tmp_path / "r"
    d.mkdir()
    for name in ("idle.png", "shadow.png", "working_00.png", "working_01.png"):
        im = Image.new("RGBA", (1100, 1100), (0, 0, 0, 0))
        im.paste((200, 100, 50, 255), (500, 10, 600, 1090))  # 8.5 tiles tall at 128 px: taller than a 7-tile grid
        im.save(d / name)
    pack.pack(str(tmp_path / "r"), str(tmp_path / "g"), str(tmp_path / "p"), name="demo-t", footprint=(3, 3))
    prev = Image.open(tmp_path / "p" / "preview-idle.png")
    assert min(prev.size) >= 550, f"preview {prev.size} clips a 550 px sprite"


def test_cycles_gpu_sprite_bounces_and_persistent_data(monkeypatch):
    from types import SimpleNamespace

    dev_gpu = SimpleNamespace(type="OPTIX", name="RTX", use=False)
    dev_cpu = SimpleNamespace(type="CPU", name="CPU", use=True)
    prefs = SimpleNamespace(compute_device_type="", devices=[dev_gpu, dev_cpu], get_devices=lambda: None)
    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(preferences=SimpleNamespace(addons={"cycles": SimpleNamespace(preferences=prefs)}))
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.delenv("LAB_CYCLES_DEVICE", raising=False)

    scene = SimpleNamespace(
        render=SimpleNamespace(engine="", film_transparent=False, use_persistent_data=False),
        cycles=SimpleNamespace(
            samples=0, use_adaptive_sampling=False, adaptive_threshold=0.0,
            use_denoising=False, denoising_input_passes="", device="", denoiser="",
            max_bounces=12, diffuse_bounces=4, glossy_bounces=4,
            transmission_bounces=12, transparent_max_bounces=8, volume_bounces=0,
        ),
    )
    chosen = cycles_gpu.configure_cycles(scene, samples=64, prefer=("OPTIX",), persistent_data=True, sprite_bounces=True)
    assert chosen == "OPTIX"
    assert dev_gpu.use is True and dev_cpu.use is False
    assert scene.render.use_persistent_data is True
    assert scene.render.film_transparent is True
    assert scene.cycles.denoising_input_passes == "RGB_ALBEDO_NORMAL"
    assert scene.cycles.max_bounces == 8 and scene.cycles.diffuse_bounces == 2 and scene.cycles.glossy_bounces == 2
    assert scene.cycles.transmission_bounces == 8 and scene.cycles.transparent_max_bounces == 8


def test_cycles_gpu_explicit_cpu_prefer_empty(monkeypatch):
    from types import SimpleNamespace

    dev_gpu = SimpleNamespace(type="OPTIX", name="RTX", use=False)
    dev_cpu = SimpleNamespace(type="CPU", name="CPU", use=True)
    prefs = SimpleNamespace(compute_device_type="", devices=[dev_gpu, dev_cpu], get_devices=lambda: None)
    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(preferences=SimpleNamespace(addons={"cycles": SimpleNamespace(preferences=prefs)}))
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.delenv("LAB_CYCLES_DEVICE", raising=False)

    scene = SimpleNamespace(
        render=SimpleNamespace(engine="", film_transparent=False, use_persistent_data=False),
        cycles=SimpleNamespace(
            samples=0, use_adaptive_sampling=False, adaptive_threshold=0.0,
            use_denoising=False, denoising_input_passes="", device="", denoiser="",
            max_bounces=12, diffuse_bounces=4, glossy_bounces=4,
            transmission_bounces=12, transparent_max_bounces=8, volume_bounces=0,
        ),
    )
    # gpu=False in camera.setup passes prefer=(); must stay CPU even when OPTIX is available.
    chosen = cycles_gpu.configure_cycles(scene, samples=32, prefer=(), persistent_data=True, sprite_bounces=True)
    assert chosen == "CPU"
    assert scene.cycles.device == "CPU"
    assert dev_gpu.use is False
