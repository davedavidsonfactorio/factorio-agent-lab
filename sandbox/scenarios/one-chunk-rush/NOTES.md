# Notes: one-chunk-rush

- **Concept:** the whole world is one 32x32 chunk with tiny ore patches and a pond. Make 100 electronic
  circuits as fast as you can; the timer is the score.
- **Agent / model:** Claude Code with Claude Opus, as a seed scenario for the lab.
- **How we worked:** the agent checked `create_surface`, `MapGenSettings.width/height`, production statistics
  and `set_game_state` with `lab.py api` before writing code, then wrote the test first.
- **What the agent got wrong:** iterated `game.players` with `ipairs` (it is a custom table, use `pairs`); the
  in-engine test caught it on the first run.
- **What surprised us:** a 32x32 `MapGenSettings` surface gives an `out-of-map` border for free.
- **Play time / difficulty:** 15 to 25 minutes, medium. Space is the real resource.
