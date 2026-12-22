# Contributing

Thanks for your interest. Open an issue before a large change, so we can agree on the approach first.

## Set up

You need Python 3.11 or newer and git. There is nothing to install.

```bash
git clone https://github.com/leehopper/claude-code-orchestration-kit.git
cd claude-code-orchestration-kit
git config core.hooksPath .githooks
python3 -m unittest discover -s tests
```

The tests use stand-ins for `claude` and `codex`, so they need no login and spend nothing. A few need macOS's
`plutil` and are skipped elsewhere.

## Send a change

- [AGENTS.md](AGENTS.md) has the repository's rules, for people and for coding agents.
- Keep each pull request to one change, and add a test for new behavior.
- For a price or model update, link the vendor page and give the date you read it.
- Never include real ledgers, transcripts, usage figures or credentials, in issues and pull requests too.

Contributions are licensed under [Apache 2.0](LICENSE).
