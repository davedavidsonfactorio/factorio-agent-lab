"""Static, prototype, engine-diagnostic, live-GUI, and Mod Portal packaging checks for standalone Factorio mods."""
import json
import os
import re
import shutil
import struct
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import common
import own_mod
import test_runner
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
    if text.startswith("\ufeff"):
        text = text[1:]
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
        elif ch in "(){}[],;=.:+-*/%^#":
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


def _extract_defines_events(slice_toks: list[tuple[str, int]]) -> list[str]:
    """Extract all `defines.events.<name>` references from a slice of Lua tokens."""
    evs: list[str] = []
    j = 0
    m = len(slice_toks)
    while j + 4 < m:
        if (
            slice_toks[j][0] == "defines"
            and slice_toks[j + 1][0] == "."
            and slice_toks[j + 2][0] == "events"
            and slice_toks[j + 3][0] == "."
            and (slice_toks[j + 4][0][0].isalpha() or slice_toks[j + 4][0][0] == "_")
        ):
            evs.append(f"defines.events.{slice_toks[j + 4][0]}")
            j += 5
        else:
            j += 1
    return evs


def _scan_event_registrations(
    cleaned: str,
    directive_lines: list[str],
    rel: str,
    top_events: dict[str, list[tuple[str, int]]],
    all_events: dict[str, list[tuple[str, int]]],
    top_nth: dict[str, list[tuple[str, int]]],
) -> None:
    """Scan script.on_event / script.on_nth_tick via token stream.

    - Supports single `defines.events.X`, inline `{defines.events.X, ...}`, same-file event tables
      (`local evs = {defines.events.X, ...}; script.on_event(evs, fn)`), and `for _, ev in pairs/ipairs(...)` loops.
    - Ignores unregistrations where the handler argument is `nil`.
    - Tracks top-level registrations (depth == 0) separately for duplicate-overwrite errors so
      conditional re-registration inside `on_load` / `on_init` / helper functions is not flagged.
    """
    toks = _lua_token_stream(cleaned)
    depth = 0
    expect_do = False
    # Unified lexical scope stack: frame maps identifier -> (kind, events_or_None, func_depth)
    # kind in ("table", "loop", "other") so innermost locals/params/loop vars always shadow outer ones.
    binding_stack: list[dict[str, tuple[str, list[str] | None, int]]] = [{}]
    block_kind_stack: list[str] = []
    fn_depth = 0
    i, n = 0, len(toks)

    def _matching_close(start: int, open_ch: str, close_ch: str) -> int:
        lvl = 1
        k = start + 1
        while k < n and lvl > 0:
            if toks[k][0] == open_ch:
                lvl += 1
            elif toks[k][0] == close_ch:
                lvl -= 1
            k += 1
        return k  # index immediately after matching close_ch (or n)

    def _lookup_binding(var: str) -> tuple[str, list[str] | None, int] | None:
        for frame in reversed(binding_stack):
            if var in frame:
                return frame[var]
        return None

    def _resolve_event_var(var: str) -> tuple[list[str], bool]:
        """Resolve an identifier via innermost lexical binding; returns (events, from_loop_var)."""
        b = _lookup_binding(var)
        if b is None or b[1] is None:
            return [], False
        return b[1], b[0] == "loop"

    def _can_mutate_table(binding: tuple[str, list[str] | None, int] | None) -> bool:
        """Only propagate table appends when inside the same function depth (never from an uncalled nested function)."""
        return binding is not None and binding[0] == "table" and binding[1] is not None and binding[2] == fn_depth

    def _invalidate_table(var: str) -> None:
        for frame in reversed(binding_stack):
            if var in frame:
                if frame[var][0] == "table" and frame[var][2] == fn_depth:
                    frame[var] = ("other", None, frame[var][2])
                return

    while i < n:
        tok, ln = toks[i]
        nxt = toks[i + 1][0] if i + 1 < n else ""
        nxt2 = toks[i + 2][0] if i + 2 < n else ""
        nxt3 = toks[i + 3][0] if i + 3 < n else ""

        # Track lexical local bindings: event tables (`local evs = { ... }` including empty `{}`) and shadows
        if tok == "local" and nxt != "function" and nxt and (nxt[0].isalpha() or nxt[0] == "_"):
            if nxt2 == "=" and nxt3 == "{":
                end_brace = _matching_close(i + 3, "{", "}")
                found = _extract_defines_events(toks[i + 4 : end_brace - 1])
                binding_stack[-1][nxt] = ("table", list(found), fn_depth)
            else:
                j_loc = i + 1
                while j_loc < n and (toks[j_loc][0][0].isalpha() or toks[j_loc][0][0] == "_"):
                    binding_stack[-1][toks[j_loc][0]] = ("other", None, fn_depth)
                    j_loc += 1
                    if j_loc < n and toks[j_loc][0] == ",":
                        j_loc += 1
                    else:
                        break

        # Track appends to known event tables: only `evs[#evs + 1] = defines.events.X` or `table.insert(evs, defines.events.X)`
        if nxt == "[" and (tok[0].isalpha() or tok[0] == "_"):
            binding = _lookup_binding(tok)
            if _can_mutate_table(binding):
                end_br = _matching_close(i + 1, "[", "]")
                if end_br < n and toks[end_br][0] == "=":
                    idx_toks = [t for t, _ in toks[i + 2 : end_br - 1]]
                    is_len_append = idx_toks == ["#", tok, "+", "1"]
                    if is_len_append:
                        rhs_evs = _extract_defines_events(toks[end_br + 1 : min(n, end_br + 7)])
                        for ev in rhs_evs:
                            if ev not in binding[1]:
                                binding[1].append(ev)
                    else:
                        # Arbitrary indexed overwrite or nil removal invalidates static event-list tracking
                        _invalidate_table(tok)
        if tok == "table" and nxt == "." and nxt2 == "insert" and nxt3 == "(":
            end_p = _matching_close(i + 3, "(", ")")
            inner = toks[i + 4 : end_p - 1]
            if inner:
                binding = _lookup_binding(inner[0][0])
                if _can_mutate_table(binding):
                    for ev in _extract_defines_events(inner[1:]):
                        if ev not in binding[1]:
                            binding[1].append(ev)

        if tok == "function":
            depth += 1
            fn_depth += 1
            param_frame: dict[str, tuple[str, list[str] | None, int]] = {}
            k_p = i + 1
            while k_p < n and toks[k_p][0] != "(":
                k_p += 1
            k_p += 1
            while k_p < n and toks[k_p][0] != ")":
                pt = toks[k_p][0]
                if pt[0].isalpha() or pt[0] == "_":
                    param_frame[pt] = ("other", None, fn_depth)
                k_p += 1
            binding_stack.append(param_frame)
            block_kind_stack.append("function")
            i += 1
            continue
        if tok in ("if", "repeat"):
            depth += 1
            binding_stack.append({})
            block_kind_stack.append("other")
            i += 1
            continue
        if tok in ("elseif", "else"):
            if len(binding_stack) > 1:
                binding_stack[-1].clear()
            i += 1
            continue
        if tok == "for":
            depth += 1
            expect_do = True
            frame: dict[str, tuple[str, list[str] | None, int]] = {}
            # Parse `for k, v in pairs/ipairs(<tbl_or_literal>) do` (requires 2+ loop vars for value binding)
            k = i + 1
            lvars: list[str] = []
            while k < n and toks[k][0] not in ("=", "in", "do"):
                t = toks[k][0]
                if t != "," and (t[0].isalpha() or t[0] == "_"):
                    lvars.append(t)
                k += 1
            for lv in lvars:
                frame[lv] = ("other", None, fn_depth)
            if k < n and toks[k][0] == "in" and len(lvars) >= 2:
                val_var = lvars[1]
                if k + 2 < n and toks[k + 1][0] in ("pairs", "ipairs") and toks[k + 2][0] == "(":
                    end_p = _matching_close(k + 2, "(", ")")
                    iter_toks = toks[k + 3 : end_p - 1]
                    iter_evs = _extract_defines_events(iter_toks)
                    if not iter_evs and len(iter_toks) == 1:
                        b_iter = _lookup_binding(iter_toks[0][0])
                        if b_iter is not None and b_iter[0] == "table" and b_iter[1]:
                            iter_evs = list(b_iter[1])
                    if iter_evs:
                        frame[val_var] = ("loop", iter_evs, fn_depth)
            binding_stack.append(frame)
            block_kind_stack.append("for")
            i += 1
            continue
        if tok == "while":
            depth += 1
            expect_do = True
            binding_stack.append({})
            block_kind_stack.append("other")
            i += 1
            continue
        if tok == "do":
            if expect_do:
                expect_do = False
            else:
                depth += 1
                binding_stack.append({})
                block_kind_stack.append("other")
            i += 1
            continue
        if tok in ("end", "until"):
            depth = max(0, depth - 1)
            if len(binding_stack) > 1:
                binding_stack.pop()
            if block_kind_stack:
                popped_kind = block_kind_stack.pop()
                if popped_kind == "function":
                    fn_depth = max(0, fn_depth - 1)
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
                        # Extract defines.events.<name> directly or via loop/table alias
                        evs = _extract_defines_events(arg0)
                        from_loop_var = False
                        if not evs and len(arg0) == 1:
                            evs, from_loop_var = _resolve_event_var(arg0[0][0])
                        is_unconditional_top = depth == 0 or (
                            from_loop_var and bool(block_kind_stack) and all(bk == "for" for bk in block_kind_stack)
                        )
                        for ev in evs:
                            all_events.setdefault(ev, []).append((rel, ln))
                            if is_unconditional_top and not _allowed(directive_lines[ln - 1], "duplicate-on-event"):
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


