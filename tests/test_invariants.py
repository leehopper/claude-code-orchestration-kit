"""Repository invariants: line length, no personal paths, standard library only, hook wiring."""
import ast
import json
import os
import re
import subprocess
import sys
import unittest

from test_hooks import ALARMS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = ["bin/" + name for name in ("bootstrap", "check-paths", "claude-pace", "codex-fleet",
           "codex_native.py", "evidence", "gauntlet-review", "kind", "model-mix", "reconcile", "seat")]
SCRIPTS += ["hooks/okit-hook", "hooks/premium-reminder"]


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class Repository(unittest.TestCase):
    def test_lines_stay_within_110_characters(self):
        for path in SCRIPTS + ["tests/test_invariants.py", "hooks/hooks.json"]:
            for number, line in enumerate(read(path).splitlines(), 1):
                self.assertLessEqual(len(line), 110, "%s:%d" % (path, number))

    def test_scripts_import_only_the_standard_library(self):
        for path in SCRIPTS + ["bin/agent-budget"]:
            for node in ast.walk(ast.parse(read(path))):
                names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
                    [node.module] if isinstance(node, ast.ImportFrom) else [])
                for name in names:
                    self.assertIn(name.split(".")[0], sys.stdlib_module_names, path)

    def test_no_file_names_a_real_home_directory(self):
        listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True)
        for path in filter(None, listed.stdout.split("\0")):
            if os.path.isfile(os.path.join(ROOT, path)):
                self.assertIsNone(re.search(r"/(?:Users|home)/[a-z]", read(path)), path)


class HooksJson(unittest.TestCase):
    def test_events_matchers_timeouts(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as handle:
            hooks = json.load(handle)["hooks"]
        self.assertEqual(set(hooks), {"PostToolUse", "SubagentStop", "PreCompact", "SessionStart"})
        matchers = {event: [group.get("matcher") for group in groups] for event, groups in hooks.items()}
        self.assertEqual(matchers, {"PostToolUse": ["^(Agent|Workflow|Bash)$", "^(Edit|Write|MultiEdit)$"],
                                   "SubagentStop": [None], "PreCompact": [None], "SessionStart": ["compact"]})
        for name in ("Agent", "Workflow", "Bash"):
            self.assertTrue(re.search(matchers["PostToolUse"][0], name))
        self.assertIsNone(re.search(matchers["PostToolUse"][0], "SubagentHandback"))
        for event, groups in hooks.items():
            (hook,) = groups[0]["hooks"]
            self.assertEqual(hook["command"], 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/okit-hook"')
            self.assertLessEqual(hook["timeout"], 15)
            self.assertLess(ALARMS[event], hook["timeout"])
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as handle:
            self.assertNotIn("hooks", json.load(handle))


if __name__ == "__main__":
    unittest.main()
