"""Static checks for scenario folders and the host mod: contract, Lua 5.2 traps, assets, sprites, PR scope.

Fast (no Factorio needed). The engine-side checks (prototype isolation, in-game tests, UPS) live in
sandbox/mod/lib/guard.lua and test_runner.py. Suppress a Lua rule on one line with `-- lab:allow-<rule>`.
"""
from __future__ import annotations

import glob
import json
import os

from . import common
import lzma
import re
import shutil
import subprocess
import zipfile
import zlib
from dataclasses import dataclass

from .common import HOST_MOD, MOD_NAME, ROOT, SCENARIOS, SLUG_RE, TEMPLATE, list_scenarios

MAX_TEST_TICKS = 18000
MAX_UPS_BUDGET_MS = 5.0
MAX_GRAPHICS_BYTES = 10 * 1024 * 1024
MAX_PREVIEW_BYTES = 1024 * 1024
MAX_SPRITE_PX = 4096
MAX_FILE_BYTES = 1024 * 1024  # any single file outside graphics/ (keeps .blend files and saves out of git)
REQUIRED = ["scenario.json", "control.lua", "test.lua", "NOTES.md"]
FORBIDDEN = ["info.json", "data.lua", "data-updates.lua", "data-final-fixes.lua", "settings.lua",
             "settings-updates.lua", "settings-final-fixes.lua", "scenarios_manifest.lua", "description.json"]
TEST_HOOK = re.compile(r"""if\s+script\.test_arg\s*==\s*(["'])test\1\s+then\s+require\(?\s*(["'])test\2\s*\)?\s+end""")
# Left in a fresh copy of _template (lab.py new-scenario fills the slug; the rest is the author's job).
PLACEHOLDERS = {
    "author": "your-github-handle",
    "agent": "which agent/model built this",
}
SUMMARY_PLACEHOLDER = "One or two sentences players see"
LOCALE_BANNED_SECTIONS = ("mod-name", "mod-description", "mod-setting-name", "mod-setting-description")
PNG_PATH_RE = re.compile(r"(^|[\s\"'=:])(/(Users|home|root|tmp|var|private|mnt|opt)/|~/|[A-Za-z]:[\\/])|\.blend\b")
ASSET_RE = re.compile(r"__factorio-agent-lab__/([^\"'\s\)\]]+)")


@dataclass
class Issue:
    severity: str  # ERROR | WARN
    rule: str
    path: str
    line: int
    message: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"{self.severity} [{self.rule}] {loc}: {self.message}"


def strip_lua(src: str, keep_strings: bool = False, *, keep_line_comments: bool = False) -> str:
    """Blank out comments and string literals (newlines kept) so code rules don't fire inside them.

    keep_line_comments preserves short comments for inline audit directives.
    keep_strings=True blanks comments only, for rules that match on string contents (the test hook)."""
    out, i, n = [], 0, len(src)

    def long_open(pos):
        if pos < n and src[pos] == "[":
            j = pos + 1
            while j < n and src[j] == "=":
                j += 1
            if j < n and src[j] == "[":
                return j - pos - 1
        return None

    def skip_long(pos, eqs):
        close = "]" + "=" * eqs + "]"
        end = src.find(close, pos)
        end = n if end < 0 else end + len(close)
        out.append(re.sub(r"[^\n]", " ", src[pos:end]))
        return end

    while i < n:
        c = src[i]
        if src.startswith("--", i):
            eqs = long_open(i + 2)
            if eqs is not None:
                out.append("  ")
                i = skip_long(i + 2, eqs)
                continue
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(src[i:j] if keep_line_comments else " " * (j - i))
            i = j
            continue
        if c == "[" and long_open(i) is not None:
            if keep_strings:
                eqs = long_open(i)
                close = "]" + "=" * eqs + "]"
                end = src.find(close, i)
                end = n if end < 0 else end + len(close)
                out.append(src[i:end])
                i = end
            else:
                i = skip_long(i, long_open(i))
            continue
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(src[i:j] if keep_strings else re.sub(r"[^\n]", " ", src[i:j]))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


LUA_RULES = [
    ("lua52", re.compile(r"//"), "'//' integer division is Lua 5.3+; Factorio runs Lua 5.2 (use math.floor)"),
    ("lua52", re.compile(r"<<|>>|&|\||~(?!=)"), "bitwise operators are Lua 5.3+; use bit32"),
    ("no-goto", re.compile(r"\bgoto\b|::\w+::"), "goto/labels: keep scenario code to plain Lua 5.2 control flow"),
    ("lua52", re.compile(r"\butf8\.|\bmath\.(type|tointeger|ult|maxinteger|mininteger)\b"), "Lua 5.3+ stdlib, not in Factorio"),
    ("no-os-io", re.compile(r"(?<![.\w])(os|io)\.\w"), "os/io do not exist in Factorio's Lua sandbox"),
    ("no-global", re.compile(r"(?<![.\w])global\s*[.\[]"), "Factorio 2.0+ renamed `global` to `storage`"),
    ("no-math-random", re.compile(r"\bmath\.random(seed)?\b"), "sandbox style: use game.create_random_generator() kept in storage (math.random shares the map's generator)"),
    ("no-active-write", re.compile(r"\.active\s*=(?!=)"), "LuaEntity.active is read-only in 2.1; use disabled_by_script"),
    ("no-fluidbox", re.compile(r"\.fluidbox\b"), "LuaEntity.fluidbox is gone in 2.1 for pumps/pipes; use get_fluid_count etc."),
]


_LUAC_CACHE: tuple[str | None, bool, str | None] | None = None


def _luac_info() -> tuple[str | None, bool, str | None]:
    """Return (luac_path, is_lua_52, warning_msg). Prefers luac5.2; falls back to generic luac with a warning."""
    global _LUAC_CACHE
    if _LUAC_CACHE is not None:
        return _LUAC_CACHE
    exe = shutil.which("luac5.2")
    if exe:
        _LUAC_CACHE = (exe, True, None)
        return _LUAC_CACHE
    generic = shutil.which("luac")
    if generic:
        v0 = "unknown"
        try:
            r = subprocess.run([generic, "-v"], capture_output=True, text=True, timeout=5)
            ver = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            v0 = ver[0] if ver else "unknown"
            if "Lua 5.2" in v0:
                _LUAC_CACHE = (generic, True, None)
                return _LUAC_CACHE
        except (OSError, subprocess.SubprocessError):
            pass
        m_ver = re.search(r"Lua\s+(\d+)\.(\d+)", v0)
        if m_ver and (int(m_ver.group(1)), int(m_ver.group(2))) < (5, 2):
            _LUAC_CACHE = (
                None,
                False,
                f"luac5.2 not installed (system luac is {v0}, older than Factorio's 5.2; syntax checks skipped)",
            )
            return _LUAC_CACHE
        _LUAC_CACHE = (
            generic,
            False,
            f"luac5.2 not installed (using {v0} for syntax checks; install lua5.2 for exact Factorio 5.2 checks)",
        )
        return _LUAC_CACHE
    _LUAC_CACHE = (None, False, "luac not installed; Lua syntax compilation checks skipped (install lua5.2)")
    return _LUAC_CACHE


