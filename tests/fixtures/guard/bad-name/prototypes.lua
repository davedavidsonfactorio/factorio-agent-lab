local item = table.deepcopy(data.raw.item["iron-chest"])
item.name = "foo-machine"
item.place_result = nil
data:extend({ item })
