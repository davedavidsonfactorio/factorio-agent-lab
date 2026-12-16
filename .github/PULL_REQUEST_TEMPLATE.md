## What is this?

<!-- Scenario: one or two sentences on the twist. Engine: what changed, why, and who it helps. -->

## Scenario checklist

- [ ] Only touches `sandbox/scenarios/<slug>/`
- [ ] `python3 workbench/lab.py lint <slug>` passes locally
- [ ] `python3 workbench/lab.py test <slug>` passes locally (paste the result line)
- [ ] I played it in the game at least once
- [ ] `NOTES.md` filled in (agent/model, what worked, what broke)
- [ ] Custom art: `art/*.py` committed, `preview/contact.png` looked at

## Engine checklist (delete for a scenario PR)

- [ ] `python3 -m pytest -q` passes locally with Factorio (paste the summary line)
- [ ] New behaviour has a test that fails without it
- [ ] Factorio behaviour you rely on was checked on the real binary (version noted)
- [ ] Docs touched where users meet it (README, docs/your-mod.md, skills, ARCHITECTURE.md)

## Agent notes

<!-- Short summary of NOTES.md: which agent/model, the most useful prompt, the biggest mistake it made. -->
