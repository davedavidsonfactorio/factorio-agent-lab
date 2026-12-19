"""Shared paths and Factorio/Blender discovery for the workbench (macOS, Linux, Windows)."""
from __future__ import annotations

import glob
import os
import platform
import re
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Monotonic version of the documented Python surface in ARCHITECTURE.md. External callers check this.
ENGINE_API_VERSION = 4
WORKBENCH = os.path.join(ROOT, "workbench")
SANDBOX = os.path.join(ROOT, "sandbox")
HOST_MOD = os.path.join(SANDBOX, "mod")
SCENARIOS = os.path.join(SANDBOX, "scenarios")
BUILD = os.path.join(ROOT, "build")
# The in-game test kit as its own tiny mod. The runner enables it in every test instance, so a mod's tests can
# `require("__agent-lab-harness__.harness")` without declaring a dependency or shipping the kit.
HARNESS_MOD = os.path.join(WORKBENCH, "harness")
HARNESS_NAME = "agent-lab-harness"
# Generated in test instances to hold a mod's out-of-mod test scenarios (lab.py mod test --tests DIR).
TESTS_MOD_NAME = "agent-lab-tests"
# Generated in test instances to apply --settings / --setting overrides via settings-final-fixes.lua.
SETTINGS_MOD_NAME = "agent-lab-settings"
# Generated in live audit instances to walk player GUIs and request runtime translations.
AUDIT_PROBE_MOD_NAME = "agent-lab-audit-probe"

MOD_NAME = "factorio-agent-lab"
TEMPLATE = "_template"
BASELINE = "lab-baseline"
RESERVED_SLUGS = frozenset({"host", "lab", "zz-lab", "lab-baseline", "scenarios", "lib", "locale"})
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
# Mods that ship with the game but are not part of the free headless server. Always off in test instances.
DLC_MODS = ["space-age", "quality", "elevated-rails", "recycler"]
# Names a mod under test may not use: the runner's own mods, the game's.
RESERVED_MOD_NAMES = frozenset({HARNESS_NAME, TESTS_MOD_NAME, SETTINGS_MOD_NAME, AUDIT_PROBE_MOD_NAME, "base", "core", *DLC_MODS})


def _windows_steam_libraries() -> list[str]:
    """Parse Steam libraryfolders.vdf on Windows to find additional Steam library paths."""
    pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    vdf = os.path.join(pf86, "Steam", "steamapps", "libraryfolders.vdf")
    libs: list[str] = []
    if not os.path.isfile(vdf):
        return libs
    try:
        text = open(vdf, encoding="utf-8", errors="replace").read()
    except OSError:
        return libs
    for m in re.finditer(r'"path"\s+"([^"]+)"', text):
        p = m.group(1).replace("\\\\", "\\")
        if p and p not in libs:
            libs.append(p)
    return libs


def _candidates() -> list[str]:
    home = os.path.expanduser("~")
    system = platform.system()
    if system == "Darwin":
        return [
            f"{home}/Library/Application Support/Steam/steamapps/common/Factorio/factorio.app/Contents/MacOS/factorio",
            "/Applications/factorio.app/Contents/MacOS/factorio",
        ]
    if system == "Windows":
        pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
        pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
        local = os.environ.get("LOCALAPPDATA") or ""
        cands = [
            os.path.join(pf86, "Steam", "steamapps", "common", "Factorio", "bin", "x64", "factorio.exe"),
            os.path.join(pf, "Factorio", "bin", "x64", "factorio.exe"),
        ]
        if local:
            cands.append(os.path.join(local, "Programs", "Factorio", "bin", "x64", "factorio.exe"))
        for lib in _windows_steam_libraries():
            cands.append(os.path.join(lib, "steamapps", "common", "Factorio", "bin", "x64", "factorio.exe"))
        return cands
    return [
        "/opt/factorio/bin/x64/factorio",
        f"{home}/.local/opt/factorio/bin/x64/factorio",
        f"{home}/factorio/bin/x64/factorio",
        f"{home}/.steam/steam/steamapps/common/Factorio/bin/x64/factorio",
        f"{home}/.local/share/Steam/steamapps/common/Factorio/bin/x64/factorio",
    ]


def find_factorio(explicit: str | None = None) -> str:
    """--factorio flag, then $FACTORIO_BIN, then `factorio` on PATH, then platform defaults."""
    for c in (explicit, os.environ.get("FACTORIO_BIN"), shutil.which("factorio"), *_candidates()):
        if c and os.path.isfile(os.path.expanduser(c)):
            return os.path.expanduser(c)
    raise FileNotFoundError(
        "Factorio binary not found. Pass --factorio PATH or set FACTORIO_BIN "
        "(free Linux headless server: https://factorio.com/get-download/stable/headless/linux64)."
    )


def factorio_root(binary: str) -> str:
    """Directory holding data/ and doc-html/ for a Factorio binary."""
    b = os.path.realpath(binary)
    if ".app/Contents/MacOS" in b:
        return os.path.dirname(os.path.dirname(b))  # factorio.app/Contents
    return os.path.dirname(os.path.dirname(os.path.dirname(b)))  # <root>/bin/x64/factorio


def _blender_version_key(path: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", os.path.basename(os.path.dirname(path)))]
    return tuple(nums) if nums else (0,)


def _windows_blender_candidates() -> list[str]:
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    local = os.environ.get("LOCALAPPDATA") or ""
    roots = [os.path.join(pf, "Blender Foundation")]
    if local:
        roots.append(os.path.join(local, "Programs", "Blender Foundation"))
    found: list[str] = []
    for root in roots:
        if os.path.isdir(root):
            found.extend(glob.glob(os.path.join(root, "Blender*", "blender.exe")))
    found.sort(key=_blender_version_key, reverse=True)
    found.append(r"C:\Program Files\Blender Foundation\Blender\blender.exe")
    return found


def find_blender(explicit: str | None = None) -> str:
    cands = [
        explicit,
        os.environ.get("BLENDER_BIN"),
        shutil.which("blender"),
        "/Applications/Blender.app/Contents/MacOS/Blender",
    ]
    if platform.system() == "Windows":
        cands.extend(_windows_blender_candidates())
    else:
        cands.append(r"C:\Program Files\Blender Foundation\Blender\blender.exe")
    for c in cands:
        if c and os.path.isfile(os.path.expanduser(c)):
            return os.path.expanduser(c)
    raise FileNotFoundError("Blender not found. Pass --blender PATH or set BLENDER_BIN.")


def scenario_dir(slug: str) -> str:
    return os.path.join(SCENARIOS, slug)


def list_scenarios(include_template: bool = False) -> list[str]:
    out = []
    for name in sorted(os.listdir(SCENARIOS)):
        if not os.path.isdir(os.path.join(SCENARIOS, name)):
            continue
        if name == TEMPLATE and not include_template:
            continue
        if name.startswith(".") or (name.startswith("_") and name != TEMPLATE):
            continue
        out.append(name)
    return out
