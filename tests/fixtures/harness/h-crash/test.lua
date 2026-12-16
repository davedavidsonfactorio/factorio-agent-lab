local t = require("__agent-lab-harness__.harness")
t.at(10, function() t.check("never", true); t.done() end)
