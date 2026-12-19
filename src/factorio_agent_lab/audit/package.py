"""Mod Portal readiness checks and clean zip packager."""
import json
import os
import struct
import tempfile
import zipfile
from pathlib import Path

from .. import common
from .. import validator

from .changelog import audit_changelog_text
from .core import Finding, _SEMVER_RE, _STRAY_NAMES, _STRAY_SUFFIXES

_PACKAGE_EXCLUDE_DIRS = frozenset({"lab-tests", "lab-preview", "art", ".git", "__pycache__"})


def _check_thumbnail_png(path: Path) -> tuple[tuple[int, int] | None, str | None, str | None]:
    """Return ((width, height), error_message, warning_message) for a thumbnail PNG."""
    try:
        from PIL import Image
    except ImportError:
        try:
            with open(path, "rb") as f:
                hdr = f.read(24)
            if len(hdr) == 24 and hdr[:8] == b"\x89PNG\r\n\x1a\n" and hdr[12:16] == b"IHDR":
                return (
                    struct.unpack(">II", hdr[16:24]),
                    None,
                    "Pillow not installed: thumbnail.png integrity could not be fully verified (install Pillow)",
                )
            return None, "thumbnail.png is not a valid PNG", None
        except OSError as exc:
            return None, f"unreadable thumbnail.png: {exc}", None

    try:
        with Image.open(path) as im:
            if im.format != "PNG":
                return None, f"thumbnail.png must be PNG, got {im.format}", None
            size = (im.width, im.height)
            im.verify()
        # Re-open and decode pixel data so truncated IDAT streams fail loudly
        with Image.open(path) as im2:
            im2.load()
        return size, None, None
    except Exception as exc:  # noqa: BLE001 - corrupt/truncated PNG
        return None, f"corrupt or truncated thumbnail.png: {exc}", None


