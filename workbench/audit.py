"""Heuristic static checks for standalone Factorio mods."""
import os
import re
from dataclasses import dataclass
from pathlib import Path

import validator

_STRAY_NAMES = {".DS_Store", "Thumbs.db", "__pycache__"}
_STRAY_SUFFIXES = (".swp", ".swo", ".bak", "~", ".orig", ".pyc")


@dataclass
class Finding:
    severity: str  # "ERROR" | "WARN" | "INFO"
    rule: str
    subject: str
    message: str
    hint: str = ""

    def format(self) -> str:
        base = f"{self.severity} [{self.rule}] {self.subject}: {self.message}"
        return f"{base} ({self.hint})" if self.hint else base


def _allowed(raw_line: str, rule: str) -> bool:
    return bool(re.search(rf"--\s*lab:allow-(?:{re.escape(rule)}|all)(?=\s|$)", raw_line))


# ---------------------------------------------------------------------------
# 1. Static runtime, lifecycle, desync, changelog & hygiene checks
# ---------------------------------------------------------------------------

_CHANGELOG_SEP = "-" * 99
_SEMVER_RE = re.compile(r"^([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})$")


def audit_changelog_text(text: str, subject: str = "changelog.txt") -> list[Finding]:
    """Validate Factorio's strict changelog.txt format (lua-api.factorio.com/latest/auxiliary/changelog-format.html)."""
    findings: list[Finding] = []
    lines = text.splitlines()
    if not lines:
        findings.append(Finding("ERROR", "changelog-format", subject, "changelog.txt is empty"))
        return findings

    seen_versions: set[str] = set()
    i = 0
    n = len(lines)
    in_section = False
    has_date = False
    in_category = False
    has_entry = False

    while i < n:
        ln = i + 1
        line = lines[i]
        if "\t" in line:
            findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "tabs are forbidden in changelog.txt"))
        if line != line.rstrip(" "):
            findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "trailing whitespace is forbidden in changelog.txt"))

        if line == "":
            i += 1
            continue

        if line == _CHANGELOG_SEP:
            in_section = True
            has_date = False
            in_category = False
            has_entry = False
            if i + 1 >= n or not lines[i + 1].startswith("Version: "):
                findings.append(
                    Finding(
                        "ERROR",
                        "changelog-format",
                        f"{subject}:{ln + 1}",
                        "line immediately after 99-dash separator must be 'Version: X.Y.Z' (not blank)",
                    )
                )
                i += 1
                continue
            vline = lines[i + 1]
            if "\t" in vline:
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln + 1}", "tabs are forbidden in changelog.txt"))
            if vline != vline.rstrip(" "):
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln + 1}", "trailing whitespace is forbidden in changelog.txt"))
            ver = vline[len("Version: ") :].strip()
            m = _SEMVER_RE.match(ver)
            if not m or tuple(int(g) for g in m.groups()) == (0, 0, 0) or any(int(g) > 65535 for g in m.groups()):
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln + 1}", f"invalid version {ver!r} (need X.Y.Z, 0..65535, not 0.0.0)"))
            elif ver in seen_versions:
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln + 1}", f"duplicate version section {ver!r}"))
            else:
                seen_versions.add(ver)
            i += 2
            continue

        if not in_section:
            findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "content before first 99-dash version separator"))
            i += 1
            continue

        if line.startswith("Date: "):
            if in_category:
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "Date: must precede categories"))
            if has_date:
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "duplicate Date: line in version section"))
            has_date = True
        elif line.startswith("      ") and not line.startswith("       "):
            if not has_entry:
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "6-space continuation line without preceding entry"))
        elif line.startswith("    - "):
            if not in_category:
                findings.append(Finding("ERROR", "changelog-format", f"{subject}:{ln}", "4-space entry before any 2-space category header"))
            has_entry = True
        elif line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
            in_category = True
            has_entry = False
        else:
            findings.append(
                Finding(
                    "ERROR",
                    "changelog-format",
                    f"{subject}:{ln}",
                    f"unrecognised changelog line: {line!r}",
                    "expected 99 dashes, 'Date: ...', '  Category:', '    - Entry', or '      continuation'",
                )
            )
        i += 1

    if not seen_versions:
        findings.append(Finding("ERROR", "changelog-format", subject, "no valid version sections found"))
    return findings