def _luac() -> str | None:
    return _luac_info()[0]


# Sandbox style rules that are legal Factorio Lua (or overly noisy on non-entity tables):
# in your own mod (lint_mod) they are warnings, not errors.
# Factorio's math.random is deterministic (seeded per map), Lua 5.2 has goto, and `.active = ...`
# is legal on plain Lua tables and LuaLogisticSection.active in Factorio 2.1.
MOD_WARN_RULES = frozenset({"no-goto", "no-math-random", "no-active-write"})


def lint_lua(path: str, rel: str, issues: list[Issue], warn_rules: frozenset = frozenset()) -> None:
    raw = open(path, encoding="utf-8", errors="replace").read()
    raw_lines = raw.splitlines()
    luac, is_52, warn = _luac_info()
    if warn and not any(i.rule == "luac-version" for i in issues):
        issues.append(Issue("WARN", "luac-version", "toolchain", 0, warn))
    if luac:
        p = subprocess.run([luac, "-p", path], capture_output=True, text=True)
        if p.returncode != 0:
            err = ((p.stderr or p.stdout).strip().splitlines() or ["syntax error"])[0]
            if not (not is_52 and "const variable" in err):  # Lua 5.5-only complaint about valid 5.2
                issues.append(Issue("ERROR", "lua-syntax", rel, 0, err))
    for i, line in enumerate(strip_lua(raw).splitlines(), 1):
        raw_line = raw_lines[i - 1] if i <= len(raw_lines) else ""
        for rule, pat, msg in LUA_RULES:
            if pat.search(line) and f"lab:allow-{rule}" not in raw_line:
                issues.append(Issue("WARN" if rule in warn_rules else "ERROR", rule, rel, i, msg))


def _assets(path: str, rel: str, slug: str, mod_root_for_assets: str, issues: list[Issue]) -> None:
    own = f"scenarios/{slug}/"
    for i, line in enumerate(open(path, encoding="utf-8-sig", errors="replace").read().splitlines(), 1):
        code = line.split("--", 1)[0]
        for m in ASSET_RE.finditer(code):
            asset = m.group(1)
            if not asset.startswith(own) or ".." in asset.split("/"):
                issues.append(Issue("ERROR", "asset-scope", rel, i, f"'{m.group(0)}' must live under __{MOD_NAME}__/{own}"))
                continue
            on_disk = os.path.join(mod_root_for_assets, asset[len(own):])
            if not os.path.splitext(asset)[1]:  # a prefix joined with suffixes in Lua: some file must match
                if glob.glob(glob.escape(on_disk) + "*"):
                    continue
            if not os.path.exists(on_disk):
                issues.append(Issue("ERROR", "asset-exists", rel, i, f"'{m.group(0)}' does not exist"))


def _locale(path: str, rel: str, issues: list[Issue], forbid_title_keys: bool,
            scope_prefix: str | None = None) -> None:
    """scope_prefix: for prototypes.cfg, which mod_builder promotes to mod-level locale; every key must
    start with it so a scenario cannot rename vanilla or another scenario's prototypes for everyone."""
    seen: dict[tuple[str, str], int] = {}
    section = ""
    for i, line in enumerate(open(path, encoding="utf-8-sig", errors="replace").read().splitlines(), 1):
        s = line.strip()
        if not s or s.startswith(("#", ";")):
            continue
        if s.startswith("["):
            if not s.endswith("]"):
                issues.append(Issue("ERROR", "locale-syntax", rel, i, "unterminated [section]"))
            section = s.strip("[]")
            if scope_prefix is not None and section in LOCALE_BANNED_SECTIONS:
                issues.append(Issue("ERROR", "locale-scope", rel, i, f"[{section}] belongs to the host mod"))
            continue
        if "=" not in s:
            issues.append(Issue("ERROR", "locale-syntax", rel, i, "expected key=value"))
            continue
        key = s.split("=", 1)[0].strip()
        if scope_prefix is not None and section not in LOCALE_BANNED_SECTIONS and not key.startswith(scope_prefix):
            issues.append(Issue("ERROR", "locale-scope", rel, i,
                                f"prototype locale key '{key}' must start with '{scope_prefix}' (it is merged mod-wide)"))
        if forbid_title_keys and not section and key in ("scenario-name", "description"):
            issues.append(Issue("ERROR", "locale-generated", rel, i,
                                f"'{key}' is generated from scenario.json title/summary; remove it"))
        if (section, key) in seen:
            issues.append(Issue("ERROR", "locale-duplicate", rel, i, f"duplicate key [{section}] {key} (first on line {seen[(section, key)]})"))
        seen[(section, key)] = i


def _png_metadata(im, rel: str, issues: list[Issue]) -> None:
    """Text chunks (tEXt/iTXt/zTXt) can carry the author's local paths (Blender stamps, editors)."""
    for k, v in (getattr(im, "text", None) or {}).items():
        if PNG_PATH_RE.search(f"{k}={v}"):
            issues.append(Issue("ERROR", "sprite-metadata", rel, 0,
                                f"PNG text chunk '{k}' contains a local path; re-save with workbench/art/pack.py"))
            return


def _safe_relpath(path: str, base: str) -> str:
    """Relative path using '/' separators, falling back to abspath across Windows drives."""
    try:
        return os.path.relpath(path, base).replace(os.sep, "/")
    except ValueError:
        return os.path.abspath(path).replace(os.sep, "/")


