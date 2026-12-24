# Privacy

The kit has no server and no telemetry. Its author receives nothing from your use of it.

- **Sent:** prompts, and the files Codex reads, go to OpenAI through your `codex` login. Claude subagents run
  inside your own Claude Code session, which sends to Anthropic. Their terms and privacy policies apply.
- **Read:** local Claude Code and Codex session files, to count tokens. The budget tools read the account
  details in Codex's `auth.json` to show which account is live, and never print its tokens.
- **Kept:** `~/.claude/orchestration-state/` (or `$OKIT_STATE_DIR`) holds the ledger, prompts, results, run logs
  and a log of subagent, workflow and Codex launches with their short descriptions and file paths. It stays on
  your machine until you delete it.
- **Deleted:** `bin/reconcile` deletes finished Codex sessions that the kit started, 7 days after their last
  use. Run it with `--keep` to stop that.
