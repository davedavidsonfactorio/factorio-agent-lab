-- Gameplay script. Runs as the scenario ("level") script: on_init when the game starts, events after.
-- Keep all mutable state in `storage`. See skills/factorio-2-1-api/SKILL.md for 2.1 API traps.

local SUPPLY = { { name = "iron-plate", count = 50 }, { name = "copper-plate", count = 50 } }

script.on_init(function()
  local surface = game.surfaces[1]
  local chest = surface.create_entity({ name = "wooden-chest", position = { 3, 0 }, force = "player" })
  for _, stack in ipairs(SUPPLY) do chest.insert(stack) end
  storage.chest = chest
end)

script.on_event(defines.events.on_player_created, function(event)
  game.get_player(event.player_index).print({ "template.welcome" })
end)

-- Test hook: the workbench runs Factorio with --test-arg test. Keep this as the last line.
if script.test_arg == "test" then require("test") end
