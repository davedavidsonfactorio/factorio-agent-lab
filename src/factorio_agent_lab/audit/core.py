"""Shared audit types, suppression helpers, dump loading, and ownership-qualification utilities."""
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .. import common
from .. import own_mod
from .. import test_runner
from .. import validator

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


_SEMVER_RE = re.compile(r"^([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})$")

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
