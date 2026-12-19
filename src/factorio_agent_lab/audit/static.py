"""Static runtime, lifecycle, desync, changelog, and hygiene checks."""
import os
import re
from pathlib import Path

from .. import validator

from .changelog import audit_changelog_text
from .core import Finding, _STRAY_NAMES, _STRAY_SUFFIXES, _allowed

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
