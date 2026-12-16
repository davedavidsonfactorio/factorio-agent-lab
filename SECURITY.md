# Security

## Reporting

Report vulnerabilities privately through GitHub: **Security > Report a vulnerability** on this repository.
Please do not open a public issue or discussion for them. Expect a first answer within a week; this is a hobby
project run in spare time.

## In scope

- Bypasses of the prototype isolation guard (`sandbox/mod/lib/guard.lua`) that let one scenario change
  another scenario or the base game.
- Anything in a released mod zip that could harm a player's game, saves or machine.
- CI or release workflow weaknesses, for example a pull request that can write to the repository or its
  releases.
- Workbench code (`workbench/`) that touches files outside its throwaway instance.

## Not a sandbox

The guard catches mistakes and casual bypasses, not a determined attacker: every scenario's
`prototypes.lua` runs in one Lua state. Maintainers read every contributed Lua file before merging, and
Factorio's own Lua environment has no file or network access. Report a guard bypass anyway: it helps.
