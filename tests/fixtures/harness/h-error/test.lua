local t = require("__factorio-agent-lab__.lib.harness")
t.at(10, function() local x = nil; return x.boom end)
t.at(20, function() t.check("after_error", true); t.done() end)
