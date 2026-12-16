-- In-engine test, loaded only under `--test-arg test`. Assert real game state, then call t.done().
local t = require("__factorio-agent-lab__.lib.harness")

t.at(1, function()
  local chest = storage.chest
  t.check("chest_exists", chest and chest.valid)
  t.check("chest_stocked", chest.get_item_count("iron-plate") == 50, chest.get_item_count("iron-plate"))
end)

t.at(60, function()
  t.check("player_exists", t.player() ~= nil)
  t.done()
end)