def _lua_token_stream(cleaned: str) -> list[tuple[str, int]]:
    """Tokenize comment/string-stripped Lua into (word_or_sym, line_no)."""
    toks: list[tuple[str, int]] = []
    line = 1
    i, n = 0, len(cleaned)
    while i < n:
        ch = cleaned[i]
        if ch == "\n":
            line += 1
            i += 1
        elif ch.isspace():
            i += 1
        elif ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (cleaned[j].isalnum() or cleaned[j] == "_"):
                j += 1
            toks.append((cleaned[i:j], line))
            i = j
        elif cleaned.startswith("..", i):
            op = "..." if cleaned.startswith("...", i) else ".."
            toks.append((op, line))
            i += len(op)
        elif ch in "(){}[],;=.:+-*/%^":
            if ch == "=" and i + 1 < n and cleaned[i + 1] == "=":
                toks.append(("==", line))
                i += 2
            else:
                toks.append((ch, line))
                i += 1
        elif ch in "~<>":
            if i + 1 < n and cleaned[i + 1] == "=":
                toks.append((cleaned[i : i + 2], line))
                i += 2
            else:
                toks.append((ch, line))
                i += 1
        elif ch.isdigit():
            j = i + 1
            while j < n and cleaned[j].isdigit():
                j += 1
            toks.append((cleaned[i:j], line))
            i = j
        else:
            i += 1
    return toks


def _extract_block_from_toks(toks: list[tuple[str, int]], start_idx: int) -> tuple[int, int] | None:
    """Given toks[start_idx] == 'function', return (start_line, end_line) of the matching 'end'."""
    n = len(toks)
    k = start_idx + 1
    while k < n and toks[k][0] != "(":
        k += 1
    if k >= n:
        return None
    pdepth = 1
    k += 1
    while k < n and pdepth > 0:
        if toks[k][0] == "(":
            pdepth += 1
        elif toks[k][0] == ")":
            pdepth -= 1
        k += 1
    body_start = k
    depth = 1
    expect_do = False
    while k < n:
        tk, ln = toks[k]
        if tk in ("function", "if", "repeat"):
            depth += 1
        elif tk in ("for", "while"):
            depth += 1
            expect_do = True
        elif tk == "do":
            if expect_do:
                expect_do = False
            else:
                depth += 1
        elif tk in ("end", "until"):
            depth -= 1
            if depth == 0:
                return body_start, k
        k += 1
    return None


def _extract_on_load_bodies(cleaned: str, directive_lines: list[str]) -> list[tuple[int, str]]:
    """Return (line_no, body_text) for inline and same-file named script.on_load(...) handlers."""
    toks = _lua_token_stream(cleaned)
    n = len(toks)

    named_fns: dict[str, tuple[int, int]] = {}
    for idx in range(n - 2):
        if toks[idx][0] == "function" and (toks[idx + 1][0][0].isalpha() or toks[idx + 1][0][0] == "_") and toks[idx + 2][0] == "(":
            span = _extract_block_from_toks(toks, idx)
            if span:
                named_fns[toks[idx + 1][0]] = span

    results: list[tuple[int, str]] = []
    i = 0
    while i + 4 < n:
        if toks[i][0] == "script" and toks[i + 1][0] == "." and toks[i + 2][0] == "on_load" and toks[i + 3][0] == "(":
            call_line = toks[i][1]
            if not _allowed(directive_lines[call_line - 1], "unsafe-on-load"):
                arg_tok = toks[i + 4][0]
                span = None
                if arg_tok == "function":
                    span = _extract_block_from_toks(toks, i + 4)
                elif i + 5 < n and toks[i + 5][0] == ")":
                    span = named_fns.get(arg_tok)
                if span:
                    start, stop = span
                    body = []
                    braces = 0
                    while start < stop:
                        token = toks[start][0]
                        if token == "function":
                            nested = _extract_block_from_toks(toks, start)
                            if nested:
                                start = nested[1] + 1
                                continue
                        if token in {"game", "rendering", "storage"} and body and body[-1] in {".", ":"}:
                            token = "_field"
                        if token == "{":
                            braces += 1
                        elif token == "}":
                            braces -= 1
                        if token == "storage" and body and (body[-1] == "local" or
                                (braces and body[-1] in {"{", ",", ";"} and toks[start + 1][0] == "=")):
                            token = "_field"
                        body.append(token)
                        start += 1
                    results.append((call_line, " ".join(body)))
            i += 4
            continue
        i += 1
    return results


