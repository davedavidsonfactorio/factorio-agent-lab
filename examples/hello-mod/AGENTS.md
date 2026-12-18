# Hello mod

## Factorio Agent Lab engine

This mod is built and checked with the Factorio Agent Lab engine
(https://github.com/davedavidsonfactorio/factorio-agent-lab). `lab` is `bin/lab` in that checkout.

```bash
lab mod check . --strict --locale  # static lint + headless load + sprites + unused data + locale coverage
lab mod audit .                    # best-practices audit (all|static|proto|engine|live|package)
lab mod inspect .                  # diff your data.raw prototypes against vanilla (or inspect a single type/name)
lab mod test .                     # runs test scenarios + migration/upgrade tests (--added-later, --upgrade-from DIR)
lab mod bench . --budget-ms 1.0    # UPS cost over vanilla (+ automatic subsystem breakdown when over budget)
lab mod preview . --quantities iron-ore,copper-ore  # headless mapgen PNG preview + resource/entity counts
lab api search <term>              # the 2.1 API reference that ships with the game: check before you call
```

`lab doctor` and `lab mod check|audit|inspect|test|bench|preview` accept `--json` for structured output. Skills in
the engine checkout's `skills/`: factorio-2-1-api, headless-testing, mod-audit, blender-sprites. Do not trust memory of
Factorio 1.1/2.0 APIs. Done means `lab mod check .`, `lab mod audit .`, and `lab mod test .` pass; never claim a pass
you did not see in the output.
