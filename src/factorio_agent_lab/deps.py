"""Factorio 2.1 info.json dependency parser, local mod directory indexer, and backtracking resolver."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from . import common
from . import validator

_PREFIX_KIND = {
    "": "required",
    "~": "no-order-required",
    "?": "optional",
    "(?)": "hidden-optional",
    "!": "incompatible",
}

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?$")
_DEP_REST_RE = re.compile(
    r"^(?P<name>.+?)\s*(?:(?P<op><=|>=|<|>|=)\s*(?P<ver>\d+\.\d+(?:\.\d+)?))?$"
)
_MAJOR_MINOR_RE = re.compile(r"^(\d+)\.(\d+)(?:\.\d+)?$")
_BUILTIN_MODS = ("base", *common.DLC_MODS)
_ALWAYS_PRESENT_BUILTINS = frozenset({"base", "core"})
_MAX_SOLVER_STEPS = 10_000


class DependencyResolutionError(ValueError):
    """Raised when info.json mod dependencies cannot be satisfied."""


class _SolverBudgetExceeded(DependencyResolutionError):
    """Internal sentinel raised immediately when backtracking exceeds _MAX_SOLVER_STEPS."""


@dataclass(frozen=True)
class DependencySpec:
    raw: str
    kind: str  # "required" | "no-order-required" | "optional" | "hidden-optional" | "incompatible"
    name: str
    op: str | None = None
    version: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class ModCandidate:
    name: str
    version: str
    version_tuple: tuple[int, int, int]
    factorio_version: str | None
    path: str
    is_zip: bool
    info: dict


@dataclass
class ResolvedDeps:
    mods: dict[str, str]
    resolved: dict[str, str] = field(default_factory=dict)
    skipped_optional: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def parse_version(ver: str) -> tuple[int, int, int]:
    """Parse Factorio version 'X.Y' or 'X.Y.Z' into a 3-int tuple."""
    if not isinstance(ver, str):
        raise ValueError(f"invalid version {ver!r}: expected 'X.Y' or 'X.Y.Z'")
    m = _VERSION_RE.match(ver.strip())
    if not m:
        raise ValueError(f"invalid version {ver!r}: expected 'X.Y' or 'X.Y.Z'")
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def version_satisfies(ver: tuple[int, int, int], op: str | None, target: tuple[int, int, int] | None) -> bool:
    """Return True if `ver` satisfies `op target` (or always True when unconstrained)."""
    if op is None or target is None:
        return True
    if op == "<":
        return ver < target
    if op == "<=":
        return ver <= target
    if op == "=":
        return ver == target
    if op == ">=":
        return ver >= target
    if op == ">":
        return ver > target
    raise ValueError(f"unknown version operator: {op!r}")


def parse_dependency(entry: str) -> DependencySpec:
    """Parse one Factorio info.json dependency string into a DependencySpec.

    Supports prefixes '' (required), '~' (no-order-required), '?' (optional), '(?)' (hidden-optional),
    and '!' (unconditional incompatible — version specifiers on '!' are ignored per Factorio spec).
    """
    if not isinstance(entry, str) or not entry.strip():
        raise ValueError(f"invalid dependency entry: {entry!r}")
    s = entry.strip()
    if s.startswith("(?)"):
        prefix, rest = "(?)", s[3:].strip()
    elif s[0] in ("?", "~", "!"):
        prefix, rest = s[0], s[1:].strip()
    else:
        prefix, rest = "", s
    if not rest:
        raise ValueError(f"invalid dependency entry: {entry!r}")
    m = _DEP_REST_RE.match(rest)
    if not m:
        raise ValueError(f"invalid dependency entry: {entry!r}")
    kind = _PREFIX_KIND[prefix]
    name = m.group("name").strip()
    op = m.group("op")
    ver_str = m.group("ver")
    if (
        not name
        or name.startswith(("(?)", "?", "~", "!"))
        or any(ch in name for ch in ("<", ">", "=", "\x00", "/", "\\"))
    ):
        raise ValueError(f"invalid dependency entry: {entry!r}")
    # Factorio treats '!' incompatibilities as unconditional, ignoring any version specifier.
    if kind == "incompatible":
        return DependencySpec(raw=entry, kind=kind, name=name, op=None, version=None)
    version = parse_version(ver_str) if ver_str is not None else None
    return DependencySpec(raw=entry, kind=kind, name=name, op=op, version=version)


def _major_minor(ver: str | None) -> tuple[int, int] | None:
    if not isinstance(ver, str):
        return None
    m = _MAJOR_MINOR_RE.match(ver.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _factorio_version_compatible(mod_fv: str | None, target_fv: str | None) -> bool:
    """Check whether `mod_fv` matches `target_fv` on major.minor."""
    target_mm = _major_minor(target_fv)
    if target_mm is None:
        return True
    if mod_fv is None:
        return True
    return _major_minor(mod_fv) == target_mm


def read_builtin_mod_versions(factorio_bin: str | None = None) -> tuple[str | None, dict[str, str]]:
    """Read installed Factorio major.minor version and built-in mod versions from <factorio_root>/data/*/info.json.

    Returns `(factorio_version, versions)` or `(None, {})` if Factorio is not available.
    """
    if factorio_bin is None:
        try:
            resolved = common.find_factorio()
        except FileNotFoundError:
            return None, {}
    else:
        expanded = os.path.expanduser(factorio_bin)
        if not os.path.isfile(expanded):
            return None, {}
        resolved = expanded

    data_dir = os.path.join(common.factorio_root(resolved), "data")
    if not os.path.isdir(data_dir):
        return None, {}

    versions: dict[str, str] = {}
    fallback_fv: str | None = None
    for bname in _BUILTIN_MODS:
        info_path = os.path.join(data_dir, bname, "info.json")
        if not os.path.isfile(info_path):
            continue
        try:
            with open(info_path, encoding="utf-8-sig") as fh:
                info = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(info, dict):
            continue
        ver = info.get("version")
        if isinstance(ver, str):
            try:
                parse_version(ver)
                versions[bname] = ver.strip()
            except ValueError:
                pass
        fv = info.get("factorio_version")
        if fallback_fv is None and isinstance(fv, str) and _major_minor(fv) is not None:
            mm = _major_minor(fv)
            assert mm is not None
            fallback_fv = f"{mm[0]}.{mm[1]}"

    factorio_version: str | None = None
    if "base" in versions:
        mm = _major_minor(versions["base"])
        if mm is not None:
            factorio_version = f"{mm[0]}.{mm[1]}"
    if factorio_version is None:
        factorio_version = fallback_fv
    return factorio_version, versions


def _candidate_from_path(path: str, is_zip: bool) -> ModCandidate | None:
    try:
        info = validator.read_info(path)
    except (FileNotFoundError, ValueError, OSError):
        return None
    name = info.get("name")
    ver_raw = info.get("version")
    if not isinstance(name, str) or name in common.RESERVED_MOD_NAMES:
        return None
    if is_zip:
        try:
            name, ver_str = validator.validate_zip_mod_metadata(info, f"zipped mod {path}")
        except ValueError:
            return None
    else:
        if not isinstance(ver_raw, str):
            return None
        ver_str = ver_raw.strip()
        if not validator.VERSION_RE.match(ver_str):
            return None
    try:
        vt = parse_version(ver_str)
    except ValueError:
        return None
    fv_raw = info.get("factorio_version")
    fv = fv_raw.strip() if isinstance(fv_raw, str) and fv_raw.strip() else None
    return ModCandidate(
        name=name,
        version=ver_str,
        version_tuple=vt,
        factorio_version=fv,
        path=os.path.abspath(path),
        is_zip=is_zip,
        info=info,
    )


def index_mods_dir(mods_dirs: list[str]) -> dict[str, list[ModCandidate]]:
    """Scan local directories for mod folders and .zip archives.

    Sorts candidates per mod name deterministically: highest version_tuple first,
    unpacked folder over .zip at the same version, then lexicographic path.
    """
    by_name: dict[str, list[ModCandidate]] = {}
    seen_real: set[str] = set()
    for mdir in mods_dirs:
        abs_dir = os.path.abspath(mdir)
        if not os.path.isdir(abs_dir):
            continue
        try:
            entries = sorted(os.listdir(abs_dir))
        except OSError:
            continue
        for entry in entries:
            if entry.startswith("."):
                continue
            full = os.path.join(abs_dir, entry)
            real = os.path.realpath(full)
            if real in seen_real:
                continue
            if os.path.isdir(full):
                if not os.path.isfile(os.path.join(full, "info.json")):
                    continue
                cand = _candidate_from_path(full, is_zip=False)
            elif os.path.isfile(full) and entry.lower().endswith(".zip"):
                cand = _candidate_from_path(full, is_zip=True)
            else:
                continue
            if cand is None:
                continue
            seen_real.add(real)
            by_name.setdefault(cand.name, []).append(cand)

    for cands in by_name.values():
        cands.sort(key=lambda c: (-c.version_tuple[0], -c.version_tuple[1], -c.version_tuple[2], 1 if c.is_zip else 0, c.path))
    return by_name


def _mod_deps(cand: ModCandidate) -> list[DependencySpec]:
    if "dependencies" not in cand.info:
        return []
    raw_deps = cand.info["dependencies"]
    if not isinstance(raw_deps, list):
        raise DependencyResolutionError(f"'{cand.name}' ({cand.path}): info.json 'dependencies' must be a list")
    specs: list[DependencySpec] = []
    for entry in raw_deps:
        try:
            specs.append(parse_dependency(entry))
        except ValueError as e:
            raise DependencyResolutionError(f"'{cand.name}' ({cand.path}): {e}") from e
    return specs


def _find_load_order_cycle(
    selected: dict[str, ModCandidate],
    deps_cache: dict[str, list[DependencySpec]],
) -> list[str] | None:
    """Detect a directed cycle in the Factorio load-ordering graph.

    Ordering edges include ONLY 'required', 'optional', and 'hidden-optional' edges
    whose target is in `selected`. 'no-order-required' ('~') and 'incompatible' ('!')
    do NOT add load-order edges.
    """
    adj: dict[str, list[str]] = {}
    for u in sorted(selected):
        edges: list[str] = []
        seen_e: set[str] = set()
        for dep in deps_cache[u]:
            if dep.kind in ("required", "optional", "hidden-optional") and dep.name in selected:
                if dep.name not in seen_e:
                    seen_e.add(dep.name)
                    edges.append(dep.name)
        adj[u] = edges

    # 0 = unvisited, 1 = on current stack, 2 = finished
    color: dict[str, int] = {u: 0 for u in adj}
    stack: list[str] = []
    pos: dict[str, int] = {}

    def dfs(u: str) -> list[str] | None:
        color[u] = 1
        pos[u] = len(stack)
        stack.append(u)
        for v in adj[u]:
            if color[v] == 1:
                return stack[pos[v]:] + [v]
            if color[v] == 0:
                cyc = dfs(v)
                if cyc is not None:
                    return cyc
        stack.pop()
        del pos[u]
        color[u] = 2
        return None

    for u in sorted(adj):
        if color[u] == 0:
            cyc = dfs(u)
            if cyc is not None:
                return cyc
    return None


def _fmt_ver(vt: tuple[int, int, int]) -> str:
    return f"{vt[0]}.{vt[1]}.{vt[2]}"


def _load_pinned_candidate(path: str, expected_name: str | None = None) -> ModCandidate:
    is_zip = os.path.isfile(path) and path.lower().endswith(".zip")
    try:
        info = validator.read_info(path)
    except (FileNotFoundError, ValueError, OSError) as e:
        raise DependencyResolutionError(f"cannot read mod metadata from {path}: {e}") from e
    name = info["name"]
    if expected_name is not None and name != expected_name:
        raise DependencyResolutionError(f"{path}: info.json name '{name}' does not match '{expected_name}'")
    if is_zip:
        try:
            name, ver_str = validator.validate_zip_mod_metadata(info, f"zipped mod {path}", expected_name=expected_name)
        except ValueError as e:
            raise DependencyResolutionError(str(e)) from e
    else:
        ver_raw = info.get("version")
        if not isinstance(ver_raw, str) or not validator.VERSION_RE.match(ver_raw.strip()):
            raise DependencyResolutionError(f"'{name}' ({path}): info.json needs a valid version (expected X.Y.Z)")
        ver_str = ver_raw.strip()
    try:
        vt = parse_version(ver_str)
    except ValueError as e:
        raise DependencyResolutionError(f"'{name}' ({path}): {e}") from e
    fv_raw = info.get("factorio_version")
    fv = fv_raw.strip() if isinstance(fv_raw, str) and fv_raw.strip() else None
    return ModCandidate(
        name=name,
        version=ver_str,
        version_tuple=vt,
        factorio_version=fv,
        path=os.path.abspath(path),
        is_zip=is_zip,
        info=info,
    )


def resolve_mod_dependencies(
    main_dir: str,
    explicit_with: dict[str, str] | list[str] | tuple[str, ...] | None = None,
    mods_dirs: list[str] | None = None,
    *,
    space_age: bool = False,
    factorio_version: str | None = None,
    builtin_versions: dict[str, str] | None = None,
) -> ResolvedDeps:
    """Resolve info.json dependencies deterministically via backtracking search.

    - Pins `main_dir` and any `explicit_with` mods, validating their `factorio_version`.
    - Filters candidates from `mods_dirs` by `factorio_version` compatibility.
    - Enforces built-in (`base` and DLC when `space_age=True`) version constraints.
    - Enforces unconditional '!' incompatibilities and version constraints on selected optional deps.
    - Checks load-order cycles separately from presence (excluding '~' edges).
    """
    main_cand = _load_pinned_candidate(main_dir)
    target_fv = factorio_version if factorio_version is not None else main_cand.factorio_version

    if factorio_version is not None and not _factorio_version_compatible(main_cand.factorio_version, target_fv):
        raise DependencyResolutionError(
            f"'{main_cand.name}' targets factorio_version {main_cand.factorio_version!r}, "
            f"incompatible with Factorio {target_fv!r}"
        )

    pinned: dict[str, ModCandidate] = {main_cand.name: main_cand}
    if explicit_with:
        if isinstance(explicit_with, dict):
            with_items: list[tuple[str | None, str]] = list(explicit_with.items())
        else:
            with_items = [(None, p) for p in explicit_with]
        for exp_name, wpath in with_items:
            wcand = _load_pinned_candidate(wpath, expected_name=exp_name)
            if not _factorio_version_compatible(wcand.factorio_version, target_fv):
                raise DependencyResolutionError(
                    f"pinned mod '{wcand.name}' ({wcand.path}) targets factorio_version "
                    f"{wcand.factorio_version!r}, incompatible with target factorio_version {target_fv!r}"
                )
            if wcand.name in pinned:
                if os.path.realpath(pinned[wcand.name].path) == os.path.realpath(wcand.path):
                    continue
                raise DependencyResolutionError(
                    f"duplicate pinned mod '{wcand.name}': {pinned[wcand.name].path} vs {wcand.path}"
                )
            pinned[wcand.name] = wcand

    # Built-in mod versions (None means present but version unknown).
    enabled_builtins: dict[str, tuple[int, int, int] | None] = {"base": None, "core": None}
    if space_age:
        for dlc in common.DLC_MODS:
            enabled_builtins[dlc] = None
    if builtin_versions:
        for bname, bver in builtin_versions.items():
            if bname in enabled_builtins:
                try:
                    enabled_builtins[bname] = parse_version(bver)
                except ValueError as e:
                    raise DependencyResolutionError(f"invalid built-in version for '{bname}': {bver!r}") from e

    searched_dirs = [os.path.abspath(d) for d in (mods_dirs or [])]
    all_candidates = index_mods_dir(searched_dirs)
    compat_candidates: dict[str, list[ModCandidate]] = {}
    for cname, cands in all_candidates.items():
        compat = [c for c in cands if _factorio_version_compatible(c.factorio_version, target_fv)]
        if compat:
            compat_candidates[cname] = compat

    deps_by_path: dict[str, list[DependencySpec]] = {}

    def get_deps(cand: ModCandidate) -> list[DependencySpec]:
        key = cand.path
        if key not in deps_by_path:
            deps_by_path[key] = _mod_deps(cand)
        return deps_by_path[key]

    # Validate pinned mods' dependency metadata up front (invalid pinned metadata is fatal).
    for pcand in pinned.values():
        get_deps(pcand)

    def check_branch(selected: dict[str, ModCandidate]) -> str | None:
        deps_map: dict[str, list[DependencySpec]] = {}
        for name, cand in selected.items():
            try:
                deps_map[name] = get_deps(cand)
            except DependencyResolutionError as e:
                return str(e)
        for mod_name, cand in selected.items():
            for dep in deps_map[mod_name]:
                if dep.kind == "incompatible":
                    if dep.name in selected:
                        return (
                            f"'{mod_name}' ({cand.version}) is incompatible with "
                            f"'{dep.name}' ({selected[dep.name].version}) via '{dep.raw}'"
                        )
                    if dep.name in enabled_builtins:
                        return f"'{mod_name}' ({cand.version}) is incompatible with built-in '{dep.name}' via '{dep.raw}'"
                    continue

                if dep.kind in ("required", "no-order-required"):
                    if dep.name in common.DLC_MODS and not space_age:
                        return (
                            f"'{mod_name}' ({cand.version}) requires DLC mod '{dep.raw}'; "
                            f"pass --space-age to enable Space Age DLC mods"
                        )
                    if dep.name in enabled_builtins:
                        bver = enabled_builtins[dep.name]
                        if bver is not None and not version_satisfies(bver, dep.op, dep.version):
                            return (
                                f"'{mod_name}' ({cand.version}) requires '{dep.raw}', "
                                f"but installed built-in '{dep.name}' is {_fmt_ver(bver)}"
                            )
                    elif dep.name in selected:
                        sver = selected[dep.name].version_tuple
                        if not version_satisfies(sver, dep.op, dep.version):
                            return (
                                f"'{mod_name}' ({cand.version}) requires '{dep.raw}', "
                                f"which conflicts with selected '{dep.name}' {selected[dep.name].version}"
                            )
                    continue

                if dep.kind in ("optional", "hidden-optional"):
                    if dep.name in enabled_builtins:
                        bver = enabled_builtins[dep.name]
                        if bver is not None and not version_satisfies(bver, dep.op, dep.version):
                            return (
                                f"'{mod_name}' ({cand.version}) has optional dependency '{dep.raw}', "
                                f"which is incompatible with installed built-in '{dep.name}' {_fmt_ver(bver)}"
                            )
                    elif dep.name in selected:
                        sver = selected[dep.name].version_tuple
                        if not version_satisfies(sver, dep.op, dep.version):
                            return (
                                f"'{mod_name}' ({cand.version}) has optional dependency '{dep.raw}', "
                                f"which is incompatible with selected '{dep.name}' {selected[dep.name].version}"
                            )

        cycle = _find_load_order_cycle(selected, deps_map)
        if cycle is not None:
            return f"load-order cycle detected: {' -> '.join(cycle)}"
        return None

    def format_missing_error(target_name: str, reqs: list[tuple[str, DependencySpec]]) -> str:
        req_desc = "; ".join(
            f"'{r}' {'has optional' if spec.kind in ('optional', 'hidden-optional') else 'requires'} '{spec.raw}'"
            for r, spec in reqs
        )
        found_all = all_candidates.get(target_name, [])
        if found_all:
            found_parts = []
            for c in found_all:
                fv_note = ""
                if not _factorio_version_compatible(c.factorio_version, target_fv):
                    fv_note = f", factorio_version {c.factorio_version!r} != {target_fv!r}"
                found_parts.append(f"{c.version}{fv_note}")
            found_str = f"found {', '.join(found_parts)}"
        else:
            found_str = "none found"
        dirs_str = ", ".join(searched_dirs) if searched_dirs else "(none)"
        return f"unsatisfied dependency '{target_name}': {req_desc} ({found_str}; searched: {dirs_str})"

    steps = [0]

    def solve_required(selected: dict[str, ModCandidate]) -> tuple[dict[str, ModCandidate] | None, str | None]:
        steps[0] += 1
        if steps[0] > _MAX_SOLVER_STEPS:
            raise _SolverBudgetExceeded("dependency resolution exceeded backtracking limit")

        err = check_branch(selected)
        if err is not None:
            return None, err

        pending: dict[str, list[tuple[str, DependencySpec]]] = {}
        all_constraints: dict[str, list[tuple[str, DependencySpec]]] = {}
        for mod_name, cand in selected.items():
            for dep in get_deps(cand):
                if dep.kind in ("required", "no-order-required"):
                    if dep.name not in selected and dep.name not in enabled_builtins:
                        pending.setdefault(dep.name, []).append((mod_name, dep))
                        all_constraints.setdefault(dep.name, []).append((mod_name, dep))
                elif dep.kind in ("optional", "hidden-optional"):
                    if dep.name not in selected and dep.name not in enabled_builtins:
                        all_constraints.setdefault(dep.name, []).append((mod_name, dep))

        if not pending:
            return dict(selected), None

        # Check unconditional incompatibilities and compute matching candidates for every pending mod,
        # picking the most constrained pending dependency first (MRV with deterministic name tie-break).
        incompat_owners: dict[str, tuple[str, ModCandidate, DependencySpec]] = {}
        for mod_name, cand in selected.items():
            for dep in get_deps(cand):
                if dep.kind == "incompatible" and dep.name in pending and dep.name not in incompat_owners:
                    incompat_owners[dep.name] = (mod_name, cand, dep)

        best_choice: tuple[int, str, list[tuple[str, DependencySpec]], list[ModCandidate]] | None = None
        for pname in sorted(pending):
            reqs = pending[pname]
            if pname in incompat_owners:
                owner_name, owner_cand, incomp_dep = incompat_owners[pname]
                req_desc = "; ".join(f"'{r}' requires '{spec.raw}'" for r, spec in reqs)
                return None, f"{req_desc}, but '{owner_name}' ({owner_cand.version}) declares '{incomp_dep.raw}'"
            constraints = all_constraints.get(pname, reqs)
            compat = compat_candidates.get(pname, [])
            matching = [
                c for c in compat
                if all(version_satisfies(c.version_tuple, spec.op, spec.version) for _, spec in constraints)
            ]
            if not matching:
                return None, format_missing_error(pname, constraints)
            choice = (len(matching), pname, constraints, matching)
            if best_choice is None or choice[:2] < best_choice[:2]:
                best_choice = choice

        assert best_choice is not None
        _, target_name, constraints, matching = best_choice

        first_err: str | None = None
        for cand in matching:
            sol, branch_err = solve_required({**selected, target_name: cand})
            if sol is not None:
                return sol, None
            if first_err is None and branch_err is not None:
                first_err = branch_err
        return None, first_err or format_missing_error(target_name, constraints)

    solution, err = solve_required(dict(pinned))
    if solution is None:
        raise DependencyResolutionError(err or "failed to resolve dependencies")

    # Deterministic optional dependency resolution: try each available optional dependency
    # in a branch-local solve; roll back cleanly with a skip note on any conflict or cycle.
    skipped_optional: list[str] = []
    tried_optional: set[str] = set()
    while True:
        opt_pending: dict[str, list[tuple[str, DependencySpec]]] = {}
        for mod_name, cand in solution.items():
            for dep in get_deps(cand):
                if dep.kind in ("optional", "hidden-optional"):
                    if dep.name in solution or dep.name in enabled_builtins or dep.name in tried_optional:
                        continue
                    opt_pending.setdefault(dep.name, []).append((mod_name, dep))
        if not opt_pending:
            break

        opt_name = next(iter(opt_pending))
        opt_reqs = opt_pending[opt_name]
        tried_optional.add(opt_name)
        req_by = ", ".join(dict.fromkeys(r for r, _ in opt_reqs))

        if opt_name in common.DLC_MODS and not space_age:
            skipped_optional.append(f"{opt_name} (optional for {req_by}: DLC disabled; pass --space-age)")
            continue

        incompat_owner: str | None = None
        for mod_name, cand in solution.items():
            for dep in get_deps(cand):
                if dep.kind == "incompatible" and dep.name == opt_name:
                    incompat_owner = mod_name
                    break
            if incompat_owner is not None:
                break
        if incompat_owner is not None:
            skipped_optional.append(f"{opt_name} (optional for {req_by}: incompatible with '{incompat_owner}')")
            continue

        compat = compat_candidates.get(opt_name, [])
        if not compat:
            if all_candidates.get(opt_name):
                skipped_optional.append(
                    f"{opt_name} (optional for {req_by}: incompatible factorio_version for {target_fv!r})"
                )
            else:
                skipped_optional.append(f"{opt_name} (optional for {req_by}: not found)")
            continue

        matching = [
            c for c in compat
            if all(version_satisfies(c.version_tuple, spec.op, spec.version) for _, spec in opt_reqs)
        ]
        if not matching:
            avail = ", ".join(c.version for c in compat)
            want = ", ".join(spec.raw for _, spec in opt_reqs)
            skipped_optional.append(f"{opt_name} (optional for {req_by}: want {want}, found {avail})")
            continue

        chosen: dict[str, ModCandidate] | None = None
        last_opt_err: str | None = None
        for cand in matching:
            trial, opt_err = solve_required({**solution, opt_name: cand})
            if trial is not None:
                chosen = trial
                break
            if last_opt_err is None and opt_err is not None:
                last_opt_err = opt_err
        if chosen is not None:
            solution = chosen
        else:
            skipped_optional.append(f"{opt_name} (optional for {req_by}: {last_opt_err or 'conflict'})")

    # Assemble deterministic output: main first, then pinned --with, then auto-resolved sorted by name.
    mods_out: dict[str, str] = {}
    for pname in pinned:
        mods_out[pname] = solution[pname].path
    resolved_out: dict[str, str] = {}
    for rname in sorted(n for n in solution if n not in pinned):
        cand = solution[rname]
        mods_out[rname] = cand.path
        resolved_out[rname] = cand.version

    notes: list[str] = []
    if resolved_out:
        parts = [
            f"{n} {solution[n].version}{' (zip)' if solution[n].is_zip else ''}"
            for n in resolved_out
        ]
        notes.append(f"resolved dependencies: {', '.join(parts)}")
    if skipped_optional:
        notes.append(f"skipped optional: {'; '.join(skipped_optional)}")

    return ResolvedDeps(
        mods=mods_out,
        resolved=resolved_out,
        skipped_optional=skipped_optional,
        notes=notes,
    )
