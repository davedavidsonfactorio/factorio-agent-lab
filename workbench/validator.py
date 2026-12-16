"""Static checks for scenario folders and the host mod: contract, Lua 5.2 traps, assets, sprites, PR scope.

Fast (no Factorio needed). The engine-side checks (prototype isolation, in-game tests, UPS) live in
sandbox/mod/lib/guard.lua and test_runner.py. Suppress a Lua rule on one line with `-- lab:allow-<rule>`.
"""
from __future__ import annotations

import glob
import json
import os

import common
import re
import shutil
import subprocess
from dataclasses import dataclass

from common import HOST_MOD, MOD_NAME, ROOT, SCENARIOS, SLUG_RE, TEMPLATE, list_scenarios

MAX_TEST_TICKS = 18000
MAX_UPS_BUDGET_MS = 5.0
MAX_GRAPHICS_BYTES = 10 * 1024 * 1024
MAX_PREVIEW_BYTES = 1024 * 1024
MAX_SPRITE_PX = 4096
REQUIRED = ["scenario.json", "control.lua", "test.lua", "NOTES.md"]
FORBIDDEN = ["info.json", "data.lua", "data-updates.lua", "data-final-fixes.lua", "settings.lua",
             "settings-updates.lua", "settings-final-fixes.lua", "scenarios_manifest.lua", "description.json"]
TEST_HOOK = re.compile(r'if\s+script\.test_arg\s*==\s*"test"\s+then\s+require\(\s*"test"\s*\)\s+end')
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


def strip_lua(src: str) -> str:
    """Blank out comments and string literals (newlines kept) so code rules don't fire inside them."""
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
            out.append(" " * (j - i))
            i = j
            continue
        if c == "[" and long_open(i) is not None:
            i = skip_long(i, long_open(i))
            continue
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(re.sub(r"[^\n]", " ", src[i:j]))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


