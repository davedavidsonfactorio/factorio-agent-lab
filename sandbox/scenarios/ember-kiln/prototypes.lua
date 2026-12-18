-- Additive prototypes for ember-kiln. Every name starts with "ember-kiln-"; graphics live in graphics/.
-- The recipe starts disabled; control.lua enables it inside this scenario only.

local GFX = "__factorio-agent-lab__/scenarios/ember-kiln/graphics/ember-kiln-hearth"
local FRAME = 448 -- px, from `lab.py render ... --emit-lua`
local FRAMES = 16

local function layer(file, extra)
  local l = { filename = GFX .. file, width = FRAME, height = FRAME, scale = 0.5 }
  for k, v in pairs(extra or {}) do l[k] = v end
  return l
end

local hearth = table.deepcopy(data.raw.furnace["steel-furnace"])
hearth.name = "ember-kiln-hearth"
hearth.icon = GFX .. "-icon.png"
hearth.icon_size = 64
hearth.icons = nil
hearth.minable = { mining_time = 0.3, result = "ember-kiln-hearth" }
hearth.collision_box = { { -1.35, -1.35 }, { 1.35, 1.35 } }
hearth.selection_box = { { -1.5, -1.5 }, { 1.5, 1.5 } }
hearth.crafting_categories = { "smelting" }
hearth.crafting_speed = 2.0
hearth.source_inventory_size = 1
hearth.result_inventory_size = 1
hearth.energy_usage = "120kW"
hearth.energy_source = {
  type = "burner",
  fuel_categories = { "chemical" },
  effectivity = 1,
  emissions_per_minute = { pollution = 6 },
  fuel_inventory_size = 1,
}
hearth.allowed_effects = { "speed", "productivity", "consumption", "pollution" }
hearth.effect_receiver = {
  uses_module_effects = false,
  uses_beacon_effects = false,
  uses_surface_effects = false,
  uses_local_effects = true,
}
hearth.next_upgrade = nil
hearth.fast_replaceable_group = nil
hearth.circuit_connector = nil
hearth.circuit_wire_max_distance = 0
hearth.water_reflection = nil
hearth.graphics_set_flipped = nil
hearth.graphics_set = {
  idle_animation = { layers = {
    layer("-idle.png", { repeat_count = FRAMES }),
    layer("-shadow.png", { repeat_count = FRAMES, draw_as_shadow = true }),
  } },
  animation = { layers = {
    layer("-working.png", { frame_count = FRAMES, line_length = 8, animation_speed = 0.35 }),
    layer("-shadow.png", { repeat_count = FRAMES, draw_as_shadow = true }),
  } },
}

local item = table.deepcopy(data.raw.item["steel-furnace"])
item.name = "ember-kiln-hearth"
item.icon = GFX .. "-icon.png"
item.icon_size = 64
item.icons = nil
item.color_hint = nil
item.order = "z[ember-kiln-hearth]"
item.place_result = "ember-kiln-hearth"

data:extend({
  hearth,
  item,
  {
    type = "recipe",
    name = "ember-kiln-hearth",
    enabled = false,
    energy_required = 2,
    ingredients = {
      { type = "item", name = "stone-brick", amount = 10 },
      { type = "item", name = "iron-plate", amount = 10 },
      { type = "item", name = "copper-plate", amount = 5 },
    },
    results = { { type = "item", name = "ember-kiln-hearth", amount = 1 } },
  },
})
