"""Premium reminders run against synthesized hook input and isolated state."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "hooks" / "premium-reminder"


class PremiumReminder(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.state = self.root / "state-dir"
        self.path = self.root / "DECISION.md"
        self.env = dict(os.environ, OKIT_STATE_DIR=str(self.state), PYTHONDONTWRITEBYTECODE="1")

    def run_hook(self, path=None, session="s1", raw=None, **extra):
        inp = {"tool_input": {"file_path": str(path or self.path)}, "session_id": session, **extra}
        result = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(inp) if raw is None else raw,
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stderr)
        return result.stdout

    def test_fires_on_design_and_plan_paths_with_exact_context(self):
        for name in ("DECISION.md", "a/PLAN.md", "docs/design/x.md", "docs/design/nested/x.md",
                     "docs/superpowers/plans/x.md", "project/plans/2026-10-05-x/y.md", "docs/specs/s/z.md"):
            with self.subTest(name=name):
                path = self.root / name
                expected = (
                    "okit: premium check: %s (and its folder) may meet a premium trigger "
                    "(irreversible change, "
                    "public interface, a design later slices depend on, routing or pricing, "
                    "a multi-session plan). If it does, a clean Fable or Astra pass may earn its cost; "
                    "it needs no one's yes. If not, carry on." % path
                )
                self.assertEqual({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                       "additionalContext": expected}},
                                 json.loads(self.run_hook(path)))

    def test_silent_on_other_paths_and_subagents(self):
        for name in ("README.md", "docs/x.md", "docs/design/x.py", "docs/designer/x.md",
                     "docs/specs/s/01-proofs/p.md", "plans/x-evidence/e.md", "plans/q/build/b.md"):
            with self.subTest(name=name):
                self.assertEqual("", self.run_hook(self.root / name))
        for field in ("agent_id", "agent_type"):
            with self.subTest(field=field):
                self.assertEqual("", self.run_hook(**{field: "child"}))
        self.assertFalse(self.state.exists())

    def test_once_per_session_and_realpath_with_exact_marker(self):
        self.path.touch()
        alias = self.root / "PLAN.md"
        alias.symlink_to(self.path)
        self.assertTrue(self.run_hook())
        digest = hashlib.sha256(str(self.path.resolve().parent).encode()).hexdigest()[:16]
        marker = self.state / "state" / "notified" / ("premium-s1-" + digest)
        self.assertTrue(marker.is_file())
        self.assertEqual(0o600, marker.stat().st_mode & 0o777)
        self.assertEqual("", self.run_hook())
        self.assertEqual("", self.run_hook(alias))
        self.assertTrue(self.run_hook(session="s2"))
        self.assertTrue(self.run_hook(self.root / "PLAN-other" / "PLAN.md"))

    def test_malformed_input_is_silent(self):
        for raw in ("", "{", "[]", "null", "{}", '{"tool_input": null}',
                    '{"tool_input": {"file_path": 42}}'):
            with self.subTest(raw=raw):
                self.assertEqual("", self.run_hook(raw=raw))
        self.assertFalse((self.state / "state").exists())

    def test_state_errors_and_invalid_sessions_are_silent(self):
        for session in ("", "../../outside", None, 42):
            with self.subTest(session=session):
                self.assertEqual("", self.run_hook(session=session))
        self.state.touch()
        self.assertEqual("", self.run_hook())

    def test_declared_paths_use_globs_relative_to_nearest_git_root(self):
        (self.root / ".git").mkdir()
        (self.root / ".premium-paths").write_text("# public interfaces\n\n api/*.py \nplans/build/*.py\n")
        for index, name in enumerate(("api/export.py", "api/deep/export.py", "plans/build/api.py")):
            self.assertTrue(self.run_hook(self.root / name, session="match%d" % index))
        for name in ("api/export.js", "other/api/export.py", "src/export.py"):
            self.assertEqual("", self.run_hook(self.root / name))
        nested = self.root / "nested"
        nested.mkdir()
        (nested / ".git").write_text("gitdir: elsewhere\n")
        self.assertEqual("", self.run_hook(nested / "api/export.py"))
        (nested / ".premium-paths").write_text("public/*.js\n")
        self.assertTrue(self.run_hook(nested / "public/api.js"))

    def test_missing_or_unreadable_declarations_do_not_hide_plan_reminders(self):
        (self.root / ".git").mkdir()
        self.assertEqual("", self.run_hook(self.root / "api/export.py"))
        declaration = self.root / ".premium-paths"
        declaration.write_bytes(b"\xff")
        self.assertEqual("", self.run_hook(self.root / "api/export.py"))
        self.assertTrue(self.run_hook(session="unreadable"))
        declaration.unlink()
        (self.root / ".premium-paths").mkdir()
        self.assertEqual("", self.run_hook(self.root / "api/export.py"))
        self.assertTrue(self.run_hook())


class PremiumHookRegistration(unittest.TestCase):
    def test_post_tool_use_has_existing_and_premium_hooks(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        groups = hooks["PostToolUse"]
        self.assertEqual(2, len(groups))
        self.assertEqual("^(Agent|Workflow|Bash)$", groups[0]["matcher"])
        expected = {"matcher": "^(Edit|Write|MultiEdit)$", "hooks": [
            {"type": "command", "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/premium-reminder"',
             "timeout": 10}]}
        self.assertEqual(expected, groups[1])
        for name in ("Edit", "Write", "MultiEdit"):
            self.assertIsNotNone(re.search(groups[1]["matcher"], name))
        for name in ("Agent", "Bash", "EditFile", "Read", "SomeWrite"):
            self.assertIsNone(re.search(groups[1]["matcher"], name))
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
