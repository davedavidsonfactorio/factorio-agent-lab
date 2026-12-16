-- Test scenario: your mod is loaded, then this scenario starts a fresh map. Set up what the test needs in
-- on_init; the harness runs the checks in test.lua. Keep the last line as is.
script.on_init(function()
  game.surfaces[1].create_entity({ name = "wooden-chest", position = { 0, 0 }, force = "player" })
end)

if script.test_arg == "test" then require("test") end
