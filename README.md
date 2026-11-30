# 100 år sedan

What Svenska Dagbladet printed exactly 100 years ago today, as today's feed.

- `editions/<1926-date>/edition.json` + `img/`: one edition, the source of truth
- `templates/`: HTML (Jinja) + CSS
- `scripts/build.py`: renders all editions → `_site/` (home = project note, `/feed/` = latest edition, `/<date>/`, `/archive/`, `/about/`, `/stats/` back office)
- `scripts/generate.py`: KB issue → Claude (map, read, compose) → photo crops → hindsight guard → `edition.json`
- `prompts/rules.md`: the editorial rules the compose step follows
- `tests/test_offline.py`: whole pipeline with KB/Wikipedia/Claude faked
- `.github/workflows/generate.yml`: run the generator for a date (manual), commit, deploy
- `scripts/probe.py`: checks KB reachability and when each issue unlocks → `probe-log.csv`
- `.github/workflows/pages.yml`: build + deploy to GitHub Pages on push
- `.github/workflows/kb-probe.yml`: runs the probe around midnight

Local: `pip install jinja2 && python scripts/build.py && open _site/index.html`
