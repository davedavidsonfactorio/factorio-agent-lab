-- One-chunk rush: the world is one 32x32 chunk with tiny ore patches and a pond.
-- Goal: produce GOAL electronic circuits. The top-left label tracks progress and time.

local SURFACE = "one-chunk"
local GOAL = 100
local HALF = 16 -- the map spans -16..15 on both axes

local PATCHES = {
  { name = "iron-ore", x1 = -14, y1 = -14, x2 = -9, y2 = -9, amount = 1500 },
  { name = "copper-ore", x1 = 9, y1 = -14, x2 = 13, y2 = -10, amount = 1500 },
  { name = "coal", x1 = -14, y1 = 9, x2 = -10, y2 = 13, amount = 1500 },
  { name = "stone", x1 = 11, y1 = 11, x2 = 13, y2 = 13, amount = 800 },
}
local POND = { x1 = -2, y1 = 10, x2 = 1, y2 = 13 }

local STARTER = {
  { name = "burner-mining-drill", count = 6 },
  { name = "stone-furnace", count = 6 },
  { name = "burner-inserter", count = 8 },
  { name = "transport-belt", count = 40 },
  { name = "wooden-chest", count = 4 },
  { name = "coal", count = 30 },
  { name = "iron-plate", count = 40 },
  -- The chunk has no trees, and small electric poles need wood: without these power is impossible.
  { name = "small-electric-pole", count = 20 },
  { name = "wood", count = 20 },
}
-- Researched at start so the layout can be planned from the first second.
local START_TECHS = { "automation", "logistics", "steam-power", "electronics" }

local function build_world()
  local surface = game.create_surface(SURFACE, {
    width = 2 * HALF,
    height = 2 * HALF,
    seed = 1,
    default_enable_all_autoplace_controls = false,
    autoplace_settings = {
      entity = { treat_missing_as_default = false, settings = {} },
      decorative = { treat_missing_as_default = false, settings = {} },
    },
  })
  surface.always_day = true
  surface.request_to_generate_chunks({ 0, 0 }, 1)
  surface.force_generate_chunk_requests()

  for _, e in ipairs(surface.find_entities_filtered({ area = { { -HALF, -HALF }, { HALF, HALF } } })) do
    e.destroy()
  end
  local tiles = {}
  for x = -HALF, HALF - 1 do
    for y = -HALF, HALF - 1 do
      local water = x >= POND.x1 and x <= POND.x2 and y >= POND.y1 and y <= POND.y2
      tiles[#tiles + 1] = { name = water and "water" or "grass-1", position = { x, y } }
    end
  end
  surface.set_tiles(tiles, true, false)
  for _, p in ipairs(PATCHES) do
    for x = p.x1, p.x2 do
      for y = p.y1, p.y2 do
        surface.create_entity({ name = p.name, position = { x + 0.5, y + 0.5 }, amount = p.amount })
      end
    end
  end
  return surface
end

local function welcome(player)
  local surface = game.surfaces[SURFACE]
  player.teleport(surface.find_non_colliding_position("character", { 0, 0 }, 8, 0.5) or { 0, 0 }, surface)
  if not storage.equipped[player.index] then
    storage.equipped[player.index] = true
    for _, stack in ipairs(STARTER) do player.insert(stack) end
  end
  player.print({ "one-chunk-rush.welcome", GOAL })
end

local function made()
  local stats = game.forces.player.get_item_production_statistics(SURFACE)
  return stats.get_input_count("electronic-circuit")
end

local function clock(ticks)
  local s = math.floor(ticks / 60)
  return string.format("%d:%02d", math.floor(s / 60), s % 60)
end

local function update()
  local count = made()
  if not storage.won_tick and count >= GOAL then
    storage.won_tick = game.tick
    game.print({ "one-chunk-rush.won", GOAL, clock(game.tick) })
    game.set_game_state({ game_finished = true, player_won = true, can_continue = true })
  end
  local caption = storage.won_tick and { "one-chunk-rush.done", GOAL, clock(storage.won_tick) }
    or { "one-chunk-rush.status", math.min(count, GOAL), GOAL, clock(game.tick) }
  for _, player in ipairs(game.connected_players) do
    local label = player.gui.top.one_chunk_rush_status
    if not label then
      label = player.gui.top.add({ type = "label", name = "one_chunk_rush_status" })
      label.style.font = "default-large-bold"
    end
    label.caption = caption
  end
end

script.on_init(function()
  storage.equipped = {}
  build_world()
  local force = game.forces.player
  force.set_spawn_position({ 0, 0 }, game.surfaces[SURFACE])
  for _, name in ipairs(START_TECHS) do force.technologies[name].researched = true end
  for _, player in pairs(game.players) do welcome(player) end
end)

script.on_event(defines.events.on_player_created, function(event)
  welcome(game.get_player(event.player_index))
end)

script.on_nth_tick(60, update)

-- Test hook: the workbench runs Factorio with --test-arg test. Keep this as the last line.
if script.test_arg == "test" then require("test") end
