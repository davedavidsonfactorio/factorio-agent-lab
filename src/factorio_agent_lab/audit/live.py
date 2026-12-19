"""Live player-present GUI, translation, consistency, and save/load audit."""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from .. import common
from .. import own_mod
from .. import test_runner
from .. import validator

from .core import Finding, _apply_settings_mods, _qualify_inferred_findings, load_audit_dumps
from .ownership import PrototypeOwnership, resolve_prototype_ownership


def _pkg_attr(name: str, default):
    pkg = sys.modules.get(__package__)
    return getattr(pkg, name, default) if pkg is not None else default


_PROBE_CONTROL_LUA_BODY = r"""
local GUI_ROOTS = {"top", "left", "center", "goal", "screen", "relative"}
local pending_translations = {}
local missing_translations = {}
local total_requested = 0
local received = 0
local started = false
local start_tick = 0
local init_roots = {}
local init_nodes = 0

local function walk_gui(el)
  if not el or not el.valid then return false, 0 end
  local count = 1
  for _, ch in ipairs(el.children) do
    local ok, sub = walk_gui(ch)
    if not ok then return false, 0 end
    count = count + sub
  end
  return true, count
end

local function scan_gui(p)
  local roots = {}
  local nodes = 0
  for _, root_name in ipairs(GUI_ROOTS) do
    local root = p.gui[root_name]
    if root and root.valid then
      for _, ch in ipairs(root.children) do
        roots[#roots + 1] = root_name .. "." .. (ch.name ~= "" and ch.name or ch.type)
        local ok, sub = walk_gui(ch)
        if not ok then
          return false, root_name, roots, nodes
        end
        nodes = nodes + sub
      end
    end
  end
  return true, nil, roots, nodes
end

local function owns_proto(cat, name)
  if PREFIX ~= nil then
    return string.sub(name, 1, #PREFIX) == PREFIX
  end
  if OWNED ~= nil then
    local bucket = OWNED[cat]
    return bucket ~= nil and bucket[name] == true
  end
  return false
end

script.on_event(defines.events.on_string_translated, function(e)
  if pending_translations[e.id] then
    pending_translations[e.id] = nil
    received = received + 1
    if not e.translated then
      missing_translations[#missing_translations + 1] = serpent.line(e.localised_string)
    end
  end
end)

script.on_event(defines.events.on_tick, function()
  local p = game.players[1]
  if not started then
    if not p or not p.valid then
      if game.tick >= 5 then
        log("LAB-AUDIT FAIL no_player")
        script.finish_test(false)
      end
      return
    end
    started = true
    start_tick = game.tick
    local ok, bad_root, roots, nodes = scan_gui(p)
    if not ok then
      log("LAB-AUDIT FAIL invalid_gui_element " .. tostring(bad_root))
      script.finish_test(false)
      return
    end
    init_roots = roots
    init_nodes = nodes
    local reqs = {}
    for _, cat in ipairs({"item", "fluid", "entity", "recipe", "technology", "tile"}) do
      for name, proto in pairs(prototypes[cat]) do
        if not proto.hidden and owns_proto(cat, name) then
          reqs[#reqs + 1] = proto.localised_name
        end
      end
    end
    total_requested = #reqs
    if total_requested > 0 then
      local ids = p.request_translations(reqs)
      if ids then
        for _, id in ipairs(ids) do pending_translations[id] = true end
      end
    end
    return
  end

  local elapsed = game.tick - start_tick
  if elapsed >= TICKS_TARGET and (received >= total_requested or elapsed >= TICKS_TARGET + 60) then
    local ok, bad_root, final_roots, final_nodes = scan_gui(p)
    if not ok then
      log("LAB-AUDIT FAIL invalid_gui_after_ticks " .. tostring(bad_root))
      script.finish_test(false)
      return
    end
    game.check_consistency()
    log(string.format(
      "LAB-AUDIT SUMMARY gui_before=%s(%d) gui_after=%s(%d) translations=%d/%d missing=%d tick=%d",
      table.concat(init_roots, ","), init_nodes,
      table.concat(final_roots, ","), final_nodes,
      received, total_requested, #missing_translations, game.tick
    ))
    if received < total_requested then
      log(string.format("LAB-AUDIT FAIL incomplete_translations %d/%d", received, total_requested))
    end
    for _, m in ipairs(missing_translations) do
      log("LAB-AUDIT MISSING-LOCALE " .. m)
    end
    script.finish_test(#missing_translations == 0 and received >= total_requested)
  end
end)
"""


_PROBE_LOG_RE = re.compile(
    r"^\s*\d+\.\d+\s+Script @__"
    + re.escape(common.AUDIT_PROBE_MOD_NAME)
    + r"__/control\.lua:\d+:\s+LAB-AUDIT\s+(SUMMARY|FAIL|MISSING-LOCALE)\s+(.*)$"
)


