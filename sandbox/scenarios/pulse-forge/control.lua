-- Pulse forge: pulse-forge-anvil machines need no power but only work while the pulse is on.
-- Goal: forge GOAL items with anvils. Anvils that are mined or destroyed keep their count.

local ANVIL = "pulse-forge-anvil"
local PERIOD = 600 -- ticks per pulse cycle (10 s)
local ON = 240     -- ticks the pulse is on at the start of each cycle (4 s)
local GOAL = 200

local STARTER = {
  { name = ANVIL, count = 4 },
  { name = "burner-mining-drill", count = 6 },
  { name = "stone-furnace", count = 6 },
  { name = "burner-inserter", count = 16 },
  { name = "iron-chest", count = 6 },
  { name = "transport-belt", count = 50 },
  { name = "coal", count = 40 },
}

local function pulse_on(tick)
  return tick % PERIOD < ON
end

-- Anvils are tracked by unit_number from build events, so the pulse never scans surfaces.
local function track(entity)
  if entity and entity.valid and entity.name == ANVIL then
    storage.anvils[entity.unit_number] = entity
    entity.disabled_by_script = not pulse_on(game.tick) -- no free crafting until the next edge
  end
end

local function forged()
  local n = storage.banked
  for id, e in pairs(storage.anvils) do
    if e.valid then n = n + e.products_finished else storage.anvils[id] = nil end
  end
  return n
end

local function equip(player)
  if storage.equipped[player.index] then return end
  storage.equipped[player.index] = true
  for _, stack in ipairs(STARTER) do player.insert(stack) end
  player.print({ "pulse-forge.welcome", GOAL })
end

local function update(event)
  local on = pulse_on(event.tick)
  for _, e in pairs(storage.anvils) do
    if e.valid then e.disabled_by_script = not on end
  end
  local count = forged()
  if not storage.won_tick and count >= GOAL then
    storage.won_tick = event.tick
    game.print({ "pulse-forge.won", GOAL })
    game.set_game_state({ game_finished = true, player_won = true, can_continue = true })
  end
  local caption = { "pulse-forge.status", on and { "pulse-forge.on" } or { "pulse-forge.off" }, math.min(count, GOAL), GOAL }
  for _, player in ipairs(game.connected_players) do
    local label = player.gui.top.pulse_forge_status
    if not label then
      label = player.gui.top.add({ type = "label", name = "pulse_forge_status" })
      label.style.font = "default-large-bold"
    end
    label.caption = caption
  end
end

local function bank(event)
  local e = event.entity
  if e and e.valid and e.name == ANVIL then
    storage.banked = storage.banked + e.products_finished
    storage.anvils[e.unit_number] = nil
  end
end

local function built(event)
  track(event.entity or event.destination)
end

script.on_init(function()
  storage.banked = 0
  storage.equipped = {}
  storage.anvils = {}
  game.forces.player.recipes[ANVIL].enabled = true
  for _, player in pairs(game.players) do equip(player) end
end)

script.on_event(defines.events.on_player_created, function(event)
  equip(game.get_player(event.player_index))
end)

local filter = { { filter = "name", name = ANVIL } }
script.on_event(defines.events.on_built_entity, built, filter)
script.on_event(defines.events.on_robot_built_entity, built, filter)
script.on_event(defines.events.script_raised_built, built, filter)
script.on_event(defines.events.script_raised_revive, built, filter)
script.on_event(defines.events.on_entity_cloned, built, filter)
script.on_event(defines.events.on_player_mined_entity, bank, filter)
script.on_event(defines.events.on_robot_mined_entity, bank, filter)
script.on_event(defines.events.on_entity_died, bank, filter)
script.on_event(defines.events.script_raised_destroy, bank, filter)
-- 30 divides ON and PERIOD, so state flips on the exact pulse edges.
script.on_nth_tick(30, update)

-- Test hook: the workbench runs Factorio with --test-arg test. Keep this as the last line.
if script.test_arg == "test" then require("test") end
