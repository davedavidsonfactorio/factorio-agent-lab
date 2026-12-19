"""Factorio changelog.txt strict format validator."""
import re

from .core import Finding, _SEMVER_RE

_CHANGELOG_SEP = "-" * 99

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
