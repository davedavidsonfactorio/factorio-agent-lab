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


def test_engine_api_version_4_and_package_imports():
    import importlib
    import common

    assert common.ENGINE_API_VERSION == 4
    art_pack = importlib.import_module("art.pack")
    art_val = importlib.import_module("art.validate")
    art_ren = importlib.import_module("art.render")
    assert hasattr(art_pack, "pack") and hasattr(art_pack, "crisp") and hasattr(art_pack, "ground_shift")
    assert hasattr(art_val, "find_vanilla_entities") and hasattr(art_val, "validate_sprite_dir")
    assert hasattr(art_val, "compare_against_vanilla") and hasattr(art_val, "_has_vanilla_sprites")
    assert hasattr(art_ren, "render_machine")


def _draw_box(size=256, box=(96, 96, 160, 160), color=(200, 100, 50, 255), bg=(0, 0, 0, 0)):
    im = Image.new("RGBA", (size, size), bg)
    im.paste(color, box)
    return im


def test_pack_multiframe_aux_passes_and_info_lua(tmp_path):
    import json
    import validate

    r = tmp_path / "r"
    g = tmp_path / "g"
    p = tmp_path / "p"
    r.mkdir()

    _draw_box().save(r / "idle.png")
    sh = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    sh.putalpha(Image.new("L", (256, 256), 5))  # low-alpha shadow-catcher noise floor
    sh.paste((0, 0, 0, 100), (100, 96, 170, 160))
    sh.save(r / "shadow.png")
    for i in range(4):
        _draw_box(box=(90 + i * 2, 96, 154 + i * 2, 160)).save(r / f"working_{i:02d}.png")
        _draw_box(box=(108, 108, 148, 148), color=(40, 220, 200, 255)).save(r / f"glow_working_{i:02d}.png")
        _draw_box(box=(110, 110, 146, 146), color=(200, 200, 200, 255)).save(r / f"tint_{i:02d}.png")
    _draw_box(box=(112, 112, 144, 144), color=(30, 180, 160, 255)).save(r / "glow.png")
    (r / "render_meta.json").write_text(json.dumps({"glow_always": True}), encoding="utf-8")

    info = pack.pack(
        str(r), str(g), str(p),
        name="demo-m",
        footprint=(3, 3),
        line_length=2,
        shadow_boost=1.5,
        sharpen=0.6,
        emit_info_lua=True,
    )
    assert info["frame"] == (128, 128)
    assert info["frames"] == 4
    assert info["sheet"] == (256, 256)
    assert info["glow"] is True and info["glow_frames"] == 1 and info["glow_always"] is True
    assert info["glow_working_frames"] == 4
    assert info["recipe_tint"] is True and info["tint_frames"] == 4
    assert info["info_lua"] == str(g / "info.lua")

    assert Image.open(g / "demo-m-glow.png").size == (128, 128)
    assert Image.open(g / "demo-m-glow-working.png").size == (256, 256)
    assert Image.open(g / "demo-m-tint.png").size == (256, 256)

    # Shadow noise floored and real shadow alpha boosted from 100 to ~150
    sh_a = Image.open(g / "demo-m-shadow.png").getchannel("A")
    assert sh_a.getextrema()[1] >= 145
    assert sh_a.getbbox()[0] > 0 and sh_a.getbbox()[2] < 128

    lua_text = (g / "info.lua").read_text(encoding="utf-8")
    for token in (
        "width = 128",
        "height = 128",
        "frames = 4",
        "line_length = 2",
        f"shift = {{ 0, {pack.ground_shift(3.0)} }}",
        "glow = true",
        "glow_always = true",
        "glow_working_frames = 4",
        "recipe_tint = true",
        "tint_frames = 4",
    ):
        assert token in lua_text, lua_text

    assert validate.validate_sprite_dir(str(g), "demo-m") == []

    # Synchronized multi-frame glow_00..03 without glow_always and emit_info_lua=False
    r2 = tmp_path / "r2"
    g2 = tmp_path / "g2"
    p2 = tmp_path / "p2"
    _fake_renders(r2, frames=4)
    for i in range(4):
        _draw_box(box=(110, 110, 146, 146), color=(255, 140, 20, 255)).save(r2 / f"glow_{i:02d}.png")
    info2 = pack.pack(str(r2), str(g2), str(p2), name="demo-g", line_length=4, emit_info_lua=False)
    assert info2["glow"] is True and info2["glow_frames"] == 4 and info2["info_lua"] is None
    assert not (g2 / "info.lua").exists()
    assert Image.open(g2 / "demo-g-glow.png").size == (512, 128)
    assert validate.validate_sprite_dir(str(g2), "demo-g") == []


