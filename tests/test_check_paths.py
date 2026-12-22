"""bin/check-paths refuses auth files, ledgers, transcripts and Codex rollouts."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "bin", "check-paths")
HOOKS_DIR = os.path.join(ROOT, ".githooks")


def load_checker():
    loader = importlib.machinery.SourceFileLoader("check_paths", SCRIPT)
    spec = importlib.util.spec_from_loader("check_paths", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


checker = load_checker()

REFUSED = {
    "auth": [".env", "deploy/.env.production", "prod.env", "auth.json", "home/.codex/auth.json",
             "keys/server.pem", "signing.key", "id_rsa", "id_ed25519.pub", ".credentials.json",
             "auth.schema.json", "credentials.schema.json", "id_rsa.schema.json"],
    "managed-config": ["config.toml", "codex/config.toml"],
    "ledger": ["ledgers/2026-09.jsonl", "state/week.json", "orchestration-state/fleet.jsonl",
               "fleet.ledger.jsonl", "codex-ledger-2026.jsonl", "spend-week38.jsonl",
               "ledger.json", "fleet-ledger.csv", "spend-week38.csv"],
    "transcript": ["sessions/2026/09/21/x.jsonl", "journal.jsonl", "run/agent-a1b2c3.jsonl",
                   "11111111-2222-4333-8444-555555555555.jsonl", "evidence/transcripts/a.md",
                   "s/subagents/agent-1.jsonl"],
    "codex-rollout": ["rollout-2026-09-21T10-00-00-abc.jsonl", "luna.rollout.jsonl"],
}

ALLOWED = [
    "README.md", "CHANGELOG.md", ".env.example", "bin/check-paths", "seats.json",
    "docs/how-it-works.md", "tests/fixtures/codex-exec-clean-run-1.jsonl",
    "tests/fixtures/hook-input-agent.json", "bin/kind",
    ".claude-plugin/plugin.json", "docs/example.json",
    "ledger.schema.json",
]


class PathRules(unittest.TestCase):
    def test_refused_paths(self):
        for category, paths in REFUSED.items():
            for path in paths:
                with self.subTest(path=path):
                    verdict = checker.check_path(path)
                    self.assertIsNotNone(verdict, "%s was allowed" % path)
                    self.assertEqual(verdict[0], category)

    def test_allowed_paths(self):
        for path in ALLOWED:
            with self.subTest(path=path):
                self.assertIsNone(checker.check_path(path))

    def test_every_tracked_file_passes(self):
        proc = subprocess.run([sys.executable, SCRIPT, "--all"], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())


class ContentRules(unittest.TestCase):
    def test_renamed_claude_transcript(self):
        row = {"parentUuid": None, "sessionId": "s", "type": "user", "message": {}}
        verdict = checker.check_content((json.dumps(row) + "\n").encode())
        self.assertEqual(verdict[0], "transcript")

    def test_renamed_codex_rollout(self):
        row = {"timestamp": "t", "type": "session_meta", "payload": {"id": "x"}}
        verdict = checker.check_content((json.dumps(row) + "\n").encode())
        self.assertEqual(verdict[0], "codex-rollout")

    def test_transcript_with_a_summary_row_first(self):
        # A real Claude Code transcript's first line is a summary row; the session
        # rows that mark it as a transcript come after.
        summary = {"type": "summary", "summary": "a title", "leafUuid": "abc"}
        row = {"parentUuid": None, "sessionId": "s", "type": "user", "message": {}}
        data = (json.dumps(summary) + "\n" + json.dumps(row) + "\n").encode()
        verdict = checker.check_content(data)
        self.assertEqual(verdict[0], "transcript")

    def test_rollout_with_a_leading_comment_like_line(self):
        # A leading JSON line that is neither marker, then the real session_meta row.
        comment = {"note": "not a marker"}
        row = {"timestamp": "t", "type": "session_meta", "payload": {"id": "x"}}
        data = (json.dumps(comment) + "\n" + json.dumps(row) + "\n").encode()
        verdict = checker.check_content(data)
        self.assertEqual(verdict[0], "codex-rollout")

    def test_rollout_with_a_leading_blank_line(self):
        row = {"timestamp": "t", "type": "session_meta", "payload": {"id": "x"}}
        data = ("   \n" + json.dumps(row) + "\n").encode()
        verdict = checker.check_content(data)
        self.assertEqual(verdict[0], "codex-rollout")

    def test_codex_exec_stream_fixture_is_allowed(self):
        rows = [{"type": "thread.started", "thread_id": "t"},
                {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 2}}]
        data = "".join(json.dumps(r) + "\n" for r in rows).encode()
        self.assertIsNone(checker.check_content(data))

    def test_secret_shaped_strings(self):
        # Built at run time so this file never holds a secret-shaped string itself.
        samples = [
            "sk-" + "ant-" + "a1B2" * 8,
            "sk-" + "proj-" + "a1B2" * 10,
            "gh" + "p_" + "a1B2" * 9,
            "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
            json.dumps({"refresh" + "_token": "rt." + "a1B2" * 8}),
        ]
        for sample in samples:
            with self.subTest(sample=sample[:12]):
                verdict = checker.check_content(("x = %s\n" % sample).encode())
                self.assertIsNotNone(verdict)
                self.assertEqual(verdict[0], "auth")

    def test_plain_text_is_allowed(self):
        self.assertIsNone(checker.check_content(b"# notes\nthe task-key is risk-based\n"))

    def test_secret_shaped_string_after_300kib_of_filler(self):
        # Built at run time so this file never holds a secret-shaped string itself.
        filler = ("x" * 79 + "\n") * (300 * 1024 // 80 + 1)
        secret = "sk-" + "ant-" + "a1B2" * 8
        data = (filler + secret + "\n").encode()
        self.assertGreater(len(data), 300 * 1024)
        verdict = checker.check_content(data)
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict[0], "auth")

    def test_binary_content_skips_the_pattern_scan(self):
        secret = ("sk-" + "ant-" + "a1B2" * 8).encode()
        data = b"\x00\x01\x02" + secret
        self.assertIsNone(checker.check_content(data))


class GitScratchRepoTestCase(unittest.TestCase):
    """Shared plumbing for the hook tests below: a scratch repo and its cleanup."""

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(("git",) + args, cwd=self.repo,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)


class PreCommitHook(GitScratchRepoTestCase):
    """The hook, run by git itself in a scratch repo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", HOOKS_DIR)

    def test_hook_is_executable(self):
        self.assertTrue(os.access(os.path.join(HOOKS_DIR, "pre-commit"), os.X_OK))
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_clean_commit_passes(self):
        self.write("notes.md", "fine\n")
        self.git("add", "notes.md")
        self.assertEqual(self.git("commit", "-q", "-m", "ok").returncode, 0)

    def test_refused_by_path(self):
        for rel in ("home/.codex/auth.json", "ledgers/week.jsonl", "journal.jsonl",
                    "rollout-2026-09-21T10-00-00-abc.jsonl"):
            with self.subTest(path=rel):
                self.write(rel, "{}\n")
                self.git("add", "-f", rel)
                proc = self.git("commit", "-q", "-m", "bad")
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(b"check-paths: refused", proc.stderr)
                self.git("reset", "-q")

    def test_refused_by_content_when_renamed(self):
        row = {"parentUuid": None, "sessionId": "s", "type": "user"}
        self.write("docs/example.jsonl", json.dumps(row) + "\n")
        self.git("add", "docs/example.jsonl")
        proc = self.git("commit", "-q", "-m", "bad")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"[transcript]", proc.stderr)

    def test_staged_content_is_what_gets_checked(self):
        # The clean version is staged; a later dirty edit in the work tree is not part of the commit.
        self.write("notes.md", "fine\n")
        self.git("add", "notes.md")
        self.write("notes.md", "-----BEGIN RSA " + "PRIVATE KEY-----\n")
        self.assertEqual(self.git("commit", "-q", "-m", "ok").returncode, 0)


