"""Tests for Issue #10: zip-aware mod info/locale/staging, info.json dependency resolver, CLI wiring, and engine parity."""
from __future__ import annotations

import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest

import common
import lab
import test_runner
import validator
from factorio_agent_lab import deps
from factorio_agent_lab.cli import sandbox


def _make_mod_dir(
    root: Path,
    name: str,
    version: str = "1.0.0",
    *,
    factorio_version: str | None = "2.1",
    dependencies: list[str] | None = None,
    folder_name: str | None = None,
    files: dict[str, str] | None = None,
) -> Path:
    d = root / (folder_name or name)
    d.mkdir(parents=True, exist_ok=True)
    info: dict = {
        "name": name,
        "version": version,
        "title": name,
        "author": "tester",
    }
    if factorio_version is not None:
        info["factorio_version"] = factorio_version
    if dependencies is not None:
        info["dependencies"] = dependencies
    (d / "info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    for rel, content in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return d


def _make_mod_zip(
    root: Path,
    name: str,
    version: str = "1.0.0",
    *,
    factorio_version: str | None = "2.1",
    dependencies: list[str] | None = None,
    zip_name: str | None = None,
    top_dir: str | None = None,
    files: dict[str, str] | None = None,
    bom: bool = False,
) -> Path:
    zpath = root / (zip_name or f"{name}_{version}.zip")
    zpath.parent.mkdir(parents=True, exist_ok=True)
    top = top_dir or f"{name}_{version}"
    info: dict = {
        "name": name,
        "version": version,
        "title": name,
        "author": "tester",
    }
    if factorio_version is not None:
        info["factorio_version"] = factorio_version
    if dependencies is not None:
        info["dependencies"] = dependencies
    encoding = "utf-8-sig" if bom else "utf-8"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(f"{top}/info.json", json.dumps(info, indent=2).encode(encoding))
        for rel, content in (files or {}).items():
            zf.writestr(f"{top}/{rel}", content.encode(encoding))
    return zpath


def _fake_factorio(tmp_path: Path) -> Path:
    fake = tmp_path / "factorio" / "bin" / "x64" / "factorio"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (tmp_path / "factorio" / "data").mkdir(parents=True, exist_ok=True)
    return fake


# ---------------------------------------------------------------- Part A: user_mods_dir, zip read_info/locale, staging


def test_user_mods_dir_moved_to_common_and_reexported():
    assert common.user_mods_dir is sandbox.user_mods_dir
    assert lab.user_mods_dir is common.user_mods_dir


def test_zip_read_info_and_parse_locale_dir(tmp_path: Path):
    z = _make_mod_zip(
        tmp_path,
        "zip-mod",
        "1.2.3",
        bom=True,
        files={
            "locale/en/a.cfg": "[item-name]\nzip-item=Zip Item\n[entity-name]\nzip-ent=Zip Entity\n",
            "locale/en/b.cfg": "[item-name]\nzip-item-2=Zip Item 2\n",
            "locale/de/a.cfg": "[item-name]\nzip-de=DE Only\n",
        },
    )
    info = validator.read_info(str(z))
    assert info["name"] == "zip-mod"
    assert info["version"] == "1.2.3"

    en = validator.parse_locale_dir(str(z), lang="en")
    assert en["item-name"] == {"zip-item", "zip-item-2"}
    assert en["entity-name"] == {"zip-ent"}
    assert validator.parse_locale_dir(str(z), lang="fr") == {}

    z_noloc = _make_mod_zip(tmp_path, "no-loc", "1.0.0")
    assert validator.parse_locale_dir(str(z_noloc), lang="en") == {}


@pytest.mark.parametrize(
    "bad_members",
    [
        {"../evil/info.json": '{"name":"evil","version":"1.0.0"}'},
        {"mod/info.json": '{"name":"mod","version":"1.0.0"}', "mod/../../escape.lua": ""},
        {"mod\\info.json": '{"name":"mod","version":"1.0.0"}'},
        {"/abs/info.json": '{"name":"mod","version":"1.0.0"}'},
        {"C:/drive/info.json": '{"name":"mod","version":"1.0.0"}'},
        {"info.json": '{"name":"mod","version":"1.0.0"}'},  # root-level info.json, no top dir
        {"mod/control.lua": ""},  # missing info.json
        {"a/info.json": '{"name":"a","version":"1.0.0"}', "b/info.json": '{"name":"b","version":"1.0.0"}'},
        {"a/info.json": '{"name":"a","version":"1.0.0"}', "extra/file.lua": ""},
    ],
)
def test_zip_read_info_rejects_zip_slip_and_malformed_layouts(tmp_path: Path, bad_members: dict[str, str]):
    zpath = tmp_path / "bad.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for member, content in bad_members.items():
            zf.writestr(member, content)
    with pytest.raises(ValueError):
        validator.read_info(str(zpath))
    with pytest.raises(ValueError):
        validator.parse_locale_dir(str(zpath))


def test_zip_read_info_rejects_corrupt_zip_and_bad_json(tmp_path: Path):
    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(b"not a zip file")
    with pytest.raises(ValueError, match="unreadable zip"):
        validator.read_info(str(corrupt))

    bad_json = tmp_path / "badjson.zip"
    with zipfile.ZipFile(bad_json, "w") as zf:
        zf.writestr("m_1.0.0/info.json", "{not json")
    with pytest.raises(ValueError, match="invalid JSON"):
        validator.read_info(str(bad_json))


@pytest.mark.parametrize(
    ("expected_name", "meta_name", "meta_version"),
    [
        ("evil", "../evil", "1.0.0"),
        ("evil", "a/b", "1.0.0"),
        ("good", "good", "../../pwn"),
        ("good", "good", "1.0.0/../../x"),
        ("good", "good", "1.0"),
        ("expected", "different", "1.0.0"),
    ],
)
def test_instance_rejects_malicious_zip_metadata_before_filesystem_mutation(
    tmp_path: Path, monkeypatch, expected_name: str, meta_name: str, meta_version: str
):
    zpath = tmp_path / "malicious.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("top/info.json", json.dumps({"name": meta_name, "version": meta_version}))
    fake = _fake_factorio(tmp_path)

    mkdtemp_called = []
    orig_mkdtemp = test_runner.tempfile.mkdtemp
    monkeypatch.setattr(test_runner.tempfile, "mkdtemp", lambda *a, **kw: mkdtemp_called.append(True) or orig_mkdtemp(*a, **kw))

    with pytest.raises(ValueError):
        test_runner.Instance({expected_name: str(zpath)}, factorio=str(fake))
    # Rejected strictly BEFORE creating any temp dir or mutating the filesystem.
    assert mkdtemp_called == []


def test_instance_zip_staging_mod_files_rejection_and_copy_fallback(tmp_path: Path, monkeypatch):
    fake = _fake_factorio(tmp_path)
    z = _make_mod_zip(tmp_path, "zip-dep", "2.3.4")

    # Reject mod_files injection on .zip
    with pytest.raises(ValueError, match="cannot inject files into zipped mod"):
        test_runner.Instance({"zip-dep": str(z)}, factorio=str(fake), mod_files={"zip-dep": {"x.lua": ""}})

    # Normal symlink staging
    with test_runner.Instance({"zip-dep": str(z)}, factorio=str(fake)) as inst:
        staged = Path(inst.mods) / "zip-dep_2.3.4.zip"
        assert staged.is_symlink()
        assert os.path.realpath(staged) == os.path.realpath(z)
        assert inst._staged_paths["zip-dep"] == str(staged)

    # Symlink fallback -> shutil.copy2
    def deny_symlink(*args, **kwargs):
        raise OSError("symlinks disabled")

    monkeypatch.setattr(os, "symlink", deny_symlink)
    with test_runner.Instance({"zip-dep": str(z)}, factorio=str(fake)) as inst:
        staged = Path(inst.mods) / "zip-dep_2.3.4.zip"
        assert staged.is_file() and not staged.is_symlink()
        assert staged.read_bytes() == z.read_bytes()


def test_instance_swap_mod_dir_zip_transitions_and_rollback_safety(tmp_path: Path, monkeypatch):
    fake = _fake_factorio(tmp_path)
    d_v1 = _make_mod_dir(tmp_path, "my-mod", "1.0.0", folder_name="my-mod-v1", files={"data.lua": "-- v1\n"})
    z_v2 = _make_mod_zip(tmp_path, "my-mod", "2.0.0", files={"data.lua": "-- v2\n"})
    z_v3 = _make_mod_zip(tmp_path, "my-mod", "3.0.0", files={"data.lua": "-- v3\n"})
    d_v4 = _make_mod_dir(tmp_path, "my-mod", "4.0.0", folder_name="my-mod-v4", files={"data.lua": "-- v4\n"})

    bad_zip = tmp_path / "bad_ver.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("top/info.json", json.dumps({"name": "my-mod", "version": "../../pwn"}))

    with test_runner.Instance({"my-mod": str(d_v1)}, factorio=str(fake)) as inst:
        mods_dir = Path(inst.mods)
        assert (mods_dir / "my-mod").exists()

        # Malformed replacement metadata MUST fail before mutating prior working entry
        with pytest.raises(ValueError):
            inst.swap_mod("my-mod", str(bad_zip))
        assert (mods_dir / "my-mod").exists()
        assert os.path.realpath(mods_dir / "my-mod") == os.path.realpath(d_v1)
        assert not list(mods_dir.glob(".lab-*"))

        # mod_files on zipped swap_mod rejected before mutating prior entry
        with pytest.raises(ValueError, match="cannot inject files into zipped mod"):
            inst.swap_mod("my-mod", str(z_v2), files={"x.lua": ""})
        assert (mods_dir / "my-mod").exists()

        # Dir -> zip transition cleans up old dir entry
        inst.swap_mod("my-mod", str(z_v2))
        assert not (mods_dir / "my-mod").exists()
        assert (mods_dir / "my-mod_2.0.0.zip").exists()

        # Simulated copy failure during swap_mod preserves prior working staged entry
        monkeypatch.setattr(os, "symlink", lambda *a, **kw: (_ for _ in ()).throw(OSError("no symlink")))
        monkeypatch.setattr(shutil, "copy2", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            inst.swap_mod("my-mod", str(z_v3))
        assert (mods_dir / "my-mod_2.0.0.zip").exists()
        assert not (mods_dir / "my-mod_3.0.0.zip").exists()
        assert not list(mods_dir.glob(".lab-*"))

        # Restore copy2 and complete zip v2 -> zip v3 -> dir v4
        monkeypatch.undo()
        inst.swap_mod("my-mod", str(z_v3))
        assert not (mods_dir / "my-mod_2.0.0.zip").exists()
        assert (mods_dir / "my-mod_3.0.0.zip").exists()

        inst.swap_mod("my-mod", str(d_v4))
        assert not (mods_dir / "my-mod_3.0.0.zip").exists()
        assert (mods_dir / "my-mod").exists()
        assert os.path.realpath(mods_dir / "my-mod") == os.path.realpath(d_v4)


# ---------------------------------------------------------------- Part B: deps parser, indexer, solver


@pytest.mark.parametrize(
    ("raw", "kind", "name", "op", "version"),
    [
        ("base >= 2.1.0", "required", "base", ">=", (2, 1, 0)),
        ("base >= 2.1", "required", "base", ">=", (2, 1, 0)),
        ("my_mod-1", "required", "my_mod-1", None, None),
        ("My Cool Mod <= 1.2.3", "required", "My Cool Mod", "<=", (1, 2, 3)),
        ("~ helper-mod = 1.0", "no-order-required", "helper-mod", "=", (1, 0, 0)),
        ("~helper-mod > 0.9.1", "no-order-required", "helper-mod", ">", (0, 9, 1)),
        ("? opt-mod < 2.0.0", "optional", "opt-mod", "<", (2, 0, 0)),
        ("?opt-mod", "optional", "opt-mod", None, None),
        ("(?) hidden-opt >= 1.5", "hidden-optional", "hidden-opt", ">=", (1, 5, 0)),
        ("(?)hidden-opt", "hidden-optional", "hidden-opt", None, None),
        ("! bad-mod", "incompatible", "bad-mod", None, None),
        ("! bad-mod >= 9.0.0", "incompatible", "bad-mod", None, None),
        ("!Bad Space Mod = 1.0.0", "incompatible", "Bad Space Mod", None, None),
    ],
)
def test_parse_dependency_all_forms(raw, kind, name, op, version):
    spec = deps.parse_dependency(raw)
    assert spec == deps.DependencySpec(raw=raw, kind=kind, name=name, op=op, version=version)


@pytest.mark.parametrize("bad", ["", "   ", "foo >= bad", "foo == 1.0.0", "foo >= 1", "!", "?", "~", "(?)", "?? foo"])
def test_parse_dependency_rejects_malformed(bad):
    with pytest.raises(ValueError):
        deps.parse_dependency(bad)


def test_version_satisfies_all_operators():
    v = (1, 2, 3)
    assert deps.version_satisfies(v, None, None)
    assert deps.version_satisfies(v, "<", (1, 2, 4)) and not deps.version_satisfies(v, "<", (1, 2, 3))
    assert deps.version_satisfies(v, "<=", (1, 2, 3)) and not deps.version_satisfies(v, "<=", (1, 2, 2))
    assert deps.version_satisfies(v, "=", (1, 2, 3)) and not deps.version_satisfies(v, "=", (1, 2, 4))
    assert deps.version_satisfies(v, ">=", (1, 2, 3)) and not deps.version_satisfies(v, ">=", (1, 2, 4))
    assert deps.version_satisfies(v, ">", (1, 2, 2)) and not deps.version_satisfies(v, ">", (1, 2, 3))


def test_index_mods_dir_sorting_and_filtering(tmp_path: Path):
    mdir = tmp_path / "mods"
    mdir.mkdir()
    # Non-mod files/folders ignored cleanly
    (mdir / "mod-list.json").write_text('{"mods":[]}', encoding="utf-8")
    (mdir / "mod-settings.dat").write_bytes(b"binary")
    (mdir / "not-a-mod").mkdir()
    (mdir / ".hidden-mod").mkdir()
    (mdir / "unrelated.zip").write_bytes(b"not a zip")

    # Same mod at multiple versions and folder vs zip at 1.5.0
    _make_mod_zip(mdir, "lib", "2.0.0")
    _make_mod_zip(mdir, "lib", "1.5.0")
    _make_mod_dir(mdir, "lib", "1.5.0", folder_name="lib_dir")
    _make_mod_dir(mdir, "lib", "1.0.0", folder_name="lib_old")

    idx = deps.index_mods_dir([str(mdir)])
    assert list(idx) == ["lib"]
    assert [(c.version, c.is_zip) for c in idx["lib"]] == [
        ("2.0.0", True),
        ("1.5.0", False),  # unpacked folder beats .zip at same version
        ("1.5.0", True),
        ("1.0.0", False),
    ]


def test_read_builtin_mod_versions_from_factorio_tree(tmp_path: Path):
    fake = _fake_factorio(tmp_path)
    data = tmp_path / "factorio" / "data"
    for name, extra in [
        ("base", {"version": "2.1.28"}),
        ("space-age", {"version": "2.1.28", "factorio_version": "2.1"}),
        ("quality", {"version": "2.1.28", "factorio_version": "2.1"}),
        ("elevated-rails", {"version": "2.1.28", "factorio_version": "2.1"}),
        ("recycler", {"version": "2.1.28", "factorio_version": "2.1"}),
    ]:
        (data / name).mkdir(parents=True, exist_ok=True)
        (data / name / "info.json").write_text(json.dumps({"name": name, **extra}), encoding="utf-8")

    fv, versions = deps.read_builtin_mod_versions(str(fake))
    assert fv == "2.1"
    assert versions["base"] == "2.1.28"
    assert versions["space-age"] == "2.1.28"
    assert versions["recycler"] == "2.1.28"

    assert deps.read_builtin_mod_versions(str(tmp_path / "missing-factorio")) == (None, {})


def test_solver_backtracking_unwinds_branch_local_transitive_deps(tmp_path: Path):
    """lib 2.0.0 -> X vs lib 1.0.0 -> Y when peer forces lib < 2.0.0: final set has Y and excludes X."""
    main = _make_mod_dir(tmp_path, "main", "1.0.0", dependencies=["lib >= 1.0.0", "peer >= 1.0.0"])
    mdir = tmp_path / "mods"
    _make_mod_dir(mdir, "lib", "2.0.0", folder_name="lib_2", dependencies=["mod-x >= 1.0.0"])
    _make_mod_dir(mdir, "lib", "1.0.0", folder_name="lib_1", dependencies=["mod-y >= 1.0.0"])
    _make_mod_dir(mdir, "peer", "1.0.0", dependencies=["lib < 2.0.0"])
    _make_mod_dir(mdir, "mod-x", "1.0.0")
    _make_mod_dir(mdir, "mod-y", "1.0.0")

    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert list(res.mods)[0] == "main"
    assert res.resolved["lib"] == "1.0.0"
    assert "mod-y" in res.mods
    assert "mod-x" not in res.mods
    assert "peer" in res.mods


def test_solver_factorio_version_filtering_and_pinned_validation(tmp_path: Path):
    main = _make_mod_dir(tmp_path, "main", "1.0.0", factorio_version="2.1", dependencies=["lib >= 1.0.0"])
    mdir = tmp_path / "mods"
    _make_mod_zip(mdir, "lib", "3.0.0", factorio_version="2.2")
    _make_mod_zip(mdir, "lib", "2.5.0", factorio_version="2.0")
    _make_mod_zip(mdir, "lib", "2.0.0", factorio_version="2.1")

    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert res.resolved == {"lib": "2.0.0"}

    # Pinned --with mod with incompatible factorio_version fails clearly
    bad_pin = _make_mod_dir(tmp_path, "bad-pin", "1.0.0", factorio_version="2.0")
    with pytest.raises(deps.DependencyResolutionError, match="factorio_version"):
        deps.resolve_mod_dependencies(str(main), explicit_with={"bad-pin": str(bad_pin)}, mods_dirs=[str(mdir)])

    # Main mod incompatible with explicit engine factorio_version fails clearly
    with pytest.raises(deps.DependencyResolutionError, match="factorio_version"):
        deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)], factorio_version="2.2")