def _split_rhs_first_tokens(toks: list[tuple[str, int]], eq_idx: int, limit: int) -> list[str]:
    """Return the first token of each top-level comma-separated RHS expression after `=` (skipping anonymous functions)."""
    n = len(toks)
    rhs_firsts: list[str] = []
    if eq_idx >= n or toks[eq_idx][0] != "=":
        return rhs_firsts
    k = eq_idx + 1
    edepth = 0
    need_first = True
    while k < n and len(rhs_firsts) < limit:
        rt = toks[k][0]
        if need_first:
            rhs_firsts.append(rt)
            need_first = False
            if rt == "function":
                span = _extract_block_from_toks(toks, k)
                if span:
                    k = span[1] + 1
                    continue
                break
        if rt == "function" and edepth == 0:
            span = _extract_block_from_toks(toks, k)
            if span:
                k = span[1] + 1
                continue
            break
        if rt in ("(", "{", "["):
            edepth += 1
        elif rt in (")", "}", "]"):
            edepth = max(0, edepth - 1)
        elif rt == "," and edepth == 0:
            need_first = True
        elif edepth == 0 and rt in (";", "local", "if", "for", "while", "repeat", "do", "return", "end", "elseif", "else", "until"):
            break
        k += 1
    return rhs_firsts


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
    # Locals shadowed inside each lexical block (pushed on block entry, popped on end/until)
    block_shadowed: list[set[str]] = []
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
                # Split top-level RHS expressions so `local a, b = function() end, {}` classifies each variable individually.
                rhs_firsts = _split_rhs_first_tokens(toks, j, len(names)) if j < n and toks[j][0] == "=" else []
                for idx_nm, nm in enumerate(names):
                    rhs = rhs_firsts[idx_nm] if idx_nm < len(rhs_firsts) else ""
                    if nm == returned_mod or nm.isupper() or _allowed(directive_lines[ln - 1], "mutable-module-local"):
                        continue
                    if rhs == "{":
                        top_tables[nm] = ln
                        top_locals[nm] = ln
                    elif rhs not in ("require", "function"):
                        top_locals[nm] = ln
            elif block_shadowed:
                block_shadowed[-1].update(names)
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
            block_shadowed.append(params)
            i += 1
            continue

        if tok in ("for", "while"):
            stack.append("loop")
            depth += 1
            expect_do_after_loop = True
            loop_vars: set[str] = set()
            if tok == "for":
                k = i + 1
                while k < n and toks[k][0] not in ("=", "in", "do"):
                    if toks[k][0][0].isalpha() or toks[k][0][0] == "_":
                        loop_vars.add(toks[k][0])
                    k += 1
            block_shadowed.append(loop_vars)
            i += 1
            continue

        if tok == "do":
            if expect_do_after_loop:
                expect_do_after_loop = False
            else:
                stack.append("other")
                depth += 1
                block_shadowed.append(set())
            i += 1
            continue

        if tok in ("if", "repeat"):
            stack.append("other")
            depth += 1
            block_shadowed.append(set())
            i += 1
            continue

        if tok in ("elseif", "else"):
            if block_shadowed:
                block_shadowed[-1].clear()
            i += 1
            continue

        if tok in ("end", "until"):
            if stack:
                kind = stack.pop()
                depth = max(0, depth - 1)
                if block_shadowed:
                    block_shadowed.pop()
                if kind == "function":
                    fn_depth = max(0, fn_depth - 1)
            i += 1
            continue

        # Detect reassignment `name = ...` / `a, b = ...` or table mutation `tbl[...] = ...` / `tbl.k = ...` / `table.insert(tbl, ...)` inside a function
        if fn_depth > 0:
            prev = toks[i - 1][0] if i > 0 else ""
            is_shadowed = any(tok in s for s in block_shadowed)
            eq_idx = -1
            if tok in top_locals and not (brace_depth and prev in ("{", ",", ";")) and prev not in (".", ":") and not is_shadowed:
                if nxt == "=":
                    eq_idx = i + 1
                elif not brace_depth and nxt == ",":
                    k_lhs = i + 1
                    while k_lhs < n and toks[k_lhs][0] == ",":
                        k_lhs += 1
                        if k_lhs >= n or not (toks[k_lhs][0][0].isalpha() or toks[k_lhs][0][0] == "_"):
                            break
                        k_lhs += 1
                        while k_lhs < n and toks[k_lhs][0] in (".", "["):
                            if toks[k_lhs][0] == ".":
                                k_lhs += 2
                            else:
                                b_lvl = 1
                                k_lhs += 1
                                while k_lhs < n and b_lvl > 0:
                                    if toks[k_lhs][0] == "[":
                                        b_lvl += 1
                                    elif toks[k_lhs][0] == "]":
                                        b_lvl -= 1
                                    k_lhs += 1
                    if k_lhs < n and toks[k_lhs][0] == "=":
                        eq_idx = k_lhs
            if eq_idx >= 0:
                # Determine this variable's 0-based slot in a multi-assignment LHS and pair with its matching RHS expression.
                lhs_pos = 0
                if prev == ",":
                    k_back = i - 1
                    while k_back >= 0 and toks[k_back][0] == ",":
                        lhs_pos += 1
                        k_back -= 1
                        # Walk backward over a single LHS item: `ident`, `a.b`, `a[idx]` (never across two adjacent idents)
                        while k_back >= 0:
                            bt = toks[k_back][0]
                            if bt == "]":
                                b_lvl = 1
                                k_back -= 1
                                while k_back >= 0 and b_lvl > 0:
                                    if toks[k_back][0] == "]":
                                        b_lvl += 1
                                    elif toks[k_back][0] == "[":
                                        b_lvl -= 1
                                    k_back -= 1
                                continue
                            if bt[0].isalpha() or bt[0] == "_":
                                k_back -= 1
                                if k_back >= 0 and toks[k_back][0] == ".":
                                    k_back -= 1
                                    continue
                                break
                            break
                rhs_firsts = _split_rhs_first_tokens(toks, eq_idx, lhs_pos + 1)
                paired_rhs = rhs_firsts[lhs_pos] if lhs_pos < len(rhs_firsts) else ""
                # Allow canonical storage alias binding (`data = storage.data` / `a, b = storage.a, storage.b`)
                if paired_rhs != "storage" and not _allowed(directive_lines[ln - 1], "mutable-module-local"):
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
                if arg_tok in top_tables and not any(arg_tok in s for s in block_shadowed):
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
        return source.read_text(encoding="utf-8-sig", errors="replace")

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
            storage_mutated = bool(
                re.search(r"\bstorage(?:\s*\.\s*\w+|\s*\[[^\]]*\])*\s*=(?!=)", body)
                or re.search(r"\btable\s*\.\s*(?:insert|remove|sort)\s*\(\s*storage\b", body)
            )
            if not storage_mutated:
                aliases = {
                    m.group(1)
                    for m in re.finditer(
                        r"\b(?:local\s+)?([A-Za-z_]\w*)\s*=\s*storage(?:\s*\.\s*\w+|\s*\[[^\]]*\])*",
                        body,
                    )
                    if m.group(1) != "storage"
                }
                for alias in aliases:
                    if re.search(rf"\b{re.escape(alias)}(?:\s*\.\s*\w+|\s*\[[^\]]*\])+\s*=(?!=)", body) or re.search(
                        rf"\btable\s*\.\s*(?:insert|remove|sort)\s*\(\s*{re.escape(alias)}\b", body
                    ):
                        storage_mutated = True
                        break
            if storage_mutated:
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


# ---------------------------------------------------------------------------
# 2. Prototype ownership & best-practices audit (from data-raw-dump.json)
# ---------------------------------------------------------------------------

_ENTITY_GRAPHICS_KEYS = (
    "graphics_set",
    "graphics_set_flipped",
    "wet_mining_graphics_set",
    "platform_graphics_set",
    "ground_picture_set",
    "elevated_picture_set",
    "animation",
    "animations",
    "base_animation",
    "idle_animation",
    "continuous_animation",
    "power_on_animation",
    "fluid_animation",
    "light_animation",
    "top_animations",
    "picture",
    "pictures",
    "lower_pictures",
    "active_picture",
    "working_light_picture",
    "structure",
    "belt_animation_set",
    "on_animation",
    "off_animation",
    "chargable_graphics",
    "stages",
    "base",
    "base_picture",
    "picture_on",
    "picture_off",
    "picture_safe",
    "picture_set",
    "picture_set_enemy",
    "variations",
    "growth_variations",
    "hand_base_picture",
    "platform_picture",
    "horizontal_animation",
    "vertical_animation",
    "connection_sprites",
    "fence_pictures",
    "cannon_base_pictures",
    "base_day_sprite",
    "rocket_sprite",
    "orientations",
    "run_animation",
    "folded_animation",
    "sprite",
    "sprites",
)

_NO_GRAPHICS_ENTITY_TYPES = frozenset({
    "arrow",
    "artillery-flare",
    "artillery-projectile",
    "character-corpse",
    "corpse",
    "deconstructible-tile-proxy",
    "entity-ghost",
    "explosion",
    "fire",
    "flame-thrower-explosion",
    "highlight-box",
    "item-entity",
    "item-request-proxy",
    "leaf-particle",
    "particle",
    "particle-source",
    "smoke-with-trigger",
    "speech-bubble",
    "sticker",
    "stream",
    "tile-ghost",
})


@dataclass
class PrototypeOwnership:
    """Resolved prototype ownership classification for a target mod.

    - mode == "prefix": fast single-dump selection matching `prefix`.
    - mode == "exact": baseline-diff with no companion `--with` mods enabled.
    - mode == "inferred": baseline-diff with companion `--with` mod(s) enabled
      (additions may include conditional prototypes registered when the target mod is present).
    - mode == "uncertain": neither `prefix` nor a clean baseline dump was available.
    """
    mode: str
    added: dict[str, set[str]] = field(default_factory=dict)
    modified: dict[str, set[str]] = field(default_factory=dict)
    removed: dict[str, set[str]] = field(default_factory=dict)
    prefix: str | None = None
    reason: str = ""

    def owns(self, proto_cat: str, name: str) -> bool:
        return name in self.added.get(proto_cat, ())

    def is_modified(self, proto_cat: str, name: str) -> bool:
        return name in self.modified.get(proto_cat, ())

    @property
    def added_count(self) -> int:
        return sum(len(v) for v in self.added.values())

    @property
    def modified_count(self) -> int:
        return sum(len(v) for v in self.modified.values())


_IDENTIFIER_PROTO_TYPES = frozenset({
    "collision-layer",
    "noise-expression",
    "noise-function",
})


def _matches_prefix(ptype: str, name: str, prefix: str) -> bool:
    """Return True if `name` matches `prefix`, accepting underscore form for identifier-style prototype types."""
    if name.startswith(prefix):
        return True
    if ptype in _IDENTIFIER_PROTO_TYPES and "-" in prefix:
        return name.startswith(prefix.replace("-", "_"))
    return False


def resolve_prototype_ownership(
    dump: dict,
    *,
    baseline_dump: dict | None = None,
    prefix: str | None = None,
    has_with_mods: bool = False,
    baseline_error: str = "",
) -> PrototypeOwnership:
    """Resolve which prototypes in `dump` belong to the target mod."""
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")

    if baseline_dump is not None:
        diff = own_mod.diff_dumps(baseline_dump, dump)
        added: dict[str, set[str]] = {}
        modified: dict[str, set[str]] = {}
        removed: dict[str, set[str]] = {}
        for key in diff["added"]:
            ptype, name = key.split("/", 1)
            added.setdefault(ptype, set()).add(name)
        for key in diff["modified"]:
            ptype, name = key.split("/", 1)
            modified.setdefault(ptype, set()).add(name)
        for key in diff["removed"]:
            ptype, name = key.split("/", 1)
            removed.setdefault(ptype, set()).add(name)
        if has_with_mods:
            return PrototypeOwnership(
                mode="inferred",
                added=added,
                modified=modified,
                removed=removed,
                prefix=prefix,
                reason="companion --with mod(s) are enabled; newly appearing prototypes may include conditional dependency additions",
            )
        return PrototypeOwnership(
            mode="exact",
            added=added,
            modified=modified,
            removed=removed,
            prefix=prefix,
        )

    if prefix is not None:
        added = {}
        for ptype, bucket in dump.items():
            if not isinstance(bucket, dict):
                continue
            matched = {name for name in bucket if isinstance(name, str) and _matches_prefix(ptype, name, prefix)}
            if matched:
                added[ptype] = matched
        return PrototypeOwnership(mode="prefix", added=added, prefix=prefix)

    reason = baseline_error or "cannot determine owned prototypes without --prefix or a baseline dump"
    return PrototypeOwnership(mode="uncertain", reason=reason)


