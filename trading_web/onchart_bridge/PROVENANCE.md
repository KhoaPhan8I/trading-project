# Provenance — vendored `onchart_bridge`

These modules are a read-only vendored copy of the ON-CHART AGI stdlib bridge
(`onchart_agi/bridge/`) from the `onchart-agi` worktree, commit
`2cfa030` ("feat(onchart-agi): add 100% on-chart MT5 AGI control center with
FCC council bridge, risk caps, skills and tests").

Copied files:

- `config.py`, `schema.py`, `fcc_client.py`, `indicators.py`, `risk.py`,
  `council.py`, `memory.py`, `skills_loader.py`

Changes made:

1. `council.py` now imports `from . import indicators, risk, schema` instead of
   `from onchart_agi.bridge import ...`, so the package is self-contained inside
   `trading_web`.
2. `council.py` `run_council` rotates the analyst model preference list per
   analyst (`analyst_models[i:] + analyst_models[:i]`). With the live FCC gateway
   on this machine, 3 parallel analysts all hitting the same first model caused
   upstream rate limiting / 60s+ timeouts; rotating spreads them across the 4
   configured free models. Council logic, schema and deterministic risk rules
   are otherwise untouched.

The `skills/*/SKILL.md` prompts were copied unchanged from `onchart_agi/skills/`.

Why vendor instead of importing the sibling worktree: the `agi-webapp` branch
does not contain `onchart_agi/`, and a trading server must not depend on the
filesystem layout of another git worktree. `trading_web/app.py` consumes these
modules directly (`council.run_council`, `risk.evaluate_risk`,
`risk.calc_lot`, `indicators.compute_features`, `MemoryStore`, `SkillLoader`,
`FCCClient`, `schema.validate_verdict`), not a re-implementation.
