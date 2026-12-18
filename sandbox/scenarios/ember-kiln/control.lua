-- Ember kiln: each ember-kiln-hearth tracks its own temperature (0..100).
-- Running hot (50..89% sweet spot; max bonus holds through 90..99% warning) grants live speed and
-- productivity bonuses via Factorio 2.1 local_effect. Hitting 100% trips a thermal lockout until
-- cooled to 35%. Adjacent water tiles quench heat for sustained operation; neighboring working kilns
-- radiate extra heat. Smelt GOAL items across your kilns to win.

local KILN = "ember-kiln-hearth"
local STEP_TICKS = 30         -- 0.5 s per thermal update
local GOAL = 250
local CROWD_RADIUS = 5.5      -- tiles center-to-center
local WATER_SEARCH_HALF = 2.5 -- 5x5 tile box centered on the 3x3 kiln (1-tile perimeter ring)

local BASE_HEAT_GAIN = 6.0
local CROWD_HEAT_GAIN = 3.0
local WORK_COOL_BASE = 0.04
local WORK_COOL_PER_WATER = 0.015
local IDLE_COOL_FLAT = 3.0
local IDLE_COOL_BASE = 0.08
local IDLE_COOL_PER_WATER = 0.02
local MAX_WATER_TILES = 6

local SWEET_MIN = 50
local WARN_MIN = 90
local OVERHEAT_AT = 100
local UNLOCK_AT = 35

local WATER_TILES = { "water", "deepwater", "water-shallow", "water-mud" }

local BAR_HALF_W = 1.10
local BAR_TOP_Y = -1.78
local BAR_BOT_Y = -1.62

local COLOR_BG = { r = 0.08, g = 0.08, b = 0.10, a = 0.85 }
local COLOR_COOL = { r = 0.25, g = 0.72, b = 0.95, a = 0.95 }
local COLOR_SWEET = { r = 0.30, g = 0.92, b = 0.42, a = 0.95 }
local COLOR_HOT = { r = 1.00, g = 0.62, b = 0.12, a = 0.95 }
local COLOR_LOCKED = { r = 0.96, g = 0.18, b = 0.14, a = 0.95 }

local STARTER = {
  { name = KILN, count = 4 },
  { name = "burner-mining-drill", count = 6 },
  { name = "burner-inserter", count = 16 },
  { name = "iron-chest", count = 6 },
  { name = "transport-belt", count = 60 },
  { name = "coal", count = 60 },
  { name = "iron-ore", count = 40 },
}

local POND_CANDIDATES = {
  { x = 10, y = -2 },
  { x = -15, y = -2 },
  { x = -2, y = 10 },
  { x = -2, y = -13 },
}

local function ensure_storage()
  storage.banked = storage.banked or 0
  storage.overheats = storage.overheats or 0
  storage.equipped = storage.equipped or {}
  storage.kilns = storage.kilns or {}
end

local function count_perimeter_water(entity)
  local p = entity.position
  local area = {
    left_top = { x = p.x - WATER_SEARCH_HALF, y = p.y - WATER_SEARCH_HALF },
    right_bottom = { x = p.x + WATER_SEARCH_HALF, y = p.y + WATER_SEARCH_HALF },
  }
  return entity.surface.count_tiles_filtered({ area = area, name = WATER_TILES })
end

local function destroy_bars(record)
  if record.bar_bg and record.bar_bg.valid then record.bar_bg.destroy() end
  if record.bar_fg and record.bar_fg.valid then record.bar_fg.destroy() end
  record.bar_bg = nil
  record.bar_fg = nil
end

local function unlink_neighbors(id, record)
  if not record.neighbors then return end
  for other_id in pairs(record.neighbors) do
    local other = storage.kilns[other_id]
    if other and other.neighbors then
      other.neighbors[id] = nil
    end
  end
  record.neighbors = {}
end

local function link_neighbors(id, record)
  record.neighbors = {}
  local e = record.entity
  if not (e and e.valid) then return end
  local nearby = e.surface.find_entities_filtered({
    name = KILN,
    position = { record.x, record.y },
    radius = CROWD_RADIUS,
  })
  for i = 1, #nearby do
    local other_e = nearby[i]
    local other_id = other_e.unit_number
    if other_id and other_id ~= id then
      local other = storage.kilns[other_id]
      if other then
        record.neighbors[other_id] = true
        other.neighbors = other.neighbors or {}
        other.neighbors[id] = true
      end
    end
  end