def _norm_box(box) -> tuple[float, float, float, float] | None:
    if isinstance(box, list) and len(box) == 2:
        p1, p2 = box[0], box[1]
        if isinstance(p1, list) and isinstance(p2, list) and len(p1) == 2 and len(p2) == 2:
            return (float(p1[0]), float(p1[1]), float(p2[0]), float(p2[1]))
        if isinstance(p1, dict) and isinstance(p2, dict) and "x" in p1 and "y" in p1 and "x" in p2 and "y" in p2:
            return (float(p1["x"]), float(p1["y"]), float(p2["x"]), float(p2["y"]))
    if isinstance(box, dict) and "left_top" in box and "right_bottom" in box:
        lt, rb = box["left_top"], box["right_bottom"]
        if isinstance(lt, list) and isinstance(rb, list) and len(lt) == 2 and len(rb) == 2:
            return (float(lt[0]), float(lt[1]), float(rb[0]), float(rb[1]))
        if isinstance(lt, dict) and isinstance(rb, dict) and "x" in lt and "y" in lt and "x" in rb and "y" in rb:
            return (float(lt["x"]), float(lt["y"]), float(rb["x"]), float(rb["y"]))
    return None


def _recipe_categories(recipe: dict) -> list[str]:
    cats: list[str] = []
    if isinstance(recipe.get("categories"), list) and recipe["categories"]:
        cats.extend(c for c in recipe["categories"] if isinstance(c, str))
    else:
        cats.append(recipe.get("category") or "crafting")
        for ac in recipe.get("additional_categories") or []:
            if isinstance(ac, str) and ac not in cats:
                cats.append(ac)
    return cats


def _entity_fluid_boxes(proto: dict) -> list[dict]:
    boxes: list[dict] = []
    if isinstance(proto.get("fluid_boxes"), list):
        boxes.extend(b for b in proto["fluid_boxes"] if isinstance(b, dict))
    elif isinstance(proto.get("fluid_boxes"), dict):
        boxes.extend(b for b in proto["fluid_boxes"].values() if isinstance(b, dict))
    if isinstance(proto.get("fluid_box"), dict):
        boxes.append(proto["fluid_box"])
    if isinstance(proto.get("output_fluid_box"), dict):
        boxes.append(proto["output_fluid_box"])
    return boxes