def _sprites(gfx_dir: str, rel_dir: str, issues: list[Issue]) -> None:
    try:
        from PIL import Image
    except ImportError:
        issues.append(Issue("WARN", "pillow", rel_dir, 0, "Pillow not installed: sprite checks skipped (pip install Pillow)"))
        return
    total = 0
    for dirpath, _, files in os.walk(gfx_dir):
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            rel = os.path.join(rel_dir, _safe_relpath(full, gfx_dir))
            total += os.path.getsize(full)
            if fn.startswith("."):
                continue
            if not fn.lower().endswith(".png"):
                issues.append(Issue("ERROR", "sprite-format", rel, 0, "graphics/ holds PNG files only"))
                continue
            try:
                with Image.open(full) as im:
                    w, h, mode = im.width, im.height, im.mode
                    im.load()  # text chunks after IDAT are only read on load
                    _png_metadata(im, rel, issues)
            except Exception as e:  # noqa: BLE001 - any decode failure is a lint error
                issues.append(Issue("ERROR", "sprite-format", rel, 0, f"unreadable PNG: {e}"))
                continue
            if mode != "RGBA":
                issues.append(Issue("ERROR", "sprite-format", rel, 0, f"PNG must be RGBA, got {mode}"))
            if w > MAX_SPRITE_PX or h > MAX_SPRITE_PX:
                issues.append(Issue("ERROR", "sprite-size", rel, 0, f"{w}x{h} exceeds {MAX_SPRITE_PX}px (split the sheet)"))
            if fn.endswith("-icon.png") and (w, h) != (64, 64):
                issues.append(Issue("ERROR", "sprite-size", rel, 0, f"icons are 64x64, got {w}x{h}"))
    if total > MAX_GRAPHICS_BYTES:
        issues.append(Issue("ERROR", "graphics-budget", rel_dir, 0, f"{total / 1e6:.1f} MB exceeds {MAX_GRAPHICS_BYTES / 1e6:.0f} MB"))


def lint_scenario(sdir: str, slug: str | None = None) -> list[Issue]:
    slug = slug or os.path.basename(os.path.normpath(sdir))
    rel_root = _safe_relpath(sdir, ROOT)
    issues: list[Issue] = []
    if slug != TEMPLATE and not SLUG_RE.match(slug):
        issues.append(Issue("ERROR", "slug", rel_root, 0, f"'{slug}' must match {SLUG_RE.pattern} (lowercase kebab-case)"))
    elif slug in common.RESERVED_SLUGS:
        issues.append(Issue("ERROR", "slug", rel_root, 0, f"'{slug}' is reserved for the host mod"))
    for fn in REQUIRED:
        if not os.path.isfile(os.path.join(sdir, fn)):
            issues.append(Issue("ERROR", "required-file", os.path.join(rel_root, fn), 0, "missing"))
    for fn in FORBIDDEN:
        if os.path.exists(os.path.join(sdir, fn)):
            issues.append(Issue("ERROR", "forbidden-file", os.path.join(rel_root, fn), 0,
                                "scenarios may not ship mod-level files (the host mod owns them)"))

    meta_path = os.path.join(sdir, "scenario.json")
    if os.path.isfile(meta_path):
        rel = os.path.join(rel_root, "scenario.json")
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
        except json.JSONDecodeError as e:
            issues.append(Issue("ERROR", "scenario-json", rel, 0, f"invalid JSON: {e}"))
            meta = None
        if isinstance(meta, dict):
            for key in ("title", "author", "summary"):
                if not isinstance(meta.get(key), str) or not meta[key].strip():
                    issues.append(Issue("ERROR", "scenario-json", rel, 0, f"'{key}' must be a non-empty string"))
            if isinstance(meta.get("title"), str) and len(meta["title"]) > 60:
                issues.append(Issue("ERROR", "scenario-json", rel, 0, "title is longer than 60 characters"))
            ticks = meta.get("test_ticks", 600)
            if not isinstance(ticks, int) or isinstance(ticks, bool) or not 1 <= ticks <= MAX_TEST_TICKS:
                issues.append(Issue("ERROR", "scenario-json", rel, 0, f"test_ticks must be an integer 1..{MAX_TEST_TICKS}"))
            budget = meta.get("ups_budget_ms", 2.0)
            if not isinstance(budget, (int, float)) or isinstance(budget, bool) or not 0 < budget <= MAX_UPS_BUDGET_MS:
                issues.append(Issue("ERROR", "scenario-json", rel, 0, f"ups_budget_ms must be in (0, {MAX_UPS_BUDGET_MS}]"))
        elif meta is not None:
            issues.append(Issue("ERROR", "scenario-json", rel, 0, "must be a JSON object"))
        if isinstance(meta, dict) and slug != TEMPLATE:
            for key, ph in PLACEHOLDERS.items():
                if meta.get(key) == ph:
                    issues.append(Issue("ERROR", "placeholder", rel, 0, f"fill in '{key}' (still the template's '{ph}')"))
            if isinstance(meta.get("summary"), str) and meta["summary"].startswith(SUMMARY_PLACEHOLDER):
                issues.append(Issue("ERROR", "placeholder", rel, 0, "write a real 'summary' for the scenario list"))
    notes = os.path.join(sdir, "NOTES.md")
    if slug != TEMPLATE and os.path.isfile(notes) and re.search(
            r"(?m)^#\s*Notes:\s*<slug>", open(notes, encoding="utf-8", errors="replace").read()):
        issues.append(Issue("ERROR", "placeholder", os.path.join(rel_root, "NOTES.md"), 0, "replace '<slug>' with the scenario slug"))

    control = os.path.join(sdir, "control.lua")
    if os.path.isfile(control) and not TEST_HOOK.search(
            strip_lua(open(control, encoding="utf-8", errors="replace").read(), keep_strings=True)):
        issues.append(Issue("ERROR", "test-hook", os.path.join(rel_root, "control.lua"), 0,
                            'must end with: if script.test_arg == "test" then require("test") end'))
    test = os.path.join(sdir, "test.lua")
    if os.path.isfile(test):
        src = strip_lua(open(test, encoding="utf-8", errors="replace").read())
        if ".done(" not in src:
            issues.append(Issue("ERROR", "test-done", os.path.join(rel_root, "test.lua"), 0,
                                "test.lua must call harness done() so the run can finish"))

    for dirpath, dirnames, files in os.walk(sdir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]
        for fn in files:
            full = os.path.join(dirpath, fn)
            rel = _safe_relpath(full, ROOT)
            parts = _safe_relpath(full, sdir).split("/")
            if fn.endswith(".lua"):
                lint_lua(full, rel, issues)
                _assets(full, rel, slug, sdir, issues)
            elif fn.endswith(".cfg") and parts[0] == "locale":
                promoted = len(parts) == 3 and parts[2] == "prototypes.cfg"
                _locale(full, rel, issues, forbid_title_keys=not promoted,
                        scope_prefix=f"{slug}-" if promoted else None)
            if parts[0] not in ("graphics", "preview") and os.path.getsize(full) > MAX_FILE_BYTES:
                issues.append(Issue("ERROR", "file-size", rel, 0,
                                    f"{os.path.getsize(full) / 1e6:.1f} MB; files outside graphics/ must stay under 1 MB"))
            if parts[0] == "preview" and os.path.getsize(full) > MAX_PREVIEW_BYTES:
                issues.append(Issue("ERROR", "preview-size", rel, 0, "preview files must be under 1 MB"))
            if parts[0] == "preview" and fn.lower().endswith(".png"):
                try:
                    from PIL import Image
                    with Image.open(full) as im:
                        im.load()
                        _png_metadata(im, rel, issues)
                except Exception:  # noqa: BLE001 - previews are best-effort; graphics/ is checked strictly
                    pass
            if parts[0] == "art" and not fn.endswith((".py", ".md")):
                issues.append(Issue("WARN", "art-sources", rel, 0, "art/ is for Blender scripts; renders belong in graphics/"))

    gfx = os.path.join(sdir, "graphics")
    if os.path.isdir(gfx):
        _sprites(gfx, _safe_relpath(gfx, ROOT), issues)
        art = os.path.join(sdir, "art")
        if not (os.path.isdir(art) and any(f.endswith(".py") for f in os.listdir(art))):
            issues.append(Issue("ERROR", "art-sources", _safe_relpath(gfx, ROOT), 0,
                                "graphics/ needs the Blender script(s) that made it in art/*.py"))
    return issues