def _scan_event_registrations(
    cleaned: str,
    directive_lines: list[str],
    rel: str,
    top_events: dict[str, list[tuple[str, int]]],
    all_events: dict[str, list[tuple[str, int]]],
    top_nth: dict[str, list[tuple[str, int]]],
) -> None:
    """Scan script.on_event / script.on_nth_tick via token stream.

    - Supports both single `defines.events.X` and list `{defines.events.X, defines.events.Y}` forms.
    - Ignores unregistrations where the handler argument is `nil`.
    - Tracks top-level registrations (depth == 0) separately for duplicate-overwrite errors so
      conditional re-registration inside `on_load` / `on_init` / helper functions is not flagged.
    """
    toks = _lua_token_stream(cleaned)
    depth = 0
    expect_do = False
    i, n = 0, len(toks)

    while i < n:
        tok, ln = toks[i]
        nxt = toks[i + 1][0] if i + 1 < n else ""
        nxt2 = toks[i + 2][0] if i + 2 < n else ""
        nxt3 = toks[i + 3][0] if i + 3 < n else ""

        if tok in ("function", "if", "repeat"):
            depth += 1
            i += 1
            continue
        if tok in ("for", "while"):
            depth += 1
            expect_do = True
            i += 1
            continue
        if tok == "do":
            if expect_do:
                expect_do = False
            else:
                depth += 1
            i += 1
            continue
        if tok in ("end", "until"):
            depth = max(0, depth - 1)
            i += 1
            continue

        if tok == "script" and nxt == "." and nxt2 in ("on_event", "on_nth_tick") and nxt3 == "(":
            kind = nxt2
            # Split call arguments at top-level commas inside (...)
            k = i + 4
            pdepth = 1
            args_toks: list[list[tuple[str, int]]] = [[]]
            while k < n and pdepth > 0:
                t, l = toks[k]
                if t in ("(", "{", "["):
                    pdepth += 1
                    args_toks[-1].append((t, l))
                elif t in (")", "}", "]"):
                    pdepth -= 1
                    if pdepth > 0:
                        args_toks[-1].append((t, l))
                elif t == "," and pdepth == 1:
                    args_toks.append([])
                else:
                    args_toks[-1].append((t, l))
                k += 1

            if len(args_toks) >= 2:
                arg0, arg1 = args_toks[0], args_toks[1]
                # Skip unregistration: script.on_event(ev, nil) / on_nth_tick(n, nil)
                is_nil = len(arg1) == 1 and arg1[0][0] == "nil"
                if not is_nil:
                    if kind == "on_event":
                        # Extract all defines.events.<name> from arg0 (handles single & { ... } list form)
                        evs: list[str] = []
                        j = 0
                        while j + 4 < len(arg0):
                            if (
                                arg0[j][0] == "defines"
                                and arg0[j + 1][0] == "."
                                and arg0[j + 2][0] == "events"
                                and arg0[j + 3][0] == "."
                            ):
                                evs.append(f"defines.events.{arg0[j + 4][0]}")
                                j += 5
                            else:
                                j += 1
                        for ev in evs:
                            all_events.setdefault(ev, []).append((rel, ln))
                            if depth == 0 and not _allowed(directive_lines[ln - 1], "duplicate-on-event"):
                                top_events.setdefault(ev, []).append((rel, ln))
                    elif kind == "on_nth_tick":
                        # Match integer literal(s) in arg0
                        expr = " ".join(t for t, _ in arg0)
                        if not re.fullmatch(r"\d+|\{ \d+(?: [,;] \d+)*(?: [,;])? \}", expr):
                            i += 3
                            continue
                        ticks_found = [t for t, _ in arg0 if t.isdigit()]
                        for tk in ticks_found:
                            if depth == 0 and not _allowed(directive_lines[ln - 1], "duplicate-on-event"):
                                top_nth.setdefault(tk, []).append((rel, ln))
            i += 3
            continue
        i += 1


