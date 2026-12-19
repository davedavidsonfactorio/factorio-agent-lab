#!/usr/bin/env python3
"""Query the shipped Factorio 2.1 API reference (runtime-api.json, prototype-api.json) and vanilla prototypes.

Finds the game via $FACTORIO_ROOT (dir holding doc-html/ and data/), or the Factorio binary (see common.py).
Never rely on Factorio 2.0 memory: run this tool to verify exact 2.1 classes, methods, read/write
attributes, prototype properties, events, defines, and vanilla prototype definitions.

Usage:
  python3 workbench/api.py class LuaEntity [member] [--filter PAT]
  python3 workbench/api.py proto assembling-machine [prop] [--filter PAT]
  python3 workbench/api.py type CollisionMaskConnector
  python3 workbench/api.py concept TilePosition
  python3 workbench/api.py event on_research_finished
  python3 workbench/api.py define direction
  python3 workbench/api.py search disabled_by_script [--limit 40]
  python3 workbench/api.py vanilla assembling-machine-2 [--lines 80]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from functools import lru_cache

from .common import factorio_root, find_factorio


def _root() -> str:
    explicit = os.environ.get("FACTORIO_ROOT")
    return os.path.expanduser(explicit) if explicit else factorio_root(find_factorio())


def doc_dir() -> str:
    return os.path.join(_root(), "doc-html")


def base_protos() -> str:
    return os.path.join(_root(), "data", "base", "prototypes")


@lru_cache(maxsize=2)
def load_api(stage: str) -> dict:
    path = os.path.join(doc_dir(), f"{stage}-api.json")
    if not os.path.exists(path):
        raise FileNotFoundError(f"Factorio API reference not found: {path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def fmt_type(t, depth: int = 0) -> str:
    if t is None:
        return "any"
    if isinstance(t, str):
        return t
    if not isinstance(t, dict):
        return str(t)
    ct = t.get("complex_type")
    if ct == "array":
        return f"{fmt_type(t['value'], depth + 1)}[]"
    if ct == "dictionary":
        return f"dict<{fmt_type(t['key'], depth + 1)}, {fmt_type(t['value'], depth + 1)}>"
    if ct == "LuaCustomTable":
        return f"LuaCustomTable<{fmt_type(t['key'], depth + 1)}, {fmt_type(t['value'], depth + 1)}>"
    if ct == "LuaLazyLoadedValue":
        return f"LuaLazyLoadedValue<{fmt_type(t['value'], depth + 1)}>"
    if ct == "union":
        opts = [fmt_type(o, depth + 1) for o in t.get("options", [])]
        return " | ".join(opts)
    if ct == "tuple":
        vals = [fmt_type(v, depth + 1) for v in t.get("values", [])]
        return "(" + ", ".join(vals) + ")"
    if ct == "literal":
        return repr(t.get("value"))
    if ct == "type":
        return fmt_type(t.get("value"), depth + 1)
    if ct == "function":
        params = [fmt_type(p, depth + 1) for p in t.get("parameters", [])]
        return f"fn({', '.join(params)})"
    if ct == "table":
        if depth > 0:
            return "table{...}"
        params = sorted(t.get("parameters", []), key=lambda p: p.get("order", 0))
        parts = [f"{p['name']}{'?' if p.get('optional') else ''}: {fmt_type(p.get('type'), depth + 1)}" for p in params]
        return "table{" + ", ".join(parts[:8]) + (", ..." if len(parts) > 8 else "") + "}"
    if ct == "LuaStruct":
        attrs = sorted(t.get("attributes", []), key=lambda a: a.get("order", 0))
        parts = [f"{a['name']}: {fmt_type(a.get('read_type'), depth + 1)}" for a in attrs]
        return "struct{" + ", ".join(parts[:8]) + (", ..." if len(parts) > 8 else "") + "}"
    if ct in ("struct", "builtin"):
        return ct
    return str(ct or t)


def short_desc(text: str, max_len: int = 120) -> str:
    if not text:
        return ""
    line = " ".join(text.strip().splitlines()[0].split())
    return line if len(line) <= max_len else line[: max_len - 3] + "..."


def attr_access(a: dict) -> str:
    r = "R" if a.get("read_type") is not None else ""
    w = "W" if a.get("write_type") is not None else ""
    return r + w or "?"


def _class_chain(rt: dict, name: str) -> list[dict]:
    by_name = {c["name"]: c for c in rt["classes"]}
    ci = {c["name"].lower(): c for c in rt["classes"]}
    cur = by_name.get(name) or ci.get(name.lower())
    if not cur:
        return []
    chain = []
    seen = set()
    while cur and cur["name"] not in seen:
        seen.add(cur["name"])
        chain.append(cur)
        parent = cur.get("parent")
        cur = by_name.get(parent) if parent else None
    return chain


def _fmt_method_sig(m: dict) -> str:
    params = sorted(m.get("parameters", []), key=lambda p: p.get("order", 0))
    takes_table = (m.get("format") or {}).get("takes_table", False)
    pstrs = [
        f"{p['name']}{'?' if p.get('optional') else ''}: {fmt_type(p.get('type'))}"
        for p in params
    ]
    inner = ", ".join(pstrs)
    call = f"{{{inner}}}" if takes_table else f"({inner})"
    rets = sorted(m.get("return_values", []), key=lambda r: r.get("order", 0))
    rstr = ", ".join(
        f"{fmt_type(r.get('type'))}{'?' if r.get('optional') else ''}" for r in rets
    )
    return f"{m['name']}{call}" + (f" -> {rstr}" if rstr else "")


def cmd_class(args) -> int:
    rt = load_api("runtime")
    chain = _class_chain(rt, args.name)
    if not chain:
        cands = [c["name"] for c in rt["classes"] if args.name.lower() in c["name"].lower()]
        print(f"Class '{args.name}' not found.", file=sys.stderr)
        if cands:
            print("Did you mean: " + ", ".join(cands[:12]), file=sys.stderr)
        return 1

    attrs: dict[str, tuple[str, dict]] = {}
    methods: dict[str, tuple[str, dict]] = {}
    for cls in reversed(chain):
        for a in cls.get("attributes", []):
            attrs[a["name"]] = (cls["name"], a)
        for m in cls.get("methods", []):
            methods[m["name"]] = (cls["name"], m)

    if args.member:
        target = args.member
        found = False
        if target in attrs:
            owner, a = attrs[target]
            found = True
            acc = attr_access(a)
            rt_s = fmt_type(a.get("read_type"))
            wt_s = fmt_type(a.get("write_type")) if a.get("write_type") is not None else None
            t_s = rt_s if wt_s is None or wt_s == rt_s else f"read={rt_s}, write={wt_s}"
            print(f"{owner}.{a['name']} [{acc}]: {t_s}{' (optional)' if a.get('optional') else ''}")
            if a.get("subclasses"):
                print(f"  subclasses: {', '.join(a['subclasses'])}")
            if a.get("description"):
                print(f"  {a['description'].strip()}")
        if target in methods:
            owner, m = methods[target]
            found = True
            print(f"{owner}:{_fmt_method_sig(m)}")
            if m.get("subclasses"):
                print(f"  subclasses: {', '.join(m['subclasses'])}")
            if m.get("description"):
                print(f"  {m['description'].strip()}")
            params = sorted(m.get("parameters", []), key=lambda p: p.get("order", 0))
            if params:
                print("  Parameters:")
                for p in params:
                    opt = "?" if p.get("optional") else ""
                    desc = short_desc(p.get("description", ""), 140)
                    print(f"    - {p['name']}{opt}: {fmt_type(p.get('type'))}" + (f" — {desc}" if desc else ""))
            rets = sorted(m.get("return_values", []), key=lambda r: r.get("order", 0))
            if any(r.get("description") for r in rets):
                print("  Returns:")
                for r in rets:
                    print(f"    - {fmt_type(r.get('type'))}: {short_desc(r.get('description', ''), 140)}")
            if m.get("raises"):
                print("  Raises: " + ", ".join(r["name"] for r in m["raises"]))
        if not found:
            pat = target.lower()
            near = sorted(n for n in list(attrs) + list(methods) if pat in n.lower())
            print(f"Member '{target}' not found on {chain[0]['name']} (version {rt['application_version']}).", file=sys.stderr)
            if near:
                print("Similar: " + ", ".join(near[:15]), file=sys.stderr)
            return 1
        return 0

    flt = re.compile(args.filter, re.I) if args.filter else None
    names = " -> ".join(c["name"] for c in chain)
    print(f"Class: {names} (Factorio {rt['application_version']})")
    if chain[0].get("description"):
        print(f"  {short_desc(chain[0]['description'], 160)}")

    a_list = [(o, a) for n, (o, a) in sorted(attrs.items()) if not flt or flt.search(n)]
    m_list = [(o, m) for n, (o, m) in sorted(methods.items()) if not flt or flt.search(n)]

    print(f"\nAttributes ({len(a_list)}):")
    for owner, a in a_list[: args.limit]:
        inh = f" ({owner})" if owner != chain[0]["name"] else ""
        sub = f" [{','.join(a['subclasses'])}]" if a.get("subclasses") else ""
        print(f"  [{attr_access(a):2}] {a['name']}: {fmt_type(a.get('read_type'))}{sub}{inh}")
    if len(a_list) > args.limit:
        print(f"  ... ({len(a_list) - args.limit} more; pass --filter or --limit)")

    print(f"\nMethods ({len(m_list)}):")
    for owner, m in m_list[: args.limit]:
        inh = f" ({owner})" if owner != chain[0]["name"] else ""
        print(f"  {_fmt_method_sig(m)}{inh}")
    if len(m_list) > args.limit:
        print(f"  ... ({len(m_list) - args.limit} more; pass --filter or --limit)")
    return 0


def _proto_chain(pt: dict, name: str) -> list[dict]:
    by_name = {p["name"]: p for p in pt["prototypes"]}
    ci = {p["name"].lower(): p for p in pt["prototypes"]}
    by_type = {p["typename"].lower(): p for p in pt["prototypes"] if p.get("typename")}
    cur = by_name.get(name) or ci.get(name.lower()) or by_type.get(name.lower())
    if not cur:
        return []
    chain = []
    seen = set()
    while cur and cur["name"] not in seen:
        seen.add(cur["name"])
        chain.append(cur)
        parent = cur.get("parent")
        cur = by_name.get(parent) if parent else None
    return chain


def cmd_proto(args) -> int:
    pt = load_api("prototype")
    chain = _proto_chain(pt, args.name)
    if not chain:
        q = args.name.lower()
        cands = [
            f"{p['name']}" + (f" ({p['typename']})" if p.get("typename") else "")
            for p in pt["prototypes"]
            if q in p["name"].lower() or q in (p.get("typename") or "").lower()
        ]
        print(f"Prototype '{args.name}' not found.", file=sys.stderr)
        if cands:
            print("Did you mean: " + ", ".join(cands[:12]), file=sys.stderr)
        return 1

    props: dict[str, tuple[str, dict]] = {}
    for p in reversed(chain):
        for pr in p.get("properties", []):
            props[pr["name"]] = (p["name"], pr)

    if args.prop:
        if args.prop not in props:
            near = sorted(n for n in props if args.prop.lower() in n.lower())
            print(f"Property '{args.prop}' not found on {chain[0]['name']}.", file=sys.stderr)
            if near:
                print("Similar: " + ", ".join(near[:15]), file=sys.stderr)
            return 1
        owner, pr = props[args.prop]
        req = "optional" if pr.get("optional") else "REQUIRED"
        default = f", default={pr['default']!r}" if "default" in pr else ""
        print(f"{owner}.{pr['name']}: {fmt_type(pr.get('type'))} ({req}{default})")
        if pr.get("description"):
            print(f"  {pr['description'].strip()}")
        return 0

    flt = re.compile(args.filter, re.I) if args.filter else None
    tn = f" [type={chain[0]['typename']!r}]" if chain[0].get("typename") else ""
    print(f"Prototype: {' -> '.join(p['name'] for p in chain)}{tn} (Factorio {pt['application_version']})")
    if chain[0].get("description"):
        print(f"  {short_desc(chain[0]['description'], 160)}")

    items = [(o, pr) for n, (o, pr) in sorted(props.items()) if not flt or flt.search(n)]
    own = chain[0]["name"]
    items.sort(key=lambda x: (0 if x[0] == own else 1, 0 if not x[1].get("optional") else 1, x[1]["name"]))
    print(f"\nProperties ({len(items)}):")
    for owner, pr in items[: args.limit]:
        opt = "?" if pr.get("optional") else "!"
        inh = f" ({owner})" if owner != own else ""
        default = f" = {pr['default']!r}" if "default" in pr and len(repr(pr["default"])) < 30 else ""
        print(f"  {opt} {pr['name']}: {fmt_type(pr.get('type'))}{default}{inh}")
    if len(items) > args.limit:
        print(f"  ... ({len(items) - args.limit} more; pass --filter or --limit)")
    return 0


def cmd_type(args) -> int:
    pt = load_api("prototype")
    by_name = {t["name"].lower(): t for t in pt["types"]}
    t = by_name.get(args.name.lower())
    if not t:
        cands = [x["name"] for x in pt["types"] if args.name.lower() in x["name"].lower()]
        print(f"Prototype type '{args.name}' not found.", file=sys.stderr)
        if cands:
            print("Did you mean: " + ", ".join(cands[:15]), file=sys.stderr)
        return 1
    parent = f" -> {t['parent']}" if t.get("parent") else ""
    print(f"Type: {t['name']}{parent} = {fmt_type(t.get('type'))}")
    if t.get("description"):
        print(f"  {t['description'].strip()[:400]}")
    props = sorted(t.get("properties") or [], key=lambda p: p.get("order", 0))
    if props:
        print(f"Properties ({len(props)}):")
        for pr in props[: args.limit]:
            opt = "?" if pr.get("optional") else "!"
            print(f"  {opt} {pr['name']}: {fmt_type(pr.get('type'))} — {short_desc(pr.get('description', ''), 90)}")
    return 0


def cmd_concept(args) -> int:
    rt = load_api("runtime")
    by_name = {c["name"].lower(): c for c in rt["concepts"]}
    c = by_name.get(args.name.lower())
    if not c:
        cands = [x["name"] for x in rt["concepts"] if args.name.lower() in x["name"].lower()]
        print(f"Concept '{args.name}' not found.", file=sys.stderr)
        if cands:
            print("Did you mean: " + ", ".join(cands[:15]), file=sys.stderr)
        return 1
    print(f"Concept: {c['name']} = {fmt_type(c.get('type'))}")
    if c.get("description"):
        print(f"  {c['description'].strip()[:500]}")
    t = c.get("type")
    if isinstance(t, dict) and t.get("complex_type") == "table":
        params = sorted(t.get("parameters", []), key=lambda x: x.get("order", 0))
        limit = getattr(args, "limit", 60)
        for p in params[:limit]:
            opt = "?" if p.get("optional") else "!"
            print(f"  {opt} {p['name']}: {fmt_type(p.get('type'))} — {short_desc(p.get('description', ''), 90)}")
        if len(params) > limit:
            print(f"  ... ({len(params) - limit} more; pass --limit)")
    return 0


def cmd_event(args) -> int:
    rt = load_api("runtime")
    q = args.pattern.lower()
    exact = [e for e in rt["events"] if e["name"].lower() == q]
    if exact:
        e = exact[0]
        print(f"Event: defines.events.{e['name']}")
        if e.get("description"):
            print(f"  {e['description'].strip()[:400]}")
        for d in sorted(e.get("data", []), key=lambda x: x.get("order", 0)):
            opt = "?" if d.get("optional") else "!"
            print(f"  {opt} {d['name']}: {fmt_type(d.get('type'))} — {short_desc(d.get('description', ''), 90)}")
        return 0
    hits = [e for e in rt["events"] if q in e["name"].lower()]
    if not hits:
        print(f"No events matching '{args.pattern}'.", file=sys.stderr)
        return 1
    for e in hits[: args.limit]:
        print(f"  {e['name']} — {short_desc(e.get('description', ''), 90)}")
    return 0


def cmd_define(args) -> int:
    rt = load_api("runtime")
    parts = [p for p in args.path.replace("defines.", "").split(".") if p]
    if not parts:
        print(f"Define path '{args.path}' must name a key under defines (e.g. 'direction', 'events').", file=sys.stderr)
        return 2
    nodes = rt["defines"]
    cur = None
    for part in parts:
        match = [n for n in nodes if n["name"].lower() == part.lower()]
        if not match:
            cands = [n["name"] for n in nodes if part.lower() in n["name"].lower()]
            print(f"Define '{args.path}' not found at '{part}'.", file=sys.stderr)
            if cands:
                print("Available: " + ", ".join(cands[:20]), file=sys.stderr)
            return 1
        cur = match[0]
        nodes = cur.get("subkeys") or []

    assert cur is not None
    print(f"defines.{'.'.join(parts)}")
    if cur.get("description"):
        print(f"  {short_desc(cur['description'], 160)}")
    filt = re.compile(args.filter, re.I) if getattr(args, "filter", None) else None
    if cur.get("subkeys"):
        subkeys = [s["name"] for s in cur["subkeys"] if not filt or filt.search(s["name"])]
        if subkeys:
            print("Subkeys: " + ", ".join(subkeys))
    if cur.get("values"):
        vals = [v for v in cur["values"] if not filt or filt.search(v["name"])]
        for v in vals[: args.limit]:
            desc = short_desc(v.get("description", ""), 90)
            print(f"  .{v['name']}" + (f" — {desc}" if desc else ""))
        if len(vals) > args.limit:
            print(f"  ... ({len(vals) - args.limit} more; pass --filter or --limit)")
    return 0


def cmd_search(args) -> int:
    pat = re.compile(args.pattern, re.I)
    rt = load_api("runtime")
    pt = load_api("prototype")
    hits: list[str] = []

    for c in rt["classes"]:
        if pat.search(c["name"]):
            hits.append(f"[rt:class] {c['name']}")
        for a in c.get("attributes", []):
            if pat.search(a["name"]):
                hits.append(f"[rt:attr]  {c['name']}.{a['name']} [{attr_access(a)}]: {fmt_type(a.get('read_type'))}")
        for m in c.get("methods", []):
            if pat.search(m["name"]):
                hits.append(f"[rt:meth]  {c['name']}:{_fmt_method_sig(m)}")
    for e in rt["events"]:
        if pat.search(e["name"]):
            hits.append(f"[rt:event] defines.events.{e['name']}")
    for c in rt["concepts"]:
        if pat.search(c["name"]):
            hits.append(f"[rt:concept] {c['name']}")
    for p in pt["prototypes"]:
        tn = p.get("typename") or ""
        if pat.search(p["name"]) or (tn and pat.search(tn)):
            hits.append(f"[pt:proto] {p['name']}" + (f" (type={tn!r})" if tn else ""))
        for pr in p.get("properties", []):
            if pat.search(pr["name"]):
                hits.append(f"[pt:prop]  {p['name']}.{pr['name']}: {fmt_type(pr.get('type'))}")
    for t in pt["types"]:
        if pat.search(t["name"]):
            hits.append(f"[pt:type]  {t['name']}")

    if not hits:
        print(f"No matches for /{args.pattern}/.", file=sys.stderr)
        return 1
    for h in hits[: args.limit]:
        print(h)
    if len(hits) > args.limit:
        print(f"... ({len(hits) - args.limit} more; narrow pattern or pass --limit)")
    return 0


def cmd_vanilla(args) -> int:
    BASE_PROTOS = base_protos()
    if not os.path.isdir(BASE_PROTOS):
        print(f"Vanilla prototypes dir not found: {BASE_PROTOS}", file=sys.stderr)
        return 1
    needle = re.compile(r'name\s*=\s*["\']' + re.escape(args.name) + r'["\']')
    matches: list[tuple[str, int, list[str]]] = []
    for root, _, files in os.walk(BASE_PROTOS):
        for fn in sorted(files):
            if not fn.endswith(".lua"):
                continue
            path = os.path.join(root, fn)
            lines = open(path, encoding="utf-8", errors="replace").readlines()
            rel = os.path.relpath(path, BASE_PROTOS)
            if args.subdir and args.subdir.lower() not in rel.lower():
                continue
            for i, line in enumerate(lines):
                if needle.search(line):
                    matches.append((rel, i, lines))

    if not matches:
        sub = args.name.lower()
        near = []
        name_re = re.compile(r'name\s*=\s*["\']([^"\']+)["\']')
        for root, _, files in os.walk(BASE_PROTOS):
            for fn in sorted(files):
                if not fn.endswith(".lua"):
                    continue
                for m in name_re.finditer(open(os.path.join(root, fn), encoding="utf-8", errors="replace").read()):
                    if sub in m.group(1).lower():
                        near.append(m.group(1))
        print(f"Vanilla prototype '{args.name}' not found.", file=sys.stderr)
        if near:
            print("Similar: " + ", ".join(sorted(set(near))[:20]), file=sys.stderr)
        return 1

    # Definitions (a line that starts with `name = "..."`) first; inline references such as
    # ingredient lists `{type = "item", name = "..."}` after them.
    defn = re.compile(r'^\s*name\s*=')
    matches.sort(key=lambda m: 0 if defn.match(m[2][m[1]]) else 1)
    for rel, idx, lines in matches[:3]:
        start = max(0, idx - 3)
        end = min(len(lines), start + args.lines)
        print(f"=== base/prototypes/{rel}:{idx + 1} ===")
        for j in range(start, end):
            print(f"{j + 1:4d} | {lines[j]}", end="")
        if end < len(lines):
            print(f"... (truncated at {args.lines} lines; pass --lines N)")
    return 0


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    factorio_parent = argparse.ArgumentParser(add_help=False)
    factorio_parent.add_argument(
        "--factorio",
        default=argparse.SUPPRESS,
        help="Factorio binary (default: $FACTORIO_BIN, PATH, usual installs)",
    )
    p = argparse.ArgumentParser(
        prog=prog,
        description="Query shipped Factorio 2.1 API docs and vanilla prototypes.",
        parents=[factorio_parent],
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("class", help="Inspect a runtime LuaClass or one member", parents=[factorio_parent])
    c.add_argument("name")
    c.add_argument("member", nargs="?")
    c.add_argument("--filter", "-f", help="Regex filter for member names")
    c.add_argument("--limit", type=int, default=60)
    c.set_defaults(fn=cmd_class)

    pr = sub.add_parser("proto", help="Inspect a prototype class (or typename like 'assembling-machine')", parents=[factorio_parent])
    pr.add_argument("name")
    pr.add_argument("prop", nargs="?")
    pr.add_argument("--filter", "-f", help="Regex filter for property names")
    pr.add_argument("--limit", type=int, default=60)
    pr.set_defaults(fn=cmd_proto)

    ty = sub.add_parser("type", help="Inspect a prototype-stage Type", parents=[factorio_parent])
    ty.add_argument("name")
    ty.add_argument("--limit", type=int, default=60)
    ty.set_defaults(fn=cmd_type)

    co = sub.add_parser("concept", help="Inspect a runtime Concept", parents=[factorio_parent])
    co.add_argument("name")
    co.add_argument("--limit", type=int, default=60)
    co.set_defaults(fn=cmd_concept)

    ev = sub.add_parser("event", help="Search or inspect runtime events", parents=[factorio_parent])
    ev.add_argument("pattern")
    ev.add_argument("--limit", type=int, default=40)
    ev.set_defaults(fn=cmd_event)

    df = sub.add_parser("define", help="Inspect defines.* (e.g. 'direction', 'events')", parents=[factorio_parent])
    df.add_argument("path")
    df.add_argument("--filter", "-f", help="Regex filter for define values and subkeys")
    df.add_argument("--limit", type=int, default=60)
    df.set_defaults(fn=cmd_define)

    sr = sub.add_parser("search", help="Search across runtime and prototype APIs", parents=[factorio_parent])
    sr.add_argument("pattern")
    sr.add_argument("--limit", type=int, default=40)
    sr.set_defaults(fn=cmd_search)

    va = sub.add_parser("vanilla", help="Inspect a vanilla prototype in data/base/prototypes/", parents=[factorio_parent])
    va.add_argument("name")
    va.add_argument("--in", dest="subdir", help="Filter prototype files by path substring (e.g. entity, tile, fluid)")
    va.add_argument("--lines", type=int, default=60)
    va.set_defaults(fn=cmd_vanilla)

    return p


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    args = build_parser(prog).parse_args(argv)
    explicit_factorio = getattr(args, "factorio", None)
    saved_bin = os.environ.get("FACTORIO_BIN")
    saved_root = os.environ.get("FACTORIO_ROOT")
    if explicit_factorio:
        os.environ["FACTORIO_BIN"] = explicit_factorio
        os.environ.pop("FACTORIO_ROOT", None)
        load_api.cache_clear()
    try:
        return args.fn(args)
    except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except re.error as e:
        print(f"ERROR: invalid regex: {e}", file=sys.stderr)
        return 2
    finally:
        if explicit_factorio:
            if saved_bin is None:
                os.environ.pop("FACTORIO_BIN", None)
            else:
                os.environ["FACTORIO_BIN"] = saved_bin
            if saved_root is None:
                os.environ.pop("FACTORIO_ROOT", None)
            else:
                os.environ["FACTORIO_ROOT"] = saved_root
            load_api.cache_clear()


if __name__ == "__main__":
    raise SystemExit(main())