def lint_host_mod() -> list[Issue]:
    issues: list[Issue] = []
    for dirpath, _, files in os.walk(HOST_MOD):
        for fn in files:
            full = os.path.join(dirpath, fn)
            if fn.endswith(".lua"):
                lint_lua(full, _safe_relpath(full, ROOT), issues)
            elif fn.endswith(".cfg"):
                _locale(full, _safe_relpath(full, ROOT), issues, forbid_title_keys=False)
    info = json.load(open(os.path.join(HOST_MOD, "info.json"), encoding="utf-8"))
    if info.get("name") != MOD_NAME or info.get("factorio_version") != "2.1":
        issues.append(Issue("ERROR", "info-json", "sandbox/mod/info.json", 0, f"name must be {MOD_NAME}, factorio_version 2.1"))
    return issues


def lint_all(slugs: list[str] | None = None) -> list[Issue]:
    issues = lint_host_mod()
    seen_luac_warn = any(i.rule == "luac-version" for i in issues)
    for slug in slugs if slugs is not None else list_scenarios(include_template=True):
        for item in lint_scenario(os.path.join(SCENARIOS, slug), slug):
            if item.rule == "luac-version":
                if seen_luac_warn:
                    continue
                seen_luac_warn = True
            issues.append(item)
    return issues


SCENARIO_PATH = re.compile(r"^sandbox/scenarios/(?!_template/)([^/]+)/")  # _template ships with the core


def check_scope(changed: list[str]) -> tuple[list[Issue], list[str], bool]:
    """PR scope: a scenario PR touches exactly one sandbox/scenarios/<slug>/ and nothing else.

    Returns (issues, touched scenario slugs, core_changed). Core changes (workbench, host mod, CI,
    docs) are fine on their own; mixing them with a scenario folder is an error so scenario PRs stay
    reviewable and conflict-free.
    """
    slugs = sorted({m.group(1) for p in changed if (m := SCENARIO_PATH.match(p))})
    core = [p for p in changed if not SCENARIO_PATH.match(p)]
    issues = []
    if len(slugs) > 1:
        issues.append(Issue("ERROR", "pr-scope", "", 0, f"one scenario per PR, this one touches: {', '.join(slugs)}"))
    if slugs and core:
        shown = ", ".join(core[:5]) + (" ..." if len(core) > 5 else "")
        issues.append(Issue("ERROR", "pr-scope", "", 0,
                            f"scenario PRs may only touch sandbox/scenarios/{slugs[0]}/; also changed: {shown}"))
    return issues, slugs, bool(core)


