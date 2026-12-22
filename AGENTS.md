# AGENTS.md

This repository is a Claude Code plugin that adds Codex beside Claude's own subagents. `docs/how-it-works.md`
describes the design.

- Inform the model instead of prescribing how it works. Enforce only hard limits, in code, with a test.
- Use what Claude Code or Codex already does before adding a mechanism.
- Scripts in `bin/` and `hooks/` are standard-library Python 3.11. Add no dependency, daemon or framework.
- Hooks must never block a tool call or fail loudly.
- An unknown cost stays unknown. Never record it as zero.
- `seats.json` holds every model name, effort and price. Date each price row and name its source. Add a row
  when a price changes and keep the old one.
- Never commit credentials, ledgers, usage data, session transcripts or Codex session files. `.githooks`
  refuses them; turn it on with `git config core.hooksPath .githooks`, and never bypass it.
- Tests build their own data in a temporary directory. They never read a real home directory or call a model.
- A change to a file the plugin ships needs a higher version in `.claude-plugin/plugin.json` and a line in
  `CHANGELOG.md`.
- Run `python3 -m unittest discover -s tests` before you commit.
