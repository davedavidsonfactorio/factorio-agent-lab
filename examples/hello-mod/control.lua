-- Runtime script. Keep mutable state in `storage` (not `global`): it is saved with the map.
local function ensure_storage()
  storage.started = true
end

script.on_init(ensure_storage)
script.on_configuration_changed(ensure_storage)

-- Each mod and the scenario have their own `storage`: tests read yours through a remote interface.
remote.add_interface("hello-mod", {
  started = function() return storage.started == true end,
})