def check_sprite_specs(dump: dict, mod_dir: str, mod_name: str = MOD_NAME) -> list[Issue]:
    """Headless Factorio never loads sprites, so check every sprite spec of mod `mod_name` (files under
    __<mod_name>__/, read from mod_dir) in a --dump-data dump against the real PNG: file exists, icon_size
    fits, and width/height x frames x lines fit the sheet. Default: the sandbox anthology."""
    try:
        from PIL import Image
    except ImportError:
        return [Issue("WARN", "pillow", "", 0, "Pillow not installed: sprite spec checks skipped "
                                               "(python3 -m pip install -r requirements.txt)")]

    prefix = f"__{mod_name}__/"
    issues: list[Issue] = []
    sizes: dict[str, tuple[int, int] | None] = {}

    def size_of(path: str):
        if path not in sizes:
            full = os.path.join(mod_dir, path[len(prefix):])
            if not os.path.isfile(full):
                sizes[path] = None
            elif not path.lower().endswith(".png"):
                sizes[path] = (0, 0)  # exists; not a sprite sheet (sound, shader...)
            else:
                with Image.open(full) as im:
                    sizes[path] = im.size
        return sizes[path]

    def num(v, default: int = 0) -> int:
        try:
            return int(v) if v is not None and not isinstance(v, bool) else default
        except (TypeError, ValueError):
            return default

    def dims(node) -> tuple[int, int]:
        size = node.get("size")
        if isinstance(size, list) and len(size) >= 2:
            return num(size[0]), num(size[1])
        return num(node.get("width", size)), num(node.get("height", size))

    def walk(node, where: str):
        if isinstance(node, list):
            for x in node:
                walk(x, where)
            return
        if not isinstance(node, dict):
            return
        icon = node.get("icon")
        if isinstance(icon, str) and icon.startswith(prefix):
            sz = size_of(icon)
            want = num(node.get("icon_size"), 64)
            if sz is None:
                issues.append(Issue("ERROR", "sprite-missing", where, 0, f"{icon} does not exist"))
            elif sz[0] < want or sz[1] < want:
                issues.append(Issue("ERROR", "sprite-spec", where, 0, f"{icon} is {sz[0]}x{sz[1]}, icon_size {want}"))
        fn = node.get("filename")
        if isinstance(fn, str) and fn.startswith(prefix):
            sz = size_of(fn)
            if sz is None:
                issues.append(Issue("ERROR", "sprite-missing", where, 0, f"{fn} does not exist"))
            elif fn.lower().endswith(".png"):
                w, h = dims(node)
                has_frame_count = node.get("frame_count") is not None
                frames = max(1, num(node.get("frame_count"), 1))
                dirs = max(1, num(node.get("direction_count"), 1))
                variations = max(1, num(node.get("variation_count"), 1))
                raw_line = num(node.get("line_length"))
                if frames == 1 and dirs > 1:
                    if raw_line > 0:
                        cols = min(raw_line, dirs)
                        rows = -(-dirs // raw_line)
                    elif has_frame_count:
                        cols = 1
                        rows = dirs
                    else:
                        cols = dirs
                        rows = 1
                    line = raw_line or cols
                elif frames == 1 and dirs == 1 and variations > 1:
                    line = raw_line or variations
                    cols = min(line, variations)
                    rows = -(-variations // line)
                else:
                    line = raw_line or frames
                    cols = min(line, frames)
                    rows = -(-frames // line) * dirs
                need_w = num(node.get("x")) + w * cols
                need_h = num(node.get("y")) + h * rows
                if w and h and (need_w > sz[0] or need_h > sz[1]):
                    extra = f", {dirs} directions" if dirs > 1 else (f", {variations} variations" if variations > 1 else "")
                    issues.append(Issue("ERROR", "sprite-spec", where, 0,
                                        f"{fn}: spec needs {need_w}x{need_h} px ({frames} frames{extra}, line_length {line}, "
                                        f"{w}x{h} each) but the PNG is {sz[0]}x{sz[1]}"))
        for f in node.get("filenames") or []:
            if isinstance(f, str) and f.startswith(prefix) and size_of(f) is None:
                issues.append(Issue("ERROR", "sprite-missing", where, 0, f"{f} does not exist"))
        w, h = dims(node)
        for stripe in node.get("stripes") or []:
            sf = stripe.get("filename") if isinstance(stripe, dict) else None
            if not (isinstance(sf, str) and sf.startswith(prefix)):
                continue
            sz = size_of(sf)
            need_w = num(stripe.get("x")) + w * max(1, num(stripe.get("width_in_frames"), 1))
            need_h = num(stripe.get("y")) + h * max(1, num(stripe.get("height_in_frames"), 1))
            if sz is None:
                issues.append(Issue("ERROR", "sprite-missing", where, 0, f"{sf} does not exist"))
            elif sf.lower().endswith(".png") and w and h and (need_w > sz[0] or need_h > sz[1]):
                issues.append(Issue("ERROR", "sprite-spec", where, 0,
                                    f"{sf}: stripe needs {need_w}x{need_h} px ({w}x{h} frames) but the PNG is {sz[0]}x{sz[1]}"))
        for k, v in node.items():
            if k == "stripes":
                continue  # checked above against the parent's frame size
            if isinstance(v, (dict, list)):
                walk(v, where)

    for ptype, protos in dump.items():
        for name, proto in (protos or {}).items():
            walk(proto, f"{ptype}/{name}")
    return issues


_UNUSED_PROTO_RE = re.compile(r"Warning PrototypeLoader\.cpp:\d+:\s*Value ROOT\.(\S+) was not used\.")


def check_unused_prototype_data(log: str) -> list[Issue]:
    """Parse Factorio `--check-unused-prototype-data` warnings from a load log into WARN issues.

    Catches typos and removed 1.1/2.0 prototype fields (e.g. `hr_version`, `max_health_points`) that
    Factorio silently ignores during data-stage loading unless asked to check."""
    issues: list[Issue] = []
    seen: set[str] = set()
    for match in _UNUSED_PROTO_RE.finditer(log):
        path = match.group(1)
        if path in seen:
            continue
        seen.add(path)
        parts = path.split(".", 2)
        if len(parts) == 3:
            where, prop = f"{parts[0]}/{parts[1]}", parts[2]
        elif len(parts) == 2:
            where, prop = parts[0], parts[1]
        else:
            where, prop = "data.raw", path
        issues.append(Issue("WARN", "unused-prototype-data", where, 0,
                            f"property '{prop}' was not used by Factorio (typo or removed 1.1/2.0 field?)"))
    return issues


# ---------------------------------------------------------------- your own mod (lab.py mod check)

MOD_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
MOD_SKIP_DIRS = {"__pycache__", "node_modules"}
MAX_ZIP_INFO_BYTES = 1 * 1024 * 1024
MAX_ZIP_LOCALE_FILE_BYTES = 4 * 1024 * 1024
MAX_ZIP_LOCALE_TOTAL_BYTES = 16 * 1024 * 1024
_ZIP_READ_ERRORS = (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, zlib.error, EOFError, lzma.LZMAError)


def validate_zip_mod_metadata(info: dict, label: str, expected_name: str | None = None) -> tuple[str, str]:
    """Validate zipped mod info.json name and 3-part X.Y.Z version shared by resolver & throwaway staging."""
    info_name = info.get("name")
    if not isinstance(info_name, str) or not MOD_NAME_RE.match(info_name):
        raise ValueError(
            f"{label}: invalid mod name {info_name!r} (must match {MOD_NAME_RE.pattern})"
        )
    if expected_name is not None and info_name != expected_name:
        raise ValueError(
            f"{label}: info.json name {info_name!r} does not match expected mod name {expected_name!r}"
        )
    version = info.get("version")
    if not isinstance(version, str) or not VERSION_RE.match(version):
        raise ValueError(f"{label}: invalid version {version!r} (expected X.Y.Z)")
    return info_name, version


def _read_zip_member_bounded(zf: zipfile.ZipFile, member: zipfile.ZipInfo | str, max_bytes: int, label: str) -> bytes:
    """Read a zip member with strict uncompressed size bounds (resists zip bombs and spoofed headers)."""
    zi = zf.getinfo(member) if isinstance(member, str) else member
    if zi.file_size > max_bytes:
        raise ValueError(f"{label}: zip member exceeds maximum allowed size ({zi.file_size} > {max_bytes} bytes)")
    with zf.open(zi, "r") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"{label}: zip member exceeds maximum allowed size (> {max_bytes} bytes)")
    return data


def _is_zip_mod(path: str) -> bool:
    return os.path.isfile(path) and path.lower().endswith(".zip")


def _validate_zip_member(raw: str, zip_path: str) -> list[str]:
    """Validate a zip member path against zip-slip (.., backslashes, leading /, drive letters, NUL)."""
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ValueError(f"{zip_path}: unsafe zip member path {raw!r}")
    if "\\" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"{zip_path}: unsafe zip member path {raw!r}")
    trimmed = raw.rstrip("/")
    if not trimmed:
        raise ValueError(f"{zip_path}: unsafe zip member path {raw!r}")
    parts = trimmed.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"{zip_path}: unsafe zip member path {raw!r}")
    return parts


