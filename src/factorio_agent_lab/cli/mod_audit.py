"""`lab mod audit` CLI command with declarative mode-flag capability table."""
from __future__ import annotations

import json
import os
import urllib.parse
from dataclasses import asdict
from pathlib import Path

from .. import common
from .helpers import _cli_err, _disabled, _md_row, _mods_from, _settings_from, common_mod_args, make_factorio_parent

_AUDIT_FLAG_SPECS = (
    ("prefix", "--prefix", lambda a: getattr(a, "prefix", None) is not None),
    ("verify_prefix", "--verify-prefix", lambda a: bool(getattr(a, "verify_prefix", False))),
    ("all_mods", "--all-mods", lambda a: bool(getattr(a, "all_mods", False))),
    ("prefix_only", "--prefix-only", lambda a: bool(getattr(a, "prefix_only", False))),
    ("ticks", "--ticks", lambda a: getattr(a, "ticks", None) is not None),
    ("out", "--out", lambda a: getattr(a, "out", None) is not None),
    ("with_mods", "--with", lambda a: bool(getattr(a, "with_mods", None))),
    ("mods_dirs", "--mods-dir", lambda a: bool(getattr(a, "mods_dirs", None))),
    ("resolve_deps", "--resolve-deps", lambda a: bool(getattr(a, "resolve_deps", False))),
    ("space_age", "--space-age", lambda a: bool(getattr(a, "space_age", False))),
    ("settings", "--settings", lambda a: bool(getattr(a, "settings", None))),
    ("setting", "--setting", lambda a: bool(getattr(a, "setting", None))),
)

_AUDIT_MODE_ALLOWED = {
    "static": frozenset(),
    "package": frozenset({"out"}),
    "proto": frozenset({"prefix", "verify_prefix", "with_mods", "mods_dirs", "resolve_deps", "space_age", "settings", "setting"}),
    "engine": frozenset({"prefix", "all_mods", "prefix_only", "with_mods", "mods_dirs", "resolve_deps", "space_age", "settings", "setting"}),
    "live": frozenset({"prefix", "ticks", "with_mods", "mods_dirs", "resolve_deps", "space_age", "settings", "setting"}),
    "all": frozenset({"prefix", "verify_prefix", "all_mods", "prefix_only", "ticks", "with_mods", "mods_dirs", "resolve_deps", "space_age", "settings", "setting"}),
}


def _escape_md_cell(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _write_audit_summary(path: str, mode: str, ok: bool, errors: int, warnings: int, infos: int,
                         findings: list, zip_path: str | None) -> None:
    status = "PASS" if ok else "FAIL"
    lines = [
        f"### Mod audit ({mode}): {status}",
        "",
        f"Errors: **{errors}** | Warnings: **{warnings}** | Info: **{infos}**",
    ]
    if zip_path:
        lines.append(f"Package: `{os.path.basename(zip_path)}`")
    lines.append("")
    if findings:
        lines.append(_md_row("severity", "rule", "subject", "message"))
        lines.append(_md_row("---", "---", "---", "---"))
        for f in findings[:50]:
            msg = f"{f.message} ({f.hint})" if f.hint else f.message
            lines.append(_md_row(f.severity, f.rule, _escape_md_cell(f.subject), _escape_md_cell(msg)))
        if len(findings) > 50:
            lines.append("")
            lines.append(f"_Showing 50 of {len(findings)} findings._")
        lines.append("")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def _resolve_sarif_location(subject: str, mod_dir: str | Path) -> dict | None:
    """Resolve `subject` (file or file:line) only if it maps to a real regular file inside `mod_dir`."""
    if not subject:
        return None
    line_no: int | None = None
    rel_part = subject
    parts = subject.rsplit(":", 1)
    if len(parts) == 2 and parts[1].isdigit():
        rel_part = parts[0]
        line_no = max(1, int(parts[1]))

    try:
        mod_real = Path(mod_dir).resolve(strict=True)
        cand = (mod_real / rel_part).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not cand.is_file() or not cand.is_relative_to(mod_real):
        return None

    try:
        cwd_real = Path(os.getcwd()).resolve()
        uri_path = cand.relative_to(cwd_real).as_posix() if cand.is_relative_to(cwd_real) else cand.relative_to(mod_real).as_posix()
    except (OSError, ValueError):
        uri_path = cand.relative_to(mod_real).as_posix()

    phys: dict = {"artifactLocation": {"uri": urllib.parse.quote(uri_path, safe="/")}}
    if line_no is not None:
        phys["region"] = {"startLine": line_no}
    return {"physicalLocation": phys}


def _write_audit_sarif(path: str, mode: str, findings: list, mod_dir: str | Path) -> None:
    level_map = {"ERROR": "error", "WARN": "warning", "INFO": "note"}
    rules_seen: dict[str, dict] = {}
    results: list[dict] = []
    for f in findings:
        if f.rule not in rules_seen:
            rules_seen[f.rule] = {"id": f.rule, "shortDescription": {"text": f.rule}}
        msg = f"{f.message} ({f.hint})" if f.hint else f.message
        res: dict = {
            "ruleId": f.rule,
            "level": level_map.get(f.severity, "note"),
            "message": {"text": f"{f.subject}: {msg}" if f.subject else msg},
        }
        loc = _resolve_sarif_location(f.subject or "", mod_dir)
        if loc is not None:
            res["locations"] = [loc]
        results.append(res)

    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {
                "driver": {
                    "name": "factorio-agent-lab",
                    "informationUri": "https://github.com/davedavidsonfactorio/factorio-agent-lab",
                    "version": f"api-{common.ENGINE_API_VERSION}",
                    "rules": list(rules_seen.values()),
                }
            },
            "automationDetails": {"id": f"factorio-agent-lab/audit/{mode}"},
            "results": results,
        }],
    }
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(sarif, fh, indent=2)
        fh.write("\n")


