local t = require("__factorio-agent-lab__.lib.harness")

local anvil, frozen_at

t.at(1, function()
  t.check("recipe_enabled", game.forces.player.recipes["pulse-forge-anvil"].enabled)
  t.check("player_has_anvils", t.player().get_item_count("pulse-forge-anvil") == 4)
  local surface = game.surfaces[1]
  local pos = surface.find_non_colliding_position("pulse-forge-anvil", { 6, 6 }, 20, 1)
  anvil = surface.create_entity({ name = "pulse-forge-anvil", position = pos, force = "player" })
  t.check("anvil_placed", anvil and anvil.valid)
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

t.at(560, function()
  t.check("frozen_while_off", anvil.products_finished == frozen_at, anvil.products_finished .. " vs " .. frozen_at)
end)

t.at(700, function()
  t.check("resumes_next_pulse", not anvil.disabled_by_script and anvil.products_finished > frozen_at, anvil.products_finished)
  t.check("status_label", t.player().gui.top.pulse_forge_status ~= nil)
  -- Mining an anvil keeps its count; then a big bank pushes past the goal.
  local before = anvil.products_finished
  anvil.destroy({ raise_destroy = false })
  storage.banked = storage.banked + before + 1000
end)

t.at(760, function()
  t.check("win_detected", storage.won_tick ~= nil)
  t.done()
end)
