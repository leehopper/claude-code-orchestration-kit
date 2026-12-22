# How it works

Claude Code already runs Claude subagents, and Codex already has a headless mode. The kit adds the parts
between them: a routing table, a launcher that prices each run, and the numbers you need before a large batch.

## Principles

- **Inform the model.** The cards and the skill say what fits a task and what it costs. How Claude Code and
  Codex do the work is left to them.
- **Enforce only hard limits.** Auth, prices, the routing table's shape and what may enter git are checked in
  code, with tests. Everything else is advice.
- **Never report an unknown as zero.** A run that times out has no final usage report. Its ledger row stays
  open until `bin/reconcile` recovers the tokens from Codex's own session file.
- **Use what is native.** There is no daemon, proxy, framework or package to install.

## The routing table

`seats.json` is the one place that names models, efforts and prices. `bin/seat validate` checks it against
`seats.schema.json`. `bin/kind resolve <kind>` prints what a task kind resolves to.

Six task kinds cover the work: `read`, `review`, `build`, `deep_build`, `draft` and `judge`. Each has a Codex
default, a Claude default and, except for `judge`, a step-up. The Claude side is the six agents in `agents/`.
To pick another model or effort you give `--model`, `--effort` and a `--reason`, and the ledger records the reason.

Prices are dated rows, so an old run keeps the price of its day. Add a row when a vendor changes a price.

## A Codex run

`bin/codex-fleet` takes one prompt, or a batch of items with a template and an optional output schema.

1. It resolves the kind to a model and effort.
2. It estimates the cost from your own past runs of that kind and compares it with what is left of the weekly
   Codex window. It refuses a batch that would not fit, and warns about one that is ahead of an even pace.
   With too little history it asks for an estimate and a reason.
3. It runs `codex exec` with the network off and a sandbox that cannot read Codex's credentials. A run can
   write only with `--write`, and only under `--cwd`.
4. It records input, cached, output and reasoning tokens for each attempt, timeouts included.
5. It keeps the state on disk, so you can resume a run by name or collect its results later.

With `--write` in a linked worktree on a `codex/` branch, Codex can commit its own work to `codex/` branches.
To do that it needs write access to the object store that the worktree shares with your main clone, so a
faulty run could damage unpushed history. Use a separate clone when that matters.

## Usage and cost

| Command | What it shows |
| --- | --- |
| `bin/agent-budget --live --account --brief` | The past week's usage at list prices, the live Codex window and the signed-in Codex account |
| `bin/model-mix` | The past week by model and by call path |
| `bin/claude-pace` | Whether Claude's weekly meter is ahead of an even pace |
| `bin/reconcile` | Fills in unpriced attempts, then deletes finished Codex sessions older than 7 days (`--keep` stops the deletion) |

Dollar figures are API list prices. On a subscription they compare one model with another, and are not a bill.

`bin/claude-pace` needs the `rate_limits` that Claude Code gives a status line script. Pipe the script's input
to `bin/claude-pace --stdin`, or have the script save `{"at": <epoch seconds>, "rate_limits": {...}}` to
`~/.claude/plan-meter.json`. Without a reading from the last 15 minutes, the pace shows as unknown.

### Set the conversion for your plan

The budget check turns credits into points of your weekly Codex window. OpenAI publishes no such figure, and
it depends on your plan. The shipped `sizing.codex_window.credits_per_point` is a rough estimate for a ChatGPT
Pro window. On a smaller plan it is far too high, and the check would approve too much. To set your own, note
the percentage the live meter shows, run some work, and divide the credits the kit recorded by the points the
meter moved.

## Hooks

The plugin's hooks never block a tool call.

- After you commit, one line shows the session's calls, context size and the work still in flight.
- When a Codex batch has ended and nobody has collected it, a line says so.
- Before automatic compaction the hook saves the work in flight, and afterwards it puts that list back.
- After an edit to a plan or design file, a reminder says that a deeper model may be worth a pass. A repo can
  list more paths in a `.premium-paths` file.

## Other tools

- `bin/evidence` reports what changed between two commits and the results of the gate commands you name.
- `bin/gauntlet-review` runs [Code Gauntlet](https://github.com/liatrio-labs/claude-code-gauntlet) headless on
  a pull request. It needs that plugin.
- `bin/check-paths` and the hooks in `.githooks/` refuse credentials, ledgers and transcripts in commits.
