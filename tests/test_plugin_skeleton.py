"""The plugin skeleton: an explicit version and the component directories."""
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PluginSkeleton(unittest.TestCase):
    def test_manifest_names_the_plugin_with_an_explicit_version(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as handle:
            manifest = json.load(handle)
        self.assertEqual(manifest["name"], "orchestration-kit")
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")

    def test_component_directories_exist(self):
        for name in ("skills", "agents", "hooks", "bin", "tests"):
            with self.subTest(directory=name):
                self.assertTrue(os.path.isdir(os.path.join(ROOT, name)))

    def test_each_skill_names_itself_and_says_when_to_load(self):
        skills = os.path.join(ROOT, "skills")
        names = sorted(os.listdir(skills))
        self.assertIn("codex-orchestration", names)
        for name in names:
            with self.subTest(skill=name), open(os.path.join(skills, name, "SKILL.md")) as handle:
                head = handle.read().split("---")[1]
                self.assertIn("name: %s\n" % name, head)
                self.assertRegex(head, r"description: \S")

    def test_gitignore_keeps_the_never_commit_list(self):
        with open(os.path.join(ROOT, ".gitignore")) as handle:
            lines = {line.strip() for line in handle}
        for entry in (".env", "auth.json", "config.toml", "ledgers/", "*.ledger.jsonl",
                      "*.rollout.jsonl", "sessions/", "journal.jsonl", "rollout-*.jsonl",
                      "agent-*.jsonl", "orchestration-state/"):
            with self.subTest(entry=entry):
                self.assertIn(entry, lines)


if __name__ == "__main__":
    unittest.main()
