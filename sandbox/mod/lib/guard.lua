-- Prototype isolation guard for the anthology host mod (data stage, Lua 5.2).
--
-- Every scenario shares one mod, so a scenario's prototypes.lua may only ADD prototypes:
--   * no existing data.raw entry may be changed or removed (vanilla or another scenario's),
--   * every new prototype name starts with "<slug>-",
--   * every "__factorio-agent-lab__/" path inside a new prototype points into scenarios/<slug>/,
--   * new recipes start disabled (the scenario enables them at runtime), nothing autoplaces,
--   * no prototype types that change every game (technologies, map presets, noise, planets...).
-- A violation raises an error, so Factorio refuses to load: locally, in CI and for players.
--
-- Pure functions take `raw` explicitly so tests/lua/test_guard.lua can run them outside Factorio.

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
  ["surface"] = true,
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
}
-- informational copy for tools and tests; the checks read the local table
guard.FORBIDDEN_TYPES = {}
for k, v in pairs(FORBIDDEN_TYPES) do guard.FORBIDDEN_TYPES[k] = v end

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
    local keys = {}
    for k in pairs(v) do keys[#keys + 1] = k end
    table.sort(keys, key_less)
    buf[#buf + 1] = "{"
    for i = 1, #keys do
      local k = keys[i]
      write(k, buf, seen)
      buf[#buf + 1] = "="
      write(v[k], buf, seen)
      buf[#buf + 1] = ","
    end
    buf[#buf + 1] = "}"
    seen[v] = nil
  elseif t == "string" then
    buf[#buf + 1] = string.format("%q", v)
  elseif t == "number" then
    buf[#buf + 1] = string.format("%.17g", v)
  else
    buf[#buf + 1] = t .. ":" .. tostring(v)
  end
end

-- Deterministic serialization: sorted keys, exact numbers, cycle guard.
local function serialize(v)
  local buf = {}
  write(v, buf, {})
  return table.concat(buf)
end
guard.serialize = serialize

-- { [type] = { [name] = serialized } } for everything in raw.
local function snapshot(raw)
  local snap = {}
  for ptype, protos in pairs(raw) do
    local s = {}
    if type(protos) == "table" then
      for name, proto in pairs(protos) do s[name] = serialize(proto) end
    end
    snap[ptype] = s
  end
  return snap
end
guard.snapshot = snapshot

-- Record prototypes added since `snap` was taken (after a passing check), so the snapshot can roll on
-- to the next scenario without re-serializing everything that is already known to be unchanged.
local function extend(snap, raw)
  for ptype, protos in pairs(raw) do
    if type(protos) == "table" then
      local s = snap[ptype]
      if not s then
        s = {}
        snap[ptype] = s
      end
      for name, proto in pairs(protos) do
        if s[name] == nil then s[name] = serialize(proto) end
      end
    end
  end
end
guard.extend = extend

local function collect_paths(v, out, seen)
  local t = type(v)
  if t == "string" then
    if string.find(v, MOD_PATH, 1, true) then out[#out + 1] = v end
  elseif t == "table" and not seen[v] then
    seen[v] = true
    for k, x in pairs(v) do
      collect_paths(k, out, seen)
      collect_paths(x, out, seen)
    end
  end
end

local function sorted(list)
  table.sort(list)
  return list
end

-- Returns a sorted list of human-readable violations (empty when the scenario only added prototypes).
local function check(slug, before, raw)
  local problems = {}
  local prefix = slug .. "-"
  local own_dir = MOD_PATH .. "scenarios/" .. slug .. "/"

  for ptype, names in pairs(before) do
    local now = raw[ptype]
    for name, ser in pairs(names) do
      local proto = type(now) == "table" and now[name] or nil
      if proto == nil then
        problems[#problems + 1] = "removed existing prototype " .. ptype .. "/" .. tostring(name)
      elseif serialize(proto) ~= ser then
        problems[#problems + 1] = "modified existing prototype " .. ptype .. "/" .. tostring(name)
      end
    end
  end

  for ptype, protos in pairs(raw) do
    local old = before[ptype] or {}
    if type(protos) == "table" then
      for name, proto in pairs(protos) do
        if old[name] == nil then
          local id = ptype .. "/" .. tostring(name)
          if type(name) ~= "string" or string.sub(name, 1, #prefix) ~= prefix then
            problems[#problems + 1] = "new prototype " .. id .. " must be named '" .. prefix .. "*'"
          end
          if FORBIDDEN_TYPES[ptype] then
            problems[#problems + 1] = "new prototype " .. id .. " has a type scenarios may not add"
          end
          if type(proto) == "table" then
            if ptype == "recipe" and proto.enabled ~= false then
              problems[#problems + 1] = "new recipe " .. id .. " must set enabled = false (enable it in control.lua)"
            end
            if proto.autoplace ~= nil then
              problems[#problems + 1] = "new prototype " .. id .. " may not autoplace"
            end
            local paths = {}
            collect_paths(proto, paths, {})
            for _, p in ipairs(paths) do
              if string.sub(p, 1, #own_dir) ~= own_dir or string.find(p, "..", 1, true) then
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
-- that overwrites fields of this module cannot weaken its own check.
function guard.load(slug, loader, raw, before)
  raw = raw or data.raw
  before = before or snapshot(raw)
  loader()
  local problems = check(slug, before, raw)
  if #problems > 0 then
    error("[factorio-agent-lab] isolation violation in " .. slug .. ":\n  " .. table.concat(problems, "\n  "))
  end
  extend(before, raw)
  return before
end

return guard