def _audit_mutable_module_locals(cleaned: str, directive_lines: list[str], rel: str, findings: list[Finding]) -> None:
    """Flag top-level 'local x = <scalar/nil>' reassigned inside a function (desync risk outside storage)."""
    toks = _lua_token_stream(cleaned)
    # Track block depth: 0 = module top-level, >0 = inside function/control block
    depth = 0
    fn_depth = 0
    # Stack of block kinds ("function" | "other") so we know when we're inside a function
    stack: list[str] = []
    # Find returned module table name (if any) so `return M` is never treated as mutable state
    m_ret = re.search(r"\breturn\s+([A-Za-z_]\w*)\s*$", cleaned.rstrip())
    returned_mod = m_ret.group(1) if m_ret else None
    # Top-level candidate mutable locals: name -> decl_line
    top_locals: dict[str, int] = {}
    top_tables: dict[str, int] = {}
    # Locals shadowed inside the current function scope (cleared when leaving function)
    fn_shadowed: list[set[str]] = []
    brace_depth = 0
    reassigned: dict[str, tuple[int, int]] = {}

    i, n = 0, len(toks)
    expect_do_after_loop = False
    while i < n:
        tok, ln = toks[i]
        nxt = toks[i + 1][0] if i + 1 < n else ""
        nxt2 = toks[i + 2][0] if i + 2 < n else ""
        nxt3 = toks[i + 3][0] if i + 3 < n else ""

        if tok == "{":
            brace_depth += 1
        elif tok == "}":
            brace_depth = max(0, brace_depth - 1)

        if tok == "local":
            if nxt == "function":
                # local function foo(...)
                i += 1
                continue
            # Collect declared identifier list (local a, b = ...)
            j = i + 1
            names: list[str] = []
            while j < n and (toks[j][0][0].isalpha() or toks[j][0][0] == "_"):
                names.append(toks[j][0])
                j += 1
                if j < n and toks[j][0] == ",":
                    j += 1
                else:
                    break
            if depth == 0:
                # Ignore module/constant tables, require(...), function(...) and ALL_CAPS constants
                rhs = toks[j + 1][0] if j + 1 < n and toks[j][0] == "=" else ""
                if rhs == "{":
                    for nm in names:
                        if nm != returned_mod and not nm.isupper() and not _allowed(directive_lines[ln - 1], "mutable-module-local"):
                            top_tables[nm] = ln
                            top_locals[nm] = ln
                elif rhs not in ("require", "function"):
                    for nm in names:
                        if nm != returned_mod and not nm.isupper() and not _allowed(directive_lines[ln - 1], "mutable-module-local"):
                            top_locals[nm] = ln
            elif fn_depth > 0 and fn_shadowed:
                fn_shadowed[-1].update(names)
            i += 1
            continue

        if tok == "function":
            stack.append("function")
            depth += 1
            fn_depth += 1
            # Collect parameter names so they count as shadowed
            params: set[str] = set()
            k = i + 1
            while k < n and toks[k][0] != "(":
                k += 1
            k += 1
            while k < n and toks[k][0] != ")":
                if toks[k][0][0].isalpha() or toks[k][0][0] == "_":
                    params.add(toks[k][0])
                k += 1
            fn_shadowed.append(params)
            i += 1
            continue

        if tok in ("for", "while"):
            stack.append("loop")
            depth += 1
            expect_do_after_loop = True
            if fn_depth > 0 and fn_shadowed and tok == "for":
                # Loop variables shadow top-level locals
                k = i + 1
                while k < n and toks[k][0] not in ("=", "in", "do"):
                    if toks[k][0][0].isalpha() or toks[k][0][0] == "_":
                        fn_shadowed[-1].add(toks[k][0])
                    k += 1
            i += 1
            continue

        if tok == "do":
            if expect_do_after_loop:
                expect_do_after_loop = False
            else:
                stack.append("other")
                depth += 1
            i += 1
            continue

        if tok in ("if", "repeat"):
            stack.append("other")
            depth += 1
            i += 1
            continue

        if tok in ("end", "until"):
            if stack:
                kind = stack.pop()
                depth = max(0, depth - 1)
                if kind == "function":
                    fn_depth = max(0, fn_depth - 1)
                    if fn_shadowed:
                        fn_shadowed.pop()
            i += 1
            continue

        # Detect reassignment `name = ...` or table mutation `tbl[...] = ...` / `tbl.k = ...` / `table.insert(tbl, ...)` inside a function
        if fn_depth > 0:
            prev = toks[i - 1][0] if i > 0 else ""
            is_shadowed = any(tok in s for s in fn_shadowed)
            if tok in top_locals and not (brace_depth and prev in ("{", ",", ";")) and nxt == "=" and prev not in (".", ":") and not is_shadowed:
                # Allow canonical storage alias binding (`data = storage.data` in on_init/on_load)
                if nxt2 != "storage" and not _allowed(directive_lines[ln - 1], "mutable-module-local"):
                    reassigned.setdefault(tok, (top_locals[tok], ln))
            elif tok in top_tables and prev not in (".", ":", "{", ",") and not is_shadowed:
                # Direct index/field write: tbl[expr] = ... or tbl.field = ...
                if nxt == "[":
                    k = i + 2
                    bdepth = 1
                    while k < n and bdepth > 0:
                        if toks[k][0] == "[":
                            bdepth += 1
                        elif toks[k][0] == "]":
                            bdepth -= 1
                        k += 1
                    if k < n and toks[k][0] == "=" and not _allowed(directive_lines[ln - 1], "mutable-module-local"):
                        reassigned.setdefault(tok, (top_tables[tok], ln))
                elif nxt == "." and nxt3 == "=" and not _allowed(directive_lines[ln - 1], "mutable-module-local"):
                    reassigned.setdefault(tok, (top_tables[tok], ln))
            elif tok == "table" and nxt == "." and nxt2 in ("insert", "remove") and nxt3 == "(":
                arg_tok = toks[i + 4][0] if i + 4 < n else ""
                if arg_tok in top_tables and not any(arg_tok in s for s in fn_shadowed):
                    if not _allowed(directive_lines[ln - 1], "mutable-module-local"):
                        reassigned.setdefault(arg_tok, (top_tables[arg_tok], ln))

        i += 1

    for nm, (decl_ln, assign_ln) in sorted(reassigned.items(), key=lambda kv: kv[1][1]):
        findings.append(
            Finding(
                "WARN",
                "mutable-module-local",
                f"{rel}:{assign_ln}",
                f"module-level local '{nm}' (declared line {decl_ln}) is mutated inside a function",
                "move runtime state into 'storage' to prevent save/load & multiplayer desyncs",
            )
        )


