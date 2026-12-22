# Auth policy

The kit launches only the vendors' own unmodified CLIs (`claude`, `codex`), on your machine, under your own
login, from Claude Code sessions. It never runs them through a proxy or router while that login is a
subscription (Claude Pro or Max, ChatGPT), never uses the Agent SDK on a subscription login, and never
stores, forwards or shares tokens or `auth.json`.

`bin/bootstrap` refuses to install, with exit 3, when it finds a router (a base-URL or provider override)
pointed at a subscription login. A plain forward proxy such as `HTTPS_PROXY` only carries the CLI's own
connection, so bootstrap notes it and carries on. `ANTHROPIC_BASE_URL` with a gateway credential bills the
API, so bootstrap only warns that the kit's subscription view of usage does not apply.

This is the kit's own policy, stricter than the vendors' wording in places, and not legal advice. The quotes
below were read on 2026-09-29. Terms change, so read the linked pages before you rely on them.

## Anthropic

[Claude Code, Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance):

- "Anthropic does not permit third-party developers to offer Claude.ai login into their own applications, or
  to route requests through Free, Pro, or Max plan credentials on behalf of their users. Moreover, developers
  may not collect, store, or intermediate Claude.ai credentials or session tokens"
- "Nor does it prevent an end user from signing in to the unmodified Claude Code binary with their own Claude
  subscription"
- "Advertised usage limits for Pro and Max plans assume ordinary, individual usage of Claude Code and the
  Agent SDK."

[Claude Code, LLM gateway](https://code.claude.com/docs/en/llm-gateway):

- "Setting only that variable, without a gateway credential, doesn't replace the subscription. Requests still
  route through the gateway, but a saved claude.ai login remains the active credential, so its usage limits
  and billing apply."

## OpenAI

[Terms of Use](https://openai.com/policies/row-terms-of-use/), effective 2026-01-01:

- "You may not share your account credentials or make your account available to anyone else and are
  responsible for all activities that occur under your account."
- Under "What you cannot do": "Interfere with or disrupt our Services, including circumvent any rate limits
  or restrictions or bypass any protective measures or safety mitigations we put on our Services."

A business or enterprise account has its own terms. Read those if that is the account you sign in with.