def _collect_asset_strings(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        if obj.startswith("__") and "/" in obj:
            out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_asset_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_asset_strings(v, out)


def _has_icon(proto: dict) -> bool:
    icon = proto.get("icon")
    if isinstance(icon, str) and icon.strip():
        return True
    icons = proto.get("icons")
    if isinstance(icons, list) and any(isinstance(layer, dict) and layer.get("icon") for layer in icons):
        return True
    return False


def _item_fuel_cats(ip: dict) -> list[str]:
    cats = list(ip.get("fuel_categories") or [])
    if not cats and ip.get("fuel_category"):
        cats = [ip["fuel_category"]]
    return cats


def _recipe_has_icon(recipe: dict, all_items: dict[str, dict], all_fluids: dict[str, dict]) -> bool:
    if _has_icon(recipe):
        return True
    mp = recipe.get("main_product")
    if mp == "":
        return False
    results = recipe.get("results") or []
    prod_name: str | None = None
    prod_type: str | None = None
    if isinstance(mp, str) and mp:
        prod_name = mp
        for res in results:
            if isinstance(res, dict) and res.get("name") == mp:
                prod_type = res.get("type")
                break
    elif len(results) == 1 and isinstance(results[0], dict):
        prod_name = results[0].get("name")
        prod_type = results[0].get("type")
    if not prod_name:
        return False
    if prod_type == "fluid":
        prod = all_fluids.get(prod_name)
    elif prod_type == "item":
        prod = all_items.get(prod_name)
    else:
        prod = all_items.get(prod_name) or all_fluids.get(prod_name)
    return isinstance(prod, dict) and _has_icon(prod)


_BUILTIN_ASSET_PREFIXES = (
    "__base__/",
    "__core__/",
    "__space-age__/",
    "__elevated-rails__/",
    "__quality__/",
)


def _uses_builtin_placeholder_art(assets: list[str], mod_name: str) -> bool:
    return (
        bool(assets)
        and any(a.startswith(_BUILTIN_ASSET_PREFIXES) for a in assets)
        and not any(a.startswith(f"__{mod_name}__/") for a in assets)
    )


def _machine_fluid_boxes_match(
    eproto: dict,
    fluid_ings: list[dict],
    fluid_outs: list[dict],
) -> bool:
    """Return True if `eproto`'s fluid boxes can satisfy every fluid ingredient/result (Kuhn bipartite matching)."""
    if not fluid_ings and not fluid_outs:
        return True
    fbs = _entity_fluid_boxes(eproto)
    in_boxes = [idx for idx, b in enumerate(fbs) if b.get("production_type") in ("input", "input-output")]
    out_boxes = [idx for idx, b in enumerate(fbs) if b.get("production_type") in ("output", "input-output")]
    all_boxes = set(in_boxes) | set(out_boxes)
    if len(fluid_ings) > len(in_boxes) or len(fluid_outs) > len(out_boxes) or (len(fluid_ings) + len(fluid_outs)) > len(all_boxes):
        return False

    candidates: list[list[int]] = []
    for reqs, pool in ((fluid_ings, in_boxes), (fluid_outs, out_boxes)):
        for req in reqs:
            fname = req.get("name")
            fb_idx = req.get("fluidbox_index")
            if isinstance(fb_idx, int) and not isinstance(fb_idx, bool) and fb_idx >= 1:
                if fb_idx > len(pool):
                    return False
                bid = pool[fb_idx - 1]
                bfilter = fbs[bid].get("filter")
                if bfilter is not None and bfilter != fname:
                    return False
                candidates.append([bid])
            else:
                opts = [bid for bid in pool if fbs[bid].get("filter") in (None, fname)]
                if not opts:
                    return False
                candidates.append(opts)

    match_box: dict[int, int] = {}

    def augment(req_idx: int, seen: set[int]) -> bool:
        for bid in candidates[req_idx]:
            if bid in seen:
                continue
            seen.add(bid)
            if bid not in match_box or augment(match_box[bid], seen):
                match_box[bid] = req_idx
                return True
        return False

    for req_idx in range(len(candidates)):
        if not augment(req_idx, set()):
            return False
    return True


def _tech_reachability(
    all_techs: dict[str, dict],
    *,
    allow_script_disabled: bool = False,
) -> tuple[set[str], dict[str, str]]:
    """Return (reachable_techs, blocked_reasons) across all technologies using iterative post-order DFS.

    `blocked_reasons` maps unreachable tech names to the blocking cause when blocked by
    a hidden prerequisite or (when `allow_script_disabled` is False) `enabled = false`
    (dangling/cyclic prereqs are reported separately as ERRORs).
    """
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    reachable: dict[str, bool] = {}
    blocked: dict[str, str] = {}

    for start in sorted(all_techs):
        if state.get(start, 0) != 0:
            continue
        stack: list[tuple[str, bool]] = [(start, False)]
        while stack:
            tname, post = stack.pop()
            if not post:
                if state.get(tname, 0) != 0:
                    continue
                tp = all_techs.get(tname)
                if not isinstance(tp, dict) or tp.get("hidden"):
                    state[tname] = 2
                    reachable[tname] = False
                    continue
                if tp.get("enabled") is False and not allow_script_disabled:
                    blocked[tname] = "technology has enabled=false"
                    state[tname] = 2
                    reachable[tname] = False
                    continue
                state[tname] = 1
                stack.append((tname, True))
                for pre in reversed(tp.get("prerequisites") or []):
                    if isinstance(pre, str) and pre in all_techs and state.get(pre, 0) == 0:
                        stack.append((pre, False))
            else:
                tp = all_techs[tname]
                ok = True
                for pre in tp.get("prerequisites") or []:
                    if not isinstance(pre, str) or pre not in all_techs:
                        ok = False
                        continue
                    pre_proto = all_techs[pre]
                    if not isinstance(pre_proto, dict):
                        ok = False
                        continue
                    if pre_proto.get("hidden"):
                        blocked.setdefault(tname, f"depends on hidden technology '{pre}'")
                        ok = False
                    elif pre_proto.get("enabled") is False and not allow_script_disabled:
                        blocked.setdefault(tname, f"depends on disabled technology '{pre}'")
                        ok = False
                    elif not reachable.get(pre, False):
                        if pre in blocked:
                            blocked.setdefault(tname, f"prerequisite '{pre}' is unreachable ({blocked[pre]})")
                        ok = False
                state[tname] = 2
                reachable[tname] = ok

    return {k for k, v in reachable.items() if v}, blocked


def audit_prototypes(
    dump: dict,
    mod_dir: str | Path | None = None,
    *,
    prefix: str | None = None,
    baseline_dump: dict | None = None,
    mod_name: str | None = None,
    has_with_mods: bool = False,
    baseline_error: str = "",
    extra_mod_dirs: list[str] | None = None,
) -> list[Finding]:
    """Audit resolved Factorio 2.1 prototypes for ownership, locale, tiles, icons, recipes, entities, and tech reachability."""
    findings: list[Finding] = []
    if mod_name is None and mod_dir is not None:
        try:
            mod_name = validator.read_info(str(mod_dir))["name"]
        except (FileNotFoundError, ValueError, OSError):
            mod_name = Path(mod_dir).name
    mod_label = mod_name or "prototypes"

    ownership = resolve_prototype_ownership(
        dump,
        baseline_dump=baseline_dump,
        prefix=prefix,
        has_with_mods=has_with_mods,
        baseline_error=baseline_error,
    )
    if ownership.mode == "uncertain":
        findings.append(
            Finding(
                "WARN",
                "ownership-uncertain",
                mod_label,
                ownership.reason,
                "pass --prefix P to select owned prototypes without a baseline dump",
            )
        )
        return findings

    if ownership.mode == "prefix" and baseline_error:
        findings.append(
            Finding(
                "WARN",
                "ownership-uncertain",
                mod_label,
                baseline_error,
                "unprefixed prototype check was skipped because the baseline dump failed",
            )
        )
    elif ownership.mode == "inferred":
        findings.append(
            Finding(
                "INFO",
                "ownership-inferred",
                mod_label,
                f"inferred ownership with companion mod(s): {ownership.added_count} target-dependent addition(s), "
                f"{ownership.modified_count} modified pre-existing prototype(s) ({ownership.reason})",
            )
        )
    elif ownership.mode == "exact" and (ownership.added_count or ownership.modified_count):
        findings.append(
            Finding(
                "INFO",
                "ownership-summary",
                mod_label,
                f"baseline diff: {ownership.added_count} added prototype(s), "
                f"{ownership.modified_count} modified pre-existing prototype(s)",
            )
        )

    # Flag unprefixed additions when both --prefix and a baseline dump are provided.
    # In inferred mode (--with companion mods active), non-prefixed additions may belong to a companion mod,
    # so report them as INFO (never failing --strict) and scope confirmed prototype checks to `prefix`.
    if prefix is not None and baseline_dump is not None:
        inferred = ownership.mode == "inferred"
        for ptype in sorted(ownership.added):
            for name in sorted(ownership.added[ptype]):
                if not _matches_prefix(ptype, name, prefix):
                    findings.append(
                        Finding(
                            "INFO" if inferred else "WARN",
                            "unprefixed-prototype",
                            f"{ptype}/{name}",
                            (
                                f"inferred addition '{name}' does not start with expected prefix {prefix!r} "
                                "(may be a conditional addition from a companion --with mod)"
                                if inferred
                                else f"added prototype '{name}' does not start with expected prefix {prefix!r}"
                            ),
                            (
                                "re-run without --with to confirm whether the target mod added this prototype"
                                if inferred
                                else "prefix custom prototype names to avoid collisions with other mods"
                            ),
                        )
                    )

    # When both --prefix and --with companion mods are active (inferred mode), restrict target-mod checks
    # to confirmed `prefix`-matching prototypes so conditional companion additions cannot produce false violations.
    effective_ownership = ownership
    if ownership.mode == "inferred" and prefix is not None:
        effective_ownership = PrototypeOwnership(
            mode="prefix",
            added={
                ptype: {n for n in names if _matches_prefix(ptype, n, prefix)}
                for ptype, names in ownership.added.items()
                if any(_matches_prefix(ptype, n, prefix) for n in names)
            },
            modified=ownership.modified,
            removed=ownership.removed,
            prefix=prefix,
        )

    # English locale coverage (reuses validator.lint_locale_against_dump with the exact resolved ownership)
    if mod_dir is not None:
        locale_issues = validator.lint_locale_against_dump(
            dump,
            str(mod_dir),
            owned=effective_ownership.added,
            extra_mod_dirs=extra_mod_dirs,
        )
        for issue in locale_issues:
            findings.append(Finding(issue.severity, issue.rule, issue.path, issue.message))

    item_types, entity_types = validator.derive_proto_categories()

    # Global lookup indexes across all loaded prototypes
    all_items: dict[str, dict] = {}
    owned_items: dict[str, dict] = {}
    for it in item_types:
        for name, proto in (dump.get(it) or {}).items():
            if not isinstance(proto, dict):
                continue
            all_items[name] = proto
            if effective_ownership.owns(it, name):
                owned_items[name] = proto

    all_fluids: dict[str, dict] = {
        name: proto for name, proto in (dump.get("fluid") or {}).items() if isinstance(proto, dict)
    }
    all_entities: dict[str, tuple[str, dict]] = {}
    owned_entities: dict[str, tuple[str, dict]] = {}
    for et in entity_types:
        for name, proto in (dump.get(et) or {}).items():
            if not isinstance(proto, dict):
                continue
            all_entities[name] = (et, proto)
            if effective_ownership.owns(et, name):
                owned_entities[name] = (et, proto)

    all_tiles: dict[str, dict] = {
        name: proto for name, proto in (dump.get("tile") or {}).items() if isinstance(proto, dict)
    }
    all_recipes: dict[str, dict] = {
        name: proto for name, proto in (dump.get("recipe") or {}).items() if isinstance(proto, dict)
    }
    all_techs: dict[str, dict] = {
        name: proto for name, proto in (dump.get("technology") or {}).items() if isinstance(proto, dict)
    }
    all_subgroups: set[str] = set((dump.get("item-subgroup") or {}).keys())

    # 1. Shared tile layers (Factorio groups tile rendering order by (layer_group or "ground-natural", layer))
    tiles_by_layer: dict[tuple[str, int], list[str]] = {}
    for tname, tp in sorted(all_tiles.items()):
        layer = tp.get("layer")
        if isinstance(layer, int) and not isinstance(layer, bool):
            group = tp.get("layer_group") or "ground-natural"
            tiles_by_layer.setdefault((group, layer), []).append(tname)
    for (group, layer), names in sorted(tiles_by_layer.items()):
        if len(names) <= 1:
            continue
        owned_in_bucket = [n for n in names if effective_ownership.owns("tile", n) and not all_tiles[n].get("hidden")]
        if owned_in_bucket:
            findings.append(
                Finding(
                    "WARN",
                    "shared-tile-layer",
                    ",".join(owned_in_bucket),
                    f"tile layer ({group}, {layer}) shared by: {', '.join(names)}",
                    "give each custom tile a distinct 'layer' so borders render deterministically",
                )
            )

    # 2. Collect crafting machines, hand-crafting categories, and global tech reachability / unlocks
    hand_cats: set[str] = set()
    for ch in (dump.get("character") or {}).values():
        if isinstance(ch, dict):
            hand_cats.update(ch.get("crafting_categories") or [])

    crafters_by_cat: dict[str, list[tuple[str, dict]]] = {}
    for et in ("assembling-machine", "furnace", "rocket-silo"):
        for ename, eproto in (dump.get(et) or {}).items():
            if not isinstance(eproto, dict) or eproto.get("hidden"):
                continue
            for cat in eproto.get("crafting_categories") or []:
                crafters_by_cat.setdefault(cat, []).append((ename, eproto))

    all_recipe_unlockers: dict[str, list[str]] = {}
    visible_recipe_unlockers: dict[str, list[str]] = {}
    for tname, tp in sorted(all_techs.items()):
        for eff in tp.get("effects") or []:
            if isinstance(eff, dict) and eff.get("type") == "unlock-recipe":
                r = eff.get("recipe")
                if isinstance(r, str):
                    all_recipe_unlockers.setdefault(r, []).append(tname)
                    if not tp.get("hidden"):
                        visible_recipe_unlockers.setdefault(r, []).append(tname)

    has_control = bool(mod_dir and os.path.isfile(os.path.join(str(mod_dir), "control.lua")))
    reachable_techs, blocked_techs = _tech_reachability(all_techs, allow_script_disabled=has_control)

    # 3. Recipes: crafters, fluid-box capacity, icons, reachability, spoilage, subgroups & UI order
    order_map: dict[tuple[str, str, str], list[str]] = {}
    for rname, r in sorted(all_recipes.items()):
        if not effective_ownership.owns("recipe", rname) or r.get("hidden"):
            continue
        ings = r.get("ingredients") or []
        results = r.get("results") or []
        fluid_ings = [x for x in ings if isinstance(x, dict) and x.get("type") == "fluid"]
        fluid_outs = [x for x in results if isinstance(x, dict) and x.get("type") == "fluid"]
        n_fi, n_fo = len(fluid_ings), len(fluid_outs)
        cats = _recipe_categories(r)

        can_hand = (n_fi == 0 and n_fo == 0) and any(c in hand_cats for c in cats)
        machines = [
            (ename, eproto)
            for c in cats
            for ename, eproto in crafters_by_cat.get(c, [])
            if not eproto.get("fixed_recipe") or eproto.get("fixed_recipe") == rname
        ]
        if not can_hand and not machines:
            findings.append(
                Finding(
                    "ERROR",
                    "recipe-no-crafter",
                    f"recipe/{rname}",
                    f"no non-hidden machine handles categories {cats}",
                )
            )
        elif n_fi > 0 or n_fo > 0:
            if not any(_machine_fluid_boxes_match(eproto, fluid_ings, fluid_outs) for _, eproto in machines):
                findings.append(
                    Finding(
                        "ERROR",
                        "recipe-fluidbox-shortfall",
                        f"recipe/{rname}",
                        f"needs {n_fi} fluid input(s) and {n_fo} fluid output(s), but no matching machine in {cats} has compatible fluid_boxes",
                    )
                )

        if not _recipe_has_icon(r, all_items, all_fluids):
            findings.append(
                Finding(
                    "ERROR",
                    "missing-icon",
                    f"recipe/{rname}",
                    "recipe has neither icon/icons nor a resolvable main/single product icon",
                )
            )

        if r.get("enabled", True) is False:
            unlockers = all_recipe_unlockers.get(rname, [])
            if not unlockers:
                findings.append(
                    Finding(
                        "WARN",
                        "recipe-unreachable",
                        f"recipe/{rname}",
                        "recipe has enabled=false and is not unlocked by any technology",
                        "unlock it in a technology effect or set enabled=true / hidden=true",
                    )
                )
            elif not any(t in reachable_techs for t in unlockers):
                findings.append(
                    Finding(
                        "WARN",
                        "recipe-unreachable",
                        f"recipe/{rname}",
                        f"recipe is only unlocked by unreachable technology/technologies: {', '.join(sorted(unlockers))}",
                    )
                )

        # Spoilage freshness check for spoilable-in -> spoilable-out recipes
        spoil_ins = {
            x["name"] for x in ings
            if isinstance(x, dict) and x.get("type", "item") == "item"
            and isinstance(x.get("name"), str)
            and ((all_items.get(x["name"]) or {}).get("spoil_ticks") or 0) > 0
        }
        if spoil_ins and not r.get("result_is_always_fresh"):
            for res in results:
                if not isinstance(res, dict) or res.get("type", "item") != "item":
                    continue
                res_name = res.get("name", "")
                if ((all_items.get(res_name) or {}).get("spoil_ticks") or 0) > 0 and not res.get("always_fresh"):
                    if res_name in spoil_ins:
                        findings.append(
                            Finding(
                                "ERROR",
                                "spoilage-decay-loop",
                                f"recipe/{rname}",
                                f"self-feeding spoilable item '{res_name}' lacks always_fresh / result_is_always_fresh (loop decays to 0% freshness)",
                            )
                        )
                    else:
                        findings.append(
                            Finding(
                                "WARN",
                                "spoilage-freshness",
                                f"recipe/{rname}",
                                f"spoilable output '{res_name}' inherits freshness from {sorted(spoil_ins)} (set always_fresh if unintended)",
                            )
                        )

        sg = r.get("subgroup")
        if sg and sg not in all_subgroups:
            findings.append(Finding("ERROR", "dangling-subgroup", f"recipe/{rname}", f"subgroup {sg!r} does not exist"))
        if len(results) > 1 and not r.get("main_product") and not r.get("order"):
            findings.append(
                Finding(
                    "WARN",
                    "recipe-ui-order",
                    f"recipe/{rname}",
                    "multi-output recipe has neither main_product nor order (sorts arbitrarily in crafting/Factoriopedia)",
                )
            )
        if sg and r.get("order"):
            order_map.setdefault(("recipe", sg, r["order"]), []).append(f"recipe/{rname}")

    # 4. Entities: boxes, pipe connections, minable, graphics, burner fuels
    placeholder_entities = 0
    total_owned_entities = 0
    for ename, (et, ep) in sorted(owned_entities.items()):
        if ep.get("hidden"):
            continue
        total_owned_entities += 1

        cbox = _norm_box(ep.get("collision_box"))
        sbox = _norm_box(ep.get("selection_box"))
        if cbox and (cbox[0] >= cbox[2] or cbox[1] >= cbox[3]):
            findings.append(Finding("ERROR", "invalid-box", f"{et}/{ename}", f"inverted collision_box {cbox}"))
        if sbox and (sbox[0] >= sbox[2] or sbox[1] >= sbox[3]):
            findings.append(Finding("ERROR", "invalid-box", f"{et}/{ename}", f"inverted selection_box {sbox}"))
        if cbox and sbox:
            eps = 1e-4
            if sbox[0] > cbox[0] + eps or sbox[1] > cbox[1] + eps or sbox[2] < cbox[2] - eps or sbox[3] < cbox[3] - eps:
                findings.append(
                    Finding(
                        "WARN",
                        "selection-smaller-than-collision",
                        f"{et}/{ename}",
                        f"selection_box {sbox} does not enclose collision_box {cbox}",
                    )
                )

        fbs = _entity_fluid_boxes(ep)
        seen_pcs: set[tuple[float, float, int]] = set()
        for idx, fb in enumerate(fbs):
            if et in ("assembling-machine", "furnace", "lab") and not fb.get("pipe_covers"):
                findings.append(
                    Finding(
                        "WARN",
                        "missing-pipe-covers",
                        f"{et}/{ename}",
                        f"fluid_box[{idx}] has no pipe_covers (hurts visual clarity)",
                    )
                )
            for pc in fb.get("pipe_connections") or []:
                if not isinstance(pc, dict):
                    continue
                pos = pc.get("position")
                direction = pc.get("direction")
                if isinstance(pos, dict):
                    pos = [pos.get("x", 0), pos.get("y", 0)]
                if isinstance(pos, list) and len(pos) == 2 and direction is not None:
                    px, py = float(pos[0]), float(pos[1])
                    key = (round(px, 3), round(py, 3), int(direction))
                    if pc.get("connection_type", "normal") == "normal":
                        if key in seen_pcs:
                            findings.append(
                                Finding(
                                    "ERROR",
                                    "duplicate-pipe-connection",
                                    f"{et}/{ename}",
                                    f"overlapping pipe_connection at pos=({px}, {py}) dir={direction}",
                                )
                            )
                        seen_pcs.add(key)
                    if sbox:
                        margin = 0.51
                        if px < sbox[0] - margin or px > sbox[2] + margin or py < sbox[1] - margin or py > sbox[3] + margin:
                            findings.append(
                                Finding(
                                    "ERROR",
                                    "pipe-connection-oob",
                                    f"{et}/{ename}",
                                    f"pipe_connection ({px}, {py}) lies outside selection_box {sbox}",
                                )
                            )

        minable = ep.get("minable")
        if isinstance(minable, dict):
            if minable.get("result") and minable["result"] not in all_items:
                findings.append(
                    Finding(
                        "ERROR",
                        "dangling-minable",
                        f"{et}/{ename}",
                        f"minable.result {minable['result']!r} does not exist",
                    )
                )
            for mr in minable.get("results") or []:
                if isinstance(mr, dict) and mr.get("type", "item") == "item" and mr.get("name") not in all_items:
                    findings.append(
                        Finding(
                            "ERROR",
                            "dangling-minable",
                            f"{et}/{ename}",
                            f"minable.results item {mr.get('name')!r} does not exist",
                        )
                    )

        if et not in _NO_GRAPHICS_ENTITY_TYPES and not any(ep.get(k) for k in _ENTITY_GRAPHICS_KEYS):
            findings.append(
                Finding("WARN", "missing-entity-graphics", f"{et}/{ename}", "entity has no recognised graphics property")
            )
        if mod_name:
            assets: list[str] = []
            for k in _ENTITY_GRAPHICS_KEYS:
                if ep.get(k):
                    _collect_asset_strings(ep[k], assets)
            if _uses_builtin_placeholder_art(assets, mod_name):
                placeholder_entities += 1

        burner = ep.get("burner") or (ep.get("energy_source") if (ep.get("energy_source") or {}).get("type") == "burner" else None)
        if isinstance(burner, dict):
            fcats = list(burner.get("fuel_categories") or [])
            if not fcats and burner.get("fuel_category"):
                fcats = [burner["fuel_category"]]
            if not fcats:
                fcats = ["chemical"]
            has_fuel = any(
                not ip.get("hidden") and ip.get("fuel_value") and any(fc in fcats for fc in _item_fuel_cats(ip))
                for ip in all_items.values()
            )
            if not has_fuel:
                findings.append(
                    Finding(
                        "ERROR",
                        "fuel-uncovered",
                        f"{et}/{ename}",
                        f"burner accepts fuel_categories={fcats}, but no non-hidden item provides that fuel",
                    )
                )

    # 5. Items & Fluids: subgroups, order, icons, place_result roundtrip, place_as_tile, spoilage graph
    placeholder_items = 0
    total_owned_items = 0
    for iname, ip in sorted(owned_items.items()):
        if ip.get("hidden"):
            continue
        total_owned_items += 1

        sg = ip.get("subgroup")
        if sg and sg not in all_subgroups:
            findings.append(Finding("ERROR", "dangling-subgroup", f"item/{iname}", f"subgroup {sg!r} does not exist"))
        if sg and ip.get("order"):
            order_map.setdefault(("item", sg, ip["order"]), []).append(f"item/{iname}")

        if not _has_icon(ip):
            findings.append(Finding("ERROR", "missing-icon", f"item/{iname}", "item has neither icon nor icons"))
        elif mod_name:
            iassets: list[str] = []
            _collect_asset_strings(ip.get("icon") or ip.get("icons"), iassets)
            if _uses_builtin_placeholder_art(iassets, mod_name):
                placeholder_items += 1

        pr = ip.get("place_result")
        if pr:
            if pr not in all_entities:
                findings.append(Finding("ERROR", "dangling-place-result", f"item/{iname}", f"place_result {pr!r} not found"))
            else:
                _, ep = all_entities[pr]
                minable = ep.get("minable") or {}
                m_res = minable.get("result")
                m_list = [r.get("name") for r in (minable.get("results") or []) if isinstance(r, dict)]
                if m_res != iname and iname not in m_list:
                    findings.append(
                        Finding(
                            "WARN",
                            "minable-roundtrip",
                            f"item/{iname}",
                            f"places '{pr}' whose minable returns {m_res or m_list!r} instead of '{iname}'",
                        )
                    )

        pat = ip.get("place_as_tile")
        if isinstance(pat, dict) and pat.get("result") not in all_tiles:
            findings.append(
                Finding("ERROR", "dangling-place-tile", f"item/{iname}", f"place_as_tile.result {pat.get('result')!r} not found")
            )

        spoil_ticks = ip.get("spoil_ticks") or 0
        spoil_res = ip.get("spoil_result")
        if spoil_ticks > 0:
            if not spoil_res and not ip.get("spoil_to_trigger_result"):
                findings.append(
                    Finding(
                        "WARN",
                        "spoilage-vanish",
                        f"item/{iname}",
                        f"spoil_ticks={spoil_ticks} has no spoil_result or spoil_to_trigger_result (item vanishes silently)",
                    )
                )
            elif spoil_res and spoil_res not in all_items:
                findings.append(
                    Finding("ERROR", "spoilage-dangling", f"item/{iname}", f"spoil_result {spoil_res!r} does not exist")
                )
            elif spoil_res:
                seen = {iname}
                cur = spoil_res
                while cur and cur in all_items:
                    if cur in seen:
                        findings.append(
                            Finding("ERROR", "spoilage-cycle", f"item/{iname}", f"spoilage chain loops back to '{cur}'")
                        )
                        break
                    seen.add(cur)
                    cur = all_items[cur].get("spoil_result")

    for fname, fp in sorted(all_fluids.items()):
        if not effective_ownership.owns("fluid", fname) or fp.get("hidden"):
            continue
        if not _has_icon(fp):
            findings.append(Finding("ERROR", "missing-icon", f"fluid/{fname}", "fluid has neither icon nor icons"))
        sg = fp.get("subgroup")
        if sg and sg not in all_subgroups:
            findings.append(Finding("ERROR", "dangling-subgroup", f"fluid/{fname}", f"subgroup {sg!r} does not exist"))
        if sg and fp.get("order"):
            order_map.setdefault(("item", sg, fp["order"]), []).append(f"fluid/{fname}")

    for (kind, sg, ord_val), entries in sorted(order_map.items()):
        if len(entries) > 1:
            findings.append(
                Finding(
                    "WARN",
                    "duplicate-order",
                    f"subgroup/{sg}",
                    f"duplicate {kind} order {ord_val!r} shared by {', '.join(sorted(entries))}",
                )
            )

    # 6. Technologies: icons, prerequisites DAG, dangling unlocks/triggers/ingredients, reachability, duplicate unlocks
    owned_tech_unlockers: dict[str, list[str]] = {}
    owned_techs = sorted(t for t in all_techs if effective_ownership.owns("technology", t))
    for tname in owned_techs:
        tp = all_techs[tname]
        if not tp.get("hidden") and not _has_icon(tp):
            findings.append(Finding("ERROR", "missing-icon", f"tech/{tname}", "technology has neither icon nor icons"))

        for pre in tp.get("prerequisites") or []:
            if pre not in all_techs:
                findings.append(Finding("ERROR", "tech-dangling-prereq", f"tech/{tname}", f"prerequisite {pre!r} does not exist"))

        for eff in tp.get("effects") or []:
            if isinstance(eff, dict) and eff.get("type") == "unlock-recipe":
                r = eff.get("recipe")
                if r not in all_recipes:
                    findings.append(Finding("ERROR", "tech-dangling-unlock", f"tech/{tname}", f"unlocks missing recipe {r!r}"))
                elif not tp.get("hidden"):
                    owned_tech_unlockers.setdefault(r, []).append(tname)

        trig = tp.get("research_trigger")
        if isinstance(trig, dict):
            tt = trig.get("type")
            if tt in ("craft-item", "send-item-to-orbit"):
                it_id = trig.get("item")
                it_name = it_id.get("name") if isinstance(it_id, dict) else it_id
                if it_name not in all_items:
                    findings.append(Finding("ERROR", "tech-dangling-trigger", f"tech/{tname}", f"{tt} trigger {it_name!r} missing"))
            elif tt == "craft-fluid" and trig.get("fluid") not in all_fluids:
                findings.append(Finding("ERROR", "tech-dangling-trigger", f"tech/{tname}", f"craft-fluid trigger {trig.get('fluid')!r} missing"))
            elif tt in ("build-entity", "mine-entity"):
                en_id = trig.get("entity")
                en_name = en_id.get("name") if isinstance(en_id, dict) else en_id
                if en_name not in all_entities:
                    findings.append(Finding("ERROR", "tech-dangling-trigger", f"tech/{tname}", f"{tt} trigger {en_name!r} missing"))

        unit = tp.get("unit")
        if isinstance(unit, dict):
            for ing in unit.get("ingredients") or []:
                pack_name = None
                if isinstance(ing, list) and ing and isinstance(ing[0], str):
                    pack_name = ing[0]
                elif isinstance(ing, dict) and isinstance(ing.get("name"), str):
                    pack_name = ing["name"]
                if pack_name and pack_name not in all_items:
                    findings.append(
                        Finding("ERROR", "tech-dangling-ingredient", f"tech/{tname}", f"science pack {pack_name!r} does not exist")
                    )

        if not tp.get("hidden") and tname in blocked_techs:
            findings.append(Finding("WARN", "tech-unreachable", f"tech/{tname}", blocked_techs[tname]))

    # Single O(V+E) three-colour DFS (0=unvisited, 1=visiting, 2=done) for tech prerequisite cycles
    color: dict[str, int] = {}
    for start_t in owned_techs:
        if color.get(start_t, 0) != 0:
            continue
        color[start_t] = 1
        dfs_stack = [(start_t, iter(all_techs[start_t].get("prerequisites") or []))]
        while dfs_stack:
            cur_t, it_p = dfs_stack[-1]
            try:
                nxt_p = next(it_p)
                st = color.get(nxt_p, 0)
                if st == 1:
                    findings.append(Finding("ERROR", "tech-cycle", f"tech/{cur_t}", f"prerequisite cycle through '{nxt_p}'"))
                elif st == 0 and nxt_p in all_techs:
                    color[nxt_p] = 1
                    dfs_stack.append((nxt_p, iter(all_techs[nxt_p].get("prerequisites") or [])))
            except StopIteration:
                color[cur_t] = 2
                dfs_stack.pop()

    # Duplicate recipe unlocks among non-hidden technologies (hidden vanilla techs disabled by total conversions are ignored)
    checked_unlock_recipes = set(owned_tech_unlockers) | {r for r in visible_recipe_unlockers if effective_ownership.owns("recipe", r)}
    for rname in sorted(checked_unlock_recipes):
        tlist = visible_recipe_unlockers.get(rname, [])
        if len(tlist) > 1:
            findings.append(
                Finding("WARN", "tech-duplicate-unlock", f"recipe/{rname}", f"unlocked by multiple technologies: {', '.join(tlist)}")
            )

    script_gated_techs = [
        t for t in owned_techs
        if not all_techs[t].get("hidden") and all_techs[t].get("enabled") is False
    ]
    if has_control and script_gated_techs:
        findings.append(
            Finding(
                "INFO",
                "tech-script-gated",
                mod_label,
                f"{len(script_gated_techs)} owned technology/technologies start with enabled=false "
                "(assumed enabled at runtime by control.lua)",
            )
        )

    if mod_name and (total_owned_entities or total_owned_items):
        findings.append(
            Finding(
                "INFO",
                "placeholder-art",
                mod_name,
                f"placeholder vanilla art remaining: {placeholder_entities}/{total_owned_entities} entities, "
                f"{placeholder_items}/{total_owned_items} items",
            )
        )

    # When ownership is inferred without a confirming --prefix (companion --with mods can conditionally add
    # prototypes), qualify inferred findings as INFO so they are visible without causing false target-mod failures.
    if effective_ownership.mode == "inferred":
        return _qualify_inferred_findings(findings)

    return findings


_INFRA_FINDING_RULES = frozenset({
    "engine-load",
    "engine-timeout",
    "engine-locale-output",
    "info-json",
    "live-create",
    "live-consistency",
    "live-player-gui",
    "live-timeout",
})


def _qualify_inferred_findings(findings: list[Finding]) -> list[Finding]:
    qualified: list[Finding] = []
    for f in findings:
        if f.severity in ("ERROR", "WARN") and f.rule not in _INFRA_FINDING_RULES:
            hint = f"{f.hint}; pass --prefix P or re-run without --with to confirm target ownership" if f.hint else (
                "inferred ownership with --with mod(s); pass --prefix P or re-run without --with to confirm"
            )
            qualified.append(
                Finding("INFO", f.rule, f.subject, f"[inferred {f.severity}] {f.message}", hint)
            )
        else:
            qualified.append(f)
    return qualified


def _apply_settings_mods(mods: dict[str, str], overrides: dict | None, work_dir: str,
                         ignore_unknown: bool = False) -> dict[str, str]:
    if not overrides:
        return dict(mods)
    smod = own_mod.make_settings_mod(overrides, work_dir, list(mods), ignore_unknown=ignore_unknown)
    return {**mods, common.SETTINGS_MOD_NAME: smod}


def load_audit_dumps(
    mods: dict[str, str],
    main_name: str,
    *,
    overrides: dict | None = None,
    factorio: str | None = None,
    disabled: list[str] | None = None,
    need_baseline: bool = True,
) -> tuple[test_runner.Result, dict | None, str]:
    """Dump target data.raw and (optionally) a matching baseline dump without `main_name`."""
    work = tempfile.mkdtemp(prefix="lab-audit-")
    try:
        load_mods = _apply_settings_mods(mods, overrides, work)
        load = test_runner.load_data_stage(load_mods, factorio, disabled=disabled, check_unused=False)
        if not load.ok or not need_baseline:
            return load, None, ""
        base_mods = {k: v for k, v in mods.items() if k != main_name}
        base_work = os.path.join(work, "base")
        os.makedirs(base_work, exist_ok=True)
        base_load_mods = _apply_settings_mods(base_mods, overrides, base_work, ignore_unknown=True) if overrides else base_mods
        base_load = test_runner.load_data_stage(base_load_mods, factorio, disabled=disabled, check_unused=False)
        if base_load.ok:
            return load, base_load.dump, ""
        return load, None, f"could not build baseline dump without '{main_name}' ({base_load.reason})"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _hidden_names_by_locale_cat(dump: dict | None) -> dict[str, set[str]]:
    if not isinstance(dump, dict):
        return {}
    item_types, entity_types = validator.derive_proto_categories()
    hidden: dict[str, set[str]] = {}
    for cat in ("recipe", "fluid", "tile", "technology"):
        bucket = dump.get(cat) or {}
        if isinstance(bucket, dict):
            hidden[cat] = {k for k, v in bucket.items() if isinstance(v, dict) and v.get("hidden")}
    hidden["item"] = {
        k for it in item_types
        for k, v in (dump.get(it) or {}).items()
        if isinstance(v, dict) and v.get("hidden")
    }
    hidden["entity"] = {
        k for et in entity_types
        for k, v in (dump.get(et) or {}).items()
        if isinstance(v, dict) and v.get("hidden")
    }
    return hidden


# ---------------------------------------------------------------------------
# 3. Engine-Native Factorio 2.1 Diagnostics
# ---------------------------------------------------------------------------

_MIPMAP_WARN_RE = re.compile(
    r"\bWarning\b.*(?:\bmipmaps?\b.*\b(?:auto)?generated\b|\b(?:auto)?generated\b.*\bmipmaps?\b)",
    re.I,
)


def parse_engine_diagnostics(
    log_text: str,
    locale_dir: str | Path,
    *,
    prefix: str | None = None,
    mod_name: str = "",
    ownership: PrototypeOwnership | None = None,
    all_mods: bool = False,
    prefix_only_unused: bool = False,
    hidden_by_cat: dict[str, set[str]] | None = None,
    dump: dict | None = None,
    require_locale_files: bool = False,
) -> list[Finding]:
    """Parse Factorio 2.1 --check-unused-prototype-data, --log-shared-tile-layers,
    --report-autogenerated-icon-mipmaps, and --dump-prototype-locale outputs.

    Note: Factorio's headless binary skips image/icon loading, so --report-autogenerated-icon-mipmaps
    warnings only appear on graphical Factorio binaries (pattern matching is best-effort and unverified
    against a graphical 2.1 client)."""
    findings: list[Finding] = []
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")

    item_types, entity_types = validator.derive_proto_categories()
    if hidden_by_cat is None and isinstance(dump, dict):
        hidden_by_cat = _hidden_names_by_locale_cat(dump)

    owned_by_cat: dict[str, set[str]] = {}
    if ownership is not None and ownership.mode != "uncertain":
        for cat in ("recipe", "fluid", "tile", "technology"):
            owned_by_cat[cat] = set(ownership.added.get(cat, ()))
        owned_by_cat["item"] = set().union(*(ownership.added.get(it, set()) for it in item_types))
        owned_by_cat["entity"] = set().union(*(ownership.added.get(et, set()) for et in entity_types))

    expected_by_cat: dict[str, set[str]] = {}
    if all_mods and isinstance(dump, dict):
        for cat in ("recipe", "fluid", "tile", "technology"):
            bucket = dump.get(cat) or {}
            if isinstance(bucket, dict):
                expected_by_cat[cat] = {k for k, v in bucket.items() if isinstance(v, dict)}
        expected_by_cat["item"] = {
            k for it in item_types for k, v in (dump.get(it) or {}).items() if isinstance(v, dict)
        }
        expected_by_cat["entity"] = {
            k for et in entity_types for k, v in (dump.get(et) or {}).items() if isinstance(v, dict)
        }
    elif ownership is not None and ownership.mode != "uncertain":
        expected_by_cat = owned_by_cat

    can_scope = all_mods or (prefix is not None) or (ownership is not None and ownership.mode != "uncertain")

    def matches_proto(cat: str, name: str) -> bool:
        if all_mods:
            return True
        if prefix is not None:
            return name.startswith(prefix)
        if ownership is not None and ownership.mode != "uncertain":
            return name in owned_by_cat.get(cat, ())
        return False

    log_only = test_runner._logfile_part(log_text)
    lines = log_only.splitlines()

    # 1. Unused prototype data warnings ("Value ROOT.<cat>.<name>.<prop> was not used.")
    seen_unused: set[str] = set()
    for line in lines:
        um = re.search(r"Value\s+(ROOT\.[^\s]+)\s+was not used\.", line)
        if not um:
            continue
        proto_path = um.group(1)
        if proto_path in seen_unused:
            continue
        include = not prefix_only_unused
        if not include:
            parts = proto_path.split(".")
            if len(parts) >= 3:
                cat, name = parts[1], parts[2]
                if prefix is not None:
                    include = _matches_prefix(cat, name, prefix)
                elif ownership is not None and ownership.mode != "uncertain":
                    include = ownership.owns(cat, name)
        if include:
            seen_unused.add(proto_path)
            findings.append(
                Finding("ERROR", "unused-prototype-data", proto_path, "unused prototype property (typo or stale key)")
            )

    # 2. Shared tile layers
    i = 0
    while i < len(lines):
        m = re.search(r"Tile rendering order #(\d+) is shared by:", lines[i])
        if m and i + 1 < len(lines):
            order_num = m.group(1)
            nxt = lines[i + 1].strip()
            if nxt and not nxt.startswith("Tile rendering order"):
                tiles = [t.strip() for t in nxt.split(",") if t.strip()]
                matched_tiles = [t for t in tiles if matches_proto("tile", t)]
                if all_mods or matched_tiles:
                    findings.append(
                        Finding(
                            "WARN",
                            "shared-tile-layer",
                            ",".join(matched_tiles or tiles[:3]),
                            f"tile rendering order #{order_num} shared by: {', '.join(tiles)}",
                            "give each custom tile a distinct 'layer' so borders render deterministically",
                        )
                    )
            i += 2
            continue
        i += 1

    # 3. Autogenerated icon mipmaps (emitted by graphical Factorio binaries; headless skips image loading)
    for line in lines:
        if "Program arguments:" in line:
            continue
        if _MIPMAP_WARN_RE.search(line):
            if all_mods or (mod_name and f"__{mod_name}__/" in line) or (prefix is not None and prefix in line):
                findings.append(
                    Finding(
                        "WARN",
                        "autogenerated-mipmap",
                        mod_name or "icons",
                        line.strip(),
                        "pre-bake 4-level icon mipmaps (64/32/16/8 px) for crisp GUI scaling",
                    )
                )

    # 4. Resolved prototype locale JSONs
    if can_scope:
        desc_check_cats = ("item", "entity", "fluid", "technology")
        locale_path = Path(locale_dir)
        for cat in ("item", "entity", "recipe", "fluid", "tile", "technology"):
            fp = locale_path / f"{cat}-locale.json"
            if not fp.is_file():
                if require_locale_files:
                    findings.append(
                        Finding(
                            "ERROR",
                            "engine-locale-output",
                            f"{cat}-locale.json",
                            "expected Factorio resolved locale dump file is missing",
                        )
                    )
                continue
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                findings.append(
                    Finding(
                        "ERROR",
                        "engine-locale-output",
                        f"{cat}-locale.json",
                        f"failed to parse locale JSON: {exc}",
                    )
                )
                continue
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("names"), dict)
                or not isinstance(data.get("descriptions"), dict)
                or not all(isinstance(k, str) and isinstance(v, str) for k, v in data["names"].items())
                or not all(isinstance(k, str) and isinstance(v, str) for k, v in data["descriptions"].items())
            ):
                findings.append(
                    Finding(
                        "ERROR",
                        "engine-locale-output",
                        f"{cat}-locale.json",
                        "locale JSON must be an object with string-to-string 'names' and 'descriptions' mappings",
                    )
                )
                continue
            names = data["names"]
            descs = data["descriptions"]
            hidden_set = (hidden_by_cat or {}).get(cat, set())
            # Factorio 2.1 omits prototypes whose localised_name fails to resolve from `names`.
            # Compare expected non-hidden prototypes against `names` whenever ownership or dump is available.
            if expected_by_cat:
                for proto_name in sorted(expected_by_cat.get(cat, ())):
                    if proto_name in hidden_set or not matches_proto(cat, proto_name):
                        continue
                    if proto_name not in names:
                        findings.append(
                            Finding(
                                "ERROR",
                                "locale-unresolved",
                                f"{cat}/{proto_name}",
                                "unresolved name (missing from Factorio resolved prototype locale)",
                            )
                        )
            for proto_name, resolved in sorted(names.items()):
                if not matches_proto(cat, proto_name) or proto_name in hidden_set:
                    continue
                if not resolved or "Unknown key:" in resolved:
                    findings.append(
                        Finding("ERROR", "locale-unresolved", f"{cat}/{proto_name}", f"unresolved name: {resolved!r}")
                    )
                desc = descs.get(proto_name)
                if desc and "Unknown key:" in desc:
                    findings.append(
                        Finding("ERROR", "locale-unresolved", f"{cat}/{proto_name}", f"unresolved description: {desc!r}")
                    )
                elif cat in desc_check_cats and not desc:
                    findings.append(
                        Finding("WARN", "locale-no-description", f"{cat}/{proto_name}", "missing resolved tooltip description")
                    )

    return findings


