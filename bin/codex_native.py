"""Native Codex options, worktree boundary and persisted event activity."""
import datetime
import json
import os
import re
import subprocess
import time


def validate_args(args):
    """Pass only native options that cannot touch pricing, auth, the sandbox or the host.

    Each --codex-arg is one whole option in its inline form, matched in full, so no value can be read
    as a flag of its own. `--config` takes `features.*` settings only: other keys (notify, mcp_servers,
    shell_environment_policy, model_providers, base URLs) run host programs, pass secrets or reroute login.
    """
    forms = (r"--config=features\.[A-Za-z0-9_.-]+=[^\s\0]+", r"--(?:enable|disable)=[A-Za-z0-9_.-]+",
             r"--search")
    for value in args.codex_arg:
        if not any(re.fullmatch(form, value) for form in forms):
            raise ValueError("--codex-arg takes --config=features.<name>=<value>, --enable=<name>, "
                             "--disable=<name> or --search; refused " + value)
    if args.network and (not args.write or not args.reason or not args.reason.strip()):
        raise ValueError("--network requires --write and --reason")


class GitBoundary:
    """Discover a linked codex/ worktree's writable roots before launch."""

    def __init__(self, cwd, write):
        self.roots = []
        if not write:
            return

        def git(*options):
            return subprocess.run(["git", "-C", cwd, *options], capture_output=True, text=True)

        result = git("rev-parse", "--is-inside-work-tree", "--absolute-git-dir",
                     "--path-format=absolute", "--git-common-dir")
        if result.returncode or not result.stdout.startswith("true\n"):
            return
        git_dir, common = result.stdout.splitlines()[1:]
        if git_dir == common:
            return
        branch = git("symbolic-ref", "-q", "HEAD")
        config = git("config", "--includes", "--file", os.path.join(common, "config"),
                     "--get", "extensions.worktreeConfig")
        if (branch.returncode == 0 and branch.stdout.strip().startswith("refs/heads/codex/") and
                config.returncode == 1):
            self.roots = [git_dir] + [os.path.join(common, name) for name in
                                     ("objects", "refs/heads/codex", "logs/refs/heads/codex")]


def record_event(activity, event):
    activity["last_event_at"] = time.time()
    item = event.get("item")
    if isinstance(item, dict):
        key = item.get("id", item.get("type"))
        if event["type"] == "item.started":
            activity["open_items"][key] = item
        elif event["type"] == "item.completed":
            activity["open_items"].pop(key, None)
        elif event["type"] == "item.updated" and key in activity["open_items"]:
            activity["open_items"][key] = item


def running_status(base, rows):
    running = {}
    for row in rows:
        if row.get("stop_reason") != "in_progress":
            continue
        path = os.path.join(base, "logs", "%s.attempt%d.jsonl.activity.json" %
                            (row["item"], row["attempt"]))
        try:
            with open(path, encoding="utf-8") as handle:
                activity = json.load(handle)
        except (OSError, ValueError):
            started = datetime.datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
            activity = {"last_event_at": started.timestamp(), "open_items": {}}
        running[row["attempt_id"]] = {
            "seconds_since_last_event": max(0, time.time() - activity["last_event_at"]),
            "open_items": list(activity["open_items"].values()),
        }
    return running