def _inspect_mod_zip(zf: zipfile.ZipFile, zip_path: str) -> tuple[str, str]:
    """Validate all zip members and return (top_dir, '<top_dir>/info.json')."""
    top_dirs: set[str] = set()
    info_members: list[str] = []
    root_files: list[str] = []
    for zi in zf.infolist():
        parts = _validate_zip_member(zi.filename, zip_path)
        is_dir = zi.is_dir() or zi.filename.endswith("/")
        if len(parts) == 1 and not is_dir:
            root_files.append(zi.filename)
        else:
            top_dirs.add(parts[0])
        if len(parts) == 2 and parts[1] == "info.json" and not is_dir:
            info_members.append(zi.filename)
    if root_files:
        raise ValueError(
            f"{zip_path}: mod zip must contain a single top-level directory (found root file {root_files[0]!r})"
        )
    if not info_members:
        raise ValueError(f"{zip_path}: mod zip has no <top>/info.json")
    if len(info_members) > 1:
        raise ValueError(f"{zip_path}: ambiguous info.json in zip ({', '.join(info_members)})")
    if len(top_dirs) != 1:
        raise ValueError(
            f"{zip_path}: mod zip must contain a single top-level directory, found {', '.join(sorted(top_dirs))}"
        )
    return next(iter(top_dirs)), info_members[0]


def _validate_info_dict(info: object, label: str) -> dict:
    if not isinstance(info, dict) or not isinstance(info.get("name"), str):
        raise ValueError(f"{label}: needs a string 'name'")
    name = info["name"]
    if not name.strip() or name in (".", "..") or any(ch in name for ch in ("\x00", "/", "\\", ":")):
        raise ValueError(f"{label}: invalid mod name {name!r}")
    return info


def read_info(mod_path: str) -> dict:
    """info.json of a mod folder or .zip archive; raises FileNotFoundError / ValueError with a readable message."""
    if _is_zip_mod(mod_path):
        try:
            with zipfile.ZipFile(mod_path, "r") as zf:
                _, info_member = _inspect_mod_zip(zf, mod_path)
                raw_bytes = _read_zip_member_bounded(
                    zf, info_member, MAX_ZIP_INFO_BYTES, f"{mod_path}!{info_member}"
                )
        except _ZIP_READ_ERRORS as e:
            raise ValueError(f"{mod_path}: unreadable zip archive: {e}") from e
        try:
            text = raw_bytes.decode("utf-8-sig")
            info = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"{mod_path}!{info_member}: invalid JSON: {e}") from e
        return _validate_info_dict(info, f"{mod_path}!{info_member}")

    path = os.path.join(mod_path, "info.json")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{mod_path} has no info.json: point lab at the folder that holds it")
    try:
        with open(path, encoding="utf-8-sig") as fh:
            info = json.load(fh)
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: invalid JSON: {e}") from e
    return _validate_info_dict(info, path)


def _mod_assets(path: str, rel: str, mod_name: str, mod_dir: str, issues: list[Issue]) -> None:
    """Verify statically resolvable `__<mod_name>__/...` asset literals in Lua files exist inside mod_dir.

    Skips dynamic format strings (`%s`) and concatenated path prefixes (`"__mod__/dir/" .. var`,
    including across newlines)."""
    raw = open(path, encoding="utf-8", errors="replace").read()
    raw_lines = raw.splitlines()
    cleaned = strip_lua(raw, keep_strings=True)
    # Match complete quoted string literals starting with __<mod_name>__/
    pat = re.compile(rf"""(?P<q>["'])__{re.escape(mod_name)}__/(?P<asset>[^"'\n]+?)(?P=q)(?P<tail>\s*\.\.)?""")
    mod_real = os.path.realpath(mod_dir)
    for m in pat.finditer(cleaned):
        line_no = cleaned.count("\n", 0, m.start()) + 1
        raw_line = raw_lines[line_no - 1] if line_no <= len(raw_lines) else ""
        if "lab:allow-asset-exists" in raw_line:
            continue
        asset = m.group("asset")
        if m.group("tail") or asset.endswith("/") or "%" in asset:
            continue  # dynamic concatenation or string.format template
        if ".." in asset.split("/"):
            issues.append(Issue("ERROR", "asset-exists", rel, line_no, f"'__{mod_name}__/{asset}' escapes mod directory"))
            continue
        on_disk = os.path.join(mod_dir, asset)
        real = os.path.realpath(on_disk)
        if not (real == mod_real or real.startswith(mod_real + os.sep)):
            issues.append(Issue("ERROR", "asset-exists", rel, line_no, f"'__{mod_name}__/{asset}' escapes mod directory"))
            continue
        if not os.path.isfile(on_disk):
            before = cleaned[:m.start()].rstrip()
            is_require = bool(re.search(r"(?<![.\w])require\s*\(?$", before))
            resolved_req = False
            if is_require and not asset.endswith(".lua"):
                candidates = [asset + ".lua"]
                if "." in asset:
                    candidates.append(asset.replace(".", "/") + ".lua")
                for cand in candidates:
                    cand_path = os.path.join(mod_dir, cand)
                    cand_real = os.path.realpath(cand_path)
                    if not (cand_real == mod_real or cand_real.startswith(mod_real + os.sep)):
                        issues.append(Issue("ERROR", "asset-exists", rel, line_no, f"'__{mod_name}__/{asset}' escapes mod directory"))
                        resolved_req = True
                        break
                    if os.path.isfile(cand_path):
                        resolved_req = True
                        break
            if not resolved_req:
                issues.append(Issue("ERROR", "asset-exists", rel, line_no, f"'__{mod_name}__/{asset}' does not exist"))


