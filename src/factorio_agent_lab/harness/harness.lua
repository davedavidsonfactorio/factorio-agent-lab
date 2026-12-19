-- In-engine test kit. A test scenario's test.lua loads it; the scenario's control.lua requires test.lua only
-- when Factorio runs with `--test-arg test` (see workbench/test_runner.py). This file is its own mod,
-- agent-lab-harness, which the runner enables in every test instance: no dependency to declare, nothing to ship.
--
--   -- last line of control.lua
--   if script.test_arg == "test" then require("test") end
--
--   -- test.lua
--   local t = require("__agent-lab-harness__.harness")
--   t.at(60, function() t.eq("chest_count", surface.count_entities_filtered({ name = "wooden-chest" }), 1) end)
--   t.wait_until("iron_smelted", function() return chest.get_item_count("iron-plate") >= 5 end, 600, function()
--     t.done()
--   end)
--
-- Results go to the log as LAB-TEST lines; t.done() calls script.finish_test(passed), so the process
-- exits 0 only when every check passed and at least one ran. A test that never calls done() fails.
-- t.at / t.after / t.wait_until chain onto the scenario's own on_tick handler instead of replacing it.

local harness = { passes = 0, fails = 0 }

local steps = {}
local pending_after = {}
local waiters = {}
local installed = false
local finished = false
local dispatching = false
local done_requested = false

local function finalize()
  if finished then return end
  finished = true
  done_requested = false
  local passed = harness.fails == 0 and harness.passes > 0
  log("LAB-TEST DONE passes=" .. harness.passes .. " fails=" .. harness.fails)
  script.finish_test(passed)
end

local function fmt(v)
  if type(v) == "table" and serpent and serpent.line then
    return serpent.line(v, { comment = false })
  end
  if type(v) == "string" then
    return string.format("%q", v)
  end
  return tostring(v)
end

local function deep_eq(a, b, seen)
  if a == b then return true end
  if type(a) ~= "table" or type(b) ~= "table" then return false end
  seen = seen or {}
  if seen[a] == b then return true end
  seen[a] = b
  for k, v in pairs(a) do
    if not deep_eq(v, b[k], seen) then return false end
  end
  for k in pairs(b) do
    if a[k] == nil then return false end
  end
  return true
end

