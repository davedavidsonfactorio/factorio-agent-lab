"""Prototype best-practices audit (from data-raw-dump.json)."""
import os
import re
import stat
from pathlib import Path

from .. import validator

from .core import Finding, _qualify_inferred_findings
from .ownership import PrototypeOwnership, _matches_prefix, resolve_prototype_ownership
from .proto_helpers import (
    _ENTITY_GRAPHICS_KEYS,
    _NO_GRAPHICS_ENTITY_TYPES,
    _collect_asset_strings,
    _entity_fluid_boxes,
    _has_icon,
    _item_fuel_cats,
    _machine_fluid_boxes_match,
    _norm_box,
    _recipe_categories,
    _recipe_has_icon,
    _tech_reachability,
    _uses_builtin_placeholder_art,
)
from .static import discover_control_lua_files

_LUA_STR_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')


def _extract_direct_recipe_enables(cleaned_lua: str) -> set[str]:
    """Return recipe names directly enabled in real Lua code (ignoring string literal contents).

    Matches `recipes["name"].enabled = true`, `recipes['name'].enabled = true`, and
    `recipes.<ident>.enabled = true`. Conservative: unresolved dynamic loops retain WARN.
    """
    placeholders: dict[str, str] = {}

    def _stash(m: re.Match) -> str:
        tok = f"__LABSTR_{len(placeholders)}__"
        raw = m.group(0)
        placeholders[tok] = raw[1:-1]
        return tok

    # Replace every string literal with an opaque placeholder token so text inside log("...")
    # can never accidentally match a recipe-enabling statement.
    masked = _LUA_STR_RE.sub(_stash, cleaned_lua)

    enabled: set[str] = set()
    for m in re.finditer(r"\brecipes\s*\[\s*(__LABSTR_\d+__)\s*\]\s*\.enabled\s*=\s*true\b", masked):
        name = placeholders.get(m.group(1))
        if name:
            enabled.add(name)
    for m in re.finditer(r"\brecipes\.([A-Za-z_][A-Za-z0-9_]*)\.enabled\s*=\s*true\b", masked):
        enabled.add(m.group(1))
    return enabled


def _collect_script_enabled_recipes(mod_dir: str | Path | None) -> set[str]:
    """Collect recipe names directly enabled in runtime Lua, enforcing containment & regular files."""
    if not mod_dir:
        return set()
    root = Path(mod_dir)
    if not root.is_dir():
        return set()
    try:
        mod_real = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return set()

    candidates: list[Path] = list(discover_control_lua_files(mod_real))
    ctrl = root / "control.lua"
    if os.path.lexists(ctrl):
        candidates.append(ctrl)
    for sub_name in ("scripts", "script"):
        sub_dir = root / sub_name
        if sub_dir.is_dir() and not sub_dir.is_symlink():
            for dp, dns, fns in os.walk(sub_dir, followlinks=False):
                dns[:] = sorted(d for d in dns if not os.path.islink(os.path.join(dp, d)))
                for fn in sorted(fns):
                    if fn.endswith(".lua"):
                        candidates.append(Path(dp) / fn)

    enabled: set[str] = set()
    seen: set[Path] = set()
    for path in candidates:
        try:
            if path.is_symlink():
                continue
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                continue
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(mod_real) or resolved in seen:
                continue
            seen.add(resolved)
            raw = resolved.read_text(encoding="utf-8-sig", errors="replace")
            cleaned = validator.strip_lua(raw, keep_strings=True)
            enabled.update(_extract_direct_recipe_enables(cleaned))
        except (OSError, RuntimeError):
            continue
    return enabled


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
    script_enabled_recipes = _collect_script_enabled_recipes(mod_dir) if has_control else set()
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
                if rname in script_enabled_recipes:
                    findings.append(
                        Finding(
                            "INFO",
                            "recipe-script-gated",
                            f"recipe/{rname}",
                            "recipe has enabled=false with no tech unlocker, referenced in runtime Lua (assumed script-unlocked)",
                        )
                    )
                else:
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
