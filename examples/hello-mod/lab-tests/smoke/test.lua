-- Loaded only under `lab mod test`. Assert real game state, then call t.done().
local t = require("__agent-lab-harness__.harness")

t.at(1, function()
  t.check("mod_on_init_ran", remote.call("hello-mod", "started"))
  t.check("chest_placed", game.surfaces[1].count_entities_filtered({ name = "wooden-chest" }) == 1)
end)

t.at(60, function()
  t.check("still_running", game.tick >= 60)
  t.done()
end)
