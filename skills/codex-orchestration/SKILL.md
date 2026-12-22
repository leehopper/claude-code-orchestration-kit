---
name: codex-orchestration
description: >-
  Load before the first Codex dispatch in any repo. How to bring Codex into the mix alongside Claude
  Code's own subagents: which model for which task, how to launch it, what it costs, and the hard limits.
---

# Codex orchestration

Claude Code runs Claude subagents natively; this kit adds Codex. By default Codex takes volume, which saves
Claude usage, and a second model family catches what the first missed. `${CLAUDE_PLUGIN_ROOT}/models.md` has
the model cards and six task kinds (read, review, build, deep_build, draft, judge) with a Codex and a Claude
default each. `bin/` below means `${CLAUDE_PLUGIN_ROOT}/bin/`; use that full path, which is what the
permission rules match.

## Budget

`bin/agent-budget --live --account --brief` shows the Claude week, the Codex window and the live Codex
account. Check that it is the account the user means to spend from. `bin/claude-pace` and `bin/model-mix`
are there when pace or the model split matters.

## Launching Codex

    bin/codex-fleet --kind <kind> --prompt "<task>"
    bin/codex-fleet --kind <kind> --model <alias> --effort <e> --reason "<why>" --prompt -

A single `--prompt` (`-` reads stdin) returns plain text; adding `--schema` returns JSON. A batch adds
`--name`, `--items` (JSONL with an `id`), `--template` (`str.format`, so double literal braces) and
`--schema`, and collects with the same inputs plus `--collect out.json`; `--dry-run` shows the rendered
prompts. `--write --cwd <dir>` lets Codex edit a tree. `estimate_required` asks for `--estimate-credits` and
`--estimate-reason` (a kind with no history on its model needs one); exit 3 means the usage limit until the
reset. A long run can go in the background: there is no silence stop; `--timeout` and the default 3-hour
backstop bound it. `--status` shows seconds since the last event and open items. Launch through
`codex-fleet`, not the Codex plugin's companion or rescue agent: those skip the priced ledger.

`bin/codex-fleet --resume <name> --prompt "<message>"` continues a run's own Codex thread with its full
context; add `--item <id>` to resume one batch item through the same priced path. It can answer a question,
redirect work, or step up effort (`--effort <e> --reason "<why>"`) without starting over. `--status` shows
each attempt's thread. A message cannot reach a turn already in progress; it goes in on the next resume.

## Coordinating with Codex

Brief Codex on the goal, the writable paths and the checks that matter; how it gets there is its own
harness's job. A few facts about running it from here:

- Codex commits its own work when `--write --cwd` is a linked worktree on a `codex/` branch (`git worktree
  add -b codex/<name> <dir>`, in a repo without `extensions.worktreeConfig`); it can move `codex/` branches
  only. Land it from the session's checkout with `git cherry-pick -n` or `git merge --squash`, then `git
  commit`, so the pre-commit hook runs (a plain cherry-pick or fast-forward skips it). Run no git inside
  that worktree: the run could repoint its git links at a planted config. Clean up by deleting the folder,
  `git worktree prune` and `git update-ref --no-deref -d`. Elsewhere the session commits Codex's work.
- Before committing, the session reads any change to hook files or the scripts they run (in this kit
  `.githooks/` and `bin/check-paths`), since its own commit runs them.
- Repeat `--codex-arg=ARG`; only `--config=features.<name>=<v>`, `--enable=<name>`, `--disable=<name>`
  and `--search` are accepted. `--network --write --reason "<why>"` enables sandbox network access and
  records the reason; network is off by default. The sandbox denies reading `~/.codex/auth.json` and
  `~/.codex/config.toml`.
- `--schema` uses strict structured output: an object root, `additionalProperties: false`, every
  property required, optional values as a null union.
- Every brief carries the deny list: `.env` files, `auth.json`, `~/.codex` and other credential
  files. `~/.codex/config.toml` can hold secrets or be managed: never read it into a prompt or edit it.
- Work one family wrote is best checked once by the other before it ships.

## Fable and Astra

Ordinary overrides, for when the work calls for them (`models.md`). Good fits: an irreversible change or data
deletion, a public interface, a design later work depends on, the kit's routing or pricing, a plan spanning
several sessions, or any task where the deeper model earns its cost. Fable is a Claude subagent (`model:
fable`); Astra is `bin/codex-fleet --kind <kind> --model astra --effort <e> --reason "<why>"`.

A Claude kind agent's effort comes from its frontmatter; the Agent tool's `effort` overrides it.
Raise it up to xhigh with a reason when the task needs it; Workflow agents stay capped at high.

## Hard limits

Subscription login only through the vendors' own CLIs, never a proxy, router or the Agent SDK on
subscription OAuth (`docs/auth-policy.md`). Codex runs from any Claude Code session doing work its user
asked for, watched or not; never from cron, launchd, CI or another scheduler
that calls the launcher with no session driving it.
