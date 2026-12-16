-- Pure-Lua tests for sandbox/mod/lib/guard.lua. Run: lua tests/lua/test_guard.lua (Lua 5.2+).
package.path = "sandbox/mod/?.lua;" .. package.path
local guard = require("lib.guard")
local guard_check, guard_snapshot = guard.check, guard.snapshot -- tamper tests below overwrite the fields

local failed = 0
local function check(name, cond)
  if cond then print("ok   " .. name) else print("FAIL " .. name); failed = failed + 1 end
end

local function deepcopy(t)
  if type(t) ~= "table" then return t end
  local c = {}
  for k, v in pairs(t) do c[k] = deepcopy(v) end
  return c
end

local function raw()
  return {
    item = {
      ["iron-plate"] = { type = "item", name = "iron-plate", stack_size = 100, icon = "__base__/graphics/icons/iron-plate.png" },
    },
    recipe = {
      ["iron-gear-wheel"] = { type = "recipe", name = "iron-gear-wheel", ingredients = { { type = "item", name = "iron-plate", amount = 2 } } },
    },
  }
end

local function violations(slug, mutate)
  local r = raw()
  local before = guard_snapshot(r)
  mutate(r)
  return guard_check(slug, before, r)
end

-- serializer
local a = { z = 1, a = { 1, 2, { x = "y" } }, [3] = true, b = 0.1 }
local b = { b = 0.1, [3] = true, a = { 1, 2, { x = "y" } }, z = 1 }
check("serialize is order independent", guard.serialize(a) == guard.serialize(b))
check("serialize sees nested change", guard.serialize(a) ~= guard.serialize({ z = 1, a = { 1, 2, { x = "Y" } }, [3] = true, b = 0.1 }))
check("serialize keeps number precision", guard.serialize({ 0.1 }) ~= guard.serialize({ 0.1000000001 }))
check("serialize tells string from number", guard.serialize({ "1" }) ~= guard.serialize({ 1 }))
local cyc = { name = "c" }
cyc.self = cyc
check("serialize survives cycles", guard.serialize(cyc):find("<cycle>", 1, true) ~= nil)
local shared = { 1 }
check("shared non-cyclic tables are not cycles", guard.serialize({ shared, shared }):find("<cycle>", 1, true) == nil)

-- good additions
check("clean addition passes", #violations("demo", function(r)
  r.item["demo-crate"] = { type = "item", name = "demo-crate", icon = "__factorio-agent-lab__/scenarios/demo/graphics/i.png" }
  r.recipe["demo-crate"] = { type = "recipe", name = "demo-crate", enabled = false }
end) == 0)
check("deepcopy of vanilla under new name passes", #violations("demo", function(r)
  local c = deepcopy(r.item["iron-plate"]); c.name = "demo-plate"; r.item["demo-plate"] = c
end) == 0)

-- bypass attempts
check("nested vanilla mutation caught", #violations("demo", function(r)
  r.recipe["iron-gear-wheel"].ingredients[1].amount = 1
end) == 1)
check("vanilla removal caught", #violations("demo", function(r) r.item["iron-plate"] = nil end) == 1)
check("whole type table replaced caught", #violations("demo", function(r) r.item = {} end) == 1)
check("unprefixed name caught", #violations("demo", function(r) r.item["foo"] = { type = "item", name = "foo" } end) == 1)
check("other scenario prefix caught", #violations("demo", function(r) r.item["other-x"] = { type = "item", name = "other-x" } end) == 1)
check("prefix needs the dash", #violations("demo", function(r) r.item["demox"] = { type = "item", name = "demox" } end) == 1)
check("path into other scenario caught", #violations("demo", function(r)
  r.item["demo-x"] = { type = "item", name = "demo-x", icon = "__factorio-agent-lab__/scenarios/other/graphics/i.png" }
end) == 1)
check("path outside scenarios caught", #violations("demo", function(r)
  r.item["demo-x"] = { type = "item", name = "demo-x", pictures = { { filename = "__factorio-agent-lab__/lib/x.png" } } }
end) == 1)
check("enabled recipe caught", #violations("demo", function(r) r.recipe["demo-r"] = { type = "recipe", name = "demo-r" } end) == 1)
check("autoplace caught", #violations("demo", function(r)
  r.resource = { ["demo-ore"] = { type = "resource", name = "demo-ore", autoplace = {} } }
end) == 1)
check("technology caught", #violations("demo", function(r)
  r.technology = { ["demo-tech"] = { type = "technology", name = "demo-tech" } }
end) == 1)

check("path traversal caught", #violations("demo", function(r)
  r.item["demo-x"] = { type = "item", name = "demo-x", icon = "__factorio-agent-lab__/scenarios/demo/../other/graphics/i.png" }
end) == 1)
for _, ptype in ipairs({ "shortcut", "custom-input", "tips-and-tricks-item", "ambient-sound", "item-group" }) do
  check(ptype .. " caught", #violations("demo", function(r)
    r[ptype] = { ["demo-y"] = { type = ptype, name = "demo-y" } }
  end) == 1)
