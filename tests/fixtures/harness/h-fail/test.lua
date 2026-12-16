local t = require("__factorio-agent-lab__.lib.harness")
t.at(10, function() t.check("good", true); t.check("bad", false, "expected"); t.done() end)
