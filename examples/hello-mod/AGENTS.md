# Hello mod

## Factorio Agent Lab engine

This mod is built and checked with the Factorio Agent Lab engine
(https://github.com/davedavidsonfactorio/factorio-agent-lab). `lab` is `bin/lab` in that checkout.

```bash
lab mod check .        # static checks + loads the mod in headless Factorio + checks every sprite spec
lab mod test .         # runs every test scenario (lab-tests/<name>/, scenarios/<name>/test.lua)
lab mod bench .        # UPS cost over the same map without this mod (add --budget-ms 1.0 to enforce)
lab api search <term>  # the 2.1 API reference that ships with the game: check before you call
```

Skills in the engine checkout's `skills/`: factorio-2-1-api, headless-testing, blender-sprites. Do not trust
memory of Factorio 1.1/2.0 APIs. Done means `lab mod check .` and `lab mod test .` pass; never claim a pass you
did not see in the output.
