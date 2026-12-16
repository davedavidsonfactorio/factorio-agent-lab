local t = require("__factorio-agent-lab__.lib.harness")

local function count_tiles(surface, name)
  return surface.count_tiles_filtered({ area = { { -16, -16 }, { 16, 16 } }, name = name })
end

t.at(1, function()
  local surface = game.surfaces["one-chunk"]
  t.check("surface_exists", surface ~= nil)
  t.check("map_is_one_chunk", surface.map_gen_settings.width == 32 and surface.map_gen_settings.height == 32)
  t.check("outside_is_void", surface.get_tile(20, 0).name == "out-of-map", surface.get_tile(20, 0).name)
  t.check("pond_present", count_tiles(surface, "water") == 16, count_tiles(surface, "water"))
  for _, ore in ipairs({ "iron-ore", "copper-ore", "coal", "stone" }) do
    local n = surface.count_entities_filtered({ name = ore })
    t.check("patch_" .. ore, n >= 9, n)
  end
  t.check("no_trees", surface.count_entities_filtered({ type = "tree" }) == 0)
  local player = t.player()
  t.check("player_moved_in", player.surface.name == "one-chunk", player.surface.name)
  t.check("player_equipped", player.get_item_count("burner-mining-drill") == 6, player.get_item_count("burner-mining-drill"))
  local recipes = game.forces.player.recipes
  for _, r in ipairs({ "assembling-machine-1", "offshore-pump", "boiler", "steam-engine", "small-electric-pole", "electronic-circuit" }) do
    t.check("recipe_" .. r, recipes[r].enabled)
  end
  -- Power needs poles, poles need wood, and the chunk has no trees.
  t.check("has_poles_or_wood", player.get_item_count("small-electric-pole") > 0 and player.get_item_count("wood") > 0)
  t.check("spawn_on_chunk", game.forces.player.get_spawn_position(surface).x == 0)
end)

local asm

t.at(2, function()
  local surface = game.surfaces["one-chunk"]
  -- The pond must take an offshore pump somewhere on its shore.
  local pump_ok = false
  for x = -4, 3 do
    for y = 8, 15 do
      for _, dir in ipairs({ defines.direction.north, defines.direction.east, defines.direction.south, defines.direction.west }) do
        if not pump_ok and surface.can_place_entity({ name = "offshore-pump", position = { x + 0.5, y + 0.5 }, direction = dir, force = "player" }) then
          pump_ok = true
        end
      end
    end
  end
  t.check("pond_takes_offshore_pump", pump_ok)
  -- Steam engine -> small pole -> assembler: power reaches a machine inside the chunk.
  local engine = surface.create_entity({ name = "steam-engine", position = { -8, -4 }, direction = defines.direction.north, force = "player" })
  t.check("engine_placed", engine ~= nil)
  engine.insert_fluid({ name = "steam", amount = 200, temperature = 165 })
  surface.create_entity({ name = "small-electric-pole", position = { -5.5, -4.5 }, force = "player" })
  asm = surface.create_entity({ name = "assembling-machine-1", position = { -2.5, -4.5 }, force = "player" })
  asm.set_recipe("electronic-circuit")
  asm.insert({ name = "iron-plate", count = 10 })
  asm.insert({ name = "copper-cable", count = 30 })
end)

t.at(120, function()
  t.check("assembler_powered_and_crafting", asm.valid and asm.products_finished > 0, asm.valid and asm.products_finished)
end)

t.at(70, function()
  local label = t.player().gui.top.one_chunk_rush_status
  t.check("status_label", label ~= nil)
  t.check("not_won_yet", storage.won_tick == nil)
  -- Pretend the factory made the circuits; the next progress update must declare the win.
  game.forces.player.get_item_production_statistics("one-chunk").on_flow("electronic-circuit", 100)
end)

t.at(130, function()
  t.check("win_detected", storage.won_tick ~= nil, storage.won_tick)
  t.check("game_won", game.finished_but_continuing or game.finished, "finished=" .. tostring(game.finished))
  t.done()
end)