class PrePushHook(unittest.TestCase):
    def test_hook_is_executable(self):
        self.assertTrue(os.access(os.path.join(HOOKS_DIR, "pre-push"), os.X_OK))


class PrePushHookPushed(GitScratchRepoTestCase):
    """The pre-push hook, run by git itself against a bare remote in a scratch repo.

    pre-push must check every commit being pushed, on whatever ref is being pushed, not
    only the checked-out one (a bad commit made with --no-verify on another branch).
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.remote = os.path.join(self.tmp.name, "remote.git")
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "--bare", self.remote],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        subprocess.run(["git", "init", "-q", self.repo],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", HOOKS_DIR)
        self.git("remote", "add", "origin", self.remote)
        self.write("base.md", "base\n")
        self.git("add", "base.md")
        self.git("commit", "-q", "-m", "base")
        self.main = self.git("branch", "--show-current").stdout.decode().strip()
        push = self.git("push", "-q", "origin", self.main)
        self.assertEqual(push.returncode, 0, push.stderr.decode())
        # Populate the remote-tracking ref check-paths --pushed needs for a brand new branch.
        self.git("fetch", "-q", "origin")

    def test_push_of_other_branch_with_bad_commit_is_refused(self):
        self.git("checkout", "-q", "-b", "topic")
        self.write("auth.json", "{}\n")
        self.git("add", "-f", "auth.json")
        commit = self.git("commit", "-q", "--no-verify", "-m", "bad")
        self.assertEqual(commit.returncode, 0, commit.stderr.decode())
        # Back on main (a ref other than topic is checked out) when topic is pushed.
        self.git("checkout", "-q", self.main)
        push = self.git("push", "-q", "origin", "topic")
        self.assertNotEqual(push.returncode, 0)
        self.assertIn(b"check-paths: refused", push.stderr)

    def test_clean_push_of_new_branch_succeeds(self):
        self.git("checkout", "-q", "-b", "feature")
        self.write("notes.md", "fine\n")
        self.git("add", "notes.md")
        self.git("commit", "-q", "-m", "ok")
        push = self.git("push", "-q", "origin", "feature")
        self.assertEqual(push.returncode, 0, push.stderr.decode())

    def test_clean_push_updating_existing_branch_succeeds(self):
        self.write("more.md", "more\n")
        self.git("add", "more.md")
        self.git("commit", "-q", "-m", "more")
        push = self.git("push", "-q", "origin", self.main)
        self.assertEqual(push.returncode, 0, push.stderr.decode())

    def test_branch_deletion_push_succeeds(self):
        self.git("checkout", "-q", "-b", "gone")
        self.write("x.md", "x\n")
        self.git("add", "x.md")
        self.git("commit", "-q", "-m", "x")
        push = self.git("push", "-q", "origin", "gone")
        self.assertEqual(push.returncode, 0, push.stderr.decode())
        self.git("checkout", "-q", self.main)
        delete = self.git("push", "-q", "origin", "--delete", "gone")
        self.assertEqual(delete.returncode, 0, delete.stderr.decode())


class PreMergeCommitHook(GitScratchRepoTestCase):
    """The merge-commit hook, run by git itself in a scratch repo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", HOOKS_DIR)
        self.write("base.md", "base\n")
        self.git("add", "base.md")
        self.git("commit", "-q", "-m", "base")
        self.main = self.git("branch", "--show-current").stdout.decode().strip()

    def test_hook_is_executable(self):
        self.assertTrue(os.access(os.path.join(HOOKS_DIR, "pre-merge-commit"), os.X_OK))

    def test_merge_bringing_in_auth_json_is_refused(self):
        self.git("checkout", "-q", "-b", "topic")
        self.write("auth.json", "{}\n")
        self.git("add", "-f", "auth.json")
        # Made with --no-verify so the branch itself carries the bad commit;
        # the merge back into main is what pre-merge-commit must catch.
        proc = self.git("commit", "-q", "--no-verify", "-m", "bad")
        self.assertEqual(proc.returncode, 0)
        self.git("checkout", "-q", self.main)
        proc = self.git("merge", "--no-ff", "--no-edit", "topic")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"check-paths: refused", proc.stderr)