def test_pack_sequence_gap_and_dimension_validation(tmp_path):
    r, g, p = tmp_path / "r", tmp_path / "g", tmp_path / "p"
    _fake_renders(r, frames=3)
    pack.pack(str(r), str(g), str(p), name="unit")
    assert (g / "unit-idle.png").is_file()

    # 1. Working sequence gap (missing working_01.png) must raise ValueError and preserve existing art
    os.remove(r / "working_01.png")
    with pytest.raises(ValueError, match="gap"):
        pack.pack(str(r), str(g), str(p), name="unit")
    assert (g / "unit-idle.png").is_file()

    # 2. Restore working_01, inject auxiliary glow count mismatch
    _draw_box().save(r / "working_01.png")
    _draw_box(color=(40, 200, 180, 255)).save(r / "glow_00.png")
    _draw_box(color=(40, 200, 180, 255)).save(r / "glow_01.png")
    with pytest.raises(ValueError, match="mismatch"):
        pack.pack(str(r), str(g), str(p), name="unit")
    os.remove(r / "glow_00.png")
    os.remove(r / "glow_01.png")

    # 3. Working frame dimension mismatch
    _draw_box(size=200).save(r / "working_02.png")
    with pytest.raises(ValueError, match="size"):
        pack.pack(str(r), str(g), str(p), name="unit")
    _draw_box(size=256).save(r / "working_02.png")

    # 4. Shadow dimension mismatch
    _draw_box(size=128).save(r / "shadow.png")
    with pytest.raises(ValueError, match="shadow.png size"):
        pack.pack(str(r), str(g), str(p), name="unit")
    _draw_box(size=256).save(r / "shadow.png")

    # 5. Static glow dimension mismatch
    _draw_box(size=128).save(r / "glow.png")
    with pytest.raises(ValueError, match="glow.png size"):
        pack.pack(str(r), str(g), str(p), name="unit")
    os.remove(r / "glow.png")

    # 6. glow_working without working frames
    r_static = tmp_path / "r_static"
    _fake_renders(r_static, frames=0)
    _draw_box(color=(40, 200, 180, 255)).save(r_static / "glow_working_00.png")
    with pytest.raises(ValueError, match="without working frames"):
        pack.pack(str(r_static), str(g), str(p), name="unit")

    # 7. Non-numeric working frame filename
    _draw_box().save(r / "working_extra.png")
    with pytest.raises(ValueError, match="non-numeric"):
        pack.pack(str(r), str(g), str(p), name="unit")


def test_pack_crisp_preserves_alpha_without_halo():
    im = _draw_box(size=128, box=(32, 32, 96, 96), color=(180, 120, 60, 255))
    sharpened = pack.crisp(im, amount=0.6)
    assert sharpened.getchannel("A").tobytes() == im.getchannel("A").tobytes()
    assert sharpened.getpixel((0, 0)) == (0, 0, 0, 0)
    assert sharpened.getpixel((31, 64)) == (0, 0, 0, 0)
    assert pack.crisp(im, amount=0.0) is im
    with pytest.raises(ValueError):
        pack.crisp(im, amount=-0.1)


