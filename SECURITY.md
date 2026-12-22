# Security policy

## Report a vulnerability

Report it privately through [GitHub's advisory form](https://github.com/leehopper/claude-code-orchestration-kit/security/advisories/new).
Please don't open a public issue. Include the plugin version, the script involved and the smallest input that
shows the problem. Remove tokens, account details and private source from anything you attach.

Fixes go into the latest version only.

## In scope

- A credential that reaches a prompt, a log, the ledger or a commit
- A Codex run that writes or reads outside what the launcher's options allow
- Command injection through a prompt, item id, path or branch name
- `bin/bootstrap` changing a file outside what it says it changes

## Known boundaries

- The kit runs `codex` and `claude` with your own login and permissions.
- Text in a repository can steer the model that reads it. Review what a `--write` run changed before you
  commit or run it.
- A run that commits from a linked worktree can write to the object store it shares with your main clone.
- The permission rules that bootstrap prints let Codex runs start without a prompt. Leave them out if you want
  to approve each run.

Report problems in Claude Code or Codex itself to Anthropic or OpenAI.