LUA_RULES = [
    ("lua52", re.compile(r"//"), "'//' integer division is Lua 5.3+; Factorio runs Lua 5.2 (use math.floor)"),
    ("lua52", re.compile(r"<<|>>|&|\||~(?!=)"), "bitwise operators are Lua 5.3+; use bit32"),
    ("lua52", re.compile(r"\bgoto\b|::\w+::"), "goto/labels: keep scenario code to plain Lua 5.2 control flow"),
    ("lua52", re.compile(r"\butf8\.|\bmath\.(type|tointeger|ult|maxinteger|mininteger)\b"), "Lua 5.3+ stdlib, not in Factorio"),
    ("no-os-io", re.compile(r"\b(os|io)\.\w"), "os/io do not exist in Factorio's Lua sandbox"),
    ("no-global", re.compile(r"\bglobal\s*[.\[]"), "Factorio 2.0+ renamed `global` to `storage`"),
    ("no-math-random", re.compile(r"\bmath\.random(seed)?\b"), "math.random desyncs saves/multiplayer; use game.create_random_generator()"),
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


def lint_lua(path: str, rel: str, issues: list[Issue]) -> None:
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
                issues.append(Issue("ERROR", rule, rel, i, msg))


def _assets(path: str, rel: str, slug: str, mod_root_for_assets: str, issues: list[Issue]) -> None:
    own = f"scenarios/{slug}/"
    for i, line in enumerate(open(path, encoding="utf-8", errors="replace").read().splitlines(), 1):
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


def _locale(path: str, rel: str, issues: list[Issue], forbid_title_keys: bool) -> None:
    seen: dict[tuple[str, str], int] = {}
    section = ""
    for i, line in enumerate(open(path, encoding="utf-8", errors="replace").read().splitlines(), 1):
        s = line.strip()
        if not s or s.startswith(("#", ";")):
            continue
        if s.startswith("["):
            if not s.endswith("]"):
                issues.append(Issue("ERROR", "locale-syntax", rel, i, "unterminated [section]"))
            section = s.strip("[]")
            continue
        if "=" not in s:
            issues.append(Issue("ERROR", "locale-syntax", rel, i, "expected key=value"))
            continue
        key = s.split("=", 1)[0].strip()
        if forbid_title_keys and not section and key in ("scenario-name", "description"):
            issues.append(Issue("ERROR", "locale-generated", rel, i,
                                f"'{key}' is generated from scenario.json title/summary; remove it"))
        if (section, key) in seen:
            issues.append(Issue("ERROR", "locale-duplicate", rel, i, f"duplicate key [{section}] {key} (first on line {seen[(section, key)]})"))
        seen[(section, key)] = i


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
            rel = os.path.join(rel_dir, os.path.relpath(full, gfx_dir))
            total += os.path.getsize(full)
            if fn.startswith("."):
                continue
            if not fn.lower().endswith(".png"):
                issues.append(Issue("ERROR", "sprite-format", rel, 0, "graphics/ holds PNG files only"))
                continue
            try:
                with Image.open(full) as im:
                    w, h, mode = im.width, im.height, im.mode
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
    rel_root = os.path.relpath(sdir, ROOT)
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

    control = os.path.join(sdir, "control.lua")
    if os.path.isfile(control) and not TEST_HOOK.search(open(control, encoding="utf-8", errors="replace").read()):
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
            rel = os.path.relpath(full, ROOT)
            parts = os.path.relpath(full, sdir).split(os.sep)
            if fn.endswith(".lua"):
                lint_lua(full, rel, issues)
                _assets(full, rel, slug, sdir, issues)
            elif fn.endswith(".cfg") and parts[0] == "locale":
                _locale(full, rel, issues, forbid_title_keys=True)
            if parts[0] == "preview" and os.path.getsize(full) > MAX_PREVIEW_BYTES:
                issues.append(Issue("ERROR", "preview-size", rel, 0, "preview files must be under 1 MB"))
            if parts[0] == "art" and not fn.endswith((".py", ".md")):
                issues.append(Issue("WARN", "art-sources", rel, 0, "art/ is for Blender scripts; renders belong in graphics/"))

    gfx = os.path.join(sdir, "graphics")
    if os.path.isdir(gfx):
        _sprites(gfx, os.path.relpath(gfx, ROOT), issues)
        art = os.path.join(sdir, "art")
        if not (os.path.isdir(art) and any(f.endswith(".py") for f in os.listdir(art))):
            issues.append(Issue("ERROR", "art-sources", os.path.relpath(gfx, ROOT), 0,
                                "graphics/ needs the Blender script(s) that made it in art/*.py"))
    return issues


def lint_host_mod() -> list[Issue]:
    issues: list[Issue] = []
    for dirpath, _, files in os.walk(HOST_MOD):
        for fn in files:
            full = os.path.join(dirpath, fn)
            if fn.endswith(".lua"):
                lint_lua(full, os.path.relpath(full, ROOT), issues)
            elif fn.endswith(".cfg"):
                _locale(full, os.path.relpath(full, ROOT), issues, forbid_title_keys=False)
    info = json.load(open(os.path.join(HOST_MOD, "info.json")))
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


SCENARIO_PATH = re.compile(r"^sandbox/scenarios/([^/]+)/")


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


def check_sprite_specs(dump: dict, mod_dir: str) -> list[Issue]:
    """Headless Factorio never loads sprites, so check every lab sprite spec in a --dump-data dump
    against the real PNG: file exists, icon_size fits, and width/height x frames x lines fit the sheet."""
    from PIL import Image

    prefix = f"__{MOD_NAME}__/"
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
            want = int(node.get("icon_size", 64))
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
                w = int(node.get("width", node.get("size", 0) if not isinstance(node.get("size"), list) else node["size"][0]))
                h = int(node.get("height", node.get("size", 0) if not isinstance(node.get("size"), list) else node["size"][1]))
                frames = int(node.get("frame_count", 1)) or 1
                line = int(node.get("line_length", 0)) or frames
                rows = -(-frames // line) * max(1, int(node.get("direction_count", 1)))
                need_w = int(node.get("x", 0)) + w * min(line, frames)
                need_h = int(node.get("y", 0)) + h * rows
                if w and h and (need_w > sz[0] or need_h > sz[1]):
                    issues.append(Issue("ERROR", "sprite-spec", where, 0,
                                        f"{fn}: spec needs {need_w}x{need_h} px ({frames} frames, line_length {line}, "
                                        f"{w}x{h} each) but the PNG is {sz[0]}x{sz[1]}"))
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                walk(v, where)

    for ptype, protos in dump.items():
        for name, proto in (protos or {}).items():
            walk(proto, f"{ptype}/{name}")
    return issues
