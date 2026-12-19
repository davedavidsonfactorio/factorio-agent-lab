"""Packaging layout, shim module identity, checkout guard, and `lab skills` safety tests."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import audit
import common
import factorio_agent_lab
import factorio_agent_lab.art.pack as pkg_pack
import factorio_agent_lab.art.validate as pkg_validate
import factorio_agent_lab.audit as pkg_audit
import factorio_agent_lab.cli.skills as skills_cli
import factorio_agent_lab.common as pkg_common
import factorio_agent_lab.lab as pkg_lab
import factorio_agent_lab.test_runner as pkg_test_runner
import factorio_agent_lab.validator as pkg_validator
import lab
import mod_builder
import pack
import test_runner
import validate
import validator


def test_workbench_shims_preserve_exact_module_identity():
    assert common is pkg_common
    assert audit is pkg_audit
    assert lab is pkg_lab
    assert test_runner is pkg_test_runner
    assert validator is pkg_validator
    assert pack is pkg_pack
    assert validate is pkg_validate
    assert factorio_agent_lab.ENGINE_API_VERSION == common.ENGINE_API_VERSION


def test_checkout_detection_and_wheel_decoy_resistance(tmp_path, monkeypatch):
    # Real checkout
    monkeypatch.setattr(common, "_CHECKOUT_CACHE", None)
    assert common.is_repo_checkout() is True
    assert Path(common.skills_dir()).name == "skills"
    info = common.get_engine_info()
    assert info["engine_api_version"] == common.ENGINE_API_VERSION
    assert info["install_mode"] in ("checkout", "editable")
    assert info["skills_dir"] == common.skills_dir()

    # Simulated wheel with _WHEEL_SKILLS present: must NEVER look at parent checkout/decoy
    fake_wheel_skills = tmp_path / "_skills"
    (fake_wheel_skills / "mod-audit").mkdir(parents=True)
    (fake_wheel_skills / "mod-audit" / "SKILL.md").write_text("# mod-audit\n", encoding="utf-8")
    monkeypatch.setattr(common, "_WHEEL_SKILLS", str(fake_wheel_skills))
    monkeypatch.setattr(common, "_CHECKOUT_CACHE", None)
    assert common.is_repo_checkout() is False
    assert common.install_mode() == "wheel"
    assert common.skills_dir() == str(fake_wheel_skills)


def test_wheel_install_rejects_all_eight_sandbox_commands_cleanly(monkeypatch, capsys):
    monkeypatch.setattr(common, "is_repo_checkout", lambda: False)
    monkeypatch.setattr(
        lab.mod_builder,
        "build",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("sandbox command should not call mod_builder.build")),
    )
    commands = [
        ["new-scenario", "demo"],
        ["lint"],
        ["build"],
        ["test"],
        ["bench", "demo"],
        ["render", "demo", "art/x.py"],
        ["install"],
        ["package"],
    ]
    for argv in commands:
        rc = lab.main(argv)
        out = capsys.readouterr().out
        assert rc == 2, f"expected exit 2 for {argv}, got {rc}: {out}"
        assert "not present in wheel installs" in out
        assert "lab mod" in out


def test_skills_path_list_and_symlink_install(tmp_path, capsys):
    assert lab.main(["skills", "path"]) == 0
    sdir = capsys.readouterr().out.strip()
    assert Path(sdir).is_dir()

    dest = tmp_path / "agent-skills"
    assert lab.main(["skills", "list", "--dest", str(dest), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["ok"] is True
    assert "mod-audit" in listed["skills"]
    assert all(row["status"] == "missing" for row in listed["targets"])

    # Auto mode in checkout creates symlinks
    assert lab.main(["skills", "install", "--dest", str(dest), "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True
    for skill in listed["skills"]:
        p = dest / skill
        assert p.is_symlink()
        assert (p / "SKILL.md").is_file()

    # Idempotent re-run reports up-to-date
    assert lab.main(["install-skills", "--dest", str(dest), "--json"]) == 0
    res2 = json.loads(capsys.readouterr().out)
    assert res2["ok"] is True
    assert all(r["action"] == "up-to-date" for r in res2["results"])


def test_skills_copy_mode_local_edit_protection_and_force(tmp_path, capsys):
    dest = tmp_path / "copied-skills"
    assert lab.main(["skills", "install", "--dest", str(dest), "--mode", "copy", "--only", "mod-audit", "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True
    skill_dir = dest / "mod-audit"
    assert skill_dir.is_dir() and not skill_dir.is_symlink()
    meta = json.loads((skill_dir / skills_cli.META_FILENAME).read_text(encoding="utf-8"))
    assert meta["managed_by"] == "factorio-agent-lab"
    assert len(meta["sha256"]) == 64

    # Edit SKILL.md locally -> reinstall without --force must refuse and keep edits
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n# local user edit\n", encoding="utf-8")
    assert lab.main(["skills", "install", "--dest", str(dest), "--mode", "copy", "--only", "mod-audit", "--json"]) == 1
    res_refused = json.loads(capsys.readouterr().out)
    assert res_refused["ok"] is False
    assert res_refused["results"][0]["status"] == "modified-locally"
    assert "# local user edit" in skill_md.read_text(encoding="utf-8")

    # --force overwrites cleanly
    assert lab.main(["skills", "install", "--dest", str(dest), "--mode", "copy", "--only", "mod-audit", "--force", "--json"]) == 0
    assert "# local user edit" not in skill_md.read_text(encoding="utf-8")


def test_skills_refuses_unmanaged_dir_and_unmanaged_symlink(tmp_path, capsys):
    dest = tmp_path / "unmanaged-test"
    unmanaged_dir = dest / "mod-audit"
    unmanaged_dir.mkdir(parents=True)
    (unmanaged_dir / "custom.txt").write_text("keep me", encoding="utf-8")

    ext = tmp_path / "external-skill"
    ext.mkdir()
    (ext / "SKILL.md").write_text("external", encoding="utf-8")
    os.symlink(str(ext), str(dest / "headless-testing"))

    assert lab.main(["skills", "install", "--dest", str(dest), "--only", "mod-audit", "headless-testing", "--json"]) == 1
    res = json.loads(capsys.readouterr().out)
    by_skill = {r["skill"]: r["status"] for r in res["results"]}
    assert by_skill["mod-audit"] == "unmanaged"
    assert by_skill["headless-testing"] == "symlink-unmanaged"
    assert (unmanaged_dir / "custom.txt").read_text(encoding="utf-8") == "keep me"
    assert os.readlink(dest / "headless-testing") == str(ext)


def test_skills_atomic_swap_rollback_for_dir_and_symlink(tmp_path, monkeypatch):
    # 1. Directory rollback when second os.rename fails
    orig_dir = tmp_path / "skill-dir"
    orig_dir.mkdir()
    (orig_dir / "SKILL.md").write_text("original dir", encoding="utf-8")
    stage_dir = tmp_path / ".lab-stage-dir"
    stage_dir.mkdir()
    (stage_dir / "SKILL.md").write_text("new dir", encoding="utf-8")

    real_rename = os.rename
    calls = {"n": 0}

    def flaky_rename(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated swap failure")
        return real_rename(src, dst)

    monkeypatch.setattr(skills_cli.os, "rename", flaky_rename)
    with pytest.raises(OSError, match="simulated swap failure"):
        skills_cli._atomic_swap(stage_dir, orig_dir)
    assert (orig_dir / "SKILL.md").read_text(encoding="utf-8") == "original dir"
    assert not stage_dir.exists()

    # 2. Symlink rollback when second os.rename fails
    target_a = tmp_path / "target-a"
    target_b = tmp_path / "target-b"
    target_a.mkdir()
    target_b.mkdir()
    orig_link = tmp_path / "skill-link"
    stage_link = tmp_path / ".lab-stage-link"
    os.symlink(str(target_a), str(orig_link))
    os.symlink(str(target_b), str(stage_link))

    calls["n"] = 0
    with pytest.raises(OSError, match="simulated swap failure"):
        skills_cli._atomic_swap(stage_link, orig_link)
    assert orig_link.is_symlink()
    assert os.readlink(orig_link) == str(target_a)
    assert not os.path.lexists(stage_link)


def test_skills_blocks_source_overlap_recovers_interrupted_swap_and_guards_symlinks(tmp_path, monkeypatch, capsys):
    # 1. Installing into bundled skills dir (even with --force) must fail without modifying source bytes
    src_root = Path(common.skills_dir())
    mod_audit_md = src_root / "mod-audit" / "SKILL.md"
    orig_bytes = mod_audit_md.read_bytes()
    assert lab.main(["skills", "install", "--dest", str(src_root), "--force", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert mod_audit_md.read_bytes() == orig_bytes

    # 2. Interrupted swap recovery: dst missing while .lab-bak-mod-audit-* remains -> recovers automatically
    dest = tmp_path / "recover-dest"
    dest.mkdir()
    bak = dest / ".lab-bak-mod-audit-deadbeef"
    bak.mkdir()
    (bak / "SKILL.md").write_text("user edited before crash", encoding="utf-8")
    (bak / skills_cli.META_FILENAME).write_text(json.dumps({
        "managed_by": "factorio-agent-lab",
        "skill": "mod-audit",
        "sha256": "0" * 64,
    }), encoding="utf-8")
    # Recovery restores backup -> inspect sees modified-locally -> install refuses without --force!
    assert lab.main(["skills", "install", "--dest", str(dest), "--mode", "copy", "--only", "mod-audit", "--json"]) == 1
    rec_doc = json.loads(capsys.readouterr().out)
    assert rec_doc["results"][0]["status"] == "modified-locally"
    assert (dest / "mod-audit" / "SKILL.md").read_text(encoding="utf-8") == "user edited before crash"
    assert not bak.exists()

    # 3. Decoy path containing 'factorio-agent-lab' substring is NOT treated as our managed symlink
    decoy_target = tmp_path / "factorio-agent-lab-experiments" / "skills" / "mod-audit"
    decoy_target.mkdir(parents=True)
    (decoy_target / "SKILL.md").write_text("user custom", encoding="utf-8")
    dest2 = tmp_path / "decoy-dest"
    dest2.mkdir()
    os.symlink(str(decoy_target), str(dest2 / "mod-audit"))
    status, _ = skills_cli.inspect_installed_skill(dest2 / "mod-audit", src_root / "mod-audit")
    assert status == "symlink-unmanaged"

    # 4. Symlink inside skill tree rejected by _tree_sha256
    bad_tree = tmp_path / "bad-skill"
    bad_tree.mkdir()
    ext_file = tmp_path / "ext.txt"
    ext_file.write_text("secret", encoding="utf-8")
    os.symlink(str(ext_file), str(bad_tree / "leak.md"))
    with pytest.raises(ValueError, match="symlinked file"):
        skills_cli._tree_sha256(bad_tree)

    # 5. PermissionError at CLI boundary returns clean JSON exit 2
    monkeypatch.setattr(skills_cli, "install_skills", lambda **kw: (_ for _ in ()).throw(PermissionError("read-only fs")))
    assert lab.main(["skills", "install", "--dest", str(tmp_path / "ro"), "--json"]) == 2
    err_doc = json.loads(capsys.readouterr().out)
    assert err_doc["ok"] is False and "read-only fs" in err_doc["error"]