end

local function rebuild_all_neighbors()
  for id, record in pairs(storage.kilns) do
    if record.entity and record.entity.valid then
      local p = record.entity.position
      record.x = p.x
      record.y = p.y
      record.surface_index = record.entity.surface.index
      record.neighbors = {}
    else
      destroy_bars(record)
      storage.kilns[id] = nil
    end
  end
  for id, record in pairs(storage.kilns) do
    link_neighbors(id, record)
  end
end

local function bar_color(heat, locked)
  if locked then return COLOR_LOCKED end
  if heat >= WARN_MIN then return COLOR_HOT end
  if heat >= SWEET_MIN then return COLOR_SWEET end
  return COLOR_COOL
end

local function sync_bars(record)
  local e = record.entity
  local left = record.x - BAR_HALF_W
  local right = record.x + BAR_HALF_W
  local top = record.y + BAR_TOP_Y
  local bot = record.y + BAR_BOT_Y

  if not (record.bar_bg and record.bar_bg.valid) then
    record.bar_bg = rendering.draw_rectangle({
      color = COLOR_BG,
      filled = true,
      left_top = { left - 0.04, top - 0.04 },
      right_bottom = { right + 0.04, bot + 0.04 },
      surface = e.surface,
    })
  end

  local frac = math.max(0.02, math.min(1.0, record.heat / 100.0))
  local fill_right = left + (right - left) * frac
  local color = bar_color(record.heat, record.locked)

  if not (record.bar_fg and record.bar_fg.valid) then
    record.bar_fg = rendering.draw_rectangle({
      color = color,
      filled = true,
      left_top = { left, top },
      right_bottom = { fill_right, bot },
      surface = e.surface,
    })
  else
    record.bar_fg.set_corners({ left, top }, { fill_right, bot })
    record.bar_fg.color = color
  end
end

local function compute_effects(heat, locked)
  if locked then return 0, 0 end
  if heat < SWEET_MIN then
    local spd = math.floor(heat * 0.5) / 100
    return spd, 0
  end
  -- Peak bonus holds through the 90..99% warning band right until lockout at 100%.
  local frac = math.min(1.0, (heat - SWEET_MIN) / (WARN_MIN - SWEET_MIN))
  local spd = math.floor(50 + 50 * frac + 0.5) / 100
  local prod = math.floor(25 + 25 * frac + 0.5) / 100
  return spd, prod
end

local function apply_state(record, is_working)
  local e = record.entity
  local heat = record.heat
  local pct = math.floor(heat + 0.5)
  local spd, prod = compute_effects(heat, record.locked)

  e.disabled_by_script = record.locked
  if spd > 0 or prod > 0 then
    e.local_effect = { speed = spd, productivity = prod }
  else
    e.local_effect = nil
  end

  if record.locked then
    e.custom_status = {
      diode = defines.entity_status_diode.red,
      label = { "ember-kiln.status-overheated", pct },
    }
  elseif heat >= WARN_MIN then
    e.custom_status = {
      diode = defines.entity_status_diode.yellow,
      label = { "ember-kiln.status-hot", pct, math.floor(prod * 100 + 0.5) },
    }
  elseif heat >= SWEET_MIN then
    e.custom_status = {
      diode = defines.entity_status_diode.green,
      label = { "ember-kiln.status-sweet", pct, math.floor(spd * 100 + 0.5), math.floor(prod * 100 + 0.5) },
    }
  elseif is_working then
    e.custom_status = {
      diode = defines.entity_status_diode.yellow,
      label = { "ember-kiln.status-warming", pct, record.water_tiles },
    }
  elseif heat >= 5 then
    e.custom_status = {
      diode = defines.entity_status_diode.yellow,
      label = { "ember-kiln.status-cooling", pct },
    }
  else
    e.custom_status = nil
  end

  sync_bars(record)
end

