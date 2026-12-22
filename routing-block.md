# Model routing (orchestration-kit)

Claude Code runs Claude subagents natively; the kit adds Codex. Model cards and six task kinds (read,
review, build, deep_build, draft, judge) are in `{{KIT}}/models.md`. Load the
`orchestration-kit:codex-orchestration` skill before the first Codex dispatch.

- Codex takes volume: `{{KIT}}/bin/codex-fleet --kind <kind> --prompt "<task>"`. An override of a kind's
  default gives `--model`, `--effort` and a `--reason`.
- Claude subagents: the cards say where Sonnet or Haiku is enough and where Opus earns its cost.
- Work one model family wrote is best checked once by the other.
- Subscription auth only through the vendors' own CLIs.