def audit_engine(
    mod_dir: str | Path,
    *,
    prefix: str | None = None,
    with_mods: dict[str, str] | None = None,
    overrides: dict | None = None,
    factorio: str | None = None,
    disabled: list[str] | None = None,
    all_mods: bool = False,
    prefix_only_unused: bool = False,
    timeout: int = 120,
    ownership: PrototypeOwnership | None = None,
    dump: dict | None = None,
) -> list[Finding]:
    """Run Factorio 2.1's native prototype & locale diagnostic flags in a throwaway instance."""
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")
    try:
        info = validator.read_info(str(mod_dir))
    except (FileNotFoundError, ValueError, OSError) as exc:
        return [Finding("ERROR", "info-json", str(mod_dir), str(exc))]
    mod_name = info["name"]
    mods: dict[str, str] = {mod_name: str(mod_dir), **(with_mods or {})}

    preamble: list[Finding] = []
    if dump is None or (not all_mods and ownership is None):
        need_baseline = (not all_mods) and (ownership is None) and (prefix is None)
        load, baseline_dump, baseline_error = load_audit_dumps(
            mods,
            mod_name,
            overrides=overrides,
            factorio=factorio,
            disabled=disabled,
            need_baseline=need_baseline,
        )
        if not load.ok:
            return [Finding("ERROR", "engine-load", mod_name, f"data stage failed: {load.reason}\n{load.tail(25)}")]
        dump = load.dump
        if not all_mods and ownership is None:
            ownership = resolve_prototype_ownership(
                load.dump,
                baseline_dump=baseline_dump,
                prefix=prefix,
                has_with_mods=bool(with_mods),
                baseline_error=baseline_error,
            )
    if not all_mods and prefix is None and ownership is not None:
        if ownership.mode == "uncertain":
            preamble.append(
                Finding(
                    "WARN",
                    "ownership-uncertain",
                    mod_name,
                    ownership.reason,
                    "pass --prefix P to scope tile and locale diagnostics without a baseline dump",
                )
            )
        elif ownership.mode == "inferred":
            preamble.append(
                Finding(
                    "INFO",
                    "ownership-inferred",
                    mod_name,
                    f"inferred ownership with companion mod(s): {ownership.added_count} target-dependent addition(s), "
                    f"{ownership.modified_count} modified pre-existing prototype(s) ({ownership.reason})",
                )
            )

    work = tempfile.mkdtemp(prefix="lab-audit-eng-")
    try:
        run_mods = _apply_settings_mods(mods, overrides, work)
        with test_runner.Instance(run_mods, factorio=factorio, disabled=disabled) as inst:
            rc, log = inst.run(
                [
                    "--check-unused-prototype-data",
                    "--log-shared-tile-layers",
                    "--report-autogenerated-icon-mipmaps",
                    "--dump-prototype-locale",
                ],
                timeout=timeout,
            )
            if rc == -1 and "TIMEOUT after" in log:
                tail = "\n".join(log.splitlines()[-20:])
                return [Finding("ERROR", "engine-timeout", mod_name, f"Factorio diagnostic run timed out after {timeout}s\n{tail}")]
            if rc != 0:
                tail = "\n".join(log.splitlines()[-25:])
                return [Finding("ERROR", "engine-load", mod_name, f"Factorio exited {rc}:\n{tail}")]
            diag = parse_engine_diagnostics(
                log,
                os.path.join(inst.data, "script-output"),
                prefix=prefix,
                mod_name=mod_name,
                ownership=ownership,
                all_mods=all_mods,
                prefix_only_unused=prefix_only_unused,
                dump=dump,
                require_locale_files=True,
            )
            if ownership is not None and ownership.mode == "inferred" and prefix is None and not all_mods:
                diag = _qualify_inferred_findings(diag)
            return preamble + diag
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# 4. Live Player-Present GUI, Translation, Consistency & Save/Load Audit
# ---------------------------------------------------------------------------

