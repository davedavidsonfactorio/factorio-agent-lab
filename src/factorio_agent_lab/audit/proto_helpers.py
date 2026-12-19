"""Pure geometry, fluid-box, icon, placeholder-art, and tech-DAG helpers for prototype auditing."""
from .core import Finding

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