# Complete Factorio 2.1 ItemPrototype and EntityPrototype typenames (fallback when doc-html is absent).
_FALLBACK_ITEM_TYPES = (
    "ammo", "armor", "blueprint", "blueprint-book", "capsule", "copy-paste-tool",
    "deconstruction-item", "gun", "item", "item-with-entity-data", "item-with-inventory",
    "item-with-label", "item-with-tags", "module", "rail-planner", "repair-tool",
    "selection-tool", "space-platform-starter-pack", "spidertron-remote", "tool", "upgrade-item",
)
_FALLBACK_ENTITY_TYPES = (
    "accumulator", "agricultural-tower", "ammo-turret", "arithmetic-combinator", "arrow",
    "artillery-flare", "artillery-projectile", "artillery-turret", "artillery-wagon",
    "assembling-machine", "asteroid", "asteroid-collector", "beacon", "beam", "boiler",
    "burner-generator", "capture-robot", "car", "cargo-bay", "cargo-landing-pad", "cargo-pod",
    "cargo-wagon", "character", "character-corpse", "cliff", "combat-robot", "constant-combinator",
    "construction-robot", "container", "corpse", "curved-rail-a", "curved-rail-b",
    "decider-combinator", "deconstructible-tile-proxy", "display-panel",
    "electric-energy-interface", "electric-pole", "electric-turret", "elevated-curved-rail-a",
    "elevated-curved-rail-b", "elevated-half-diagonal-rail", "elevated-straight-rail",
    "entity-ghost", "explosion", "fire", "fish", "fluid-turret", "fluid-wagon", "furnace",
    "fusion-generator", "fusion-reactor", "gate", "generator", "half-diagonal-rail",
    "heat-interface", "heat-pipe", "highlight-box", "infinity-cargo-wagon", "infinity-container",
    "infinity-pipe", "inserter", "item-entity", "item-request-proxy", "lab", "lamp", "land-mine",
    "lane-splitter", "legacy-curved-rail", "legacy-straight-rail", "lightning",
    "lightning-attractor", "linked-belt", "linked-container", "loader", "loader-1x1", "locomotive",
    "logistic-container", "logistic-robot", "market", "mining-drill", "offshore-pump",
    "particle-source", "pipe", "pipe-to-ground", "plant", "player-port", "power-switch",
    "programmable-speaker", "projectile", "proxy-container", "pump", "radar", "rail-chain-signal",
    "rail-ramp", "rail-remnants", "rail-signal", "rail-support", "reactor", "resource", "roboport",
    "rocket-silo", "rocket-silo-rocket", "rocket-silo-rocket-shadow", "segment", "segmented-unit",
    "selector-combinator", "simple-entity", "simple-entity-with-force", "simple-entity-with-owner",
    "smoke-with-trigger", "solar-panel", "space-platform-hub", "speech-bubble", "spider-leg",
    "spider-unit", "spider-vehicle", "splitter", "sticker", "storage-tank", "straight-rail",
    "stream", "temporary-container", "thruster", "tile-ghost", "train-stop", "transport-belt",
    "tree", "turret", "underground-belt", "unit", "unit-spawner", "valve", "wall",
)


def derive_proto_categories() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Derive all ItemPrototype and EntityPrototype typenames from shipped prototype-api.json.

    Falls back to the checked-in Factorio 2.1 list when Factorio's doc-html API JSON is not installed."""
    from . import api as api_mod
    try:
        pt = api_mod.load_api("prototype")
    except (FileNotFoundError, OSError):
        return _FALLBACK_ITEM_TYPES, _FALLBACK_ENTITY_TYPES

    by_name = {p["name"]: p for p in pt["prototypes"]}

    def inherits(p: dict, target: str) -> bool:
        seen: set[str] = set()
        cur = p
        while cur and cur["name"] not in seen:
            if cur["name"] == target:
                return True
            seen.add(cur["name"])
            cur = by_name.get(cur.get("parent")) if cur.get("parent") else None
        return False

    items = tuple(sorted({p["typename"] for p in pt["prototypes"] if p.get("typename") and inherits(p, "ItemPrototype")}))
    entities = tuple(sorted({p["typename"] for p in pt["prototypes"] if p.get("typename") and inherits(p, "EntityPrototype")}))
    if not items or not entities:
        return _FALLBACK_ITEM_TYPES, _FALLBACK_ENTITY_TYPES
    return items, entities


def _parse_locale_lines(lines, sections: dict[str, set[str]]) -> None:
    section: str | None = None
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith(("#", ";")):
            continue
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1].strip()
            sections.setdefault(section, set())
            continue
        if "=" in s and section is not None:
            sections[section].add(s.split("=", 1)[0].strip())


def parse_locale_dir(mod_path: str, lang: str = "en") -> dict[str, set[str]]:
    """Read `locale/<lang>/*.cfg` files under a mod folder or .zip archive into `{section: {keys}}`."""
    sections: dict[str, set[str]] = {}
    if _is_zip_mod(mod_path):
        try:
            with zipfile.ZipFile(mod_path, "r") as zf:
                top_dir, _ = _inspect_mod_zip(zf, mod_path)
                cfg_members: list[tuple[str, zipfile.ZipInfo]] = []
                for zi in zf.infolist():
                    if zi.is_dir() or zi.filename.endswith("/"):
                        continue
                    parts = zi.filename.rstrip("/").split("/")
                    if len(parts) == 4 and parts[0] == top_dir and parts[1] == "locale" and parts[2] == lang and parts[3].endswith(".cfg"):
                        cfg_members.append((parts[3], zi))
                cfg_members.sort(key=lambda item: item[0])
                total_bytes = 0
                for _, zi in cfg_members:
                    remaining = MAX_ZIP_LOCALE_TOTAL_BYTES - total_bytes
                    if remaining <= 0 or zi.file_size > remaining:
                        raise ValueError(
                            f"{mod_path}: locale archive data exceeds maximum allowed size ({MAX_ZIP_LOCALE_TOTAL_BYTES} bytes)"
                        )
                    cap = min(MAX_ZIP_LOCALE_FILE_BYTES, remaining)
                    raw_cfg = _read_zip_member_bounded(zf, zi, cap, f"{mod_path}!{zi.filename}")
                    total_bytes += len(raw_cfg)
                    text = raw_cfg.decode("utf-8-sig", errors="replace")
                    _parse_locale_lines(text.splitlines(), sections)
        except _ZIP_READ_ERRORS as e:
            raise ValueError(f"{mod_path}: unreadable zip archive: {e}") from e
        return sections

    locale_dir = os.path.join(mod_path, "locale", lang)
    if not os.path.isdir(locale_dir):
        return sections
    for fn in sorted(os.listdir(locale_dir)):
        if not fn.endswith(".cfg"):
            continue
        with open(os.path.join(locale_dir, fn), encoding="utf-8-sig", errors="replace") as fh:
            _parse_locale_lines(fh, sections)
    return sections