_PROBE_CONTROL_LUA_BODY = r"""
local GUI_ROOTS = {"top", "left", "center", "goal", "screen", "relative"}
local pending_translations = {}
local missing_translations = {}
local total_requested = 0
local received = 0
local started = false
local start_tick = 0
local init_roots = {}
local init_nodes = 0

local function walk_gui(el)
  if not el or not el.valid then return false, 0 end
  local count = 1
  for _, ch in ipairs(el.children) do
    local ok, sub = walk_gui(ch)
    if not ok then return false, 0 end
    count = count + sub
  end
  return true, count
end

local function scan_gui(p)
  local roots = {}
  local nodes = 0
  for _, root_name in ipairs(GUI_ROOTS) do
    local root = p.gui[root_name]
    if root and root.valid then
      for _, ch in ipairs(root.children) do
        roots[#roots + 1] = root_name .. "." .. (ch.name ~= "" and ch.name or ch.type)
        local ok, sub = walk_gui(ch)
        if not ok then
          return false, root_name, roots, nodes
        end
        nodes = nodes + sub
      end
    end
  end
  return true, nil, roots, nodes
end

local function owns_proto(cat, name)
  if PREFIX ~= nil then
    return string.sub(name, 1, #PREFIX) == PREFIX
  end
  if OWNED ~= nil then
    local bucket = OWNED[cat]
    return bucket ~= nil and bucket[name] == true
  end
  return false
end

script.on_event(defines.events.on_string_translated, function(e)
  if pending_translations[e.id] then
    pending_translations[e.id] = nil
    received = received + 1
    if not e.translated then
      missing_translations[#missing_translations + 1] = serpent.line(e.localised_string)
    end
  end
end)

script.on_event(defines.events.on_tick, function()
  local p = game.players[1]
  if not started then
    if not p or not p.valid then
      if game.tick >= 5 then
        log("LAB-AUDIT FAIL no_player")
        script.finish_test(false)
      end
      return
    end
    started = true
    start_tick = game.tick
    local ok, bad_root, roots, nodes = scan_gui(p)
    if not ok then
      log("LAB-AUDIT FAIL invalid_gui_element " .. tostring(bad_root))
      script.finish_test(false)
      return
    end
    init_roots = roots
    init_nodes = nodes
    local reqs = {}
    for _, cat in ipairs({"item", "fluid", "entity", "recipe", "technology", "tile"}) do
      for name, proto in pairs(prototypes[cat]) do
        if not proto.hidden and owns_proto(cat, name) then
          reqs[#reqs + 1] = proto.localised_name
        end
      end
    end
    total_requested = #reqs
    if total_requested > 0 then
      local ids = p.request_translations(reqs)
      if ids then
        for _, id in ipairs(ids) do pending_translations[id] = true end
      end
    end
    return
  end

  local elapsed = game.tick - start_tick
  if elapsed >= TICKS_TARGET and (received >= total_requested or elapsed >= TICKS_TARGET + 60) then
    local ok, bad_root, final_roots, final_nodes = scan_gui(p)
    if not ok then
      log("LAB-AUDIT FAIL invalid_gui_after_ticks " .. tostring(bad_root))
      script.finish_test(false)
      return
    end
    game.check_consistency()
    log(string.format(
      "LAB-AUDIT SUMMARY gui_before=%s(%d) gui_after=%s(%d) translations=%d/%d missing=%d tick=%d",
      table.concat(init_roots, ","), init_nodes,
      table.concat(final_roots, ","), final_nodes,
      received, total_requested, #missing_translations, game.tick
    ))
    if received < total_requested then
      log(string.format("LAB-AUDIT FAIL incomplete_translations %d/%d", received, total_requested))
    end
    for _, m in ipairs(missing_translations) do
      log("LAB-AUDIT MISSING-LOCALE " .. m)
    end
    script.finish_test(#missing_translations == 0 and received >= total_requested)
  end
end)
"""


