-- Runtime script. Keep mutable state in `storage` (not `global`): it is saved with the map.
script.on_init(function()
  storage.started = true
end)

-- Each mod and the scenario have their own `storage`: tests read yours through a remote interface.
remote.add_interface("hello-mod", {
  started = function() return storage.started == true end,
})