def test_solver_builtin_versions_and_dlc_handling(tmp_path: Path):
    # base >= 2.1.29 on 2.1.28 fails cleanly
    main_impossible = _make_mod_dir(tmp_path, "main-imp", "1.0.0", dependencies=["base >= 2.1.29"])
    with pytest.raises(deps.DependencyResolutionError, match="base >= 2.1.29"):
        deps.resolve_mod_dependencies(
            str(main_impossible),
            mods_dirs=[],
            factorio_version="2.1",
            builtin_versions={"base": "2.1.28"},
        )

    # Backtracks from lib 2.0.0 (needs base >= 2.1.29) to lib 1.0.0 (needs base >= 2.1.0)
    main_bt = _make_mod_dir(tmp_path, "main-bt", "1.0.0", dependencies=["lib >= 1.0.0"])
    mdir = tmp_path / "mods"
    _make_mod_dir(mdir, "lib", "2.0.0", folder_name="lib_2", dependencies=["base >= 2.1.29"])
    _make_mod_dir(mdir, "lib", "1.0.0", folder_name="lib_1", dependencies=["base >= 2.1.0"])
    res = deps.resolve_mod_dependencies(
        str(main_bt),
        mods_dirs=[str(mdir)],
        factorio_version="2.1",
        builtin_versions={"base": "2.1.28"},
    )
    assert res.resolved == {"lib": "1.0.0"}

    # Required DLC fails with --space-age hint when space_age=False, succeeds when space_age=True
    main_dlc = _make_mod_dir(tmp_path, "main-dlc", "1.0.0", dependencies=["space-age >= 2.1.0"])
    with pytest.raises(deps.DependencyResolutionError, match="--space-age"):
        deps.resolve_mod_dependencies(str(main_dlc), space_age=False, builtin_versions={"base": "2.1.28"})
    res_sa = deps.resolve_mod_dependencies(
        str(main_dlc), space_age=True, builtin_versions={"base": "2.1.28", "space-age": "2.1.28"}
    )
    assert list(res_sa.mods) == ["main-dlc"]

    # Optional DLC skipped cleanly with note when space_age=False
    main_opt_dlc = _make_mod_dir(tmp_path, "main-opt-dlc", "1.0.0", dependencies=["? space-age >= 2.1.0"])
    res_opt = deps.resolve_mod_dependencies(str(main_opt_dlc), space_age=False)
    assert any("space-age" in s and "--space-age" in s for s in res_opt.skipped_optional)