def cmd_mod_audit(a) -> int:
    from .. import audit

    prefix = getattr(a, "prefix", None)
    verify_prefix = getattr(a, "verify_prefix", False)
    all_mods = getattr(a, "all_mods", False)
    prefix_only = getattr(a, "prefix_only", False)
    ticks = getattr(a, "ticks", None)
    out_dir = getattr(a, "out", None)
    json_out = getattr(a, "json_out", False)

    allowed = _AUDIT_MODE_ALLOWED[a.mode]
    disallowed = [flag for key, flag, is_set in _AUDIT_FLAG_SPECS if key not in allowed and is_set(a)]
    if disallowed:
        if a.mode == "all" and disallowed == ["--out"]:
            return _cli_err("mod audit all: --out is only supported for package mode", json_out)
        return _cli_err(f"mod audit {a.mode}: unsupported option(s) for {a.mode} mode: {', '.join(disallowed)}", json_out)

    if all_mods and prefix_only:
        return _cli_err(f"mod audit {a.mode}: --all-mods cannot be combined with --prefix-only", json_out)
    if ticks is not None and ticks < 1:
        return _cli_err(f"mod audit {a.mode}: --ticks must be a positive integer", json_out)
    if prefix is not None and not prefix:
        return _cli_err("mod audit: --prefix must not be empty", json_out)
    if verify_prefix and prefix is None:
        return _cli_err("mod audit: --verify-prefix requires --prefix", json_out)

    zip_path: str | None = None
    findings: list[audit.Finding] = []
    if a.mode == "package":
        try:
            findings, zip_path = audit.package_mod(a.dir, out_dir=out_dir, strict=a.strict)
        except OSError as exc:
            return _cli_err(f"mod audit package: {exc}", json_out)
    else:
        mods = _mods_from(a, json_out)
        if mods is None:
            return 2
        overrides = _settings_from(a, json_out)
        if overrides is None:
            return 2
        main_name = next(iter(mods))
        with_mods_map = {k: v for k, v in mods.items() if k != main_name}
        extra_dirs = list(with_mods_map.values())

        if a.mode == "static":
            try:
                findings = audit.audit_static(a.dir)
            except OSError as exc:
                return _cli_err(f"mod audit: {exc}", json_out)
        elif a.mode == "proto":
            need_baseline = (prefix is None) or verify_prefix
            load, baseline_dump, baseline_error = audit.load_audit_dumps(
                mods,
                main_name,
                overrides=overrides,
                factorio=a.factorio,
                disabled=_disabled(a),
                need_baseline=need_baseline,
            )
            if not load.ok:
                if json_out:
                    return _cli_err(f"data stage failed: {load.reason}", json_out, code=1)
                print(f"FAIL data stage: {', '.join(mods)} did not load: {load.reason}\n{load.tail(30)}")
                return 1
            findings = audit.audit_prototypes(
                load.dump,
                mods[main_name],
                prefix=prefix,
                baseline_dump=baseline_dump,
                mod_name=main_name,
                has_with_mods=bool(extra_dirs),
                baseline_error=baseline_error,
                extra_mod_dirs=extra_dirs,
            )
        elif a.mode == "engine":
            findings = audit.audit_engine(
                mods[main_name],
                prefix=prefix,
                with_mods=with_mods_map,
                overrides=overrides,
                factorio=a.factorio,
                disabled=_disabled(a),
                all_mods=all_mods,
                prefix_only_unused=prefix_only,
            )
        elif a.mode == "live":
            findings = audit.audit_live(
                mods[main_name],
                prefix=prefix,
                with_mods=with_mods_map,
                overrides=overrides,
                factorio=a.factorio,
                disabled=_disabled(a),
                ticks=130 if ticks is None else ticks,
            )
        elif a.mode == "all":
            try:
                findings = audit.audit_all(
                    mods[main_name],
                    prefix=prefix,
                    verify_prefix=verify_prefix,
                    with_mods=with_mods_map,
                    overrides=overrides,
                    factorio=a.factorio,
                    disabled=_disabled(a),
                    all_mods=all_mods,
                    prefix_only_unused=prefix_only,
                    ticks=130 if ticks is None else ticks,
                )
            except OSError as exc:
                return _cli_err(f"mod audit: {exc}", json_out)

    errors = sum(f.severity == "ERROR" for f in findings)
    warnings = sum(f.severity == "WARN" for f in findings)
    infos = sum(f.severity == "INFO" for f in findings)
    ok = not errors and not (a.strict and warnings)
    if getattr(a, "summary", None):
        _write_audit_summary(a.summary, a.mode, ok, errors, warnings, infos, findings, zip_path)
    if getattr(a, "sarif", None):
        _write_audit_sarif(a.sarif, a.mode, findings, a.dir)
    if json_out:
        payload = dict(ok=ok, mode=a.mode, errors=errors, warnings=warnings, infos=infos,
                       findings=[asdict(f) for f in findings])
        if a.mode == "package":
            payload["zip_path"] = zip_path
        print(json.dumps(payload))
    else:
        for finding in findings:
            print(finding.format())
        suffix = f", {infos} info" if infos else ""
        print(f"{a.mode} audit: {errors} errors, {warnings} warnings{suffix}")
    return int(not ok)


