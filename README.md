# Claude Code Orchestration Kit

[![CI](https://github.com/leehopper/claude-code-orchestration-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/leehopper/claude-code-orchestration-kit/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**Bring Codex into Claude Code, and know what each run costs.**

Claude Code is good at running Claude subagents. This plugin lets the same session hand work to OpenAI's Codex
CLI too: it says which model fits the task, launches it, prices every attempt and checks your weekly window
before a large batch.

## Why use it

- **You get a second opinion from another model family.** Codex can check what Claude wrote, and the reverse.
- **Your Claude usage lasts longer.** Reading, reviewing and bounded builds can go to Codex.
- **You see the cost.** Each attempt is recorded with its tokens and list price, including the ones that time out.
- **Batches stop before they hit the limit.** The kit estimates a batch from your own history and refuses one
  that will not fit in what is left of the week.
- **There is little to it.** It is standard-library Python and Markdown, with no server, proxy or telemetry.

## Task kinds

| Kind | For | Codex default | Claude default |
| --- | --- | --- | --- |
| `read` | Extracting facts from sources | Terra, medium | Haiku, medium |
| `review` | Finding and refuting defects | Terra, medium | Sonnet, medium |
| `build` | A bounded change | Sol, high | Sonnet, medium |
| `deep_build` | A change across modules | Sol, high | Opus, medium |
| `draft` | Records and summaries | Terra, medium | Sonnet, medium |
| `judge` | The final acceptance check | Sol, xhigh | Opus, high |

[models.md](models.md) has a short card for each model. The defaults are opinions, kept in
[seats.json](seats.json), and any run can override them with a reason.

## Install

You need:

- macOS or Linux, git and Python 3.11 or newer
- Claude Code 2.1.354 or newer
- Codex CLI 0.155.0 or newer, signed in

Clone the kit somewhere permanent, because the plugin runs from the clone:

```bash
git clone https://github.com/leehopper/claude-code-orchestration-kit.git ~/src/orchestration-kit
```

Add these two lines to `~/.claude/CLAUDE.md` where you want the routing notes to go:

```text
<!-- orchestration-kit:routing:begin -->
<!-- orchestration-kit:routing:end -->
```

Then see what the installer would do, and run it:

```bash
~/src/orchestration-kit/bin/bootstrap --dry-run
~/src/orchestration-kit/bin/bootstrap
```

It installs the plugin, writes the notes between those two lines, and prints permission rules that you can add
to `settings.json` yourself. With those rules in place, Codex runs start without asking you first.

Last, [set the usage conversion for your plan](docs/how-it-works.md#set-the-conversion-for-your-plan). The
shipped figure is an estimate for ChatGPT Pro, and on a smaller plan the budget check would approve too much.

To remove it, run these, then delete the text between the two lines in `~/.claude/CLAUDE.md`, any permission
rules you added, the clone, and `~/.claude/orchestration-state/`, which holds your prompts, results and logs:

```bash
claude plugin uninstall orchestration-kit@orchestration-kit
claude plugin marketplace remove orchestration-kit
```

## Use

Ask in plain words, such as "have Codex review this branch", and Claude Code loads the plugin's skill. You can
also run the launcher yourself. These examples assume you are in the clone:

```bash
bin/codex-fleet --kind review --cwd ~/src/my-app --prompt "Review the last commit for bugs" \
  --estimate-credits 50 --estimate-reason "first run, a guess"
bin/codex-fleet --resume <name> --prompt "Now check the tests" \
  --estimate-credits 50 --estimate-reason "first run, a guess"
bin/agent-budget --live --brief
```

A kind needs three successful runs on the same model family in the last 28 days before the kit can estimate from
your own history. Until then each run, a resume included, asks for `--estimate-credits` and `--estimate-reason`.
A credit is the unit OpenAI meters Codex in. The estimate is compared with what is left of your week, and a run
that would not fit is refused, so guess a realistic upper figure. Once you have history, drop the two flags; a
run still asks for them if too many recent ones ended without a known cost.
Each run prints its name when it starts, for `--resume`.

[How it works](docs/how-it-works.md) covers batches, write access, the ledger and the hooks.

## What it reads, writes and sends

- It sends prompts to OpenAI through your own `codex` login. The Claude subagents it describes run inside your
  own Claude Code session. It contacts nothing else itself.
- It reads your local Claude Code and Codex session files to count tokens.
- It keeps its ledger and logs in `~/.claude/orchestration-state/`, on your machine.
- Its hooks run in every Claude Code session while the plugin is enabled. They log subagent and Codex
  launches, and never block.

See [PRIVACY.md](PRIVACY.md), [SECURITY.md](SECURITY.md) and the [auth policy](docs/auth-policy.md).

## Limits

- The kit is one developer's daily tool, shared as is. Models and prices change, so check the dates in `seats.json`.
- The author uses it on macOS. The tests also run on Linux. On Linux, bootstrap does not read managed Claude
  Code settings when it checks for a router.
- Windows is not supported.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report bugs in
[issues](https://github.com/leehopper/claude-code-orchestration-kit/issues).

## License

[Apache 2.0](LICENSE)
