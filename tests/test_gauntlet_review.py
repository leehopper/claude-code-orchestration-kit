"""bin/gauntlet-review launches code-gauntlet headlessly on Sonnet at low effort."""
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "bin", "gauntlet-review")

STUB = """#!/usr/bin/env python3
import json
import os
import sys
import time

record = {
    "argv": sys.argv[1:],
    "env": {
        k: v
        for k, v in os.environ.items()
        if k.startswith(("CLAUDE", "ANTHROPIC", "CODE_GAUNTLET"))
    },
}
with open(os.environ["STUB_RECORD_PATH"], "w") as handle:
    json.dump(record, handle)

sleep_s = os.environ.get("STUB_SLEEP_SECONDS")
if sleep_s:
    time.sleep(float(sleep_s))

out_dir = os.environ.get("CODE_GAUNTLET_OUTPUT_DIR")
if out_dir and os.environ.get("STUB_WRITE_ARTIFACTS", "1") != "0":
    with open(os.path.join(out_dir, "code-gauntlet-report-abc123.md"), "w") as handle:
        handle.write("# report\\n")
    with open(os.path.join(out_dir, "code-gauntlet-findings-abc123.json"), "w") as handle:
        handle.write("[]")

result = json.loads(os.environ.get("STUB_RESULT_JSON", '{"total_cost_usd": 0.42}'))
print(json.dumps(result))
sys.exit(int(os.environ.get("STUB_EXIT_CODE", "0")))
"""

GH_STUB = """#!/usr/bin/env python3
import os
import sys

exit_code = int(os.environ.get("STUB_GH_EXIT_CODE", "0"))
if exit_code != 0:
    sys.stderr.write(os.environ.get("STUB_GH_STDERR", "gh: not found\\n"))
    sys.exit(exit_code)

sys.stdout.write(os.environ.get("STUB_GH_STDOUT", '{"isDraft": false}'))
sys.exit(0)
"""


class GauntletReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo_dir = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo_dir)
        subprocess.run(["git", "init", "-q"], cwd=self.repo_dir, check=True)

        bin_dir = os.path.join(self.tmp.name, "stub-bin")
        os.makedirs(bin_dir)
        stub_path = os.path.join(bin_dir, "claude")
        with open(stub_path, "w") as handle:
            handle.write(STUB)
        os.chmod(stub_path, os.stat(stub_path).st_mode | stat.S_IEXEC)

        gh_stub_path = os.path.join(bin_dir, "gh")
        with open(gh_stub_path, "w") as handle:
            handle.write(GH_STUB)
        os.chmod(gh_stub_path, os.stat(gh_stub_path).st_mode | stat.S_IEXEC)

        self.record_path = os.path.join(self.tmp.name, "record.json")
        self.out_dir = os.path.join(self.tmp.name, "out")

        self.env = {
            "PATH": bin_dir + os.pathsep + "/usr/bin" + os.pathsep + "/bin",
            "STUB_RECORD_PATH": self.record_path,
            # Ambient parent-session vars that must never reach the child.
            "CLAUDE_CODE_SESSION_ID": "parent-session-should-not-leak",
            "ANTHROPIC_BASE_URL": "https://parent-should-not-leak.example",
            "HOME": os.environ.get("HOME", ""),
        }

    def run_script(self, args, env_overrides=None):
        env = dict(self.env)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, SCRIPT, *args],
            cwd=self.repo_dir,
            env=env,
            capture_output=True,
            text=True,
        )

    def read_record(self):
        with open(self.record_path) as handle:
            return json.load(handle)

    def test_model_and_effort_are_pinned(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        argv = record["argv"]
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertIn("--effort", argv)
        self.assertEqual(argv[argv.index("--effort") + 1], "low")

    def test_fable_never_appears_in_the_command(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        joined = " ".join(record["argv"]).lower()
        self.assertNotIn("fable", joined)

    def test_no_permission_flags_in_the_command(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        argv = record["argv"]
        self.assertNotIn("--permission-mode", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--allowedTools", argv)

    def test_background_wait_ceiling_is_zero(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertEqual(record["env"]["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0")

    def test_parent_session_and_base_url_do_not_reach_the_child(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", record["env"])
        self.assertNotIn("ANTHROPIC_BASE_URL", record["env"])

    def test_slash_command_carries_the_target(self):
        proc = self.run_script(["777", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        argv = record["argv"]
        prompt = argv[argv.index("-p") + 1]
        self.assertEqual(prompt, "/code-gauntlet:code-gauntlet 777")

    def test_no_comment_flag_pins_delivery_and_post_mode(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertEqual(record["env"]["CODE_GAUNTLET_DELIVERY"], "markdown")
        self.assertEqual(record["env"]["CODE_GAUNTLET_POST_MODE"], "dry-run")

    def test_comment_flag_leaves_delivery_and_post_mode_unset(self):
        proc = self.run_script(["42", "--out", self.out_dir, "--comment"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertNotIn("CODE_GAUNTLET_DELIVERY", record["env"])
        self.assertNotIn("CODE_GAUNTLET_POST_MODE", record["env"])

    def test_headless_env_pins_reach_the_child(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        env = record["env"]
        self.assertEqual(env["CODE_GAUNTLET_HEADLESS"], "1")
        self.assertEqual(env["CODE_GAUNTLET_OUTPUT_DIR"], self.out_dir)
        self.assertEqual(env["CODE_GAUNTLET_DELIVERY"], "markdown")
        self.assertEqual(env["CODE_GAUNTLET_POST_MODE"], "dry-run")
        self.assertEqual(env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0")

    def test_recursion_guard_refuses_when_already_headless(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir], env_overrides={"CODE_GAUNTLET_HEADLESS": "1"}
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("already inside a headless gauntlet run", proc.stderr)
        self.assertFalse(os.path.exists(self.record_path))

    def test_out_dir_receives_cmd_result_and_stderr_files(self):
        proc = self.run_script(["42", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("cmd.txt", "result.json", "stderr.txt"):
            self.assertTrue(
                os.path.isfile(os.path.join(self.out_dir, name)), f"missing {name}"
            )

    def test_child_session_id_is_recorded_for_model_mix(self):
        for code in (0, 17):
            proc = self.run_script(["42", "--out", self.out_dir], env_overrides={
                "STUB_EXIT_CODE": str(code),
                "STUB_RESULT_JSON": json.dumps({"session_id": "child-session"})})
            self.assertEqual(proc.returncode, code, proc.stderr)
            with open(os.path.join(self.out_dir, "session.json")) as handle:
                self.assertEqual(json.load(handle), {"session_id": "child-session"})

    def test_print_command_runs_nothing(self):
        proc = self.run_script(["42", "--out", self.out_dir, "--print-command"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(self.record_path))
        self.assertFalse(os.path.exists(self.out_dir))
        payload = json.loads(proc.stdout)
        self.assertIn("--model", payload["command"])
        self.assertIn("sonnet", payload["command"])

    def test_no_model_override_flag_exists(self):
        proc = self.run_script(["42", "--out", self.out_dir, "--model", "opus"])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unrecognized arguments", proc.stderr)

    def test_nonzero_child_exit_is_reported_and_propagated(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir], env_overrides={"STUB_EXIT_CODE": "17"}
        )
        self.assertEqual(proc.returncode, 17)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["exit_code"], 17)

    def test_summary_line_reports_cost_when_present(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir],
            env_overrides={
                "STUB_RESULT_JSON": json.dumps({"total_cost_usd": 1.23}),
                "STUB_WRITE_ARTIFACTS": "1",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["total_cost_usd"], 1.23)
        self.assertIn("wall_seconds", summary)
        self.assertEqual(summary["out_dir"], self.out_dir)
        self.assertEqual(summary["review"], "ok")

    def test_timeout_is_reported_as_124_with_partial_output(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir, "--timeout", "1"],
            env_overrides={"STUB_SLEEP_SECONDS": "5"},
        )
        self.assertEqual(proc.returncode, 124)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["exit_code"], 124)
        self.assertTrue(summary["timed_out"])
        for name in ("cmd.txt", "result.json", "stderr.txt"):
            self.assertTrue(
                os.path.isfile(os.path.join(self.out_dir, name)), f"missing {name}"
            )
        with open(os.path.join(self.out_dir, "stderr.txt")) as handle:
            self.assertIn("timed out", handle.read())

    def test_timeout_bytes_are_decoded_before_writing_output(self):
        import importlib.machinery
        import importlib.util
        from unittest import mock

        loader = importlib.machinery.SourceFileLoader("gauntlet_review", SCRIPT)
        spec = importlib.util.spec_from_loader("gauntlet_review", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        timeout = subprocess.TimeoutExpired(
            ["claude"], 30, output=b"partial out", stderr=b"partial err"
        )
        output = io.StringIO()
        with mock.patch.object(module, "git_toplevel", return_value=self.repo_dir):
            with mock.patch.object(module.subprocess, "run", side_effect=timeout):
                with contextlib.redirect_stdout(output):
                    exit_code = module.main([
                        "feature/test", "--repo-dir", self.repo_dir,
                        "--out", self.out_dir, "--timeout", "30",
                    ])

        self.assertEqual(exit_code, 124)
        summary = json.loads(output.getvalue())
        self.assertEqual(summary["exit_code"], 124)
        self.assertTrue(summary["timed_out"])
        with open(os.path.join(self.out_dir, "stderr.txt")) as handle:
            self.assertEqual(
                handle.read(),
                "partial err\ngauntlet-review: timed out after 30s\n",
            )
        with open(os.path.join(self.out_dir, "result.json")) as handle:
            self.assertEqual(handle.read(), "partial out")

    def test_non_git_repo_dir_is_a_setup_error(self):
        non_repo = os.path.join(self.tmp.name, "not-a-repo")
        os.makedirs(non_repo)
        proc = self.run_script(["42", "--repo-dir", non_repo, "--out", self.out_dir])
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertIn("error", payload)

    def test_claudecode_exact_match_does_not_reach_the_child(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir], env_overrides={"CLAUDECODE": "1"}
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertNotIn("CLAUDECODE", record["env"])

    def test_report_and_findings_paths_are_found_when_written(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir], env_overrides={"STUB_WRITE_ARTIFACTS": "1"}
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(
            summary["report_path"], os.path.join(self.out_dir, "code-gauntlet-report-abc123.md")
        )
        self.assertEqual(
            summary["findings_path"],
            os.path.join(self.out_dir, "code-gauntlet-findings-abc123.json"),
        )

    def test_target_must_be_a_pr_number_or_plain_git_ref(self):
        proc = self.run_script(["1; rm -rf /", "--out", self.out_dir])
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertIn("error", payload)
        self.assertFalse(os.path.exists(self.record_path))

    def test_target_accepts_a_pr_number_and_a_branch_name(self):
        for target in ("42", "fix-draft-check", "feature/x.y"):
            with self.subTest(target=target):
                out_dir = os.path.join(self.tmp.name, "out-" + _slug_for_test(target))
                proc = self.run_script([target, "--out", out_dir])
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_draft_pr_launches_nothing_and_exits_2_with_ready_hint(self):
        proc = self.run_script(
            ["356", "--out", self.out_dir],
            env_overrides={"STUB_GH_STDOUT": json.dumps({"isDraft": True})},
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("draft", proc.stderr)
        self.assertIn("gh pr ready 356", proc.stderr)
        self.assertIn("357", proc.stderr)
        self.assertFalse(os.path.exists(self.record_path))
        self.assertFalse(os.path.exists(self.out_dir))

    def test_gh_failure_exits_2_and_launches_nothing(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir],
            env_overrides={"STUB_GH_EXIT_CODE": "1", "STUB_GH_STDERR": "gh: no such pr\n"},
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("gh pr view failed", proc.stderr)
        self.assertFalse(os.path.exists(self.record_path))
        self.assertFalse(os.path.exists(self.out_dir))

    def test_gh_unexpected_output_exits_2_and_launches_nothing(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir],
            env_overrides={"STUB_GH_STDOUT": "not json"},
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unexpected gh output", proc.stderr)
        self.assertFalse(os.path.exists(self.record_path))

    def test_gh_json_without_a_boolean_isdraft_exits_2_and_launches_nothing(self):
        for stdout in ('{}', '{"isDraft": "true"}', '[true]'):
            proc = self.run_script(
                ["42", "--out", self.out_dir],
                env_overrides={"STUB_GH_STDOUT": stdout},
            )
            self.assertEqual(proc.returncode, 2, stdout)
            self.assertIn("unexpected gh output", proc.stderr)
            self.assertFalse(os.path.exists(self.record_path))

    def test_gh_timeout_is_an_unknown_draft_state(self):
        import importlib.machinery
        import importlib.util
        from unittest import mock
        loader = importlib.machinery.SourceFileLoader("gauntlet_review", SCRIPT)
        spec = importlib.util.spec_from_loader("gauntlet_review", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        timeout = subprocess.TimeoutExpired(["gh"], 30)
        with mock.patch.object(module.subprocess, "run", side_effect=timeout):
            is_draft, error = module.check_draft(self.out_dir, "42")
        self.assertIsNone(is_draft)
        self.assertIn("timed out", error)

    def test_branch_target_skips_draft_check_even_when_gh_fails(self):
        proc = self.run_script(
            ["feature/x.y", "--out", self.out_dir],
            env_overrides={
                "STUB_GH_EXIT_CODE": "1",
                "STUB_GH_STDERR": "no pull requests found for branch \"feature/x.y\"\n",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertIn("--model", record["argv"])

    def test_non_draft_pr_proceeds_as_before(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir],
            env_overrides={"STUB_GH_STDOUT": json.dumps({"isDraft": False})},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.read_record()
        self.assertIn("--model", record["argv"])

    def test_child_exit_zero_with_no_report_is_a_failed_review(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir],
            env_overrides={"STUB_WRITE_ARTIFACTS": "0"},
        )
        self.assertEqual(proc.returncode, 1)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["review"], "missing_report")
        # The summary agrees with the process exit, so a reader of either sees the failure.
        self.assertEqual(summary["exit_code"], 1)
        self.assertIsNone(summary["report_path"])
        self.assertIn("no report was found", proc.stderr)

    def test_normal_run_gives_review_ok_and_exit_0(self):
        proc = self.run_script(
            ["42", "--out", self.out_dir],
            env_overrides={"STUB_WRITE_ARTIFACTS": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["review"], "ok")
        self.assertIsNotNone(summary["report_path"])

    def test_print_command_does_not_call_gh(self):
        bin_dir = self.env["PATH"].split(os.pathsep)[0]
        os.remove(os.path.join(bin_dir, "gh"))
        proc = self.run_script(["42", "--out", self.out_dir, "--print-command"])
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_missing_gh_binary_is_a_setup_error_not_a_traceback(self):
        bin_dir = self.env["PATH"].split(os.pathsep)[0]
        os.remove(os.path.join(bin_dir, "gh"))
        os.symlink(shutil.which("git"), os.path.join(bin_dir, "git"))
        # Only the stub directory, so a gh installed on this machine is not found.
        proc = self.run_script(["42", "--out", self.out_dir], env_overrides={"PATH": bin_dir})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("cannot run gh", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_reused_out_dir_with_a_stale_report_is_not_reported_ok(self):
        os.makedirs(self.out_dir)
        stale_report = os.path.join(self.out_dir, "code-gauntlet-report-old.md")
        with open(stale_report, "w") as handle:
            handle.write("# stale\n")
        old_time = time.time() - 3600
        os.utime(stale_report, (old_time, old_time))

        proc = self.run_script(
            ["42", "--out", self.out_dir], env_overrides={"STUB_WRITE_ARTIFACTS": "0"}
        )
        self.assertEqual(proc.returncode, 1)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["review"], "missing_report")
        self.assertIsNone(summary["report_path"])

    def test_print_command_reports_env_removed(self):
        proc = self.run_script(["42", "--out", self.out_dir, "--print-command"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("CLAUDECODE", payload["env_removed"])
        self.assertIn("CLAUDE_", payload["env_removed"])


def _slug_for_test(value):
    return "".join(c if c.isalnum() else "-" for c in value)


if __name__ == "__main__":
    unittest.main()