def register_mod_audit(msub) -> None:
    p = msub.add_parser(
        "audit",
        parents=[make_factorio_parent()],
        help="best-practices audit (all|static|proto|engine|live) and clean Mod Portal packaging",
    )
    common_mod_args(p)
    p.add_argument("mode", nargs="?", default="all", choices=["all", "static", "proto", "engine", "live", "package"],
                   help="audit mode (default: all = static + proto + engine + live)")
    p.add_argument("--prefix", help="prototype name prefix to audit (fast path; omit for baseline-diff ownership)")
    p.add_argument("--verify-prefix", action="store_true",
                   help="with --prefix in proto/all mode, also diff against baseline to flag unprefixed additions")
    p.add_argument("--all-mods", action="store_true",
                   help="engine/all mode: include vanilla/dependency tile, mipmap, and locale warnings")
    p.add_argument("--prefix-only", action="store_true",
                   help="engine/all mode: only report unused prototype properties matching --prefix / owned prototypes")
    p.add_argument("--ticks", type=int, default=None,
                   help="live/all mode: simulation ticks for consistency benchmark and player GUI probe (default: 130)")
    p.add_argument("--out", "--out-dir", dest="out", metavar="DIR",
                   help="package mode: output directory for <name>_<version>.zip (default: <mod-parent>/dist)")
    p.add_argument("--summary", metavar="FILE",
                   help="append a markdown findings summary table here (e.g. $GITHUB_STEP_SUMMARY)")
    p.add_argument("--sarif", metavar="FILE",
                   help="write SARIF 2.1.0 findings report here (for GitHub Code Scanning)")
    p.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p.add_argument("--json", dest="json_out", action="store_true", help="machine-readable JSON output")
    p.set_defaults(fn=cmd_mod_audit)