def test_solver_unconditional_incompatibility_and_optional_version_enforcement(tmp_path: Path):
    # Unconditional '!': '! bad >= 9.0.0' still rejects 'bad 1.0.0'
    main_inc = _make_mod_dir(tmp_path, "main-inc", "1.0.0", dependencies=["! bad >= 9.0.0"])
    bad = _make_mod_dir(tmp_path, "bad", "1.0.0")
    with pytest.raises(deps.DependencyResolutionError, match="incompatible"):
        deps.resolve_mod_dependencies(str(main_inc), explicit_with={"bad": str(bad)})

    # Optional version enforcement: '? opt >= 2.0.0' fails when opt 1.0.0 is selected via --with or required dep
    main_opt = _make_mod_dir(tmp_path, "main-opt", "1.0.0", dependencies=["? opt >= 2.0.0"])
    opt_v1 = _make_mod_dir(tmp_path, "opt", "1.0.0")
    with pytest.raises(deps.DependencyResolutionError, match="optional dependency"):
        deps.resolve_mod_dependencies(str(main_opt), explicit_with={"opt": str(opt_v1)})

    # When opt 1.0.0 is NOT pinned or required, it is skipped cleanly with a note
    mdir = tmp_path / "mods"
    _make_mod_dir(mdir, "opt", "1.0.0")
    res = deps.resolve_mod_dependencies(str(main_opt), mods_dirs=[str(mdir)])
    assert list(res.mods) == ["main-opt"]
    assert any("opt" in s for s in res.skipped_optional)