class PrePushHookMergeCommit(GitScratchRepoTestCase):
    """A merge commit that itself adds a bad file must be caught at push (item 1)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.remote = os.path.join(self.tmp.name, "remote.git")
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "--bare", self.remote],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        subprocess.run(["git", "init", "-q", self.repo],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", HOOKS_DIR)
        self.git("remote", "add", "origin", self.remote)
        self.write("base.md", "base\n")
        self.git("add", "base.md")
        self.git("commit", "-q", "-m", "base")
        self.main = self.git("branch", "--show-current").stdout.decode().strip()
        push = self.git("push", "-q", "origin", self.main)
        self.assertEqual(push.returncode, 0, push.stderr.decode())
        self.git("fetch", "-q", "origin")

    def test_merge_commit_adding_auth_json_is_refused_at_push(self):
        self.git("checkout", "-q", "-b", "topic")
        self.write("topic.md", "topic\n")
        self.git("add", "topic.md")
        self.git("commit", "-q", "-m", "topic")
        self.git("checkout", "-q", self.main)
        self.write("main.md", "main\n")
        self.git("add", "main.md")
        self.git("commit", "-q", "-m", "main")
        # Clean merge, no conflicts, made with --no-verify so pre-merge-commit never sees it.
        merge = self.git("merge", "--no-ff", "--no-edit", "--no-verify", "topic")
        self.assertEqual(merge.returncode, 0, merge.stderr.decode())
        # auth.json exists in neither parent; fold it into the merge commit itself by
        # amending it, keeping both parents, so diff-tree without -m shows nothing for it.
        self.write("auth.json", "{}\n")
        self.git("add", "-f", "auth.json")
        amend = self.git("commit", "-q", "--no-verify", "--amend", "--no-edit")
        self.assertEqual(amend.returncode, 0, amend.stderr.decode())
        show = self.git("show", "--name-only", "--pretty=format:", "HEAD")
        self.assertIn(b"auth.json", show.stdout)
        push = self.git("push", "-q", "origin", self.main)
        self.assertNotEqual(push.returncode, 0)
        self.assertIn(b"check-paths: refused", push.stderr)
        self.assertIn(b"auth.json", push.stderr)


class CheckPushedStdin(unittest.TestCase):
    """check_pushed and its --pushed CLI on malformed stdin (item 2)."""

    def test_unparseable_line_writes_to_stderr_and_exits_2(self):
        proc = subprocess.run([sys.executable, SCRIPT, "--pushed"], cwd=ROOT,
                              input=b"not-four-fields\n",
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"check-paths", proc.stderr)


class ReadBlobFailure(unittest.TestCase):
    """read_blob on a commit:path git show cannot read (item 3)."""

    def test_bad_commit_path_exits_2_like_git(self):
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); "
             "import importlib.machinery, importlib.util; "
             "loader = importlib.machinery.SourceFileLoader('check_paths', %r); "
             "spec = importlib.util.spec_from_loader('check_paths', loader); "
             "module = importlib.util.module_from_spec(spec); loader.exec_module(module); "
             "module.read_blob('HEAD', 'no/such/path-xyz')" % (os.path.dirname(SCRIPT), SCRIPT)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr)


class MarkerSniffFullScan(unittest.TestCase):
    """The marker sniff scans every line, not just the first SNIFF_LINES (item 4)."""

    def test_session_row_after_300_non_json_lines_is_refused(self):
        filler = "not json at all\n" * 300
        row = {"parentUuid": None, "sessionId": "s", "type": "user", "message": {}}
        data = (filler + json.dumps(row) + "\n").encode()
        verdict = checker.check_content(data)
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict[0], "transcript")

    def test_session_row_after_300_json_object_lines_is_refused(self):
        filler = "".join(json.dumps({"i": i}) + "\n" for i in range(300))
        row = {"parentUuid": None, "sessionId": "s", "type": "user", "message": {}}
        data = (filler + json.dumps(row) + "\n").encode()
        verdict = checker.check_content(data)
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict[0], "transcript")

    def test_large_text_file_with_no_marker_is_fast(self):
        import time
        line = "x" * 79 + "\n"
        data = (line * (5 * 1024 * 1024 // len(line))).encode()
        self.assertGreater(len(data), 4 * 1024 * 1024)
        start = time.time()
        verdict = checker.check_content(data)
        elapsed = time.time() - start
        self.assertIsNone(verdict)
        self.assertLess(elapsed, 2.0)


class AuthGlobsNarrowed(unittest.TestCase):
    """Auth globs are narrowed to avoid refusing benign names (item 5)."""

    def test_benign_names_allowed(self):
        for path in ("authors.json", "docs/authors.json", "credentials-example.json",
                     "auth-example.json"):
            with self.subTest(path=path):
                self.assertIsNone(checker.check_path(path))

    def test_narrowed_shapes_still_refused(self):
        for path in ("auth.json", "auth-prod.json", "auth.prod.json",
                      ".credentials.json", "credentials.json", "credentials-prod.json",
                      "credentials.prod.json"):
            with self.subTest(path=path):
                verdict = checker.check_path(path)
                self.assertIsNotNone(verdict, "%s was allowed" % path)
                self.assertEqual(verdict[0], "auth")

    def test_schema_files_still_refused(self):
        for path in ("auth.schema.json", "credentials.schema.json"):
            with self.subTest(path=path):
                verdict = checker.check_path(path)
                self.assertIsNotNone(verdict, "%s was allowed" % path)
                self.assertEqual(verdict[0], "auth")


if __name__ == "__main__":
    unittest.main()
