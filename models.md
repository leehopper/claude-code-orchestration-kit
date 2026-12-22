# Model cards - 2026-12-21

Read before delegation. Cards guide judgment; they are not a router or a ranking.
The defaults assume that Codex usage is more plentiful than Claude usage, so Codex takes volume.
If yours is the other way round, change `task_kinds` in `seats.json` and these cards.
An override needs a task reason and never widens writable scope.
The advice combines vendor guidance, public benchmarks and the author's use. It is not a benchmark.

## Opus 5.6
ID: `claude-opus-5-6`. Choose for the driver, consequential checks, deep builds and main stage plans.
Effort: medium for red team and blocker or major final checks; high for final judging.
Limit: it can read more than a task needs, so scope research. A safeguard can hand a request to an older
Opus, which books both models.

## Sonnet 5.6
ID: `claude-sonnet-5-6`. Choose routine cross-family review, refute, judgment recon, builds and summaries.
Effort: medium, including decision and roadmap records. Past medium, step to Opus rather than Sonnet high.
Limit: Sonnet low suits cheap volume, not review; it checks less.

## Haiku 5.5
ID: `claude-haiku-5-5`. Choose supplied-source extraction, PR bodies and fixed-shape records.
Effort: medium. Use Sonnet for judgment recon and for summaries that other agents read.
Limit: not a default for semantic grading. Prompts over 100,000 tokens cost five times as much.

## Fable 5.2
ID: `claude-fable-5-2`. Choose for design passes and any task where its depth earns its cost.
Effort: high, the Workflow cap; the Agent tool may set xhigh.
Limit: it costs twice as much as Opus 5.6, so say what Opus at xhigh would miss.

## Luna
ID: `gpt-6-luna`. Choose fixed-schema extraction and single-finding refute; fallback for review.
Effort: high. Step up extraction or refute to Terra medium.
Limit: avoid ambiguous builds and broad rewrites.

## Terra 6.1
ID: `gpt-6.1-terra`. Choose review lenses, judgment extraction and recon, mechanical fixes and prose drafts.
Effort: medium; low or medium for prose. Step up complex coding to Sol, and a risky change's review to Sol high.
Limit: it can miss defects that Sol high finds, and long lists can come back incomplete, so count what
returns. Its tokens cost ten times Luna's.

## Sol 6.2
ID: `gpt-6.2-sol`. Choose bounded builds, logic fixes, refactors, hard fixes and structured plans.
Effort: high, stepping to xhigh; xhigh for red team, closure and final judging. Review step-up: medium;
for a risky change, override to high with a reason.
Limit: bound its writable scope, and allow long builds time to finish.

## Astra 6.3
ID: `gpt-6.3-astra`. Choose for design passes and any task where its depth earns its cost.
Effort: xhigh for depth; low or medium for wide, shallow questions.
Limit: it costs four times as much per token as Sol, and long runs multiply that.

## Task kinds

Opus and Sonnet below mean 5.6, Haiku 5.5. L/M/H/X mean low/medium/high/xhigh. Step-ups need a task reason.

| Kind | Codex default -> step-up | Claude default -> step-up |
|---|---|---|
| read | Luna H fixed schema; Terra M judgment -> Sol H | Haiku M supplied facts -> Sonnet M judgment |
| review | Terra M lens -> Sol M (risky change: override to Sol H); Luna H refute -> Terra M | Sonnet M -> Opus M blocker/major or red team |
| build | Sol H -> X; Terra M mechanical -> Sol H | Sonnet M -> deep_build |
| deep_build | Sol H -> X | Opus M |
| draft | Terra L/M prose -> Sol H; Sol H plans -> X | Haiku M fixed; Sonnet M records; Opus M main plan |
| judge | Sol X; no ordinary step-up | Opus H; no ordinary premium step-up |

Fixed-schema read steps to Terra M before hard recon uses Sol H. Red team and closure use Sol X.
Claude main structured plans and handoffs use Opus M; summaries others read use Sonnet M.
Final checks use the family other than the last substantive editor.
Never default to max or ultra. Claude Workflow effort stays at or below high; the Agent tool's `effort`
may raise a kind agent's level to xhigh with a reason.