def test_has_vanilla_sprites_and_headless_guard(tmp_path, monkeypatch):
    import io
    import validate

    headless_ent = tmp_path / "headless" / "data" / "base" / "graphics" / "entity"
    headless_ent.mkdir(parents=True)
    assert validate._has_vanilla_sprites(str(headless_ent)) is False

    real_ent = tmp_path / "steam" / "data" / "base" / "graphics" / "entity"
    am2 = real_ent / "assembling-machine-2"
    am2.mkdir(parents=True)
    Image.new("RGBA", (64, 64), (100, 100, 100, 255)).save(am2 / "assembling-machine-2-base.png")
    assert validate._has_vanilla_sprites(str(real_ent)) is True

    # Env var pointing at headless empty dir is rejected with a warning
    warn_buf = io.StringIO()
    monkeypatch.setenv("FACTORIO_VANILLA_ENT", str(headless_ent))
    found, searched = validate.find_vanilla_entities(warn_stream=warn_buf)
    assert found == "" and searched == [str(headless_ent)]
    assert "headless" in warn_buf.getvalue()

    # Env var pointing at real dir succeeds
    monkeypatch.setenv("FACTORIO_VANILLA_ENT", str(real_ent))
    found, searched = validate.find_vanilla_entities(warn_stream=io.StringIO())
    assert found == str(real_ent) and searched == [str(real_ent)]

    # Without env var, headless candidate falls through to real candidate
    monkeypatch.delenv("FACTORIO_VANILLA_ENT", raising=False)
    monkeypatch.setattr(validate, "_vanilla_candidates", lambda factorio=None: [str(headless_ent), str(real_ent)])
    found, searched = validate.find_vanilla_entities(warn_stream=io.StringIO())
    assert found == str(real_ent)
    assert searched == [str(headless_ent), str(real_ent)]


def test_validate_sprite_dir_catches_errors(tmp_path):
    from PIL import ImageDraw
    import validate

    # Missing required files
    empty = tmp_path / "empty"
    empty.mkdir()
    errs = validate.validate_sprite_dir(str(empty), "bot")
    assert len(errs) == 3 and all("missing required file" in e for e in errs)

    # Start from a valid packed dir
    r, g, p = tmp_path / "r", tmp_path / "g", tmp_path / "p"
    _fake_renders(r, frames=2)
    pack.pack(str(r), str(g), str(p), name="bot")
    assert validate.validate_sprite_dir(str(g), "bot") == []

    # Odd dimensions on idle
    odd_dir = tmp_path / "odd"
    shutil.copytree(g, odd_dir)
    _draw_box(size=127, box=(20, 20, 80, 80)).save(odd_dir / "bot-idle.png")
    _draw_box(size=127, box=(20, 20, 80, 80)).save(odd_dir / "bot-shadow.png")
    errs = validate.validate_sprite_dir(str(odd_dir), "bot")
    assert any("must be even" in e for e in errs), errs

    # Non-RGBA mode and bad icon dimensions
    mode_dir = tmp_path / "mode"
    shutil.copytree(g, mode_dir)
    Image.new("RGB", (128, 128), (10, 20, 30)).save(mode_dir / "bot-idle.png")
    Image.new("RGBA", (32, 32), (10, 20, 30, 255)).save(mode_dir / "bot-icon.png")
    errs = validate.validate_sprite_dir(str(mode_dir), "bot")
    assert any("expected RGBA" in e for e in errs) and any("64x64 RGBA" in e for e in errs)

    # Idle, shadow, working frame, and auxiliary clipping
    clip_dir = tmp_path / "clip"
    shutil.copytree(g, clip_dir)
    im = Image.open(clip_dir / "bot-idle.png")
    ImageDraw.Draw(im).rectangle([0, 20, 4, 30], fill=(255, 0, 0, 255))
    im.save(clip_dir / "bot-idle.png")
    sh = Image.open(clip_dir / "bot-shadow.png")
    ImageDraw.Draw(sh).rectangle([sh.width - 2, 20, sh.width - 1, 30], fill=(0, 0, 0, 128))
    sh.save(clip_dir / "bot-shadow.png")
    wk = Image.open(clip_dir / "bot-working.png")
    ImageDraw.Draw(wk).rectangle([128, 20, 130, 30], fill=(255, 0, 0, 255))  # frame (1,0) left edge
    wk.save(clip_dir / "bot-working.png")
    _draw_box(size=128, box=(0, 20, 10, 30), color=(40, 200, 180, 255)).save(clip_dir / "bot-glow.png")
    errs = validate.validate_sprite_dir(str(clip_dir), "bot")
    assert any("bot-idle.png clips canvas edge" in e for e in errs), errs
    assert any("bot-shadow.png clips canvas edge" in e for e in errs), errs
    assert any("bot-working.png frame (1,0) clips canvas edge" in e for e in errs), errs
    assert any("bot-glow.png frame (0,0) clips canvas edge" in e for e in errs), errs

    # Grid alignment error on working sheet
    grid_dir = tmp_path / "grid"
    shutil.copytree(g, grid_dir)
    Image.new("RGBA", (200, 128), (10, 20, 30, 255)).save(grid_dir / "bot-working.png")
    errs = validate.validate_sprite_dir(str(grid_dir), "bot")
    assert any("is not a grid" in e for e in errs), errs


