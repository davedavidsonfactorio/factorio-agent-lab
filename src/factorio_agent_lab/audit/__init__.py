"""Static, prototype, engine-diagnostic, live-GUI, and Mod Portal packaging checks for standalone Factorio mods."""
from pathlib import Path

from .. import validator

from .changelog import _CHANGELOG_SEP, audit_changelog_text
from .core import (
    Finding,
    _INFRA_FINDING_RULES,
    _SEMVER_RE,
    _STRAY_NAMES,
    _STRAY_SUFFIXES,
    _allowed,
    _apply_settings_mods,
    _hidden_names_by_locale_cat,
    _qualify_inferred_findings,
    load_audit_dumps,
)
from .engine import _MIPMAP_WARN_RE, audit_engine, parse_engine_diagnostics
from .live import (
    _PROBE_CONTROL_LUA_BODY,
    _PROBE_LOG_RE,
    _make_probe_mod,
    _owned_sets_for_probe,
    audit_live,
    parse_live_probe_log,
)
from .ownership import PrototypeOwnership, _IDENTIFIER_PROTO_TYPES, _matches_prefix, resolve_prototype_ownership
from .package import _PACKAGE_EXCLUDE_DIRS, _check_thumbnail_png, _is_excluded_package_rel, _safe_resolve, package_mod
from .proto import audit_prototypes
from .proto_helpers import _tech_reachability
from .static import audit_static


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

__all__ = [
    "Finding",
    "PrototypeOwnership",
    "resolve_prototype_ownership",
    "load_audit_dumps",
    "audit_changelog_text",
    "audit_static",
    "audit_prototypes",
    "parse_engine_diagnostics",
    "audit_engine",
    "parse_live_probe_log",
    "audit_live",
    "audit_all",
    "package_mod",
]
