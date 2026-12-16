local t = require("__factorio-agent-lab__.lib.harness")

local anvil, frozen_at

t.at(1, function()
  t.check("recipe_enabled", game.forces.player.recipes["pulse-forge-anvil"].enabled)
  t.check("player_has_anvils", t.player().get_item_count("pulse-forge-anvil") == 4)
  local surface = game.surfaces[1]
  local pos = surface.find_non_colliding_position("pulse-forge-anvil", { 6, 6 }, 20, 1)
  anvil = surface.create_entity({ name = "pulse-forge-anvil", position = pos, force = "player", raise_built = true })
  t.check("anvil_placed", anvil and anvil.valid)
  t.check("anvil_tracked", storage.anvils[anvil.unit_number] == anvil)
  anvil.set_recipe("iron-gear-wheel")
  anvil.insert({ name = "iron-plate", count = 200 })
end)

t.at(150, function()
  t.check("works_during_pulse", not anvil.disabled_by_script and anvil.products_finished > 0, anvil.products_finished)
end)

t.at(300, function()
  t.check("stops_after_pulse", anvil.disabled_by_script)
  frozen_at = anvil.products_finished
end)

t.at(400, function()
  -- Pulse is off (400 % 600 >= 240): a freshly built anvil must not craft until the next edge.
  local surface = game.surfaces[1]
  local pos = surface.find_non_colliding_position("pulse-forge-anvil", { -6, -6 }, 20, 1)
  local late = surface.create_entity({ name = "pulse-forge-anvil", position = pos, force = "player", raise_built = true })
  t.check("built_off_pulse_waits", late.disabled_by_script)
  late.destroy({ raise_destroy = true })
end)

t.at(560, function()
  t.check("frozen_while_off", anvil.products_finished == frozen_at, anvil.products_finished .. " vs " .. frozen_at)
end)

t.at(700, function()
  t.check("resumes_next_pulse", not anvil.disabled_by_script and anvil.products_finished > frozen_at, anvil.products_finished)
  t.check("status_label", t.player().gui.top.pulse_forge_status ~= nil)
  -- Mining an anvil banks its count through the real event handler.
  local made = anvil.products_finished
  local banked = storage.banked
  t.check("player_mines_anvil", t.player().mine_entity(anvil, true))
  t.check("mined_count_banked", storage.banked == banked + made, storage.banked .. " vs " .. (banked + made))
  t.check("mined_anvil_untracked", next(storage.anvils) == nil)
  -- A second anvil destroyed by script banks too; then a big bank pushes past the goal.
  local surface = game.surfaces[1]
  local pos = surface.find_non_colliding_position("pulse-forge-anvil", { 6, 6 }, 20, 1)
  local second = surface.create_entity({ name = "pulse-forge-anvil", position = pos, force = "player", raise_built = true })
  second.destroy({ raise_destroy = true })
  t.check("destroyed_anvil_untracked", next(storage.anvils) == nil)
  storage.banked = storage.banked + 1000
end)

t.at(760, function()
  t.check("win_detected", storage.won_tick ~= nil)
  t.done()
end)