def audit_static(mod_dir: str | Path) -> list[Finding]:
    """Static best-practices audit of control-stage Lua, changelog.txt, and mod directory hygiene."""
    findings: list[Finding] = []
    if not os.path.isdir(mod_dir):
        findings.append(Finding("ERROR", "mod-dir", str(mod_dir), "mod directory does not exist"))
        return findings

    def read_source(path):
        source = Path(path)
        if not source.resolve().is_relative_to(Path(mod_dir).resolve()) or not source.is_file():
            raise OSError(f"expected a regular file inside the mod: {path}")
        return source.read_text(encoding="utf-8", errors="replace")

    # 1. Stray files in mod directory
    for dirpath, dirnames, filenames in os.walk(mod_dir):
        dirnames.sort()
        for d in list(dirnames):
            if d in {".git", "art", "lab-tests", "lab-preview"}:
                dirnames.remove(d)
            elif d in _STRAY_NAMES:
                rel = os.path.relpath(os.path.join(dirpath, d), mod_dir).replace(os.sep, "/")
                findings.append(Finding("WARN", "stray-mod-file", rel, f"stray directory '{d}' inside mod folder"))
                dirnames.remove(d)
        for fn in sorted(filenames):
            if fn in _STRAY_NAMES or fn.endswith(_STRAY_SUFFIXES):
                rel = os.path.relpath(os.path.join(dirpath, fn), mod_dir).replace(os.sep, "/")
                findings.append(Finding("WARN", "stray-mod-file", rel, f"stray file '{fn}' inside mod folder"))

    # 2. changelog.txt strict validation if present
    cl_path = os.path.join(mod_dir, "changelog.txt")
    if os.path.exists(cl_path):
        rel = os.path.relpath(cl_path, mod_dir).replace(os.sep, "/")
        findings.extend(audit_changelog_text(read_source(cl_path), rel))

    # 3. Runtime Lua checks across control.lua and scripts/**/*.lua
    runtime_files: list[str] = []
    ctrl = os.path.join(mod_dir, "control.lua")
    if os.path.exists(ctrl):
        runtime_files.append(ctrl)
    scripts_dir = os.path.join(mod_dir, "scripts")
    if os.path.isdir(scripts_dir):
        for dp, dirs, fns in os.walk(scripts_dir):
            dirs.sort()
            for fn in sorted(fns):
                if fn.endswith(".lua"):
                    runtime_files.append(os.path.join(dp, fn))

    event_regs: dict[str, list[tuple[str, int]]] = {}
    all_event_regs: dict[str, list[tuple[str, int]]] = {}
    nth_regs: dict[str, list[tuple[str, int]]] = {}
    init_site = None
    suppressed_build_sites = set()
    has_on_config_changed = False

    for path in runtime_files:
        rel = os.path.relpath(path, mod_dir).replace(os.sep, "/")
        raw = read_source(path)
        directive_lines = validator.strip_lua(raw, keep_line_comments=True).split("\n")
        cleaned = validator.strip_lua(raw)

        for match in re.finditer(r"\bscript\.on_init\s*\(", cleaned):
            line = cleaned.count("\n", 0, match.start()) + 1
            if not _allowed(directive_lines[line - 1], "missing-config-changed"):
                init_site = f"{rel}:{line}"
        for line, text in enumerate(directive_lines, 1):
            if _allowed(text, "incomplete-build-events"):
                suppressed_build_sites.add((rel, line))
        if re.search(r"\bscript\.on_configuration_changed\s*\(", cleaned):
            has_on_config_changed = True

        _scan_event_registrations(cleaned, directive_lines, rel, event_regs, all_event_regs, nth_regs)

        # on_load safety
        for start_ln, body in _extract_on_load_bodies(cleaned, directive_lines):
            if re.search(r"\bgame\s*[\.\[]", body):
                findings.append(
                    Finding(
                        "ERROR",
                        "unsafe-on-load",
                        f"{rel}:{start_ln}",
                        "script.on_load() references 'game' (unavailable/forbidden during on_load)",
                    )
                )
            if re.search(r"\brendering\s*[\.\[]", body):
                findings.append(
                    Finding(
                        "ERROR",
                        "unsafe-on-load",
                        f"{rel}:{start_ln}",
                        "script.on_load() references 'rendering' (forbidden during on_load)",
                    )
                )
            if re.search(r"\bstorage(?:\s*\.\s*\w+|\s*\[[^\]]*\])*\s*=(?!=)", body):
                findings.append(
                    Finding(
                        "ERROR",
                        "unsafe-on-load",
                        f"{rel}:{start_ln}",
                        "script.on_load() mutates 'storage' (causes crashes/desyncs; use on_init/on_configuration_changed)",
                    )
                )

        # Mutable module-level locals
        _audit_mutable_module_locals(cleaned, directive_lines, rel, findings)

    # Report duplicate event registrations (silently overwrite each other in Factorio!)
    for ev, locs in sorted(event_regs.items()):
        if len(locs) > 1:
            loc_str = ", ".join(f"{r}:{l}" for r, l in locs)
            findings.append(
                Finding(
                    "ERROR",
                    "duplicate-on-event",
                    locs[-1][0] + f":{locs[-1][1]}",
                    f"{ev} registered {len(locs)} times ({loc_str}); later call silently overwrites earlier handler",
                )
            )
    for tick, locs in sorted(nth_regs.items()):
        if len(locs) > 1:
            loc_str = ", ".join(f"{r}:{l}" for r, l in locs)
            findings.append(
                Finding(
                    "ERROR",
                    "duplicate-on-event",
                    locs[-1][0] + f":{locs[-1][1]}",
                    f"on_nth_tick({tick}) registered {len(locs)} times ({loc_str}); later call silently overwrites earlier handler",
                )
            )

    # Build-event completeness (classic overhaul mod compatibility rule)
    built_events = {
        "defines.events.on_built_entity",
        "defines.events.on_robot_built_entity",
        "defines.events.script_raised_built",
        "defines.events.script_raised_revive",
        "defines.events.on_entity_cloned",
    }
    present_built = built_events & set(all_event_regs)
    sites = sorted({site for ev in present_built for site in all_event_regs[ev]})
    if sites and suppressed_build_sites.isdisjoint(sites):
        missing_built = sorted(e.split(".")[-1] for e in (built_events - present_built))
        if missing_built:
            first_rel, first_ln = sites[0]
            findings.append(
                Finding(
                    "WARN",
                    "incomplete-build-events",
                    f"{first_rel}:{first_ln}",
                    f"build handlers registered without: {', '.join(missing_built)}",
                    "registering revive & clone keeps blueprints, editor and companion mods consistent",
                )
            )

    if init_site and not has_on_config_changed:
        findings.append(
            Finding(
                "WARN",
                "missing-config-changed",
                init_site,
                "script.on_init() is registered without script.on_configuration_changed()",
                "existing saves won't migrate storage/tunables across mod updates",
            )
        )

    return findings