def lint_locale_against_dump(
    dump: dict,
    mod_dir: str,
    prefix: str | None = None,
    baseline_dump: dict | None = None,
    lang: str = "en",
    extra_mod_dirs: list[str] | None = None,
    owned: dict[str, set[str]] | None = None,
) -> list[Issue]:
    """Verify owned non-hidden tiles, fluids, items, recipes, technologies and entities have locale keys
    under `locale/<lang>/*.cfg`.

    Selects prototypes from `owned` when given, else those matching `prefix`, otherwise those present in
    `dump` but absent from `baseline_dump`."""
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")
    if owned is None and prefix is None and baseline_dump is None:
        raise ValueError("lint_locale_against_dump requires owned, prefix, or baseline_dump")
    sections = parse_locale_dir(mod_dir, lang=lang)
    for extra in extra_mod_dirs or ():
        for sec, keys in parse_locale_dir(extra, lang=lang).items():
            sections.setdefault(sec, set()).update(keys)
    item_types, entity_types = derive_proto_categories()
    issues: list[Issue] = []
    loc_label = f"locale/{lang}/*.cfg"

    def is_owned(proto_cat: str, name: str) -> bool:
        if owned is not None:
            return name in owned.get(proto_cat, ())
        if prefix is not None:
            return name.startswith(prefix)
        base_bucket = (baseline_dump.get(proto_cat) or {}) if baseline_dump is not None else {}
        return name not in base_bucket

    def find_proto(cats: tuple[str, ...], name: str) -> tuple[str | None, dict | None]:
        for c in cats:
            bucket = dump.get(c) or {}
            if isinstance(bucket.get(name), dict):
                return c, bucket[name]
        return None, None

    def entity_localized(name: str) -> bool:
        cat, proto = find_proto(entity_types, name)
        if proto is not None and (proto.get("localised_name") or not is_owned(cat, name)):
            return True
        return name in sections.get("entity-name", ())

    def tile_localized(name: str) -> bool:
        proto = (dump.get("tile") or {}).get(name)
        if isinstance(proto, dict) and (proto.get("localised_name") or not is_owned("tile", name)):
            return True
        return name in sections.get("tile-name", ())

    def fluid_localized(name: str) -> bool:
        proto = (dump.get("fluid") or {}).get(name)
        if isinstance(proto, dict) and (proto.get("localised_name") or not is_owned("fluid", name)):
            return True
        return name in sections.get("fluid-name", ())

    def item_localized(name: str, proto_cat: str | None = None, proto: dict | None = None) -> bool:
        if proto is None:
            proto_cat, proto = find_proto(item_types, name)
        if proto is not None:
            if proto.get("localised_name") or (proto_cat and not is_owned(proto_cat, name)):
                return True
        if name in sections.get("item-name", ()):
            return True
        if proto is not None:
            pr = proto.get("place_result")
            if isinstance(pr, str) and pr and entity_localized(pr):
                return True
            pat = proto.get("place_as_tile")
            if isinstance(pat, dict) and isinstance(pat.get("result"), str) and tile_localized(pat["result"]):
                return True
        return False

    def product_localized(name: str, ptype: str | None = None) -> bool:
        if ptype == "fluid":
            return fluid_localized(name)
        if ptype == "item":
            return item_localized(name)
        return item_localized(name) or fluid_localized(name)

    def check_bucket(proto_cat: str, locale_sec: str) -> None:
        for name, proto in sorted((dump.get(proto_cat) or {}).items()):
            if not isinstance(proto, dict) or not is_owned(proto_cat, name):
                continue
            if proto.get("hidden") or proto.get("localised_name"):
                continue
            if name in sections.get(locale_sec, ()):
                continue
            if proto_cat == "technology":
                m_lvl = re.match(r"^(.+)-\d+$", name)
                if m_lvl and m_lvl.group(1) in sections.get(locale_sec, ()):
                    continue
            if proto_cat in item_types and item_localized(name, proto_cat, proto):
                continue
            if proto_cat == "recipe":
                mp = proto.get("main_product")
                mp_type = None
                results = proto.get("results") or []
                if mp:
                    for r in results:
                        if isinstance(r, dict) and r.get("name") == mp:
                            mp_type = r.get("type")
                            break
                elif mp is None and len(results) == 1 and isinstance(results[0], dict):
                    mp = results[0].get("name")
                    mp_type = results[0].get("type")
                if isinstance(mp, str) and mp and product_localized(mp, mp_type):
                    continue
            issues.append(Issue("ERROR", "locale-complete", loc_label, 0,
                                f"missing [{locale_sec}] entry for '{name}' ({proto_cat})"))

    check_bucket("tile", "tile-name")
    check_bucket("fluid", "fluid-name")
    for it in item_types:
        check_bucket(it, "item-name")
    check_bucket("recipe", "recipe-name")
    check_bucket("technology", "technology-name")
    for et in entity_types:
        check_bucket(et, "entity-name")
    return issues


def lint_mod(mod_dir: str) -> list[Issue]:
    """Static checks for any mod folder: info.json, Lua 5.2 and 2.x API traps in every .lua, locale syntax,
    readable PNGs without local paths in their metadata. No sandbox contract (prefixes, scope, budgets)."""
    issues: list[Issue] = []
    rel_base = os.path.dirname(os.path.abspath(mod_dir))
    info_rel = _safe_relpath(os.path.join(mod_dir, "info.json"), rel_base)
    try:
        info = read_info(mod_dir)
    except (FileNotFoundError, ValueError) as e:
        return [Issue("ERROR", "info-json", info_rel, 0, str(e))]
    if not MOD_NAME_RE.match(info["name"]):
        issues.append(Issue("ERROR", "info-json", info_rel, 0, "name: letters, digits, '-' and '_' only, max 100"))
    elif info["name"] in common.RESERVED_MOD_NAMES:
        issues.append(Issue("ERROR", "info-json", info_rel, 0, f"name '{info['name']}' is reserved (the game's or the engine's own mod)"))
    if not isinstance(info.get("version"), str) or not VERSION_RE.match(info["version"]):
        issues.append(Issue("ERROR", "info-json", info_rel, 0, "version must be X.Y.Z"))
    if info.get("factorio_version") != "2.1":
        issues.append(Issue("WARN", "info-json", info_rel, 0,
                            f"factorio_version is {info.get('factorio_version')!r}; this engine targets 2.1"))
    try:
        from PIL import Image
    except ImportError:
        Image = None
        issues.append(Issue("WARN", "pillow", info_rel, 0, "Pillow not installed: PNG checks skipped"))
    for dirpath, dirnames, files in os.walk(mod_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in MOD_SKIP_DIRS)
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            rel = _safe_relpath(full, rel_base)
            parts = _safe_relpath(full, mod_dir).split("/")
            if fn.endswith(".lua"):
                lint_lua(full, rel, issues, warn_rules=MOD_WARN_RULES)
                _mod_assets(full, rel, info["name"], mod_dir, issues)
            elif fn.endswith(".cfg") and parts[0] == "locale" and len(parts) == 3:
                _locale(full, rel, issues, forbid_title_keys=False)
            elif fn.lower().endswith(".png") and Image is not None:
                try:
                    with Image.open(full) as im:
                        im.load()
                        _png_metadata(im, rel, issues)
                except Exception as e:  # noqa: BLE001 - any decode failure is a lint error
                    issues.append(Issue("ERROR", "sprite-format", rel, 0, f"unreadable PNG: {e}"))
    return issues
