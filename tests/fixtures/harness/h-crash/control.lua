script.on_event(defines.events.on_tick, function(e) if e.tick == 3 then error("scenario crashed") end end)
if script.test_arg == "test" then require("test") end