def test_compare_against_vanilla_dual_scale_and_fallback(tmp_path):
    import validate

    r, g, p = tmp_path / "r", tmp_path / "g", tmp_path / "p"
    _fake_renders(r, frames=0)
    pack.pack(str(r), str(g), str(p), name="unit", footprint=(3, 3))

    # Build a synthetic vanilla entity dir
    vdir = tmp_path / "vanilla"
    am2 = vdir / "assembling-machine-2"
    chest = vdir / "wooden-chest"
    am2.mkdir(parents=True)
    chest.mkdir(parents=True)
    _draw_box(size=128, box=(20, 20, 100, 100), color=(0, 0, 0, 120)).save(am2 / "assembling-machine-2-shadow.png")
    _draw_box(size=128, box=(20, 20, 100, 100), color=(80, 120, 180, 255)).save(am2 / "assembling-machine-2-base.png")
    _draw_box(size=160, box=(10, 10, 100, 100), color=(200, 180, 80, 255)).save(am2 / "assembling-machine-2-anim.png")
    _draw_box(size=64, box=(10, 10, 50, 50), color=(0, 0, 0, 120)).save(chest / "wooden-chest-shadow.png")
    _draw_box(size=64, box=(10, 10, 50, 50), color=(150, 110, 60, 255)).save(chest / "wooden-chest.png")

    out_dual = tmp_path / "cmp-dual.png"
    validate.compare_against_vanilla(str(g), "unit", str(out_dual), 3.0, vanilla_dir=str(vdir), include_half_scale=True)
    im_dual = Image.open(out_dual)

    out_single = tmp_path / "cmp-single.png"
    validate.compare_against_vanilla(str(g), "unit", str(out_single), 3.0, vanilla_dir=str(vdir), include_half_scale=False)
    im_single = Image.open(out_single)

    assert im_dual.width == im_single.width and im_dual.width >= 960  # 3 panels x >= 320 px
    assert im_dual.height > im_single.height  # includes 32 px/tile second row

    # Fallback when vanilla sprites are unavailable
    out_novan = tmp_path / "cmp-novan.png"
    validate.compare_against_vanilla(str(g), "unit", str(out_novan), 3.0, vanilla_dir="")
    im_novan = Image.open(out_novan)
    assert im_novan.width == im_single.width // 3


def test_lab_mod_art_cli(tmp_path, capsys):
    import json
    import lab

    r, g, p = tmp_path / "r", tmp_path / "g", tmp_path / "p"
    _fake_renders(r, frames=2)

    rc = lab.main([
        "mod", "art", "pack", str(r), str(g), str(p),
        "--name", "cli-unit", "--footprint", "2x2", "--sharpen", "--validate", "--emit-lua", "--json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["frames"] == 2 and payload["frame"] == [128, 128]
    assert "lua_snippet" in payload and (g / "info.lua").is_file()

    rc = lab.main(["mod", "art", "validate", str(g), "cli-unit", "--json"])
    assert rc == 0
    vout = json.loads(capsys.readouterr().out)
    assert vout["ok"] is True and vout["errors"] == []

    cmp_out = tmp_path / "cli-cmp.png"
    rc = lab.main(["mod", "art", "compare", str(g), "cli-unit", "--out", str(cmp_out), "--vanilla-dir", "", "--json"])
    assert rc == 0
    cout = json.loads(capsys.readouterr().out)
    assert cout["ok"] is True and cout["half_scale"] is True and cmp_out.is_file()
