local item = table.deepcopy(data.raw.item["iron-chest"])
item.name = "good-proto-crate"
item.icon = "__factorio-agent-lab__/scenarios/good-proto/graphics/icon.png"
item.place_result = nil
data:extend({
  item,
  { type = "recipe", name = "good-proto-crate", enabled = false, ingredients = {}, results = { { type = "item", name = "good-proto-crate", amount = 1 } } },
})