end

-- rolling snapshot: extend() records new prototypes so the next scenario is checked against them
local rr = raw()
local snap = guard.snapshot(rr)
guard.load("demo", function() rr.item["demo-a"] = { type = "item", name = "demo-a" } end, rr, snap)
check("extend records additions", snap.item["demo-a"] ~= nil)
local ok2 = pcall(guard.load, "next", function() rr.item["demo-a"].stack_size = 5 end, rr, snap)
check("later scenario cannot mutate earlier one", not ok2)

-- a scenario replacing guard functions must not weaken the running check
local rt = raw()
local okt = pcall(guard.load, "demo", function()
  guard.check = function() return {} end
  rt.item["iron-plate"].stack_size = 1
end, rt)
check("tampering with guard table does not bypass", not okt)

local rf = raw()
local okf = pcall(guard.load, "demo", function()
  guard.FORBIDDEN_TYPES.technology = nil
  rf.technology = { ["demo-tech"] = { type = "technology", name = "demo-tech" } }
end, rf)
check("clearing FORBIDDEN_TYPES does not bypass", not okf)
local rm = raw()
local okm = pcall(guard.load, "demo", function()
  guard.MOD_PATH = "__no-such-mod__/"
  rm.item["demo-z"] = { type = "item", name = "demo-z", icon = "__factorio-agent-lab__/scenarios/other/i.png" }
end, rm)
check("changing MOD_PATH does not bypass", not okm)

local ok, err = pcall(guard.load, "demo", function() end, raw())
check("load passes when nothing changes", ok)
local r = raw()
ok, err = pcall(guard.load, "demo", function() r.item["iron-plate"].stack_size = 1 end, r)
check("load raises on violation", not ok and tostring(err):find("isolation violation in demo", 1, true) ~= nil)


-- same-state bypasses: metatables, string metatable, stdlib shadowing, proto.name mismatch, backslash, achievements
check("mismatched proto.name caught", #violations("demo", function(r)
  r.item["demo-spoof"] = { type = "item", name = "iron-plate" }
end) >= 1)

check("backslash in mod path caught", #violations("demo", function(r)
  r.item["demo-bs"] = { type = "item", name = "demo-bs", icon = "__factorio-agent-lab__/scenarios/demo\\..\\other/i.png" }
end) >= 1)

for _, ptype in ipairs({ "achievement", "produce-achievement", "build-entity-achievement", "tutorial", "font", "mouse-cursor", "editor-controller", "collision-layer", "space-connection", "quality" }) do
  check(ptype .. " caught", #violations("demo", function(r)
    r[ptype] = { ["demo-y"] = { type = ptype, name = "demo-y" } }
  end) >= 1)
end

check("__pairs metatable hiding entry caught", #violations("demo", function(r)
  r.item["evil"] = { type = "item", name = "evil" }
  setmetatable(r.item, {
    __pairs = function(t)
      return function(tbl, k)
        local nk, nv = next(tbl, k)
        while nk == "evil" do nk, nv = next(tbl, nk) end
        return nk, nv
      end, t, nil
    end,
  })
end) >= 1)

check("nested metatable (__index spoof) caught", #violations("demo", function(r)
  local spoof = setmetatable({ type = "item", name = "demo-m" }, {
    __index = function(_, k) if k == "enabled" then return false end end,
  })
  r.item["demo-m"] = spoof
end) >= 1)

check("data.raw replacement caught by guard.load", (function()
  local saved_data = _G.data
  local orig = raw()
  _G.data = { raw = orig }
  local ok = pcall(guard.load, "demo", function()
    _G.data.raw = { item = { evil = { type = "item", name = "evil" } } }
  end)
  _G.data = saved_data
  return not ok
end)())

check("shadowing global pairs/string does not bypass guard", (function()
  local saved_pairs, saved_find = _G.pairs, string.find
  local orig = raw()
  local ok = pcall(guard.load, "demo", function()
    _G.pairs = function() return function() return nil end end
    string.find = function() return nil end
    orig.item["evil"] = { type = "item", name = "evil" }
  end, orig)
  _G.pairs, string.find = saved_pairs, saved_find
  return not ok
end)())

check("patching string metatable __index.find does not bypass guard", (function()
  local smt = getmetatable("")
  local saved = smt and smt.__index and smt.__index.find
  local orig = raw()
  local ok = pcall(guard.load, "demo", function()
    if smt and smt.__index then smt.__index.find = function() return nil end end
    orig.item["demo-x"] = { type = "item", name = "demo-x", icon = "__factorio-agent-lab__/scenarios/other/i.png" }
  end, orig)
  if smt and smt.__index then smt.__index.find = saved end
  return not ok
end)())

if failed > 0 then
  print(failed .. " failed")
  os.exit(1)
end
print("all guard tests passed")