local function run_waiters(tick)
  if #waiters == 0 then return end
  local remaining = {}
  local timed_out = false
  -- Snapshot current list so a callback registering a new waiter does not run on the same tick.
  local active = waiters
  waiters = {}
  dispatching = true
  for _, w in ipairs(active) do
    if not w.deadline then
      w.deadline = tick + w.max_ticks - 1
    end
    local ok, val = pcall(w.cond)
    if not ok then
      harness.check(w.name, false, val)
      timed_out = true
    elseif val then
      harness.check(w.name, true)
      if w.fn then
        local fok, ferr = pcall(w.fn, val)
        if not fok then harness.check(w.name .. "_callback", false, ferr) end
      end
    elseif tick >= w.deadline then
      harness.check(w.name, false, "timed out after " .. w.max_ticks .. " ticks (tick " .. tick .. ")")
      timed_out = true
    else
      table.insert(remaining, w)
    end
  end
  dispatching = false
  for _, w in ipairs(waiters) do
    table.insert(remaining, w)
  end
  waiters = remaining
  if done_requested or (not finished and timed_out and next(steps) == nil and #waiters == 0) then
    finalize()
  end
end

local function run_steps(tick)
  if finished then return end
  if #pending_after > 0 then
    local queued = pending_after
    pending_after = {}
    for _, item in ipairs(queued) do
      local target = tick + item.delay - 1
      steps[target] = steps[target] or {}
      table.insert(steps[target], item.fn)
    end
  end
  local due = steps[tick]
  if due then
    steps[tick] = nil
    for _, fn in ipairs(due) do
      if finished then return end
      local ok, err = pcall(fn)
      if not ok then harness.check("step_at_tick_" .. tick, false, err) end
    end
  end
  if not finished then run_waiters(tick) end
end

local function install()
  if installed then return end
  installed = true
  local previous = script.get_event_handler(defines.events.on_tick)
  script.on_event(defines.events.on_tick, function(event)
    if previous then previous(event) end
    run_steps(event.tick)
  end)
end

-- Run fn at game tick `tick` (>= 1). Several steps may share a tick; they run in registration order.
function harness.at(tick, fn)
  assert(type(tick) == "number" and tick >= 1 and tick % 1 == 0, "harness.at: tick must be a whole number >= 1")
  assert(type(fn) == "function", "harness.at: fn must be a function")
  steps[tick] = steps[tick] or {}
  table.insert(steps[tick], fn)
  install()
end

-- Run fn `delay` ticks from now. At runtime schedules at game.tick + delay; at module scope (before game
-- exists, e.g. in --test-save on a save at tick 100000) schedules relative to the first tick after load
-- (delay = 1 runs on the first tick after load).
function harness.after(delay, fn)
  assert(type(delay) == "number" and delay >= 1 and delay % 1 == 0, "harness.after: delay must be a whole number >= 1")
  assert(type(fn) == "function", "harness.after: fn must be a function")
  if game ~= nil then
    harness.at(game.tick + delay, fn)
  else
    table.insert(pending_after, { delay = delay, fn = fn })
    install()
  end
end

-- Poll cond() each tick for up to max_ticks attempts (starting on the next poll). Records PASS `name` and
-- invokes optional fn(val) as soon as cond() returns truthy; records FAIL `name` if max_ticks elapses first.
function harness.wait_until(name, cond, max_ticks, fn)
  assert(type(cond) == "function", "harness.wait_until: cond must be a function")
  assert(type(max_ticks) == "number" and max_ticks >= 1 and max_ticks % 1 == 0,
    "harness.wait_until: max_ticks must be a whole number >= 1")
  assert(fn == nil or type(fn) == "function", "harness.wait_until: fn must be a function or nil")
  table.insert(waiters, { name = name, cond = cond, max_ticks = max_ticks, deadline = nil, fn = fn })
  install()
end

function harness.check(name, cond, detail)
  -- The runner reads "LAB-TEST PASS <name>" up to the first space: keep names one word.
  name = string.gsub(tostring(name), "%s+", "_")
  if cond then
    harness.passes = harness.passes + 1
    log("LAB-TEST PASS " .. name)
  else
    harness.fails = harness.fails + 1
    log("LAB-TEST FAIL " .. name .. " " .. tostring(detail == nil and "" or detail))
  end
  return cond
end

function harness.fail(name, detail)
  return harness.check(name, false, detail)
end

-- Deep equality check with automatic expected/got formatting on failure.
function harness.eq(name, actual, expected, detail)
  if deep_eq(actual, expected) then
    return harness.check(name, true)
  end
  local msg = "expected " .. fmt(expected) .. ", got " .. fmt(actual)
  if detail ~= nil then msg = msg .. " (" .. tostring(detail) .. ")" end
  return harness.check(name, false, msg)
end

-- Numeric tolerance check with automatic expected/got formatting on failure.
function harness.near(name, actual, expected, tol, detail)
  tol = tol == nil and 1e-6 or tol
  if type(actual) == "number" and type(expected) == "number" and math.abs(actual - expected) <= tol then
    return harness.check(name, true)
  end
  local msg = "expected " .. fmt(expected) .. " +/- " .. fmt(tol) .. ", got " .. fmt(actual)
  if detail ~= nil then msg = msg .. " (" .. tostring(detail) .. ")" end
  return harness.check(name, false, msg)
end

-- Ends the test run. Passed means: no failed check and at least one passing check.
-- If called while run_waiters is evaluating same-tick waiters, defers script.finish_test until that pass finishes.
function harness.done()
  if finished then return end
  if dispatching then
    done_requested = true
    return
  end
  finalize()
end

-- The single player that --test-scenario / --test-save creates.
function harness.player()
  return game.get_player(1)
end

return harness
