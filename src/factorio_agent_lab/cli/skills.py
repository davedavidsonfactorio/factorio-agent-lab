"""`lab skills path|list|install` (and `lab install-skills`) crash-safe skill management."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import stat
from pathlib import Path

from .. import common
from .helpers import _cli_err

META_FILENAME = ".lab-skill-meta.json"
_MANAGED_BY = "factorio-agent-lab"
_IGNORE_NAMES = frozenset({META_FILENAME, "__pycache__", ".DS_Store"})


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _paths_overlap(path_a: Path, path_b: Path) -> bool:
    ra = Path(os.path.realpath(path_a))
    rb = Path(os.path.realpath(path_b))
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def _tree_sha256(root: Path) -> str:
    """Deterministic SHA-256 of sorted relative POSIX paths and file bytes (rejecting symlinks/non-regular files)."""
    h = hashlib.sha256()
    entries: list[tuple[str, Path]] = []
    for dp, dns, fns in os.walk(root, followlinks=False, onerror=_raise_walk_error):
        for d in list(dns):
            if d in _IGNORE_NAMES:
                dns.remove(d)
                continue
            dpath = Path(dp) / d
            if os.path.islink(dpath):
                raise ValueError(f"refusing symlinked directory in skill tree: {dpath}")
        dns.sort()
        for fn in sorted(fns):
            if fn in _IGNORE_NAMES or fn.endswith(".pyc"):
                continue
            full = Path(dp) / fn
            if os.path.islink(full):
                raise ValueError(f"refusing symlinked file in skill tree: {full}")
            st = os.lstat(full)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"refusing non-regular file in skill tree: {full}")
            rel = full.relative_to(root).as_posix()
            entries.append((rel, full))
    entries.sort(key=lambda x: x[0])
    for rel, full in entries:
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(full.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()


def discover_skills(src_root: Path | None = None) -> list[str]:
    root = Path(common.skills_dir()) if src_root is None else src_root
    out: list[str] = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir() and (entry / "SKILL.md").is_file():
            out.append(entry.name)
    return out


def target_dirs(agent: str = "agents", scope: str = "user", dest: str | None = None) -> list[Path]:
    if dest:
        return [Path(os.path.expanduser(dest))]
    base = Path.home() if scope == "user" else Path.cwd()
    if agent == "agents":
        return [base / ".agents" / "skills"]
    if agent == "claude":
        return [base / ".claude" / "skills"]
    return [base / ".agents" / "skills", base / ".claude" / "skills"]


def _is_verified_lab_skill_dir(target_path: Path, skill_name: str) -> bool:
    """True only when `target_path` is a verified factorio-agent-lab checkout or installed wheel skill dir."""
    if target_path.name != skill_name:
        return False
    parent = target_path.parent
    # Installed wheel layout: <site-packages>/factorio_agent_lab/_skills/<skill>
    if parent.name == "_skills" and parent.parent.name == "factorio_agent_lab":
        pkg_init = parent.parent / "__init__.py"
        if pkg_init.is_file():
            return True
    # Verified git checkout layout: <repo>/skills/<skill>
    if parent.name == "skills":
        repo_root = parent.parent
        host_info = repo_root / "sandbox" / "mod" / "info.json"
        if (repo_root / "bin" / "lab").is_file() and host_info.is_file():
            try:
                info = json.loads(host_info.read_text(encoding="utf-8-sig"))
                return isinstance(info, dict) and info.get("name") == "factorio-agent-lab"
            except (OSError, json.JSONDecodeError):
                return False
    return False


def _is_our_symlink(dst: Path, src: Path) -> tuple[bool, bool]:
    """Return (is_ours, is_current) for an existing symlink `dst` without loose substring matching."""
    try:
        os.readlink(dst)
    except OSError:
        return False, False
    resolved = Path(os.path.realpath(dst))
    src_real = Path(os.path.realpath(src))
    if resolved == src_real:
        return True, True
    if _is_verified_lab_skill_dir(resolved, src.name):
        return True, False
    return False, False


def inspect_installed_skill(dst: Path, src: Path, src_hash: str | None = None) -> tuple[str, str]:
    """Inspect `<target>/<skill>` without dereferencing unmanaged symlinks."""
    if not os.path.lexists(dst):
        return "missing", ""
    if os.path.islink(dst):
        ours, current = _is_our_symlink(dst, src)
        if ours and current:
            return "symlink-current", os.readlink(dst)
        if ours:
            return "symlink-stale", os.readlink(dst)
        return "symlink-unmanaged", os.readlink(dst)
    if not dst.is_dir():
        return "unmanaged", "not a directory"
    meta_path = dst / META_FILENAME
    if not meta_path.is_file():
        return "unmanaged", "missing managed metadata"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "unmanaged", "unreadable managed metadata"
    if not isinstance(meta, dict) or meta.get("managed_by") != _MANAGED_BY:
        return "unmanaged", "not managed by factorio-agent-lab"
    recorded = meta.get("sha256")
    if not isinstance(recorded, str) or not recorded:
        return "unmanaged", "missing sha256 in metadata"
    actual = _tree_sha256(dst)
    if actual != recorded:
        return "modified-locally", "local edits differ from installed stamp"
    want = src_hash if src_hash is not None else _tree_sha256(src)
    if actual == want:
        return "current", meta.get("engine_version", "")
    return "stale", meta.get("engine_version", "")


def _remove_entry(path: Path) -> None:
    if os.path.islink(path) or path.is_file():
        os.unlink(path)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _atomic_swap(stage: Path, dst: Path) -> None:
    """Crash-safe replacement with rollback for both directories and symlinks."""
    backup: Path | None = None
    if os.path.lexists(dst):
        backup = dst.parent / f".lab-bak-{dst.name}-{secrets.token_hex(6)}"
        os.rename(dst, backup)
    try:
        os.rename(stage, dst)
    except Exception:
        if backup is not None and os.path.lexists(backup):
            os.rename(backup, dst)
        if os.path.lexists(stage):
            _remove_entry(stage)
        raise
    if backup is not None and os.path.lexists(backup):
        _remove_entry(backup)


def _recover_interrupted_swap(target_dir: Path, skill: str) -> bool:
    """Recover an interrupted `_atomic_swap` if `dst` is missing while a `.lab-bak-<skill>-*` backup remains."""
    if not target_dir.is_dir():
        return False
    dst = target_dir / skill
    bak_prefix = f".lab-bak-{skill}-"
    stage_prefix = f".lab-stage-{skill}-"
    backups: list[Path] = []
    stages: list[Path] = []
    for entry in target_dir.iterdir():
        if entry.name.startswith(bak_prefix):
            backups.append(entry)
        elif entry.name.startswith(stage_prefix):
            stages.append(entry)

    recovered = False
    if not os.path.lexists(dst) and backups:
        backups.sort(key=lambda p: os.lstat(p).st_mtime_ns, reverse=True)
        os.rename(backups[0], dst)
        recovered = True
        for extra_bak in backups[1:]:
            _remove_entry(extra_bak)
    for stg in stages:
        _remove_entry(stg)
    return recovered


def _stage_copy(src: Path, target_dir: Path, skill: str, src_hash: str) -> Path:
    stage = target_dir / f".lab-stage-{skill}-{secrets.token_hex(6)}"
    shutil.copytree(src, stage, symlinks=False, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    try:
        staged_hash = _tree_sha256(stage)
        if staged_hash != src_hash:
            raise OSError(f"staged skill '{skill}' failed integrity verification (hash mismatch)")
        meta = {
            "managed_by": _MANAGED_BY,
            "skill": skill,
            "engine_version": common.ENGINE_VERSION,
            "engine_api_version": common.ENGINE_API_VERSION,
            "sha256": src_hash,
        }
        (stage / META_FILENAME).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    except Exception:
        _remove_entry(stage)
        raise
    return stage


def _stage_symlink(src: Path, target_dir: Path, skill: str) -> Path:
    stage = target_dir / f".lab-stage-{skill}-{secrets.token_hex(6)}"
    os.symlink(str(src), str(stage))
    return stage


def install_skills(
    *,
    agent: str = "agents",
    scope: str = "user",
    dest: str | None = None,
    mode: str = "auto",
    only: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> tuple[bool, list[dict], list[str]]:
    """Install bundled skills into target director(y/ies). Returns (ok, results, warnings)."""
    src_root = Path(common.skills_dir())
    available = discover_skills(src_root)
    if only:
        unknown = [s for s in only if s not in available]
        if unknown:
            raise ValueError(f"unknown skill(s): {', '.join(unknown)}; available: {', '.join(available)}")
        selected = [s for s in available if s in set(only)]
    else:
        selected = available

    eff_mode = ("symlink" if common.install_mode() in ("checkout", "editable") else "copy") if mode == "auto" else mode
    targets = target_dirs(agent=agent, scope=scope, dest=dest)

    results: list[dict] = []
    warnings: list[str] = []
    all_ok = True

    for tdir in targets:
        if _paths_overlap(tdir, src_root):
            raise ValueError(
                f"refusing to install skills into destination overlapping bundled source tree: {tdir}"
            )
        if not dry_run:
            tdir.mkdir(parents=True, exist_ok=True)
        real_src_root = Path(os.path.realpath(src_root))
        real_tdir = Path(os.path.realpath(tdir))
        for skill in selected:
            src = src_root / skill
            dst = tdir / skill
            # Check the entry path inside resolved `tdir` without dereferencing an existing symlink leaf at `dst`.
            dst_entry_loc = real_tdir / skill
            if (
                dst_entry_loc == real_src_root
                or dst_entry_loc.is_relative_to(real_src_root)
                or real_src_root.is_relative_to(dst_entry_loc)
            ):
                raise ValueError(
                    f"refusing to install skill '{skill}' into destination overlapping source tree: {dst}"
                )
            if not dry_run:
                _recover_interrupted_swap(tdir, skill)
            src_hash = _tree_sha256(src)
            cur_status, detail = inspect_installed_skill(dst, src, src_hash=src_hash)

            if cur_status in ("modified-locally", "unmanaged", "symlink-unmanaged") and not force:
                all_ok = False
                results.append({
                    "skill": skill,
                    "target": str(dst),
                    "mode": eff_mode,
                    "action": "refused",
                    "status": cur_status,
                    "detail": detail or "pass --force to overwrite",
                })
                continue

            if eff_mode == "symlink" and cur_status == "symlink-current":
                results.append({
                    "skill": skill,
                    "target": str(dst),
                    "mode": eff_mode,
                    "action": "up-to-date",
                    "status": cur_status,
                })
                continue
            if eff_mode == "copy" and cur_status == "current":
                results.append({
                    "skill": skill,
                    "target": str(dst),
                    "mode": eff_mode,
                    "action": "up-to-date",
                    "status": cur_status,
                })
                continue

            action = "installed" if cur_status == "missing" else "updated"
            if dry_run:
                results.append({
                    "skill": skill,
                    "target": str(dst),
                    "mode": eff_mode,
                    "action": f"would-{action[:-2]}e" if action == "updated" else "would-install",
                    "status": cur_status,
                })
                continue

            used_mode = eff_mode
            if eff_mode == "symlink":
                try:
                    stage = _stage_symlink(src, tdir, skill)
                except OSError as exc:
                    warnings.append(f"{skill}: symlink unavailable ({exc}); fell back to copy mode")
                    used_mode = "copy"
                    stage = _stage_copy(src, tdir, skill, src_hash)
            else:
                stage = _stage_copy(src, tdir, skill, src_hash)

            _atomic_swap(stage, dst)
            results.append({
                "skill": skill,
                "target": str(dst),
                "mode": used_mode,
                "action": action,
                "status": "symlink-current" if used_mode == "symlink" else "current",
            })

    return all_ok, results, warnings


def summarize_default_skills_status() -> dict:
    """Quick summary of bundled skills and their state in `~/.agents/skills` for `lab doctor`."""
    try:
        src_root = Path(common.skills_dir())
    except FileNotFoundError:
        return {"ok": False, "path": None, "installed": {}}
    skills = discover_skills(src_root)
    default_dir = Path.home() / ".agents" / "skills"
    statuses: dict[str, str] = {}
    for s in skills:
        st, _ = inspect_installed_skill(default_dir / s, src_root / s)
        statuses[s] = st
    return {"ok": True, "path": str(src_root), "default_target": str(default_dir), "statuses": statuses}


def cmd_skills_path(a) -> int:
    print(common.skills_dir())
    return 0


def cmd_skills_list(a) -> int:
    json_out = getattr(a, "json_out", False)
    src_root = Path(common.skills_dir())
    skills = discover_skills(src_root)
    targets = target_dirs(agent=a.agent, scope=a.scope, dest=a.dest)
    rows = []
    for tdir in targets:
        for s in skills:
            st, detail = inspect_installed_skill(tdir / s, src_root / s)
            rows.append({"skill": s, "target": str(tdir / s), "status": st, "detail": detail})
    if json_out:
        print(json.dumps({
            "ok": True,
            "skills_dir": str(src_root),
            "install_mode": common.install_mode(),
            "skills": skills,
            "targets": rows,
        }, indent=2))
        return 0
    print(f"skills source: {src_root} (install_mode={common.install_mode()})")
    for row in rows:
        extra = f" ({row['detail']})" if row["detail"] else ""
        print(f"  {row['skill']:20s} {row['status']:18s} {row['target']}{extra}")
    return 0


def cmd_skills_install(a) -> int:
    json_out = getattr(a, "json_out", False)
    try:
        ok, results, warnings = install_skills(
            agent=a.agent,
            scope=a.scope,
            dest=a.dest,
            mode=a.mode,
            only=a.only,
            force=a.force,
            dry_run=a.dry_run,
        )
    except (FileNotFoundError, ValueError) as exc:
        return _cli_err(f"skills install: {exc}", json_out, code=2)

    if json_out:
        print(json.dumps({
            "ok": ok,
            "install_mode": common.install_mode(),
            "warnings": warnings,
            "results": results,
        }, indent=2))
        return 0 if ok else 1

    for w in warnings:
        print(f"WARN: {w}")
    for r in results:
        extra = f" ({r['detail']})" if r.get("detail") else ""
        print(f"  {r['action']:13s} {r['skill']:20s} [{r['mode']}] -> {r['target']}{extra}")
    if not ok:
        print("skills install: refused to overwrite locally modified or unmanaged skill(s); re-run with --force to replace")
        return 1
    return 0


def _add_install_args(p) -> None:
    p.add_argument("--agent", choices=["agents", "claude", "all"], default="agents",
                   help="target agent skills layout (default: agents -> ~/.agents/skills)")
    p.add_argument("--scope", choices=["user", "project"], default="user",
                   help="install into user home (~/) or current project (./) (default: user)")
    p.add_argument("--dest", metavar="DIR", help="explicit target directory (overrides --agent/--scope)")
    p.add_argument("--mode", choices=["auto", "symlink", "copy"], default="auto",
                   help="auto: symlink from git checkout, copy+stamp from wheel (default: auto)")
    p.add_argument("--only", nargs="+", metavar="NAME", help="install only these skill names")
    p.add_argument("--force", action="store_true", help="overwrite unmanaged or locally modified skills")
    p.add_argument("--dry-run", action="store_true", help="show planned actions without modifying files")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")


def register_skills(sub, parser_class=None) -> None:
    p = sub.add_parser("skills", help="locate, inspect, or install bundled Factorio 2.1 agent skills")
    sp_kw = {"parser_class": parser_class} if parser_class is not None else {}
    ssub = p.add_subparsers(dest="skills_cmd", required=True, **sp_kw)

    sp_path = ssub.add_parser("path", help="print the bundled skills directory path")
    sp_path.set_defaults(fn=cmd_skills_path)

    sp_list = ssub.add_parser("list", help="list bundled skills and their installation status")
    sp_list.add_argument("--agent", choices=["agents", "claude", "all"], default="agents")
    sp_list.add_argument("--scope", choices=["user", "project"], default="user")
    sp_list.add_argument("--dest", metavar="DIR")
    sp_list.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    sp_list.set_defaults(fn=cmd_skills_list)

    sp_inst = ssub.add_parser("install", help="install bundled skills into an agent skills directory")
    _add_install_args(sp_inst)
    sp_inst.set_defaults(fn=cmd_skills_install)

    # Convenience alias (Decision D3)
    alias = sub.add_parser("install-skills", help="alias for `lab skills install`")
    _add_install_args(alias)
    alias.set_defaults(fn=cmd_skills_install)