local function track(entity)
  if not (entity and entity.valid and entity.name == KILN) then return end
  ensure_storage()
  local id = entity.unit_number
  local p = entity.position
  local existing = storage.kilns[id]
  if existing then
    unlink_neighbors(id, existing)
    existing.entity = entity
    existing.x = p.x
    existing.y = p.y
    existing.surface_index = entity.surface.index
    existing.water_tiles = count_perimeter_water(entity)
    link_neighbors(id, existing)
    apply_state(existing, false)
    return
  end
  local record = {
    entity = entity,
    x = p.x,
    y = p.y,
    surface_index = entity.surface.index,
    heat = 0,
    locked = false,
    water_tiles = count_perimeter_water(entity),
    neighbors = {},
    bar_bg = nil,
    bar_fg = nil,
  }
  storage.kilns[id] = record
  link_neighbors(id, record)
  apply_state(record, false)
end

local function untrack(event)
  local e = event.entity
  if not (e and e.valid and e.name == KILN) then return end
  ensure_storage()
  local id = e.unit_number
  local record = storage.kilns[id]
  if record then
    unlink_neighbors(id, record)
    destroy_bars(record)
    storage.kilns[id] = nil
  end
  storage.banked = storage.banked + e.products_finished
end

local function refresh_water_on_surface(surface_index, tiles)
  ensure_storage()
  local min_x, max_x, min_y, max_y
  if tiles and #tiles > 0 then
    for i = 1, #tiles do
      local pos = tiles[i].position
      local tx = pos.x or pos[1]
      local ty = pos.y or pos[2]
      if tx and ty then
        if not min_x or tx < min_x then min_x = tx end
        if not max_x or tx > max_x then max_x = tx end
        if not min_y or ty < min_y then min_y = ty end
        if not max_y or ty > max_y then max_y = ty end
      end
    end
  end
  -- Tile coordinate (tx, ty) covers [tx, tx+1] x [ty, ty+1]; expand bbox by WATER_SEARCH_HALF + 1.
  local pad = WATER_SEARCH_HALF + 1.0
  for id, record in pairs(storage.kilns) do
    if record.entity and record.entity.valid then
      if record.surface_index == surface_index then
        if not min_x or (
          record.x >= min_x - pad and record.x <= max_x + pad
          and record.y >= min_y - pad and record.y <= max_y + pad
        ) then
          record.water_tiles = count_perimeter_water(record.entity)
        end
      end
    else
      unlink_neighbors(id, record)
      destroy_bars(record)
      storage.kilns[id] = nil
    end
  end
end