def _is_excluded_package_rel(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return True
    for d in parts[:-1]:
        if d.startswith(".") or d in _STRAY_NAMES or d in _PACKAGE_EXCLUDE_DIRS:
            return True
    fn = parts[-1]
    return fn.startswith(".") or fn in _STRAY_NAMES or fn.endswith(_STRAY_SUFFIXES)


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def package_mod(
    mod_dir: str | Path,
    out_dir: str | Path | None = None,
    *,
    strict: bool = False,
) -> tuple[list[Finding], str | None]:
    """Validate Mod Portal readiness and atomically build a clean `<name>_<version>.zip`."""
    findings: list[Finding] = []
    mod_root = Path(mod_dir)
    if not mod_root.is_dir():
        findings.append(Finding("ERROR", "package-info", str(mod_dir), "mod directory does not exist"))
        return findings, None
    mod_real = _safe_resolve(mod_root)
    if mod_real is None:
        findings.append(Finding("ERROR", "package-info", str(mod_dir), "could not resolve mod directory"))
        return findings, None

    try:
        out_root = Path(out_dir).resolve() if out_dir is not None else (mod_real.parent / "dist")
    except (OSError, RuntimeError) as exc:
        findings.append(Finding("ERROR", "package-out", str(out_dir), f"invalid output directory: {exc}"))
        return findings, None
    if out_root == mod_real:
        findings.append(
            Finding(
                "ERROR",
                "package-out",
                str(out_root),
                "output directory must not be the mod root itself (use a separate --out directory such as dist)",
            )
        )
        return findings, None

    info_path = mod_root / "info.json"
    info_resolved = _safe_resolve(info_path)
    if info_resolved is None or not info_resolved.is_file() or not info_resolved.is_relative_to(mod_real):
        findings.append(Finding("ERROR", "package-info", str(mod_dir), "info.json missing or escapes mod directory"))
        return findings, None

    try:
        info = json.loads(info_resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        findings.append(Finding("ERROR", "package-info", "info.json", f"invalid info.json: {exc}"))
        return findings, None
    if not isinstance(info, dict):
        findings.append(Finding("ERROR", "package-info", "info.json", "info.json must be a JSON object"))
        return findings, None

    for req in ("name", "version", "title", "author", "factorio_version"):
        val = info.get(req)
        if not isinstance(val, str) or not val.strip():
            findings.append(Finding("ERROR", "package-info", "info.json", f"missing required field '{req}'"))

    name = info.get("name")
    if isinstance(name, str) and name.strip():
        if not validator.MOD_NAME_RE.match(name):
            findings.append(Finding("ERROR", "package-info", "info.json", f"invalid mod name {name!r}"))
        elif name in common.RESERVED_MOD_NAMES:
            findings.append(Finding("ERROR", "package-info", "info.json", f"mod name {name!r} is reserved"))

    ver = str(info.get("version") or "")
    m_ver = _SEMVER_RE.match(ver)
    if not m_ver or tuple(int(g) for g in m_ver.groups()) == (0, 0, 0) or any(int(g) > 65535 for g in m_ver.groups()):
        findings.append(Finding("ERROR", "package-info", "info.json", f"version {ver!r} must be X.Y.Z (0..65535, not 0.0.0)"))

    if info.get("factorio_version") and info.get("factorio_version") != "2.1":
        findings.append(
            Finding("WARN", "package-info", "info.json", f"factorio_version is {info.get('factorio_version')!r}; target is '2.1'")
        )

    cl_path = mod_root / "changelog.txt"
    if cl_path.exists() or cl_path.is_symlink():
        cl_resolved = _safe_resolve(cl_path)
        if cl_resolved is None or not cl_resolved.is_file() or not cl_resolved.is_relative_to(mod_real):
            findings.append(Finding("ERROR", "package-symlink", "changelog.txt", "changelog.txt escapes mod directory or is broken"))
        else:
            findings.extend(audit_changelog_text(cl_resolved.read_text(encoding="utf-8-sig", errors="replace"), "changelog.txt"))
    else:
        findings.append(Finding("WARN", "package-changelog", str(name or mod_dir), "changelog.txt not found (recommended for Mod Portal)"))

    thumb = mod_root / "thumbnail.png"
    if not thumb.exists() and not thumb.is_symlink():
        findings.append(Finding("WARN", "package-thumbnail", str(name or mod_dir), "thumbnail.png missing (Mod Portal recommends 144x144 PNG)"))
    else:
        thumb_resolved = _safe_resolve(thumb)
        if thumb_resolved is None or not thumb_resolved.is_file() or not thumb_resolved.is_relative_to(mod_real):
            findings.append(Finding("ERROR", "package-symlink", "thumbnail.png", "thumbnail.png escapes mod directory or is broken"))
        else:
            sz, err_msg, warn_msg = _check_thumbnail_png(thumb_resolved)
            if err_msg:
                findings.append(Finding("ERROR", "package-thumbnail", "thumbnail.png", err_msg))
            else:
                if warn_msg:
                    findings.append(Finding("WARN", "package-thumbnail", "thumbnail.png", warn_msg))
                if sz != (144, 144):
                    findings.append(Finding("WARN", "package-thumbnail", "thumbnail.png", f"size is {sz}, Mod Portal recommends 144x144"))

    pkg_stem = f"{name}_{ver}" if (isinstance(name, str) and name and ver) else "mod"
    final_zip = out_root / f"{pkg_stem}.zip"
    prune_out_dir = out_root.is_relative_to(mod_real)

    def _on_walk_error(exc: OSError) -> None:
        subject = exc.filename or str(mod_real)
        try:
            subject = Path(subject).relative_to(mod_real).as_posix()
        except ValueError:
            pass
        findings.append(Finding("ERROR", "package-read", subject, f"could not scan mod directory: {exc}"))

    # Walk mod files once up front: enforce containment and readability before writing any zip.
    pack_files: list[tuple[Path, str]] = []
    for dp, dirnames, filenames in os.walk(mod_real, followlinks=False, onerror=_on_walk_error):
        dp_path = Path(dp)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.startswith(".") or d in _STRAY_NAMES or d in _PACKAGE_EXCLUDE_DIRS:
                continue
            d_path = dp_path / d
            if d_path.is_symlink():
                rel = d_path.relative_to(mod_real).as_posix()
                findings.append(
                    Finding("ERROR", "package-symlink", rel, "directory symlinks are not supported in Mod Portal packages")
                )
                continue
            if prune_out_dir and d_path == out_root:
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fn in sorted(filenames):
            if fn.startswith(".") or fn in _STRAY_NAMES or fn.endswith(_STRAY_SUFFIXES):
                continue
            full = dp_path / fn
            rel = full.relative_to(mod_real).as_posix()
            if full.is_symlink():
                resolved = _safe_resolve(full)
                if resolved is None or not resolved.is_relative_to(mod_real) or not resolved.is_file():
                    findings.append(
                        Finding("ERROR", "package-symlink", rel, "symlink escapes mod folder, loops, or does not target a regular file")
                    )
                    continue
                target_rel = resolved.relative_to(mod_real)
                if _is_excluded_package_rel(target_rel) or (prune_out_dir and resolved.is_relative_to(out_root)):
                    findings.append(
                        Finding(
                            "ERROR",
                            "package-symlink",
                            rel,
                            f"symlink targets excluded path '{target_rel.as_posix()}'",
                        )
                    )
                    continue
                pack_files.append((resolved, f"{pkg_stem}/{rel}"))
                continue
            if not full.is_file():
                continue
            pack_files.append((full, f"{pkg_stem}/{rel}"))

    if any(f.severity == "ERROR" or (strict and f.severity == "WARN") for f in findings):
        return findings, None

    out_root.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{pkg_stem}-", suffix=".zip.tmp", dir=str(out_root))
    os.close(fd)
    tmp_zip = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for src_path, arcname in pack_files:
                zf.write(src_path, arcname)
        os.replace(tmp_zip, final_zip)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise

    findings.append(
        Finding("INFO", "package-built", str(final_zip), f"wrote {len(pack_files)} files ({final_zip.stat().st_size} bytes)")
    )
    return findings, str(final_zip)
