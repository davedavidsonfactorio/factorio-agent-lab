-- Additive prototypes for pulse-forge. Every name starts with "pulse-forge-"; graphics live in graphics/.
-- The recipe starts disabled; control.lua enables it inside this scenario only.

local GFX = "__factorio-agent-lab__/scenarios/pulse-forge/graphics/pulse-forge-anvil"
local FRAME = 384 -- px, from `lab.py render ... --emit-lua`
local FRAMES = 16

local function layer(file, extra)
  local l = { filename = GFX .. file, width = FRAME, height = FRAME, scale = 0.5 }
  for k, v in pairs(extra or {}) do l[k] = v end
  return l
end

local anvil = table.deepcopy(data.raw["assembling-machine"]["assembling-machine-2"])
anvil.name = "pulse-forge-anvil"
anvil.icon = GFX .. "-icon.png"
anvil.icon_size = 64
anvil.icons = nil
anvil.minable = { mining_time = 0.2, result = "pulse-forge-anvil" }
anvil.collision_box = { { -0.85, -0.85 }, { 0.85, 0.85 } }
anvil.selection_box = { { -1, -1 }, { 1, 1 } }
anvil.crafting_categories = { "crafting" }
anvil.crafting_speed = 2
anvil.energy_source = { type = "void" }
anvil.energy_usage = "1kW"
anvil.fluid_boxes = nil
anvil.fluid_boxes_off_when_no_fluid_recipe = nil
anvil.module_slots = 0
anvil.allowed_effects = {}
anvil.next_upgrade = nil
anvil.fast_replaceable_group = nil
anvil.circuit_connector = nil
anvil.circuit_wire_max_distance = 0
anvil.water_reflection = nil
anvil.graphics_set = {
  idle_animation = { layers = {
    layer("-idle.png", { repeat_count = FRAMES }),
    layer("-shadow.png", { repeat_count = FRAMES, draw_as_shadow = true }),
  } },
  animation = { layers = {
    layer("-working.png", { frame_count = FRAMES, line_length = 8, animation_speed = 0.5 }),
    layer("-shadow.png", { repeat_count = FRAMES, draw_as_shadow = true }),
  } },
}

local item = table.deepcopy(data.raw.item["assembling-machine-2"])
item.name = "pulse-forge-anvil"
item.icon = GFX .. "-icon.png"
item.icon_size = 64
item.icons = nil
item.color_hint = nil
item.order = "z[pulse-forge-anvil]"
item.place_result = "pulse-forge-anvil"

data:extend({
  anvil,
  item,
  {
    type = "recipe",
    name = "pulse-forge-anvil",
    enabled = false,
    energy_required = 2,
    ingredients = { { type = "item", name = "stone", amount = 10 }, { type = "item", name = "iron-plate", amount = 10 } },
    results = { { type = "item", name = "pulse-forge-anvil", amount = 1 } },
  },
})