local function ensure_starter_pond(surface)
  surface.request_to_generate_chunks({ 0, 0 }, 2)
  surface.force_generate_chunk_requests()

  local existing_water = surface.count_tiles_filtered({
    area = { left_top = { -18, -18 }, right_bottom = { 18, 18 } },
    name = WATER_TILES,
  })
  if existing_water >= 12 then return end

  local chosen = POND_CANDIDATES[1]
  for _, cand in ipairs(POND_CANDIDATES) do
    local res = surface.count_entities_filtered({
      area = { left_top = { cand.x - 1, cand.y - 1 }, right_bottom = { cand.x + 7, cand.y + 5 } },
      type = "resource",
    })
    if res == 0 then
      chosen = cand
      break
    end
  end

  local tiles = {}
  for dx = 0, 5 do
    for dy = 0, 3 do
      tiles[#tiles + 1] = { name = "water", position = { chosen.x + dx, chosen.y + dy } }
    end
  end
  surface.set_tiles(tiles, true, false)
  storage.starter_pond = chosen
end

local function equip(player)
  ensure_storage()
  if storage.equipped[player.index] then return end
  storage.equipped[player.index] = true
  for _, stack in ipairs(STARTER) do player.insert(stack) end
  player.print({ "ember-kiln.welcome", GOAL })
end

local function update(event)
  ensure_storage()

  local working = {}
  local active_ids = {}
  for id, record in pairs(storage.kilns) do
    local e = record.entity
    if e and e.valid then
      active_ids[#active_ids + 1] = id
      working[id] = (not record.locked) and (e.status == defines.entity_status.working)
    else
      unlink_neighbors(id, record)
      destroy_bars(record)
      storage.kilns[id] = nil
    end
  end

  local total_smelted = storage.banked
  local kiln_count = #active_ids
  local optimal_count = 0
  local locked_count = 0

  for i = 1, kiln_count do
    local id = active_ids[i]
    local record = storage.kilns[id]
    local e = record.entity
    local is_working = working[id]

    local neighbors = 0
    if is_working and record.neighbors then
      for other_id in pairs(record.neighbors) do
        if working[other_id] then
          neighbors = neighbors + 1
        end
      end
    end

    local w = math.min(record.water_tiles, MAX_WATER_TILES)
    if is_working then
      local gain = BASE_HEAT_GAIN + CROWD_HEAT_GAIN * neighbors
      local cool = (WORK_COOL_BASE + WORK_COOL_PER_WATER * w) * record.heat
      record.heat = record.heat + gain - cool
    else
      local cool = IDLE_COOL_FLAT + (IDLE_COOL_BASE + IDLE_COOL_PER_WATER * w) * record.heat
      record.heat = record.heat - cool
    end

    if record.heat < 0 then record.heat = 0 end
    if record.heat > OVERHEAT_AT then record.heat = OVERHEAT_AT end

    if not record.locked and record.heat >= OVERHEAT_AT then
      record.locked = true
      storage.overheats = storage.overheats + 1
    elseif record.locked and record.heat <= UNLOCK_AT then
      record.locked = false
    end

    apply_state(record, is_working)

    total_smelted = total_smelted + e.products_finished
    if record.locked then
      locked_count = locked_count + 1
    elseif record.heat >= SWEET_MIN and record.heat < WARN_MIN then
      optimal_count = optimal_count + 1
    end
  end

  if not storage.won_tick and total_smelted >= GOAL then
    storage.won_tick = event.tick
    game.print({ "ember-kiln.won", GOAL, storage.overheats })
    game.set_game_state({ game_finished = true, player_won = true, can_continue = true })
  end

  local caption = {
    "ember-kiln.hud",
    math.min(total_smelted, GOAL),
    GOAL,
    kiln_count,
    optimal_count,
    locked_count,
  }
  for _, player in ipairs(game.connected_players) do
    local label = player.gui.top.ember_kiln_status
    if not label then
      label = player.gui.top.add({ type = "label", name = "ember_kiln_status" })
      label.style.font = "default-large-bold"
    end
    label.caption = caption
  end
end

local function on_built(event)
  track(event.entity or event.destination)
end

local function on_tile_changed(event)
  if event.surface_index then
    refresh_water_on_surface(event.surface_index, event.tiles)
  end
end

script.on_init(function()
  ensure_storage()
  game.forces.player.recipes[KILN].enabled = true
  ensure_starter_pond(game.surfaces[1])
  for _, player in pairs(game.players) do equip(player) end
end)

script.on_configuration_changed(function()
  ensure_storage()
  if game.forces.player and game.forces.player.recipes[KILN] then
    game.forces.player.recipes[KILN].enabled = true
  end
  rebuild_all_neighbors()
  for _, surface in pairs(game.surfaces) do
    refresh_water_on_surface(surface.index)
  end
end)

script.on_event(defines.events.on_player_created, function(event)
  equip(game.get_player(event.player_index))
end)

local kiln_filter = { { filter = "name", name = KILN } }
script.on_event(defines.events.on_built_entity, on_built, kiln_filter)
script.on_event(defines.events.on_robot_built_entity, on_built, kiln_filter)
script.on_event(defines.events.script_raised_built, on_built, kiln_filter)
script.on_event(defines.events.script_raised_revive, on_built, kiln_filter)
script.on_event(defines.events.on_entity_cloned, on_built, kiln_filter)

script.on_event(defines.events.on_player_mined_entity, untrack, kiln_filter)
script.on_event(defines.events.on_robot_mined_entity, untrack, kiln_filter)
script.on_event(defines.events.on_entity_died, untrack, kiln_filter)
script.on_event(defines.events.script_raised_destroy, untrack, kiln_filter)

script.on_event(defines.events.on_player_built_tile, on_tile_changed)
script.on_event(defines.events.on_robot_built_tile, on_tile_changed)
script.on_event(defines.events.on_player_mined_tile, on_tile_changed)
script.on_event(defines.events.on_robot_mined_tile, on_tile_changed)
script.on_event(defines.events.script_raised_set_tiles, on_tile_changed)

script.on_nth_tick(STEP_TICKS, update)

-- Test hook: the workbench runs Factorio with --test-arg test. Keep this as the last line.
if script.test_arg == "test" then require("test") end
