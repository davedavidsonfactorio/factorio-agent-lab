local t = require("__factorio-agent-lab__.lib.harness")
t.at(10, function() t.check("never", true); t.done() end)