def _owned_sets_for_probe(ownership: PrototypeOwnership | None) -> dict[str, dict[str, bool]] | None:
    if ownership is None or ownership.mode == "uncertain":
        return None
    item_types, entity_types = validator.derive_proto_categories()
    out: dict[str, dict[str, bool]] = {}
    for cat in ("recipe", "fluid", "tile", "technology"):
        names = ownership.added.get(cat, ())
        if names:
            out[cat] = {n: True for n in sorted(names)}
    item_names = sorted(set().union(*(ownership.added.get(it, set()) for it in item_types)))
    if item_names:
        out["item"] = {n: True for n in item_names}
    entity_names = sorted(set().union(*(ownership.added.get(et, set()) for et in entity_types)))
    if entity_names:
        out["entity"] = {n: True for n in entity_names}
    return out


def parse_live_probe_log(rc: int, log_text: str, mod_name: str) -> list[Finding]:
    """Parse log output emitted by the ephemeral `agent-lab-audit-probe` `--test-save` run."""
    findings: list[Finding] = []
    if rc == -1 and "TIMEOUT after" in log_text:
        tail = "\n".join(log_text.splitlines()[-20:])
        return [Finding("ERROR", "live-timeout", mod_name, f"Factorio live probe timed out:\n{tail}")]

    log_only = test_runner._logfile_part(log_text)
    summary_text: str | None = None
    has_reported_error = False
    for line in log_only.splitlines():
        m = _PROBE_LOG_RE.match(line)
        if not m:
            continue
        kind, payload = m.group(1), m.group(2).strip()
        if kind == "MISSING-LOCALE":
            findings.append(Finding("ERROR", "live-untranslated", mod_name, f"runtime translation missing for {payload}"))
            has_reported_error = True
        elif kind == "FAIL":
            findings.append(Finding("ERROR", "live-player-gui", mod_name, payload))
            has_reported_error = True
        elif kind == "SUMMARY":
            summary_text = payload

    saw_summary = summary_text is not None
    passed_line = test_runner._PASSED.search(log_only) is not None
    run_passed = rc == 0 and passed_line and saw_summary and not has_reported_error
    if saw_summary:
        label = "player+GUI+config_changed PASS" if run_passed else "player+GUI+config_changed snapshot"
        findings.insert(0, Finding("INFO", "live-player-gui", mod_name, f"{label} ({summary_text})"))

    if not saw_summary or (rc == 0 and not passed_line) or (rc != 0 and not has_reported_error):
        first_err = test_runner._first_error(log_text)
        err_lines = [ln for ln in log_only.splitlines() if "Error" in ln or "LAB-AUDIT" in ln][-15:]
        detail = first_err or ("\n".join(err_lines) if err_lines else log_text[-1200:])
        findings.append(
            Finding(
                "ERROR",
                "live-player-gui",
                mod_name,
                f"--test-save exited {rc} (summary={saw_summary}, passed={passed_line}):\n{detail}",
            )
        )
    return findings


def _make_probe_mod(out_root: str, depends: list[str], prefix: str | None,
                    owned_map: dict[str, dict[str, bool]] | None, ticks: int) -> str:
    probe_dir = os.path.join(out_root, common.AUDIT_PROBE_MOD_NAME)
    if os.path.exists(probe_dir):
        shutil.rmtree(probe_dir)
    os.makedirs(probe_dir)
    with open(os.path.join(probe_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "name": common.AUDIT_PROBE_MOD_NAME,
                "version": "0.0.1",
                "title": "Factorio Agent Lab: audit probe",
                "author": "factorio-agent-lab",
                "factorio_version": "2.1",
                "dependencies": ["base >= 2.1", *depends],
            },
            f,
            indent=2,
        )
    header = (
        f"local PREFIX = {own_mod.to_lua(prefix)}\n"
        f"local OWNED = {own_mod.to_lua(owned_map)}\n"
        f"local TICKS_TARGET = {int(ticks)}\n"
    )
    with open(os.path.join(probe_dir, "control.lua"), "w", encoding="utf-8", newline="\n") as f:
        f.write(header + _PROBE_CONTROL_LUA_BODY)
    return probe_dir