_PROBE_LOG_RE = re.compile(
    r"^\s*\d+\.\d+\s+Script @__"
    + re.escape(common.AUDIT_PROBE_MOD_NAME)
    + r"__/control\.lua:\d+:\s+LAB-AUDIT\s+(SUMMARY|FAIL|MISSING-LOCALE)\s+(.*)$"
)


def _owned_sets_for_probe(ownership: PrototypeOwnership | None) -> dict[str, dict[str, bool]] | None:
    if ownership is None or ownership.mode == "uncertain":
        return None
    item_types, entity_types = validator.derive_proto_categories()
    out: dict[str, dict[str, bool]] = {}
    for cat in ("recipe", "fluid", "tile", "technology"):
        names = ownership.added.get(cat, ())
        if names:
            out[cat] = {n: True for n in sorted(names)}
    item_names = sorted(set().union(*(ownership.added.get(it, set()) for it in item_types)))
    if item_names:
        out["item"] = {n: True for n in item_names}
    entity_names = sorted(set().union(*(ownership.added.get(et, set()) for et in entity_types)))
    if entity_names:
        out["entity"] = {n: True for n in entity_names}
    return out


def parse_live_probe_log(rc: int, log_text: str, mod_name: str) -> list[Finding]:
    """Parse log output emitted by the ephemeral `agent-lab-audit-probe` `--test-save` run."""
    findings: list[Finding] = []
    if rc == -1 and "TIMEOUT after" in log_text:
        tail = "\n".join(log_text.splitlines()[-20:])
        return [Finding("ERROR", "live-timeout", mod_name, f"Factorio live probe timed out:\n{tail}")]

    log_only = test_runner._logfile_part(log_text)
    summary_text: str | None = None
    has_reported_error = False
    for line in log_only.splitlines():
        m = _PROBE_LOG_RE.match(line)
        if not m:
            continue
        kind, payload = m.group(1), m.group(2).strip()
        if kind == "MISSING-LOCALE":
            findings.append(Finding("ERROR", "live-untranslated", mod_name, f"runtime translation missing for {payload}"))
            has_reported_error = True
        elif kind == "FAIL":
            findings.append(Finding("ERROR", "live-player-gui", mod_name, payload))
            has_reported_error = True
        elif kind == "SUMMARY":
            summary_text = payload

    saw_summary = summary_text is not None
    passed_line = test_runner._PASSED.search(log_only) is not None
    run_passed = rc == 0 and passed_line and saw_summary and not has_reported_error
    if saw_summary:
        label = "player+GUI+config_changed PASS" if run_passed else "player+GUI+config_changed snapshot"
        findings.insert(0, Finding("INFO", "live-player-gui", mod_name, f"{label} ({summary_text})"))

    if not saw_summary or (rc == 0 and not passed_line) or (rc != 0 and not has_reported_error):
        first_err = test_runner._first_error(log_text)
        err_lines = [ln for ln in log_only.splitlines() if "Error" in ln or "LAB-AUDIT" in ln][-15:]
        detail = first_err or ("\n".join(err_lines) if err_lines else log_text[-1200:])
        findings.append(
            Finding(
                "ERROR",
                "live-player-gui",
                mod_name,
                f"--test-save exited {rc} (summary={saw_summary}, passed={passed_line}):\n{detail}",
            )
        )
    return findings


