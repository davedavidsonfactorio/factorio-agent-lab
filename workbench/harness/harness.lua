-- In-engine test kit. A test scenario's test.lua loads it; the scenario's control.lua requires test.lua only
-- when Factorio runs with `--test-arg test` (see workbench/test_runner.py). This file is its own mod,
-- agent-lab-harness, which the runner enables in every test instance: no dependency to declare, nothing to ship.
--
--   -- last line of control.lua
--   if script.test_arg == "test" then require("test") end
--
--   -- test.lua
--   local t = require("__agent-lab-harness__.harness")
--   t.at(60, function() t.check("chest_placed", chest.valid) end)
--   t.at(600, function() t.check("goal_reached", storage.won, storage.progress); t.done() end)
--
-- Results go to the log as LAB-TEST lines; t.done() calls script.finish_test(passed), so the process
-- exits 0 only when every check passed and at least one ran. A test that never calls done() fails.
-- t.at chains onto the scenario's own on_tick handler instead of replacing it.

local harness = { passes = 0, fails = 0 }

local steps = {}
local installed = false

local function run_steps(tick)
  local due = steps[tick]
  if not due then return end
  steps[tick] = nil
  for _, fn in ipairs(due) do
    local ok, err = pcall(fn)
    if not ok then harness.check("step_at_tick_" .. tick, false, err) end
  end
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
  steps[tick] = steps[tick] or {}
  table.insert(steps[tick], fn)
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

-- Ends the test run. Passed means: no failed check and at least one passing check.
function harness.done()
  local passed = harness.fails == 0 and harness.passes > 0
  log("LAB-TEST DONE passes=" .. harness.passes .. " fails=" .. harness.fails)
  script.finish_test(passed)
end

-- The single player that --test-scenario creates.
function harness.player()
  return game.get_player(1)
end

return harness
