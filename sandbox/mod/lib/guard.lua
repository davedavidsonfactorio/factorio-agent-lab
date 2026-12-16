-- Prototype isolation guard for the anthology host mod (data stage, Lua 5.2).
--
-- Every scenario shares one mod, so a scenario's prototypes.lua may only ADD prototypes:
--   * no existing data.raw entry may be changed or removed (vanilla or another scenario's),
--   * every new prototype name starts with "<slug>-" and matches proto.name,
--   * every "__factorio-agent-lab__/" path inside a new prototype points into scenarios/<slug>/,
--   * new recipes start disabled (the scenario enables them at runtime), nothing autoplaces,
--   * no prototype types that change every game (technologies, achievements, map presets, fonts, planets...),
--   * no metatables on data.raw or prototype tables, and no replacing data.raw.
-- A violation raises an error, so Factorio refuses to load: locally, in CI and for players.
--
-- Threat model: catches mistakes and casual same-state bypasses; maintainer code review of contributor
-- Lua remains required because all prototypes.lua files run in the same Lua state.
-- Pure functions take `raw` explicitly so tests/lua/test_guard.lua can run them outside Factorio.

-- Capture stdlib functions at load time (must be required before any scenario code) so shadowing
-- globals or patching string metatables cannot weaken checks. Never use string method syntax.
local next = next
local rawget = rawget
local rawequal = rawequal
local getmetatable = getmetatable
local type = type
local tostring = tostring
local error = error
local tsort = table.sort
local tconcat = table.concat
local sfind = string.find
local ssub = string.sub
local sformat = string.format

local guard = {}

local MOD_PATH = "__factorio-agent-lab__/"
guard.MOD_PATH = MOD_PATH -- informational copy; the checks use the local

local FORBIDDEN_TYPES = {
  ["technology"] = true,
  ["map-gen-presets"] = true,
  ["map-settings"] = true,
  ["noise-expression"] = true,
  ["noise-function"] = true,
  ["autoplace-control"] = true,
  ["planet"] = true,
  ["space-location"] = true,
  ["space-connection"] = true,
  ["surface"] = true,
  ["surface-property"] = true,
  ["airborne-pollutant"] = true,
  ["quality"] = true,
  ["collision-layer"] = true,
  ["utility-constants"] = true,
  ["utility-sprites"] = true,
  ["utility-sounds"] = true,
  ["gui-style"] = true,
  ["shortcut"] = true,
  ["custom-input"] = true,
  ["tips-and-tricks-item"] = true,
  ["tips-and-tricks-item-category"] = true,
  ["ambient-sound"] = true,
  ["item-group"] = true,
  ["achievement"] = true,
  ["tutorial"] = true,
  ["font"] = true,
  ["mouse-cursor"] = true,
  ["editor-controller"] = true,
  ["god-controller"] = true,
  ["remote-controller"] = true,
  ["spectator-controller"] = true,
}
-- informational copy for tools and tests; the checks read the local table
guard.FORBIDDEN_TYPES = {}
for k, v in next, FORBIDDEN_TYPES do guard.FORBIDDEN_TYPES[k] = v end

local function is_forbidden_type(ptype)
  if FORBIDDEN_TYPES[ptype] then return true end
  if type(ptype) == "string" and #ptype >= 12 and ssub(ptype, -12) == "-achievement" then
    return true
  end
  return false
end

local function key_less(a, b)
  local ta, tb = type(a), type(b)
  if ta ~= tb then return ta < tb end
  if ta == "number" or ta == "string" then return a < b end
  return tostring(a) < tostring(b)
end

local function write(v, buf, seen)
  local t = type(v)
  if t == "table" then
    if seen[v] then
      buf[#buf + 1] = "<cycle>"
      return
    end
    seen[v] = true
    if getmetatable(v) ~= nil then buf[#buf + 1] = "<mt>" end -- a metatable added later reads as a change
    local keys = {}
    for k in next, v do keys[#keys + 1] = k end
    tsort(keys, key_less)
    buf[#buf + 1] = "{"
    for i = 1, #keys do
      local k = keys[i]
      write(k, buf, seen)
      buf[#buf + 1] = "="
      write(rawget(v, k), buf, seen)
      buf[#buf + 1] = ","
    end
    buf[#buf + 1] = "}"
    seen[v] = nil
  elseif t == "string" then
    buf[#buf + 1] = sformat("%q", v)
  elseif t == "number" then
    buf[#buf + 1] = sformat("%.17g", v)
  else
    buf[#buf + 1] = t .. ":" .. tostring(v)
  end
end

-- Deterministic serialization: sorted keys, exact numbers, raw table traversal, cycle guard.
local function serialize(v)
  local buf = {}
  write(v, buf, {})
  return tconcat(buf)
end
guard.serialize = serialize

-- { [type] = { [name] = serialized } } for everything in raw.
local function snapshot(raw)
  local snap = {}
  for ptype, protos in next, raw do
    local s = {}
    if type(protos) == "table" then
      for name, proto in next, protos do s[name] = serialize(proto) end
    end
    snap[ptype] = s
  end
  return snap
end
guard.snapshot = snapshot

-- Record prototypes added since `snap` was taken (after a passing check), so the snapshot can roll on
-- to the next scenario without re-serializing everything that is already known to be unchanged.
local function extend(snap, raw)
  for ptype, protos in next, raw do
    if type(protos) == "table" then
      local s = snap[ptype]
      if not s then
        s = {}
        snap[ptype] = s
      end
      for name, proto in next, protos do
        if s[name] == nil then s[name] = serialize(proto) end
      end
    end
  end
end
guard.extend = extend

local function has_metatable(v, seen)
  if type(v) ~= "table" or seen[v] then return false end
  if getmetatable(v) ~= nil then return true end
  seen[v] = true
  for k, x in next, v do
    if has_metatable(k, seen) or has_metatable(x, seen) then return true end
  end
  return false
end

local function collect_paths(v, out, seen)
  local t = type(v)
  if t == "string" then
    if sfind(v, MOD_PATH, 1, true) then out[#out + 1] = v end
  elseif t == "table" and not seen[v] then
    seen[v] = true
    for k, x in next, v do
      collect_paths(k, out, seen)
      collect_paths(x, out, seen)
    end
  end
end

local function sorted(list)
  tsort(list)
  return list
end

-- Returns a sorted list of human-readable violations (empty when the scenario only added prototypes).
local function check(slug, before, raw)
  local problems = {}
  local prefix = slug .. "-"
  local own_dir = MOD_PATH .. "scenarios/" .. slug .. "/"

  if getmetatable(raw) ~= nil then
    problems[#problems + 1] = "data.raw may not have a metatable"
  end

  for ptype, names in next, before do
    local now = rawget(raw, ptype)
    if type(now) == "table" and getmetatable(now) ~= nil then
      problems[#problems + 1] = "data.raw[" .. tostring(ptype) .. "] may not have a metatable"
    end
    for name, ser in next, names do
      local proto = type(now) == "table" and rawget(now, name) or nil
      if proto == nil then
        problems[#problems + 1] = "removed existing prototype " .. tostring(ptype) .. "/" .. tostring(name)
      elseif serialize(proto) ~= ser then
        problems[#problems + 1] = "modified existing prototype " .. tostring(ptype) .. "/" .. tostring(name)
      end
    end
  end

  for ptype, protos in next, raw do
    local old = before[ptype] or {}
    if type(protos) == "table" then
      if before[ptype] == nil and getmetatable(protos) ~= nil then
        problems[#problems + 1] = "data.raw[" .. tostring(ptype) .. "] may not have a metatable"
      end
      for name, proto in next, protos do
        if old[name] == nil then
          local id = tostring(ptype) .. "/" .. tostring(name)
          if type(name) ~= "string" or ssub(name, 1, #prefix) ~= prefix then
            problems[#problems + 1] = "new prototype " .. id .. " must be named '" .. prefix .. "*'"
          end
          if is_forbidden_type(ptype) then
            problems[#problems + 1] = "new prototype " .. id .. " has a type scenarios may not add"
          end
          if type(proto) == "table" then
            if has_metatable(proto, {}) then
              problems[#problems + 1] = "new prototype " .. id .. " may not use a metatable"
            end
            local pname = rawget(proto, "name")
            if pname ~= nil and pname ~= name then
              problems[#problems + 1] = "new prototype " .. id .. " has mismatched proto.name '" .. tostring(pname) .. "'"
            end
            local ptype_field = rawget(proto, "type")
            if ptype_field ~= nil and ptype_field ~= ptype then
              problems[#problems + 1] = "new prototype " .. id .. " has mismatched proto.type '" .. tostring(ptype_field) .. "'"
            end
            if ptype == "recipe" and rawget(proto, "enabled") ~= false then
              problems[#problems + 1] = "new recipe " .. id .. " must set enabled = false (enable it in control.lua)"
            end
            if rawget(proto, "autoplace") ~= nil then
              problems[#problems + 1] = "new prototype " .. id .. " may not autoplace"
            end
            local paths = {}
            collect_paths(proto, paths, {})
            for i = 1, #paths do
              local p = paths[i]
              if ssub(p, 1, #own_dir) ~= own_dir or sfind(p, "..", 1, true) or sfind(p, "\\", 1, true) then
                problems[#problems + 1] = "new prototype " .. id .. " references '" .. p .. "' outside " .. own_dir
              end
            end
          end
        end
      end
    end
  end
  return sorted(problems)
end
guard.check = check

-- Data-stage entry point: run the scenario's loader, verify against `before` (a snapshot; taken now when
-- nil), raise on violations, then roll the snapshot forward. Uses local functions only, so a scenario
-- that overwrites globals or fields of this module cannot weaken its own check.
function guard.load(slug, loader, raw, before)
  local check_global_raw = (raw == nil)
  local data_tbl = check_global_raw and data or nil
  raw = raw or (data_tbl and rawget(data_tbl, "raw"))
  before = before or snapshot(raw)
  loader()
  if check_global_raw and (not rawequal(data, data_tbl) or not rawequal(rawget(data_tbl, "raw"), raw)) then
    error("[factorio-agent-lab] isolation violation in " .. slug .. ":\n  replaced data.raw")
  end
  local problems = check(slug, before, raw)
  if #problems > 0 then
    error("[factorio-agent-lab] isolation violation in " .. slug .. ":\n  " .. tconcat(problems, "\n  "))
  end
  extend(before, raw)
  return before
end

return guard