def audit_live(
    mod_dir: str | Path,
    *,
    prefix: str | None = None,
    with_mods: dict[str, str] | None = None,
    overrides: dict | None = None,
    factorio: str | None = None,
    disabled: list[str] | None = None,
    ticks: int = 130,
    timeout: int = 120,
    ownership: PrototypeOwnership | None = None,
) -> list[Finding]:
    """Run live Freeplay --create -> --benchmark-consistency -> config-changed player-GUI & translation probe."""
    if prefix is not None and not prefix:
        raise ValueError("prefix must be a non-empty string")
    if not isinstance(ticks, int) or isinstance(ticks, bool) or ticks < 1:
        raise ValueError(f"ticks must be a positive integer, got {ticks!r}")
    try:
        info = validator.read_info(str(mod_dir))
    except (FileNotFoundError, ValueError, OSError) as exc:
        return [Finding("ERROR", "info-json", str(mod_dir), str(exc))]
    mod_name = info["name"]
    mods: dict[str, str] = {mod_name: str(mod_dir), **(with_mods or {})}

    findings: list[Finding] = []
    if ownership is None and prefix is None:
        load, baseline_dump, baseline_error = _pkg_attr("load_audit_dumps", load_audit_dumps)(
            mods,
            mod_name,
            overrides=overrides,
            factorio=factorio,
            disabled=disabled,
            need_baseline=True,
        )
        if not load.ok:
            return [Finding("ERROR", "live-create", mod_name, f"data stage failed: {load.reason}\n{load.tail(25)}")]
        ownership = _pkg_attr("resolve_prototype_ownership", resolve_prototype_ownership)(
            load.dump,
            baseline_dump=baseline_dump,
            has_with_mods=bool(with_mods),
            baseline_error=baseline_error,
        )
    if prefix is None and ownership is not None:
        if ownership.mode == "uncertain":
            findings.append(
                Finding(
                    "WARN",
                    "ownership-uncertain",
                    mod_name,
                    ownership.reason,
                    "live translation requests were skipped; pass --prefix P to check runtime translations",
                )
            )
        elif ownership.mode == "inferred":
            findings.append(
                Finding(
                    "INFO",
                    "ownership-inferred",
                    mod_name,
                    f"inferred ownership with companion mod(s): {ownership.added_count} target-dependent addition(s), "
                    f"{ownership.modified_count} modified pre-existing prototype(s) ({ownership.reason})",
                )
            )

    work = tempfile.mkdtemp(prefix="lab-audit-live-")
    try:
        run_mods = _apply_settings_mods(mods, overrides, work)
        with test_runner.Instance(run_mods, factorio=factorio, disabled=disabled) as inst:
            save_zip = os.path.join(inst.work, "audit-save.zip")

            # Step 1: --create (tests clean Freeplay on_init + worldgen + storage serialization)
            rc_create, log_create = inst.run(["--create", save_zip], timeout=timeout)
            if rc_create == -1 and "TIMEOUT after" in log_create:
                findings.append(Finding("ERROR", "live-timeout", mod_name, f"--create timed out after {timeout}s"))
                return findings
            if rc_create != 0 or not os.path.exists(save_zip):
                detail = test_runner._first_error(log_create) or log_create[-1500:]
                findings.append(Finding("ERROR", "live-create", mod_name, f"--create failed (rc={rc_create}):\n{detail}"))
                return findings

            # Step 2: --benchmark --benchmark-consistency (tests on_load + C++ consistency + baseline ms/tick)
            rc_bench, log_bench = inst.run(
                ["--benchmark", save_zip, "--benchmark-ticks", str(ticks), "--benchmark-consistency"],
                timeout=timeout,
            )
            if rc_bench == -1 and "TIMEOUT after" in log_bench:
                findings.append(Finding("ERROR", "live-timeout", mod_name, f"--benchmark-consistency timed out after {timeout}s"))
                return findings
            if rc_bench != 0:
                detail = test_runner._first_error(log_bench) or log_bench[-1500:]
                findings.append(Finding("ERROR", "live-consistency", mod_name, f"--benchmark-consistency failed (rc={rc_bench}):\n{detail}"))
                return findings
            m_avg = re.search(r"avg:\s*([0-9.]+)\s*ms", log_bench)
            avg_txt = f" (avg {m_avg.group(1)} ms/tick)" if m_avg else ""
            findings.append(
                Finding("INFO", "live-benchmark", mod_name, f"save/load + {ticks}-tick consistency PASS{avg_txt}")
            )

            # Step 3: Add ephemeral agent-lab-audit-probe -> triggers on_configuration_changed + player GUI + translations
            owned_map = None if prefix is not None else _owned_sets_for_probe(ownership)
            probe_dir = _make_probe_mod(work, list(run_mods), prefix, owned_map, ticks)
            inst.swap_mod(common.AUDIT_PROBE_MOD_NAME, probe_dir)
            inst.set_enabled({**{m: True for m in run_mods}, common.AUDIT_PROBE_MOD_NAME: True}, disabled)

            rc_live, log_live = inst.run(
                ["--test-save", save_zip, "--test-ticks", str(ticks + 120)],
                timeout=timeout,
            )
            probe_findings = parse_live_probe_log(rc_live, log_live, mod_name)
            if ownership is not None and ownership.mode == "inferred" and prefix is None:
                probe_findings = _qualify_inferred_findings(probe_findings)
            findings.extend(probe_findings)
            return findings
    finally:
        shutil.rmtree(work, ignore_errors=True)
