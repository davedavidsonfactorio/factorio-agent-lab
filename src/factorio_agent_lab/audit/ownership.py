"""Prototype ownership resolution (baseline diff, prefix, and companion-mod inference)."""
from dataclasses import dataclass, field

from .. import own_mod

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