def test_solver_optional_rollback_on_broken_sub_deps(tmp_path: Path):
    main = _make_mod_dir(tmp_path, "main", "1.0.0", dependencies=["? opt >= 1.0.0"])
    mdir = tmp_path / "mods"
    # opt requires present-sub AND missing-sub -> rolling back opt must NOT leak present-sub
    _make_mod_dir(mdir, "opt", "1.0.0", dependencies=["present-sub >= 1.0.0", "missing-sub >= 1.0.0"])
    _make_mod_dir(mdir, "present-sub", "1.0.0")

    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert list(res.mods) == ["main"]
    assert "present-sub" not in res.mods
    assert any("opt" in s and "missing-sub" in s for s in res.skipped_optional)


def test_solver_presence_vs_load_order_cycles(tmp_path: Path):
    # A -> B and B ~ A: PASSES (~ adds presence, no load-order edge)
    d1 = tmp_path / "case1"
    a1 = _make_mod_dir(d1, "mod-a", "1.0.0", dependencies=["mod-b >= 1.0.0"])
    m1 = d1 / "mods"
    _make_mod_dir(m1, "mod-b", "1.0.0", dependencies=["~ mod-a >= 1.0.0"])
    res = deps.resolve_mod_dependencies(str(a1), mods_dirs=[str(m1)])
    assert set(res.mods) == {"mod-a", "mod-b"}

    # A -> B and B -> A: FAILS with load-order cycle
    d2 = tmp_path / "case2"
    a2 = _make_mod_dir(d2, "mod-a", "1.0.0", dependencies=["mod-b >= 1.0.0"])
    m2 = d2 / "mods"
    _make_mod_dir(m2, "mod-b", "1.0.0", dependencies=["mod-a >= 1.0.0"])
    with pytest.raises(deps.DependencyResolutionError, match="load-order cycle"):
        deps.resolve_mod_dependencies(str(a2), mods_dirs=[str(m2)])

    # A -> B and selected B ? A: FAILS with load-order cycle
    d3 = tmp_path / "case3"
    a3 = _make_mod_dir(d3, "mod-a", "1.0.0", dependencies=["mod-b >= 1.0.0"])
    m3 = d3 / "mods"
    _make_mod_dir(m3, "mod-b", "1.0.0", dependencies=["? mod-a >= 1.0.0"])
    with pytest.raises(deps.DependencyResolutionError, match="load-order cycle"):
        deps.resolve_mod_dependencies(str(a3), mods_dirs=[str(m3)])

    # A ? B and B -> A: optional B rolls back cleanly due to cycle
    d4 = tmp_path / "case4"
    a4 = _make_mod_dir(d4, "mod-a", "1.0.0", dependencies=["? mod-b >= 1.0.0"])
    m4 = d4 / "mods"
    _make_mod_dir(m4, "mod-b", "1.0.0", dependencies=["mod-a >= 1.0.0"])
    res4 = deps.resolve_mod_dependencies(str(a4), mods_dirs=[str(m4)])
    assert list(res4.mods) == ["mod-a"]
    assert any("mod-b" in s and "cycle" in s for s in res4.skipped_optional)


