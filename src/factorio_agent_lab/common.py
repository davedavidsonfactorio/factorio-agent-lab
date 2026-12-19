"""Shared paths and Factorio/Blender discovery for the workbench (macOS, Linux, Windows)."""
from __future__ import annotations

import glob
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import urllib.parse
import urllib.request

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
# Backwards-compatible alias for sibling-clone callers expecting common.WORKBENCH.
WORKBENCH = PKG_DIR
ART_DIR = os.path.join(PKG_DIR, "art")
_WHEEL_SKILLS = os.path.join(PKG_DIR, "_skills")

# Monotonic version of the documented Python surface in ARCHITECTURE.md. External callers check this.
ENGINE_API_VERSION = 4

_CHECKOUT_CACHE: bool | None = None


def _detect_version() -> str:
    try:
        return importlib.metadata.version("factorio-agent-lab")
    except importlib.metadata.PackageNotFoundError:
        return "0.4.0-dev"


ENGINE_VERSION = _detect_version()


def _candidate_repo_root() -> str | None:
    """Return the candidate git checkout root iff PKG_DIR sits at <root>/src/factorio_agent_lab."""
    if os.path.basename(PKG_DIR) != "factorio_agent_lab":
        return None
    src_dir = os.path.dirname(PKG_DIR)
    if os.path.basename(src_dir) != "src":
        return None
    return os.path.dirname(src_dir)


def is_repo_checkout() -> bool:
    """True only when running from an ownership-verified factorio-agent-lab git checkout (never in wheels)."""
    global _CHECKOUT_CACHE
    if _CHECKOUT_CACHE is not None:
        return _CHECKOUT_CACHE
    if os.path.isdir(_WHEEL_SKILLS):
        _CHECKOUT_CACHE = False
        return False
    cand = _candidate_repo_root()
    if not cand:
        _CHECKOUT_CACHE = False
        return False
    bin_lab = os.path.join(cand, "bin", "lab")
    scen_dir = os.path.join(cand, "sandbox", "scenarios")
    host_info = os.path.join(cand, "sandbox", "mod", "info.json")
    if not (os.path.isfile(bin_lab) and os.path.isdir(scen_dir) and os.path.isfile(host_info)):
        _CHECKOUT_CACHE = False
        return False
    try:
        info = json.loads(open(host_info, encoding="utf-8-sig").read())
        ok = isinstance(info, dict) and info.get("name") == "factorio-agent-lab"
    except (OSError, json.JSONDecodeError):
        ok = False
    _CHECKOUT_CACHE = ok
    return ok


def _is_editable_install() -> bool:
    cand = _candidate_repo_root()
    if not cand:
        return False
    try:
        dist = importlib.metadata.distribution("factorio-agent-lab")
        raw = dist.read_text("direct_url.json")
        if raw:
            data = json.loads(raw)
            if not (data.get("dir_info") or {}).get("editable"):
                return False
            url = data.get("url") or ""
            if url.startswith("file://"):
                parsed = urllib.parse.urlparse(url)
                url_path = urllib.request.url2pathname(parsed.path)
                return os.path.realpath(url_path) == os.path.realpath(cand)
            return False
    except (importlib.metadata.PackageNotFoundError, OSError, json.JSONDecodeError):
        pass
    return False


def install_mode() -> str:
    """Return 'wheel', 'editable', or 'checkout'."""
    if os.path.isdir(_WHEEL_SKILLS):
        return "wheel"
    if is_repo_checkout() and _is_editable_install():
        return "editable"
    if is_repo_checkout():
        return "checkout"
    return "wheel"


def skills_dir() -> str:
    """Locate bundled agent skills (package-owned wheel _skills first, then verified repo checkout skills/)."""
    if os.path.isdir(_WHEEL_SKILLS):
        return _WHEEL_SKILLS
    if is_repo_checkout():
        cand = os.path.join(ROOT, "skills")
        if os.path.isdir(cand):
            return cand
    raise FileNotFoundError(
        "Factorio Agent Lab skills directory not found in package or repository checkout."
    )


def _git_head_sha() -> str | None:
    if not is_repo_checkout():
        return None
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if top.returncode != 0 or os.path.realpath(top.stdout.strip()) != os.path.realpath(ROOT):
            return None
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def get_engine_info() -> dict:
    """Return structured engine metadata (API version, package version, install mode, paths, git SHA)."""
    try:
        sdir: str | None = skills_dir()
    except FileNotFoundError:
        sdir = None
    return {
        "engine_api_version": ENGINE_API_VERSION,
        "version": ENGINE_VERSION,
        "install_mode": install_mode(),
        "pkg_dir": PKG_DIR,
        "skills_dir": sdir,
        "git_sha": _git_head_sha(),
    }


ROOT = _candidate_repo_root() if is_repo_checkout() else PKG_DIR
SANDBOX = os.path.join(ROOT, "sandbox")
HOST_MOD = os.path.join(SANDBOX, "mod")
SCENARIOS = os.path.join(SANDBOX, "scenarios")
BUILD = os.path.join(ROOT, "build")
# The in-game test kit as its own tiny mod. The runner enables it in every test instance, so a mod's tests can
# `require("__agent-lab-harness__.harness")` without declaring a dependency or shipping the kit.
HARNESS_MOD = os.path.join(PKG_DIR, "harness")
BASELINE_SRC = os.path.join(PKG_DIR, "baseline")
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


def user_mods_dir() -> str:
    """Locate the user's Factorio mods directory across macOS, Windows, and Linux (standard, Snap, Flatpak)."""
    system = platform.system()
    if system == "Darwin":
        return os.path.expanduser("~/Library/Application Support/factorio/mods")
    if system == "Windows":
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming")
        return os.path.join(appdata, "Factorio", "mods")
    candidates = [
        os.path.expanduser("~/.factorio/mods"),
        os.path.expanduser("~/snap/steam/common/.factorio/mods"),
        os.path.expanduser("~/.var/app/com.valvesoftware.Steam/.factorio/mods"),
    ]
    for path in candidates:
        if os.path.isfile(os.path.join(path, "mod-list.json")):
            return path
    for path in candidates:
        if os.path.isdir(path):
            return path
    return candidates[0]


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
