"""`lab doctor` environment inspection command."""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys

from .. import common
from .. import validator

from .helpers import lab_attr, make_factorio_parent
from .skills import summarize_default_skills_status


def cmd_doctor(a) -> int:
    """Report each tool the workbench uses; exit 1 when a required one (Factorio, Pillow) is missing."""
    ok = True
    json_out = getattr(a, "json_out", False)
    skills_info = summarize_default_skills_status()
    info: dict = {
        "engine_api_version": common.ENGINE_API_VERSION,
        "version": common.ENGINE_VERSION,
        "install_mode": common.install_mode(),
        "skills": skills_info,
        "python": {"version": platform.python_version(), "executable": sys.executable},
    }
    try:
        import PIL
        info["pillow"] = {"ok": True, "version": PIL.__version__}
        if not json_out:
            print(f"python   {platform.python_version()} ({sys.executable})")
            print(f"pillow   {PIL.__version__}")
    except ImportError:
        ok = False
        info["pillow"] = {"ok": False, "error": "python3 -m pip install -r requirements.txt"}
        if not json_out:
            print(f"python   {platform.python_version()} ({sys.executable})")
            print("pillow   MISSING: python3 -m pip install -r requirements.txt")
    try:
        fbin = common.find_factorio(a.factorio)
        ver: str | None = None
        probe_err: str | None = None
        try:
            proc = lab_attr("subprocess", subprocess).run([fbin, "--version"], capture_output=True, text=True, timeout=60)
            if proc.returncode != 0:
                probe_err = f"--version exited {proc.returncode}"
            else:
                m = re.search(r"Version:\s*(\d+\.\d+(?:\.\d+)*)\b", proc.stdout or "")
                if m:
                    ver = m.group(1)
                else:
                    probe_err = "--version did not report a Factorio version"
        except (OSError, subprocess.SubprocessError) as exc:
            probe_err = str(exc)
        docs = os.path.join(common.factorio_root(fbin), "doc-html")
        has_docs = os.path.isdir(docs)
        if probe_err is not None:
            ok = False
            info["factorio"] = {"ok": False, "path": fbin, "error": probe_err}
            info["api_docs"] = {"ok": has_docs, "path": docs}
            if not json_out:
                print(f"factorio BROKEN ({fbin}): {probe_err}")
                print(f"api docs {'found' if has_docs else 'MISSING (lab api needs ' + docs + ')'}")
        else:
            info["factorio"] = {"ok": True, "version": ver, "path": fbin}
            info["api_docs"] = {"ok": has_docs, "path": docs}
            if not json_out:
                print(f"factorio {ver} ({fbin})")
                print(f"api docs {'found' if has_docs else 'MISSING (lab api needs ' + docs + ')'}")
    except FileNotFoundError as e:
        ok = False
        info["factorio"] = {"ok": False, "error": str(e)}
        info["api_docs"] = {"ok": False}
        if not json_out:
            print(f"factorio MISSING: {e}")
    luac, is_52, warn = validator._luac_info()
    info["luac"] = {"path": luac, "lua52": is_52, "warning": warn}
    if not json_out:
        print(f"luac     {luac or 'missing'}" + (f" ({warn})" if warn else " (Lua 5.2)" if is_52 else ""))
    try:
        bbin = common.find_blender(getattr(a, "blender", None))
        info["blender"] = {"ok": True, "path": bbin}
        if not json_out:
            print(f"blender  {bbin} (only for lab render)")
    except FileNotFoundError:
        info["blender"] = {"ok": False, "path": None}
        if not json_out:
            print("blender  not found (only needed for lab render; set BLENDER_BIN)")
    if not json_out:
        s_path = skills_info.get("path") or "missing"
        print(f"engine   v{common.ENGINE_VERSION} (api={common.ENGINE_API_VERSION}, mode={common.install_mode()})")
        print(f"skills   {s_path}")
    info["ok"] = ok
    info["ready"] = ok
    if json_out:
        print(json.dumps(info, indent=2))
    else:
        print("doctor: ready" if ok else "doctor: missing required tools (see above)")
    return 0 if ok else 1


def register_doctor(sub) -> None:
    p = sub.add_parser(
        "doctor",
        parents=[make_factorio_parent()],
        help="show which Factorio, Python, Pillow, luac and Blender the workbench uses",
    )
    p.add_argument("--blender", help="Blender binary (default: $BLENDER_BIN, PATH, usual installs)")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_doctor)
