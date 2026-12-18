local t = require("__agent-lab-harness__.harness")

local KILN = "ember-kiln-hearth"
local GOAL = 250
local INITIAL_ORE = 50
local dry_kiln, shore_kiln, crowd_a, crowd_b
local dry_id, shore_id, crowd_a_id, crowd_b_id
local shore_bar_bg, shore_bar_fg, crowd_a_bar_fg
local shore_ore_inserted

local function set_area_tiles(surface, x0, y0, x1, y1, tile_name)
  local tiles = {}
  for x = x0, x1 do
    for y = y0, y1 do
      tiles[#tiles + 1] = { name = tile_name, position = { x, y } }
    end
  end
  surface.set_tiles(tiles, true, false, true, true)
end

local function clear_zone(surface, x0, y0, x1, y1)
  local ents = surface.find_entities({ { x0, y0 }, { x1, y1 } })
  for _, e in ipairs(ents) do
    if e.valid and e.type ~= "character" then
      e.destroy()
    end
  end
end

local function fuel_and_load(kiln)
  kiln.insert({ name = "coal", count = 50 })
  return kiln.insert({ name = "iron-ore", count = INITIAL_ORE })
end

-- Step 1: Verify init state (recipe unlocked, starter gear, starter water availability),
-- then prepare deterministic dry, shoreline, and crowded test zones far enough apart not to interfere.
t.at(1, function()
  local surface = game.surfaces[1]
  t.check("recipe_enabled", game.forces.player.recipes[KILN].enabled)
  t.eq("starter_kilns", t.player().get_item_count(KILN), 4)
  t.check("starter_water_available", surface.count_tiles_filtered({
    area = { { -20, -20 }, { 20, 20 } },
    name = { "water", "deepwater", "water-shallow", "water-mud" },
  }) >= 12)

  -- Ensure chunks around our test pads are generated and clean.
  surface.request_to_generate_chunks({ 40, 0 }, 2)
  surface.request_to_generate_chunks({ -40, 0 }, 2)
  surface.request_to_generate_chunks({ 0, 40 }, 2)
  surface.force_generate_chunk_requests()

  -- Zone A: Dry solo kiln at (40.5, 0.5) on guaranteed grass.
  set_area_tiles(surface, 34, -6, 46, 6, "grass-1")
  clear_zone(surface, 35, -5, 45, 5)
  dry_kiln = surface.create_entity({ name = KILN, position = { 40.5, 0.5 }, force = "player", raise_built = true })
  t.check("dry_kiln_placed", dry_kiln and dry_kiln.valid)
  dry_id = dry_kiln.unit_number
  t.check("dry_kiln_tracked", storage.kilns[dry_id] ~= nil)
  t.eq("dry_kiln_zero_water", storage.kilns[dry_id].water_tiles, 0)
  fuel_and_load(dry_kiln)

  -- Zone B: Shoreline kiln at (-40.5, 0.5) with 3 adjacent water tiles on its north edge (y = -2).
  set_area_tiles(surface, -46, -6, -34, 6, "grass-1")
  clear_zone(surface, -45, -5, -35, 5)
  set_area_tiles(surface, -42, -2, -40, -2, "water")
  shore_kiln = surface.create_entity({ name = KILN, position = { -40.5, 0.5 }, force = "player", raise_built = true })
  t.check("shore_kiln_placed", shore_kiln and shore_kiln.valid)
  shore_id = shore_kiln.unit_number
  t.eq("shore_kiln_water_count", storage.kilns[shore_id].water_tiles, 3)
  shore_bar_bg = storage.kilns[shore_id].bar_bg
  shore_bar_fg = storage.kilns[shore_id].bar_fg
  t.check("thermal_bar_created", shore_bar_bg and shore_bar_bg.valid and shore_bar_fg and shore_bar_fg.valid)
  shore_ore_inserted = fuel_and_load(shore_kiln)

  -- Zone C: Two crowded dry kilns side-by-side at (0.5, 40.5) and (3.5, 40.5) (distance = 3 <= 5.5).
  set_area_tiles(surface, -6, 34, 10, 46, "grass-1")
  clear_zone(surface, -5, 35, 9, 45)
  crowd_a = surface.create_entity({ name = KILN, position = { 0.5, 40.5 }, force = "player", raise_built = true })
  crowd_b = surface.create_entity({ name = KILN, position = { 3.5, 40.5 }, force = "player", raise_built = true })
  t.check("crowded_kilns_placed", crowd_a and crowd_a.valid and crowd_b and crowd_b.valid)
  crowd_a_id = crowd_a.unit_number
  crowd_b_id = crowd_b.unit_number
  t.check("crowded_neighbors_cached",
    storage.kilns[crowd_a_id].neighbors[crowd_b_id] == true and storage.kilns[crowd_b_id].neighbors[crowd_a_id] == true)
  t.check("solo_has_no_neighbors", next(storage.kilns[dry_id].neighbors) == nil)
  crowd_a_bar_fg = storage.kilns[crowd_a_id].bar_fg
  fuel_and_load(crowd_a)
  fuel_and_load(crowd_b)

  -- Chain stage 3 -> 4 -> 5 -> 6 sequentially via nested wait_until so each stage starts after the previous completes.
  t.wait_until("crowded_kiln_overheats", function()
    return storage.kilns[crowd_a_id] and storage.kilns[crowd_a_id].locked
  end, 600, function()
    t.check("crowded_disabled_by_script", crowd_a.disabled_by_script)
    t.eq("crowded_effect_cleared_on_lockout", crowd_a.local_effect, {})
    t.check("crowded_red_status_diode",
      crowd_a.custom_status and crowd_a.custom_status.diode == defines.entity_status_diode.red)
    t.check("overheat_counter_incremented", storage.overheats >= 1, storage.overheats)
    t.check("dry_solo_not_yet_locked", not storage.kilns[dry_id].locked,
      string.format("dry_heat=%.1f", storage.kilns[dry_id].heat))

    crowd_a.destroy({ raise_destroy = true })
    t.check("neighbor_unlinked_on_destroy",
      storage.kilns[crowd_b_id] and storage.kilns[crowd_b_id].neighbors[crowd_a_id] == nil)
    crowd_b.destroy({ raise_destroy = true })
    t.check("destroyed_kilns_untracked", storage.kilns[crowd_a_id] == nil and storage.kilns[crowd_b_id] == nil)
    t.check("destroyed_kiln_bar_cleaned", not crowd_a_bar_fg.valid)

    -- Stage 4: Wait for solo dry kiln to overheat while shoreline kiln holds the 50..89% sweet spot.
    t.wait_until("dry_solo_overheats", function()
      return storage.kilns[dry_id] and storage.kilns[dry_id].locked
    end, 700, function()
      local shore_rec = storage.kilns[shore_id]
      t.check("dry_solo_locked", dry_kiln.disabled_by_script)
      t.check("shore_never_locked", not shore_rec.locked and not shore_kiln.disabled_by_script,
        string.format("heat=%.1f", shore_rec.heat))
      t.check("shore_holds_sweet_spot", shore_rec.heat >= 50 and shore_rec.heat < 90,
        string.format("heat=%.1f", shore_rec.heat))
      local eff = shore_kiln.local_effect
      t.check("shore_has_local_effect", eff ~= nil and eff.speed >= 0.5 and eff.productivity >= 0.25,
        eff and string.format("spd=%.2f prod=%.2f", eff.speed or 0, eff.productivity or 0) or "nil")
      t.check("shore_green_status_diode",
        shore_kiln.custom_status and shore_kiln.custom_status.diode == defines.entity_status_diode.green)

      -- Verify real productivity output: plates produced strictly exceed iron ore consumed (1:1 base recipe).
      local ore_left = shore_kiln.get_inventory(defines.inventory.crafter_input).get_item_count("iron-ore")
      local ore_consumed = shore_ore_inserted - ore_left
      local plates_out = shore_kiln.get_inventory(defines.inventory.crafter_output).get_item_count("iron-plate")
      t.check("shore_produced_plates", plates_out > 0 and shore_kiln.products_finished > 0,
        string.format("plates=%d finished=%d", plates_out, shore_kiln.products_finished))
      t.check("shore_productivity_active",
        shore_kiln.bonus_progress > 0 and (plates_out + shore_kiln.bonus_progress) > ore_consumed,
        string.format("plates=%d ore_consumed=%d bonus_progress=%.3f", plates_out, ore_consumed, shore_kiln.bonus_progress))

      -- Stage 5: Wait for solo dry kiln to cool <= 35% and recover from lockout.
      t.wait_until("dry_solo_recovers_from_lockout", function()
        return storage.kilns[dry_id] and not storage.kilns[dry_id].locked
      end, 500, function()
        t.check("dry_solo_re_enabled", not dry_kiln.disabled_by_script)
        t.check("dry_solo_cooled_below_unlock", storage.kilns[dry_id].heat <= 35,
          string.format("heat=%.1f", storage.kilns[dry_id].heat))

        -- By recovery (~4s later in the sweet spot), productivity has emitted strictly more plates than ore removed.
        local ore_left_late = shore_kiln.get_inventory(defines.inventory.crafter_input).get_item_count("iron-ore")
        local ore_consumed_late = shore_ore_inserted - ore_left_late
        local plates_out_late = shore_kiln.get_inventory(defines.inventory.crafter_output).get_item_count("iron-plate")
        t.check("shore_productivity_created_bonus_plates", plates_out_late > ore_consumed_late,
          string.format("plates=%d ore_consumed=%d", plates_out_late, ore_consumed_late))

        -- Distant tile change must NOT rescan shoreline kiln (verified with a sentinel);
        -- landfilling its own adjacent water must live-update water_tiles to 0.
        storage.kilns[shore_id].water_tiles = 99
        set_area_tiles(surface, 36, -4, 36, -4, "dirt-1")
        t.eq("distant_tile_change_skips_shore_kiln", storage.kilns[shore_id].water_tiles, 99)
        set_area_tiles(surface, -42, -2, -40, -2, "grass-1")
        t.eq("tile_change_refreshed_water_to_zero", storage.kilns[shore_id].water_tiles, 0)

        -- Mining shore_kiln banks its products_finished and destroys its LuaRenderObjects.
        local made = shore_kiln.products_finished
        local banked_before = storage.banked
        t.check("player_mines_shore_kiln", t.player().mine_entity(shore_kiln, true))
        t.eq("mined_products_banked", storage.banked, banked_before + made)
        t.check("mined_kiln_untracked", storage.kilns[shore_id] == nil)
        t.check("render_bars_destroyed_on_mine", not shore_bar_bg.valid and not shore_bar_fg.valid)

        -- Hold total at GOAL - 1 (249) across a full 30-tick update() by clearing dry_kiln's input first,
        -- then re-feed ore so a real smelt crosses GOAL and triggers victory.
        dry_kiln.get_inventory(defines.inventory.crafter_input).clear()
        t.after(95, function()
          local dry_before_win = dry_kiln.products_finished
          storage.banked = GOAL - 1 - dry_before_win
          t.after(35, function()
            t.check("no_premature_victory_after_update_at_249", storage.won_tick == nil)
            dry_kiln.insert({ name = "iron-ore", count = 5 })

            -- Stage 6: Real smelting completion in dry_kiln pushes total_smelted >= GOAL and triggers victory.
            t.wait_until("victory_triggered_by_real_smelt", function()
              return storage.won_tick ~= nil
            end, 300, function()
              t.check("real_smelt_crossed_goal", dry_kiln.products_finished > dry_before_win,
                string.format("before=%d after=%d", dry_before_win, dry_kiln.products_finished))
              t.check("won_tick_recorded", storage.won_tick > 0, storage.won_tick)
              dry_kiln.destroy({ raise_destroy = true })
              t.check("all_kilns_cleaned", next(storage.kilns) == nil)
              t.done()
            end)
          end)
        end)
      end)
    end)
  end)
end)

-- Step 2: After 150 ticks (5 thermal steps = 2.5s), crowded pair must heat noticeably faster than solo dry kiln,
-- and solo dry kiln heats faster than shoreline-quenched kiln.
t.at(155, function()
  local h_shore = storage.kilns[shore_id].heat
  local h_dry = storage.kilns[dry_id].heat
  local h_crowd = storage.kilns[crowd_a_id].heat
  t.check("all_kilns_heating", h_shore > 15 and h_dry > 20 and h_crowd > 30,
    string.format("shore=%.1f dry=%.1f crowd=%.1f", h_shore, h_dry, h_crowd))
  t.check("crowding_heats_faster_than_solo", h_crowd > h_dry + 5,
    string.format("crowd=%.1f vs dry=%.1f", h_crowd, h_dry))
  t.check("water_cools_relative_to_dry", h_shore < h_dry,
    string.format("shore=%.1f vs dry=%.1f", h_shore, h_dry))
  t.check("hud_label_created", t.player().gui.top.ember_kiln_status ~= nil)
end)
