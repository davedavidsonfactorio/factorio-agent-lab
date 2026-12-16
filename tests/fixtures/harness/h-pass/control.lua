script.on_event(defines.events.on_tick, function(e) if e.tick == 5 then storage.scenario_ticked = true end end)
if script.test_arg == "test" then require("test") end