def test_solver_missing_dep_error_includes_context(tmp_path: Path):
    main = _make_mod_dir(tmp_path, "main", "1.0.0", dependencies=["missing-lib >= 2.0.0"])
    mdir = tmp_path / "search-here"
    _make_mod_dir(mdir, "missing-lib", "1.0.0")
    with pytest.raises(deps.DependencyResolutionError) as exc:
        deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    msg = str(exc.value)
    assert "main" in msg
    assert "missing-lib >= 2.0.0" in msg
    assert "1.0.0" in msg
    assert str(mdir) in msg


# ---------------------------------------------------------------- Part C: CLI wiring


def test_cli_mods_dir_resolve_deps_and_json_cleanliness(tmp_path: Path, monkeypatch, capsys):
    main = _make_mod_dir(tmp_path, "my-mod", "1.0.0", dependencies=["dep-a >= 1.0.0", "? dep-opt >= 1.0.0"])
    mdir = tmp_path / "mods"
    _make_mod_zip(mdir, "dep-a", "1.2.0")

    seen_mods: list[dict[str, str]] = []
    monkeypatch.setattr(
        test_runner,
        "load_data_stage",
        lambda mods, *a, **kw: seen_mods.append(dict(mods)) or test_runner.Result(ok=True, dump={}, log=""),
    )

    # --mods-dir resolves dep-a and skips dep-opt without polluting --json stdout
    rc = lab.main(["mod", "check", str(main), "--mods-dir", str(mdir), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["mods"] == ["my-mod", "dep-a"]
    assert seen_mods[0]["dep-a"].endswith("dep-a_1.2.0.zip")

    # Non-JSON mode prints concise deps notes
    rc = lab.main(["mod", "check", str(main), "--mods-dir", str(mdir)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "deps: resolved dependencies: dep-a 1.2.0 (zip)" in out
    assert "deps: skipped optional: dep-opt" in out

    # --resolve-deps without --mods-dir defaults to common.user_mods_dir()
    monkeypatch.setattr(common, "user_mods_dir", lambda: str(mdir))
    rc = lab.main(["mod", "check", str(main), "--resolve-deps", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["mods"] == ["my-mod", "dep-a"]

    # Explicit --with pins older version over newer version in --mods-dir
    pinned_a = _make_mod_dir(tmp_path, "dep-a", "1.0.0", folder_name="pinned-dep-a")
    seen_mods.clear()
    rc = lab.main(["mod", "check", str(main), "--with", str(pinned_a), "--mods-dir", str(mdir), "--json"])
    assert rc == 0
    assert os.path.realpath(seen_mods[0]["dep-a"]) == os.path.realpath(pinned_a)


def test_cli_error_cases_and_audit_mode_guards(tmp_path: Path, capsys):
    main = _make_mod_dir(tmp_path, "my-mod", "1.0.0", dependencies=["missing >= 1.0.0"])
    empty_dir = tmp_path / "empty-mods"
    empty_dir.mkdir()
    main_zip = _make_mod_zip(tmp_path, "zipped-main", "1.0.0")

    # Primary target .zip rejected cleanly with exit 2
    assert lab.main(["mod", "check", str(main_zip), "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False and "primary target" in err["error"]

    # Missing --mods-dir -> exit 2
    assert lab.main(["mod", "check", str(main), "--mods-dir", str(tmp_path / "nope"), "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False and "--mods-dir not found" in err["error"]

    # Missing required dependency -> exit 2
    assert lab.main(["mod", "check", str(main), "--mods-dir", str(empty_dir), "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False and "missing >= 1.0.0" in err["error"]

    # audit static / package reject --mods-dir and --resolve-deps with exit 2
    assert lab.main(["mod", "audit", str(main), "static", "--mods-dir", str(empty_dir), "--json"]) == 2
    assert "--mods-dir" in json.loads(capsys.readouterr().out)["error"]

    assert lab.main(["mod", "audit", str(main), "package", "--resolve-deps", "--json"]) == 2
    assert "--resolve-deps" in json.loads(capsys.readouterr().out)["error"]


# ---------------------------------------------------------------- Part D: Real Factorio 2.1.28 engine tests


@pytest.mark.engine
def test_engine_read_builtin_mod_versions():
    fv, versions = deps.read_builtin_mod_versions()
    assert fv == "2.1"
    assert "base" in versions and versions["base"].startswith("2.1.")


@pytest.mark.engine
def test_engine_end_to_end_folder_to_zip_deps_check_audit_and_test(tmp_path: Path, capsys):
    """End-to-end on Factorio 2.1.28: main -> folder dep-a -> zipped dep-b_1.0.0.zip + missing ? dep-opt."""
    mdir = tmp_path / "mods"
    mdir.mkdir()

    # Zipped transitive dependency dep-b: provides item + locale (including locale for main-mod's widget)
    _make_mod_zip(
        mdir,
        "dep-b",
        "1.0.0",
        dependencies=["base >= 2.1.0"],
        files={
            "data.lua": (
                'data:extend({\n'
                '  {\n'
                '    type = "item",\n'
                '    name = "dep-b-ingot",\n'
                '    icon = "__base__/graphics/icons/iron-plate.png",\n'
                '    icon_size = 64,\n'
                '    subgroup = "intermediate-product",\n'
                '    order = "z[dep-b-ingot]",\n'
                '    stack_size = 50,\n'
                '  },\n'
                '})\n'
            ),
            "locale/en/dep-b.cfg": (
                "[item-name]\n"
                "dep-b-ingot=Dep B Ingot\n"
                "main-dep-widget=Main Dep Widget\n"
                "[item-description]\n"
                "dep-b-ingot=Ingot supplied by zipped dep-b.\n"
                "main-dep-widget=Widget localized via zipped dep-b.\n"
            ),
        },
    )

    # Folder dependency dep-a: depends on zipped dep-b and adds recipe crafting dep-b-ingot
    _make_mod_dir(
        mdir,
        "dep-a",
        "1.0.0",
        dependencies=["base >= 2.1.0", "dep-b >= 1.0.0"],
        files={
            "data.lua": (
                'data:extend({\n'
                '  {\n'
                '    type = "recipe",\n'
                '    name = "dep-a-ingot",\n'
                '    enabled = true,\n'
                '    categories = {"crafting"},\n'
                '    ingredients = {{type = "item", name = "iron-plate", amount = 1}},\n'
                '    results = {{type = "item", name = "dep-b-ingot", amount = 1}},\n'
                '  },\n'
                '})\n'
            ),
        },
    )

    # Target mod: depends on dep-a and optional missing dep-opt; defines item + recipe using dep-b-ingot
    main = _make_mod_dir(
        tmp_path,
        "main-dep",
        "0.1.0",
        dependencies=["base >= 2.1.0", "dep-a >= 1.0.0", "? dep-opt >= 1.0.0"],
        files={
            "data.lua": (
                'data:extend({\n'
                '  {\n'
                '    type = "item",\n'
                '    name = "main-dep-widget",\n'
                '    icon = "__base__/graphics/icons/iron-gear-wheel.png",\n'
                '    icon_size = 64,\n'
                '    subgroup = "intermediate-product",\n'
                '    order = "z[main-dep-widget]",\n'
                '    stack_size = 50,\n'
                '  },\n'
                '  {\n'
                '    type = "recipe",\n'
                '    name = "main-dep-widget",\n'
                '    enabled = true,\n'
                '    categories = {"crafting"},\n'
                '    ingredients = {{type = "item", name = "dep-b-ingot", amount = 1}},\n'
                '    results = {{type = "item", name = "main-dep-widget", amount = 1}},\n'
                '  },\n'
                '})\n'
            ),
            "control.lua": (
                "local function ensure()\n"
                "  storage.ready = true\n"
                "end\n"
                "script.on_init(ensure)\n"
                "script.on_configuration_changed(ensure)\n"
            ),
            "lab-tests/smoke/control.lua": 'if script.test_arg == "test" then require("test") end\n',
            "lab-tests/smoke/test.lua": (
                'local t = require("__agent-lab-harness__.harness")\n'
                "t.at(1, function()\n"
                '  t.check("dep_a_active", script.active_mods["dep-a"] == "1.0.0")\n'
                '  t.check("dep_b_zip_active", script.active_mods["dep-b"] == "1.0.0")\n'
                '  t.check("widget_proto", prototypes.item["main-dep-widget"] ~= nil)\n'
                "  t.done()\n"
                "end)\n"
            ),
        },
    )

    # 1. lab mod check --locale --mods-dir (verifies zipped locale recognition too; allow only
    #    toolchain [luac-version] warning in CI environments where luac5.2 is not installed).
    rc = lab.main(["mod", "check", str(main), "--locale", "--mods-dir", str(mdir)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "dep-b 1.0.0 (zip)" in out
    warn_lines = [ln for ln in out.splitlines() if ln.startswith(("WARN ", "ERROR "))]
    assert all(ln.startswith("WARN [luac-version] ") for ln in warn_lines), out

    # 2. lab mod audit all --strict --ticks 60 --mods-dir (JSON stdout clean!)
    rc = lab.main(["mod", "audit", str(main), "all", "--strict", "--ticks", "60", "--mods-dir", str(mdir), "--json"])
    raw_audit = capsys.readouterr().out
    assert rc == 0, raw_audit
    audit_doc = json.loads(raw_audit)
    assert audit_doc["ok"] is True
    assert audit_doc["errors"] == 0
    assert audit_doc["warnings"] == 0

    # 3. lab mod test --mods-dir
    rc = lab.main(["mod", "test", str(main), "--mods-dir", str(mdir)])
    test_out = capsys.readouterr().out
    assert rc == 0, test_out
    assert "PASS smoke" in test_out


@pytest.mark.engine
def test_engine_mixed_tilde_cycle_loads_cleanly(tmp_path: Path, capsys):
    """Valid mixed '~' pair (A -> B, B ~ A) resolves and loads cleanly in Factorio 2.1.28."""
    mdir = tmp_path / "mods"
    main = _make_mod_dir(tmp_path, "tilde-a", "1.0.0", dependencies=["base >= 2.1.0", "tilde-b >= 1.0.0"])
    _make_mod_dir(mdir, "tilde-b", "1.0.0", dependencies=["base >= 2.1.0", "~ tilde-a >= 1.0.0"])

    rc = lab.main(["mod", "check", str(main), "--mods-dir", str(mdir), "--json"])
    out = capsys.readouterr().out
    assert rc == 0, out
    chk = json.loads(out)
    assert chk["ok"] is True and chk["data_stage_ok"] is True and chk["errors"] == 0
    assert all(it["rule"] == "luac-version" for it in chk["issues"]), chk["issues"]


@pytest.mark.engine
def test_engine_negative_parity_unconditional_incompatibility(tmp_path: Path):
    """Both deps.resolve_mod_dependencies and direct Factorio 2.1.28 reject '! bad >= 9.0.0' vs 'bad 1.0.0'."""
    main = _make_mod_dir(tmp_path, "neg-inc", "1.0.0", dependencies=["base >= 2.1.0", "! bad-inc >= 9.0.0"])
    bad = _make_mod_dir(tmp_path, "bad-inc", "1.0.0", dependencies=["base >= 2.1.0"])

    with pytest.raises(deps.DependencyResolutionError, match="incompatible"):
        deps.resolve_mod_dependencies(str(main), explicit_with={"bad-inc": str(bad)})

    # Bypass resolver and load directly in Factorio 2.1.28
    load = test_runner.load_data_stage({"neg-inc": str(main), "bad-inc": str(bad)}, check_unused=False)
    assert not load.ok, f"Expected Factorio to reject unconditional '!' incompatibility:\n{load.tail(30)}"


@pytest.mark.engine
def test_engine_negative_parity_incompatible_optional_version(tmp_path: Path):
    """Both deps.resolve_mod_dependencies and direct Factorio 2.1.28 reject '? opt >= 2.0.0' with 'opt 1.0.0'."""
    main = _make_mod_dir(tmp_path, "neg-opt", "1.0.0", dependencies=["base >= 2.1.0", "? opt-ver >= 2.0.0"])
    opt = _make_mod_dir(tmp_path, "opt-ver", "1.0.0", dependencies=["base >= 2.1.0"])

    with pytest.raises(deps.DependencyResolutionError, match="optional dependency"):
        deps.resolve_mod_dependencies(str(main), explicit_with={"opt-ver": str(opt)})

    # Bypass resolver and load directly in Factorio 2.1.28
    load = test_runner.load_data_stage({"neg-opt": str(main), "opt-ver": str(opt)}, check_unused=False)
    assert not load.ok, f"Expected Factorio to reject incompatible optional version:\n{load.tail(30)}"


# ---------------------------------------------------------------- code review regressions


def test_malformed_candidate_deps_backtracks_and_skips_optional(tmp_path: Path):
    mdir = tmp_path / "mods"
    main = _make_mod_dir(
        tmp_path,
        "app",
        "1.0.0",
        dependencies=["base >= 2.1", "lib >= 1.0.0", "? broken-opt >= 1.0.0"],
    )
    # lib 2.0.0 has malformed dependencies (not a list); lib 1.0.0 is valid -> must backtrack to 1.0.0.
    bad_lib = mdir / "lib_2.0.0"
    bad_lib.mkdir(parents=True)
    (bad_lib / "info.json").write_text(
        json.dumps({"name": "lib", "version": "2.0.0", "factorio_version": "2.1", "dependencies": "not-a-list"}),
        encoding="utf-8",
    )
    _make_mod_dir(mdir, "lib_1.0.0", "1.0.0", dependencies=["base >= 2.1"])
    (mdir / "lib_1.0.0" / "info.json").write_text(
        json.dumps({"name": "lib", "version": "1.0.0", "factorio_version": "2.1", "dependencies": ["base >= 2.1"]}),
        encoding="utf-8",
    )
    # broken-opt has malformed dependency string -> optional branch skips cleanly with note.
    _make_mod_dir(mdir, "broken-opt", "1.0.0", dependencies=[""])

    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert res.resolved == {"lib": "1.0.0"}
    assert "broken-opt" not in res.mods
    assert any("broken-opt" in s and "invalid dependency entry" in s for s in res.skipped_optional)

    # Explicit "dependencies": null is malformed (unlike omitted key): discovered backtracks, pinned fails.
    null_lib = mdir / "null-lib_2.0.0"
    null_lib.mkdir(parents=True)
    (null_lib / "info.json").write_text(
        json.dumps({"name": "null-lib", "version": "2.0.0", "factorio_version": "2.1", "dependencies": None}),
        encoding="utf-8",
    )
    ok_null_lib = _make_mod_dir(mdir, "null-lib_1.0.0", "1.0.0", dependencies=["base >= 2.1"])
    (ok_null_lib / "info.json").write_text(
        json.dumps({"name": "null-lib", "version": "1.0.0", "factorio_version": "2.1", "dependencies": ["base >= 2.1"]}),
        encoding="utf-8",
    )
    app_null = _make_mod_dir(tmp_path, "app-null", "1.0.0", dependencies=["base >= 2.1", "null-lib >= 1.0.0"])
    res_null = deps.resolve_mod_dependencies(str(app_null), mods_dirs=[str(mdir)])
    assert res_null.resolved == {"null-lib": "1.0.0"}
    with pytest.raises(deps.DependencyResolutionError, match="must be a list"):
        deps.resolve_mod_dependencies(str(app_null), explicit_with={"null-lib": str(null_lib)})


def test_two_part_version_rejected_for_both_folders_and_zips(tmp_path: Path):
    mdir = tmp_path / "mods"
    mdir.mkdir()
    main = _make_mod_dir(tmp_path, "app", "1.0.0", dependencies=["base >= 2.1", "lib >= 1.0.0", "flib >= 1.0.0"])
    # Zip declaring 2-part version "2.0" is invalid; must be skipped for 1.9.0.
    bad_zip = _make_mod_zip(mdir, "lib", "2.0", dependencies=["base >= 2.1"])
    _make_mod_zip(mdir, "lib", "1.9.0", dependencies=["base >= 2.1"])
    # Folder declaring 2-part version "2.0" is also invalid; must be skipped for 1.9.0 zip.
    bad_dir = _make_mod_dir(mdir, "flib_2.0", "2.0", dependencies=["base >= 2.1"])
    (bad_dir / "info.json").write_text(
        json.dumps({"name": "flib", "version": "2.0", "factorio_version": "2.1", "dependencies": ["base >= 2.1"]}),
        encoding="utf-8",
    )
    _make_mod_zip(mdir, "flib", "1.9.0", dependencies=["base >= 2.1"])

    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert res.resolved == {"flib": "1.9.0", "lib": "1.9.0"}

    # Explicitly pinning either a 2-part zip or 2-part folder fails early in resolver.
    with pytest.raises(deps.DependencyResolutionError, match="expected X.Y.Z"):
        deps.resolve_mod_dependencies(str(main), explicit_with={"lib": str(bad_zip)})
    with pytest.raises(deps.DependencyResolutionError, match="expected X.Y.Z"):
        deps.resolve_mod_dependencies(str(main), explicit_with={"flib": str(bad_dir)})


def test_zip_size_limits_and_encrypted_or_unsupported_archives(tmp_path: Path, monkeypatch):
    mdir = tmp_path / "mods"
    mdir.mkdir()
    main = _make_mod_dir(tmp_path, "app", "1.0.0", dependencies=["base >= 2.1", "good >= 1.0.0"])
    good_zip = _make_mod_zip(mdir, "good", "1.0.0", files={"locale/en/g.cfg": "[item-name]\ng-x=X\n"})

    # Oversized info.json rejected cleanly
    big_info_zip = mdir / "big_1.0.0.zip"
    with zipfile.ZipFile(big_info_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big_1.0.0/info.json", json.dumps({"name": "big", "version": "1.0.0", "pad": "x" * 2048}))
    monkeypatch.setattr(validator, "MAX_ZIP_INFO_BYTES", 512)
    with pytest.raises(ValueError, match="exceeds maximum allowed size"):
        validator.read_info(str(big_info_zip))
    monkeypatch.undo()

    # Cumulative locale limit: two individually permitted files (~300 bytes each) exceed 512-byte total cap.
    big_loc_zip = _make_mod_zip(
        mdir,
        "bigloc",
        "1.0.0",
        files={
            "locale/en/a.cfg": "[item-name]\n" + ("a=1\n" * 70),
            "locale/en/b.cfg": "[item-name]\n" + ("b=2\n" * 70),
        },
    )
    monkeypatch.setattr(validator, "MAX_ZIP_LOCALE_FILE_BYTES", 400)
    monkeypatch.setattr(validator, "MAX_ZIP_LOCALE_TOTAL_BYTES", 512)
    with pytest.raises(ValueError, match="locale archive data exceeds maximum allowed size"):
        validator.parse_locale_dir(str(big_loc_zip))
    # Per-file locale limit: single ~300-byte file exceeds 200-byte per-file cap while under total cap.
    monkeypatch.setattr(validator, "MAX_ZIP_LOCALE_FILE_BYTES", 200)
    monkeypatch.setattr(validator, "MAX_ZIP_LOCALE_TOTAL_BYTES", 4096)
    with pytest.raises(ValueError, match="zip member exceeds maximum allowed size"):
        validator.parse_locale_dir(str(big_loc_zip))
    monkeypatch.undo()

    # Encrypted (RuntimeError), unsupported compression (NotImplementedError), truncated (EOFError),
    # and corrupt LZMA (lzma.LZMAError) are normalized to ValueError and skipped cleanly during indexing.
    import lzma

    enc_zip = _make_mod_zip(mdir, "enc", "1.0.0")
    unsup_zip = _make_mod_zip(mdir, "unsup", "1.0.0")
    eof_zip = _make_mod_zip(mdir, "trunc", "1.0.0")
    lzma_zip = _make_mod_zip(mdir, "badlzma", "1.0.0")
    orig_open = zipfile.ZipFile.open

    def fake_open(self, name, mode="r", pwd=None, *, force_zip64=False):
        fname = str(getattr(self, "filename", ""))
        if fname == str(enc_zip):
            raise RuntimeError("File is encrypted, password required")
        if fname == str(unsup_zip):
            raise NotImplementedError("compression type 99 not supported")
        if fname == str(eof_zip):
            raise EOFError("truncated zip member")
        if fname == str(lzma_zip):
            raise lzma.LZMAError("corrupt lzma stream")
        return orig_open(self, name, mode=mode, pwd=pwd, force_zip64=force_zip64)

    monkeypatch.setattr(zipfile.ZipFile, "open", fake_open)
    for bad in (enc_zip, unsup_zip, eof_zip, lzma_zip):
        with pytest.raises(ValueError, match="unreadable zip archive"):
            validator.read_info(str(bad))
    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert res.resolved == {"good": "1.0.0"}
    assert os.path.realpath(res.mods["good"]) == os.path.realpath(str(good_zip))


def test_solver_budget_exhaustion_propagates_distinct_error(tmp_path: Path, monkeypatch):
    mdir = tmp_path / "mods"
    main = _make_mod_dir(tmp_path, "app", "1.0.0", dependencies=["base >= 2.1", "a >= 1.0.0"])
    _make_mod_dir(mdir, "a_2", "2.0.0", dependencies=["base >= 2.1", "missing-dep >= 1.0.0"])
    (mdir / "a_2" / "info.json").write_text(
        json.dumps({"name": "a", "version": "2.0.0", "factorio_version": "2.1", "dependencies": ["base >= 2.1", "missing-dep >= 1.0.0"]}),
        encoding="utf-8",
    )
    _make_mod_dir(mdir, "a_1", "1.0.0", dependencies=["base >= 2.1"])
    (mdir / "a_1" / "info.json").write_text(
        json.dumps({"name": "a", "version": "1.0.0", "factorio_version": "2.1", "dependencies": ["base >= 2.1"]}),
        encoding="utf-8",
    )

    monkeypatch.setattr(deps, "_MAX_SOLVER_STEPS", 2)
    with pytest.raises(deps.DependencyResolutionError, match="backtracking limit"):
        deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])


def test_solver_mrv_avoids_exponential_blowup_with_many_independent_deps(tmp_path: Path):
    """Main requires lib (2 versions), 14 independent 2-version deps, and peer (1 version) forcing lib < 2.0.0."""
    mdir = tmp_path / "mods"
    ind_deps = [f"ind-{i:02d} >= 1.0.0" for i in range(14)]
    main = _make_mod_dir(
        tmp_path,
        "app-mrv",
        "1.0.0",
        dependencies=["base >= 2.1", "lib >= 1.0.0", *ind_deps, "peer >= 1.0.0"],
    )
    _make_mod_zip(mdir, "lib", "2.0.0", dependencies=["base >= 2.1"])
    _make_mod_zip(mdir, "lib", "1.0.0", dependencies=["base >= 2.1"])
    for i in range(14):
        _make_mod_zip(mdir, f"ind-{i:02d}", "2.0.0", dependencies=["base >= 2.1"])
        _make_mod_zip(mdir, f"ind-{i:02d}", "1.0.0", dependencies=["base >= 2.1"])
    _make_mod_zip(mdir, "peer", "1.0.0", dependencies=["base >= 2.1", "lib < 2.0.0"])

    res = deps.resolve_mod_dependencies(str(main), mods_dirs=[str(mdir)])
    assert res.resolved["lib"] == "1.0.0"
    assert res.resolved["peer"] == "1.0.0"
    assert res.resolved["ind-00"] == "2.0.0"


def test_swap_mod_zip_transition_atomic_and_restores_on_publish_and_cleanup_failure(tmp_path: Path, monkeypatch):
    fake_bin = tmp_path / "bin" / "x64" / "factorio"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("", encoding="utf-8")

    z1 = _make_mod_zip(tmp_path, "dep", "1.0.0")
    z2 = _make_mod_zip(tmp_path, "dep", "2.0.0")
    inst = test_runner.Instance({"dep": str(z1)}, factorio=str(fake_bin))
    try:
        old_dst = os.path.join(inst.mods, "dep_1.0.0.zip")
        new_dst = os.path.join(inst.mods, "dep_2.0.0.zip")
        assert os.path.lexists(old_dst)

        # Simulate BOTH publish failure AND stage cleanup failure: backup MUST still be restored.
        orig_rename = os.rename
        orig_remove = test_runner._remove_mod_entry

        def fail_on_publish(src, dst):
            if os.path.abspath(dst) == os.path.abspath(new_dst):
                raise OSError("simulated publish failure")
            return orig_rename(src, dst)

        def fail_on_stage_remove(path):
            if ".lab-stage-" in os.path.basename(path):
                raise OSError("simulated stage cleanup failure")
            return orig_remove(path)

        monkeypatch.setattr(os, "rename", fail_on_publish)
        monkeypatch.setattr(test_runner, "_remove_mod_entry", fail_on_stage_remove)
        with pytest.raises(OSError, match="simulated publish failure"):
            inst.swap_mod("dep", str(z2))

        # Original version MUST be restored even though stage cleanup raised OSError.
        assert os.path.lexists(old_dst)
        assert not os.path.lexists(new_dst)
        assert inst._staged_paths["dep"] == old_dst
        live_zips = [e for e in os.listdir(inst.mods) if e.endswith(".zip")]
        assert live_zips == ["dep_1.0.0.zip"]
    finally:
        shutil.rmtree(inst.work, ignore_errors=True)