def _make_probe_mod(out_root: str, depends: list[str], prefix: str | None,
                    owned_map: dict[str, dict[str, bool]] | None, ticks: int) -> str:
    probe_dir = os.path.join(out_root, common.AUDIT_PROBE_MOD_NAME)
    if os.path.exists(probe_dir):
        shutil.rmtree(probe_dir)
    os.makedirs(probe_dir)
    with open(os.path.join(probe_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "name": common.AUDIT_PROBE_MOD_NAME,
                "version": "0.0.1",
                "title": "Factorio Agent Lab: audit probe",
                "author": "factorio-agent-lab",
                "factorio_version": "2.1",
                "dependencies": ["base >= 2.1", *depends],
            },
            f,
            indent=2,
        )
    header = (
        f"local PREFIX = {own_mod.to_lua(prefix)}\n"
        f"local OWNED = {own_mod.to_lua(owned_map)}\n"
        f"local TICKS_TARGET = {int(ticks)}\n"
    )
    with open(os.path.join(probe_dir, "control.lua"), "w", encoding="utf-8", newline="\n") as f:
        f.write(header + _PROBE_CONTROL_LUA_BODY)
    return probe_dir


def audit_live(
    mod_dir: str | Path,
    *,
    prefix: str | None = None,
    with_mods: dict[str, str] | None = None,
    overrides: dict | None = None,
    factorio: str | None = None,
    disabled: list[str] | None = None,
    ticks: int = 130,
    timeout: int = 120,
    ownership: PrototypeOwnership | None = None,
) -> list[Finding]:
    """Run live Freeplay --create -> --benchmark-consistency -> config-changed player-GUI & translation probe."""
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")
    if not isinstance(ticks, int) or isinstance(ticks, bool) or ticks < 1:
        raise ValueError(f"ticks must be a positive integer, got {ticks!r}")
    try:
        info = validator.read_info(str(mod_dir))
    except (FileNotFoundError, ValueError, OSError) as exc:
        return [Finding("ERROR", "info-json", str(mod_dir), str(exc))]
    mod_name = info["name"]
    mods: dict[str, str] = {mod_name: str(mod_dir), **(with_mods or {})}

    findings: list[Finding] = []
    if ownership is None and prefix is None:
        load, baseline_dump, baseline_error = load_audit_dumps(
            mods,
            mod_name,
            overrides=overrides,
            factorio=factorio,
            disabled=disabled,
            need_baseline=True,
        )
        if not load.ok:
            return [Finding("ERROR", "live-create", mod_name, f"data stage failed: {load.reason}\n{load.tail(25)}")]
        ownership = resolve_prototype_ownership(
            load.dump,
            baseline_dump=baseline_dump,
            has_with_mods=bool(with_mods),
            baseline_error=baseline_error,
        )
    if prefix is None and ownership is not None:
        if ownership.mode == "uncertain":
            findings.append(
                Finding(
                    "WARN",
                    "ownership-uncertain",
                    mod_name,
                    ownership.reason,
                    "live translation requests were skipped; pass --prefix P to check runtime translations",
                )
            )
        elif ownership.mode == "inferred":
            findings.append(
                Finding(
                    "INFO",
                    "ownership-inferred",
                    mod_name,
                    f"inferred ownership with companion mod(s): {ownership.added_count} target-dependent addition(s), "
                    f"{ownership.modified_count} modified pre-existing prototype(s) ({ownership.reason})",
                )
            )

    work = tempfile.mkdtemp(prefix="lab-audit-live-")
    try:
        run_mods = _apply_settings_mods(mods, overrides, work)
        with test_runner.Instance(run_mods, factorio=factorio, disabled=disabled) as inst:
            save_zip = os.path.join(inst.work, "audit-save.zip")

            # Step 1: --create (tests clean Freeplay on_init + worldgen + storage serialization)
            rc_create, log_create = inst.run(["--create", save_zip], timeout=timeout)
            if rc_create == -1 and "TIMEOUT after" in log_create:
                findings.append(Finding("ERROR", "live-timeout", mod_name, f"--create timed out after {timeout}s"))
                return findings
            if rc_create != 0 or not os.path.exists(save_zip):
                detail = test_runner._first_error(log_create) or log_create[-1500:]
                findings.append(Finding("ERROR", "live-create", mod_name, f"--create failed (rc={rc_create}):\n{detail}"))
                return findings

            # Step 2: --benchmark --benchmark-consistency (tests on_load + C++ consistency + baseline ms/tick)
            rc_bench, log_bench = inst.run(
                ["--benchmark", save_zip, "--benchmark-ticks", str(ticks), "--benchmark-consistency"],
                timeout=timeout,
            )
            if rc_bench == -1 and "TIMEOUT after" in log_bench:
                findings.append(Finding("ERROR", "live-timeout", mod_name, f"--benchmark-consistency timed out after {timeout}s"))
                return findings
            if rc_bench != 0:
                detail = test_runner._first_error(log_bench) or log_bench[-1500:]
                findings.append(Finding("ERROR", "live-consistency", mod_name, f"--benchmark-consistency failed (rc={rc_bench}):\n{detail}"))
                return findings
            m_avg = re.search(r"avg:\s*([0-9.]+)\s*ms", log_bench)
            avg_txt = f" (avg {m_avg.group(1)} ms/tick)" if m_avg else ""
            findings.append(
                Finding("INFO", "live-benchmark", mod_name, f"save/load + {ticks}-tick consistency PASS{avg_txt}")
            )

            # Step 3: Add ephemeral agent-lab-audit-probe -> triggers on_configuration_changed + player GUI + translations
            owned_map = None if prefix is not None else _owned_sets_for_probe(ownership)
            probe_dir = _make_probe_mod(work, list(run_mods), prefix, owned_map, ticks)
            inst.swap_mod(common.AUDIT_PROBE_MOD_NAME, probe_dir)
            inst.set_enabled({**{m: True for m in run_mods}, common.AUDIT_PROBE_MOD_NAME: True}, disabled)

            rc_live, log_live = inst.run(
                ["--test-save", save_zip, "--test-ticks", str(ticks + 120)],
                timeout=timeout,
            )
            probe_findings = parse_live_probe_log(rc_live, log_live, mod_name)
            if ownership is not None and ownership.mode == "inferred" and prefix is None:
                probe_findings = _qualify_inferred_findings(probe_findings)
            findings.extend(probe_findings)
            return findings
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# 5. Full Audit Orchestration (static + proto + engine + live)
# ---------------------------------------------------------------------------

def audit_all(
    mod_dir: str | Path,
    *,
    prefix: str | None = None,
    verify_prefix: bool = False,
    with_mods: dict[str, str] | None = None,
    overrides: dict | None = None,
    factorio: str | None = None,
    disabled: list[str] | None = None,
    all_mods: bool = False,
    prefix_only_unused: bool = False,
    ticks: int = 130,
    timeout: int = 120,
) -> list[Finding]:
    """Run static, prototype, engine-diagnostic, and live-GUI audits sharing one data-stage dump."""
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")
    if verify_prefix and prefix is None:
        raise ValueError("verify_prefix requires prefix")
    if all_mods and prefix_only_unused:
        raise ValueError("all_mods cannot be combined with prefix_only_unused")
    if not isinstance(ticks, int) or isinstance(ticks, bool) or ticks < 1:
        raise ValueError(f"ticks must be a positive integer, got {ticks!r}")

    findings: list[Finding] = []
    findings.extend(audit_static(mod_dir))

    try:
        info = validator.read_info(str(mod_dir))
    except (FileNotFoundError, ValueError, OSError) as exc:
        findings.append(Finding("ERROR", "info-json", str(mod_dir), str(exc)))
        return findings

    mod_name = info["name"]
    mods: dict[str, str] = {mod_name: str(mod_dir), **(with_mods or {})}
    extra_dirs = list((with_mods or {}).values())
    need_baseline = (prefix is None) or verify_prefix
    load, baseline_dump, baseline_error = load_audit_dumps(
        mods,
        mod_name,
        overrides=overrides,
        factorio=factorio,
        disabled=disabled,
        need_baseline=need_baseline,
    )
    if not load.ok:
        findings.append(Finding("ERROR", "engine-load", mod_name, f"data stage failed: {load.reason}\n{load.tail(25)}"))
        return findings

    ownership = resolve_prototype_ownership(
        load.dump,
        baseline_dump=baseline_dump,
        prefix=prefix,
        has_with_mods=bool(with_mods),
        baseline_error=baseline_error,
    )

    proto_findings = audit_prototypes(
        load.dump,
        mod_dir,
        prefix=prefix,
        baseline_dump=baseline_dump,
        mod_name=mod_name,
        has_with_mods=bool(with_mods),
        baseline_error=baseline_error,
        extra_mod_dirs=extra_dirs,
    )
    engine_findings = audit_engine(
        mod_dir,
        prefix=prefix,
        with_mods=with_mods,
        overrides=overrides,
        factorio=factorio,
        disabled=disabled,
        all_mods=all_mods,
        prefix_only_unused=prefix_only_unused,
        timeout=timeout,
        ownership=ownership,
        dump=load.dump,
    )
    live_findings = audit_live(
        mod_dir,
        prefix=prefix,
        with_mods=with_mods,
        overrides=overrides,
        factorio=factorio,
        disabled=disabled,
        ticks=ticks,
        timeout=timeout,
        ownership=ownership,
    )

    seen_preamble: set[tuple[str, str, str]] = set()
    for f in (*proto_findings, *engine_findings, *live_findings):
        if f.rule in ("ownership-uncertain", "ownership-inferred", "ownership-summary"):
            key = (f.severity, f.rule, f.subject)
            if key in seen_preamble:
                continue
            seen_preamble.add(key)
        findings.append(f)
    return findings


# ---------------------------------------------------------------------------
# 6. Mod Portal Readiness & Clean Zip Packager
# ---------------------------------------------------------------------------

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
