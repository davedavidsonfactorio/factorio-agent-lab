local item = table.deepcopy(data.raw.item["iron-chest"])
item.name = "bad-path-crate"
item.place_result = nil
item.icon = "__factorio-agent-lab__/scenarios/good-proto/graphics/icon.png"
data:extend({ item })
