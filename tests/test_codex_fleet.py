"""Synthesized fleet fixtures: command, validation, attempts, resume, receipts and pickup."""
import glob
import importlib.machinery
import importlib.util
import json
import os
from datetime import datetime
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from unittest import mock

import fleet_helpers as H
import test_hooks as hook_tests

THREAD = "11111111-1111-4111-8111-111111111111"
THREAD_B = "22222222-2222-4222-8222-222222222222"

USAGE = {
    "input_tokens": 1200,
    "cached_input_tokens": 400,
    "cache_write_input_tokens": 100,
    "output_tokens": 300,
    "reasoning_output_tokens": 250,
}

RESULT = {"ok": True, "note": "done"}


def clean_stream(thread_id=THREAD, usage=None, text=None):
    return H.stream(*H.clean_events(thread_id, usage if usage is not None else USAGE,
                                    json.dumps(RESULT if text is None else text)))


def thread_only(thread_id=THREAD):
    return H.stream({"type": "thread.started", "thread_id": thread_id})


class FleetCase(unittest.TestCase):

    seat = "build"
    fleet = "f1"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stub_dir = os.path.join(self.tmp.name, "stub-bin")
        H.make_stub(self.stub_dir)
        self.state = os.path.join(self.tmp.name, "okit-state")
        os.makedirs(self.state)
        guard = mock.patch.dict(os.environ, {"OKIT_STATE_DIR": self.state,
                                             "CODEX_HOME": os.path.join(self.tmp.name, "codex-home")})
        guard.start()
        self.addCleanup(guard.stop)
        self.record_dir = os.path.join(self.tmp.name, "records")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=True)
        self.template = os.path.join(self.tmp.name, "prompt.txt")
        with open(self.template, "w", encoding="utf-8") as handle:
            handle.write("Task: {task}")
        self.items_path = self.write_items(["a"])

    def write_items(self, ids):
        path = os.path.join(self.tmp.name, "items.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            for item in ids:
                handle.write(json.dumps({"id": item, "task": "do " + item}) + "\n")
        self.items_path = path
        return path

    def env(self, **extra):
        extra.setdefault("STUB_RECORD_DIR", self.record_dir)
        return H.make_env(self.stub_dir, self.state, **extra)

    def base_args(self, seat=None, name=None, engine_mode="both"):
        args = ["--name", name or self.fleet,
                "--items", self.items_path,
                "--template", self.template,
                "--kind", seat or self.seat,
                "--cwd", self.work,
                "--workers", "1"]
        if engine_mode:
            args += ["--engine-mode", engine_mode]
        return args

    def run_fleet(self, args, **envextra):
        args = list(args)
        skip = ("--dry-run", "--status", "--collect", "--estimate-credits", "--estimate-reason")
        if not any(flag in args for flag in skip):
            args += ["--estimate-credits", "1", "--estimate-reason", "test-bootstrap"]
        return H.run_fleet(args, self.env(**envextra), cwd=self.work)

    def run_clean(self, args=None, **envextra):
        envextra.setdefault("STUB_STREAM", clean_stream())
        envextra.setdefault("STUB_WRITE_OUT", "1")
        envextra.setdefault("STUB_OUT_TEXT", json.dumps(RESULT))
        return self.run_fleet(args if args is not None else self.base_args(), **envextra)

    @property
    def ledger(self):
        return os.path.join(self.state, "ledgers", "codex.jsonl")

    def fleet_dir(self, name=None):
        return os.path.join(self.state, "fleets", name or self.fleet)

    def receipts(self, name=None):
        paths = glob.glob(os.path.join(self.fleet_dir(name), "receipts", "*.json"))
        result = []
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                result.append(json.load(handle))
        return result

    def rows(self):
        return H.folded(self.ledger)

    def row(self, item, attempt, fleet=None):
        key = "%s/%s/%d" % (fleet or self.fleet, item, attempt)
        rows = self.rows()
        self.assertIn(key, rows, "no ledger row %s; rows: %s" % (key, sorted(rows)))
        return rows[key]

    def records(self):
        out = []
        if not os.path.isdir(self.record_dir):
            return out
        names = [n for n in os.listdir(self.record_dir) if n.endswith(".json")]
        for name in sorted(names, key=lambda n: int(n[:-5])):
            with open(os.path.join(self.record_dir, name), "r", encoding="utf-8") as h:
                out.append(json.load(h))
        return out

    def assert_permissions(self, argv, *, write=False, network=False, roots=(), codex_home=None):
        configs = [argv[index + 1] for index, value in enumerate(argv) if value == "-c"]
        profile = "\n".join(value for value in configs
                            if value.startswith(("default_permissions=", "permissions.")))
        config = tomllib.loads(profile)
        # The launcher runs with HOME set to the state dir.
        homes = [os.path.join(self.state, ".codex")] + ([codex_home] if codex_home else [])
        filesystem = {root: "write" for root in roots}
        for home in homes:
            for name in ("auth.json", "config.toml"):
                path = os.path.join(os.path.abspath(home), name)
                filesystem.update({path: "deny", os.path.realpath(path): "deny"})
        self.assertEqual(config["default_permissions"], "okit")
        self.assertEqual(config["permissions"]["okit"], {
            "extends": ":workspace" if write else ":read-only",
            "filesystem": filesystem, "network": {"enabled": network},
        })
        self.assertNotIn("-s", argv)
        self.assertNotIn("--sandbox", argv)
        self.assertFalse(any(value.startswith("sandbox_workspace_write.") for value in configs))


class ModelLiteral(FleetCase):
    def test_model_override_requires_effort_and_reason(self):
        proc = self.run_fleet(self.base_args() + ["--model", "luna"])
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("OVERRIDE_INCOMPLETE", proc.stderr)

    def test_effort_override_requires_model_and_reason(self):
        proc = self.run_fleet(self.base_args() + ["--effort", "xhigh"])
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("OVERRIDE_INCOMPLETE", proc.stderr)

    def test_half_specified_collect_is_a_clean_usage_error(self):
        proc = self.run_fleet(["--name", "half", "--kind", "build", "--items", "i.jsonl",
                               "--collect", "o.json"])
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("--items and --template are required", proc.stderr)

    def test_model_and_effort_come_from_the_resolver(self):
        resolved = H.resolve(self.seat)
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[0]["argv"]
        self.assertIn("-m", argv)
        self.assertEqual(argv[argv.index("-m") + 1], resolved["model_id"])
        self.assertIn("-c", argv)
        self.assertIn("model_reasoning_effort=" + resolved["effort"],
                      [argv[index + 1] for index, value in enumerate(argv) if value == "-c"])


class ResolverRefusals(FleetCase):
    def assert_refused(self, proc, code):
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn(code, proc.stderr)
        self.assertEqual(self.receipts()[0]["outcome"], "prelaunch_failed")
        self.assertFalse(os.path.exists(os.path.join(self.fleet_dir(), "results")))
        self.assertFalse(os.path.exists(self.ledger),
                         "a ledger row was written despite a refusal")
        self.assertEqual(self.records(), [])

    def test_engine_unavailable_passes_through(self):
        args = self.base_args(engine_mode="claude_only")
        self.assert_refused(self.run_fleet(args), "ENGINE_UNAVAILABLE")



    def test_unknown_kind_passes_through(self):
        self.assert_refused(self.run_fleet(self.base_args(seat="no_such_seat")),
                            "UNKNOWN_KIND")


class CodexCommand(FleetCase):
    def test_fixed_flags_and_paths(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.records()[0]
        argv = record["argv"]
        self.assertIn("--json", argv)
        self.assertIn("--skip-git-repo-check", argv)
        self.assertIn("-C", argv)
        self.assertEqual(os.path.realpath(argv[argv.index("-C") + 1]),
                         os.path.realpath(self.work))
        self.assertIn("-o", argv)
        self.assertEqual(argv[argv.index("-o") + 1],
                         os.path.join(self.fleet_dir(), "results", "a.attempt1.out"))
        self.assertNotIn("--ephemeral", argv)
        self.assertNotIn("features.plugins=false", argv)
        self.assertNotIn("skills.include_instructions=false", argv)
        self.assertEqual(self.row("a", 1)["timeout_s"], 10800)

    def test_cwd_defaults_to_the_launching_directory(self):
        args = self.base_args()
        cwd_index = args.index("--cwd")
        del args[cwd_index:cwd_index + 2]

        proc = self.run_clean(args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.row("a", 1)["cwd"], os.path.realpath(self.work))

    def test_sandbox_is_read_only_without_write(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[0]["argv"]
        self.assert_permissions(argv)

    def test_a_set_codex_home_is_denied_too_and_odd_paths_stay_valid_toml(self):
        home = os.path.join(self.tmp.name, 'codex "home" \\ \u00e9 \x7f')
        proc = self.run_clean(CODEX_HOME=home)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_permissions(self.records()[0]["argv"], codex_home=home)

    def test_sandbox_is_workspace_write_with_write(self):
        proc = self.run_clean(self.base_args() + ["--write"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[0]["argv"]
        self.assert_permissions(argv, write=True)

    def test_linked_worktree_gets_only_its_metadata_and_shared_data(self):
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=x@example.test",
                        "commit", "-q", "--allow-empty", "-m", "fixture"], cwd=self.work, check=True)
        linked = os.path.join(self.tmp.name, "linked")
        subprocess.run(["git", "worktree", "add", "-q", "-b", "codex/probe", linked],
                       cwd=self.work, check=True)
        args = self.base_args() + ["--write"]
        args[args.index(self.work)] = linked
        proc = self.run_clean(args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        common = os.path.realpath(os.path.join(self.work, ".git"))
        expected = {os.path.join(common, "worktrees", "linked")}
        expected.update(os.path.join(common, sub) for sub in
                        ("objects", "refs/heads/codex", "logs/refs/heads/codex"))
        self.assert_permissions(self.records()[0]["argv"], write=True, roots=expected)
        proc = self.run_clean(["--resume", self.fleet])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_permissions(self.records()[-1]["argv"], write=True, roots=expected)
        # Resuming in a different cwd must rediscover the current Git boundary.
        proc = self.run_clean(["--resume", self.fleet, "--cwd", self.work])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_permissions(self.records()[-1]["argv"], write=True)
        for name in ("hooks", "config"):
            protected = os.path.join(common, name)
            self.assertFalse(any(os.path.commonpath([root, protected]) == root for root in expected))


    def test_no_output_schema_without_schema(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("--output-schema", self.records()[0]["argv"])

    def test_output_schema_is_passed_with_schema(self):
        schema_path = os.path.join(self.tmp.name, "schema.json")
        with open(schema_path, "w", encoding="utf-8") as handle:
            json.dump({"type": "object", "required": ["ok"],
                       "properties": {"ok": {"type": "boolean"}}}, handle)
        proc = self.run_clean(self.base_args() + ["--schema", schema_path])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[0]["argv"]
        self.assertIn("--output-schema", argv)
        self.assertEqual(argv[argv.index("--output-schema") + 1], schema_path)

    def test_prompt_is_the_last_argument(self):
        # A stale dry-run rendering on disk is replaced by the prompt the launch rendered.
        stale = os.path.join(self.fleet_dir(), "prompts", "a.txt")
        os.makedirs(os.path.dirname(stale))
        with open(stale, "w", encoding="utf-8") as handle:
            handle.write("Task: {task}")
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.records()[0]["argv"][-1], "Task: do a")
        with open(stale, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "Task: do a")

    def test_stdin_is_empty_and_not_a_terminal(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = self.records()[0]
        self.assertFalse(record["stdin_isatty"])
        self.assertEqual(record["stdin"], "")


class CleanRun(FleetCase):
    def test_terminal_row_of_a_solved_attempt(self):
        resolved = H.resolve(self.seat)
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        row = self.row("a", 1)
        self.assertEqual(row["outcome"], "solved")
        self.assertEqual(row["stop_reason"], "completed")
        self.assertEqual(row["usage"], USAGE)
        self.assertEqual(row["usage_source"], "turn.completed")
        self.assertTrue(row["attributed"])
        self.assertEqual(row["thread_id"], THREAD)
        self.assertGreater(row["wall_s"], 0)
        self.assertFalse(row["escalated"])
        self.assertEqual(row["seat"], self.seat)
        self.assertEqual(row["model"], resolved["model_id"])
        self.assertEqual(row["effort"], resolved["effort"])
        self.assertEqual(row["fleet"], self.fleet)
        self.assertEqual(row["item"], "a")
        self.assertEqual(row["attempt"], 1)
        self.assertEqual(row["v"], 1)
        self.assertEqual(row["exit_code"], 0)

    def test_result_file_holds_the_parsed_result(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        path = os.path.join(self.fleet_dir(), "results", "a.json")
        self.assertTrue(os.path.isfile(path), "no results/a.json")
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), RESULT)

    def test_open_row_precedes_the_terminal_row(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        raw = [r for r in H.read_ledger(self.ledger)
               if r["attempt_id"] == "%s/a/1" % self.fleet]
        self.assertEqual(len(raw), 2, "expected an open row then a terminal row")
        self.assertIsNone(raw[0]["outcome"])
        self.assertEqual(raw[0]["stop_reason"], "in_progress")
        self.assertIsNone(raw[0]["usage"])
        self.assertFalse(raw[0]["attributed"])
        self.assertEqual(raw[0]["thread_id"], THREAD)
        self.assertEqual(raw[1]["outcome"], "solved")


class AttemptTimeouts(FleetCase):
    def test_backstop_stops_without_restarting_and_names_resume(self):
        proc = self.run_fleet(self.base_args() + ["--timeout", "1"],
                              STUB_STREAM=thread_only(), STUB_SLEEP_AFTER_THREAD="5")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.row("a", 1)["timeout_reason"], "backstop")
        self.assertEqual(self.row("a", 1)["timeout_s"], 1)
        self.assertEqual(len(self.records()), 1)
        self.assertIn("codex-fleet --resume f1", proc.stderr)
        attempt, = self.receipts()[0]["attempts"]
        self.assertEqual((attempt["thread_id"], attempt["timeout_reason"]), (THREAD, "backstop"))

    def test_silent_thread_can_finish_after_the_former_idle_limit(self):
        module = H.load_fleet()
        runner = module.Fleet(module.build_parser().parse_args(self.base_args()))
        clock = [0]

        def elapsed():
            clock[0] += 901
            return clock[0]

        with mock.patch.dict(os.environ, self.env(STUB_STREAM=clean_stream()), clear=True), \
                mock.patch.object(module.time, "monotonic", side_effect=elapsed):
            row = runner.run_attempt("a", 1, H.resolve(self.seat), 10800)
        self.assertEqual(row["stop_reason"], "completed")
        self.assertIsNone(row["timeout_reason"])
        self.assertGreater(row["wall_s"], 900)

    def test_active_events_cannot_extend_the_backstop(self):
        text = thread_only() + H.stream(*[{"type": "item.started"}] * 20)
        proc = self.run_fleet(self.base_args() + ["--timeout", "1"],
                              STUB_STREAM=text, STUB_EVENT_DELAY="0.1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.row("a", 1)["timeout_reason"], "backstop")

    def test_removed_retry_flag_and_nonpositive_backstops_are_refused(self):
        for flags in (["--retry-factor", "2"], ["--timeout", "0"], ["--timeout", "-1"]):
            self.assertEqual(self.run_clean(self.base_args() + flags).returncode, 2)
        self.assertEqual(self.records(), [])


class UsageLimit(FleetCase):
    def test_limit_abandons_the_item_and_stops_the_fleet(self):
        self.write_items(["a", "b"])
        limit = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "error", "message": "You've hit your usage limit. Try later."},
        )
        proc = self.run_fleet(self.base_args(), STUB_STREAM=limit, STUB_EXIT="1")
        self.assertEqual(proc.returncode, 3, proc.stderr)

        row = self.row("a", 1)
        self.assertEqual(row["outcome"], "abandoned")
        self.assertEqual(row["stop_reason"], "usage_limit")
        self.assertFalse(row["attributed"])

        for key in self.rows():
            self.assertNotIn("/b/", key, "item b started after the usage limit")
        self.assertEqual(len(self.records()), 1,
                         "the stub was invoked more than once after a usage limit")


class UsageFieldPin(FleetCase):
    def test_required_fields_are_read_from_seats_json(self):
        module = H.load_fleet()
        with open(H.SEATS_JSON, "r", encoding="utf-8") as handle:
            table = json.load(handle)
        self.assertEqual(list(module.required_usage_fields()),
                         list(table["ledger"]["codex_fields"]))

    def assert_field_failure(self, usage, field):
        proc = self.run_fleet(self.base_args(),
                              STUB_STREAM=clean_stream(usage=usage),
                              STUB_WRITE_OUT="1",
                              STUB_OUT_TEXT=json.dumps(RESULT))
        self.assertEqual(proc.returncode, 4, proc.stdout)
        self.assertIn("usage fields changed", proc.stderr)
        self.assertIn(field, proc.stderr)
        row = self.row("a", 1)
        self.assertEqual(row["stop_reason"], "usage_fields_changed")
        self.assertFalse(row["attributed"])
        self.assertEqual(row["usage"], usage)
        self.assertEqual(row["outcome"], "abandoned")

    def test_a_missing_field_is_a_loud_failure(self):
        usage = dict(USAGE)
        del usage["reasoning_output_tokens"]
        self.assert_field_failure(usage, "reasoning_output_tokens")

    def test_a_non_integer_field_is_the_same_failure(self):
        usage = dict(USAGE)
        usage["input_tokens"] = "1200"
        self.assert_field_failure(usage, "input_tokens")

    def test_missing_usage_object_is_a_loud_failure(self):
        # F-003: turn.completed with no "usage" key at all (renamed to token_usage)
        # must be treated the same as a usage object missing every required field,
        # not silently recorded as solved/attributed with usage null.
        stream_text = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "item.completed",
             "item": {"type": "agent_message", "text": json.dumps(RESULT)}},
            {"type": "turn.completed", "token_usage": dict(USAGE)},
        )
        proc = self.run_fleet(self.base_args(), STUB_STREAM=stream_text,
                              STUB_WRITE_OUT="1", STUB_OUT_TEXT=json.dumps(RESULT))
        self.assertEqual(proc.returncode, 4, proc.stdout)
        self.assertIn("usage fields changed", proc.stderr)
        self.assertIn("input_tokens missing", proc.stderr)
        row = self.row("a", 1)
        self.assertEqual(row["stop_reason"], "usage_fields_changed")
        self.assertFalse(row["attributed"])
        self.assertIsNone(row["usage"])
        self.assertEqual(row["outcome"], "abandoned")


class UnloggedRaise(FleetCase):
    def test_run_attempt_writes_the_row_before_the_exception_propagates(self):
        module = H.load_fleet()
        parser = module.build_parser()
        args = parser.parse_args(self.base_args())
        fleet = module.Fleet(args)

        def boom(lines):
            raise RuntimeError("injected parse failure")

        original = module.parse_events
        module.parse_events = boom
        self.addCleanup(setattr, module, "parse_events", original)

        env = self.env(STUB_STREAM=clean_stream())
        original_environ = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(original_environ)))

        resolved = H.resolve(self.seat)
        with self.assertRaises(RuntimeError):
            fleet.run_attempt("a", 1, resolved, 5)

        row = self.row("a", 1)
        self.assertEqual(row["outcome"], "abandoned")
        self.assertEqual(row["stop_reason"], "launcher_error")


class NonTimeoutFailures(FleetCase):
    def test_single_blank_final_messages_are_unparseable_and_usage_is_kept(self):
        silent = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "turn.completed", "usage": dict(USAGE)},
        )
        for index, text in enumerate((None, "", " \n\t")):
            with self.subTest(text=text):
                name = "blank-%d" % index
                args = ["--name", name, "--kind", self.seat, "--prompt", "Return an answer."]
                proc = self.run_fleet(args, STUB_STREAM=silent,
                                      STUB_WRITE_OUT="1" if text is not None else "",
                                      STUB_OUT_TEXT=text or "")
                self.assertEqual(proc.returncode, 1, proc.stderr)
                row = self.row("item", 1, fleet=name)
                self.assertEqual((row["outcome"], row["stop_reason"]), ("abandoned", "unparseable"))
                self.assertTrue(row["attributed"])
                self.assertEqual(row["usage"], USAGE)
                self.assertIn("codex-fleet --resume " + name, proc.stderr)
                self.assertFalse(os.path.exists(os.path.join(self.fleet_dir(name), "results", "item.json")))
                self.assertEqual(self.receipts(name)[0]["outcome"], "failed")

    def test_turn_failed_abandons_without_restarting(self):
        failed = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "turn.failed", "error": {"message": "the model gave up"}},
        )
        proc = self.run_fleet(self.base_args(), STUB_STREAM=failed, STUB_EXIT="1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.row("a", 1)["stop_reason"], "turn_failed")
        self.assertEqual(self.row("a", 1)["outcome"], "abandoned")
        self.assertEqual(len(self.records()), 1)
        self.assertIn("codex-fleet --resume f1", proc.stderr)

    def test_exit_zero_without_a_final_message_is_unparseable(self):
        silent = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "turn.completed", "usage": dict(USAGE)},
        )
        proc = self.run_fleet(self.base_args(), STUB_STREAM=silent, STUB_EXIT="0")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.row("a", 1)["stop_reason"], "unparseable")
        self.assertEqual(self.row("a", 1)["outcome"], "abandoned")
        self.assertEqual(len(self.records()), 1)

    def test_exit_one_with_no_further_events_is_a_nonzero_exit(self):
        proc = self.run_fleet(self.base_args(), STUB_STREAM=thread_only(),
                              STUB_EXIT="1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.row("a", 1)["stop_reason"], "nonzero_exit")
        self.assertEqual(self.row("a", 1)["outcome"], "abandoned")
        self.assertEqual(len(self.records()), 1)

    def test_failure_before_thread_started_gets_one_retry(self):
        proc = self.run_fleet(self.base_args(), STUB_STREAM="", STUB_EXIT="1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(len(self.records()), 2)
        self.assertEqual([r["thread_id"] for r in self.rows().values()], [None, None])


class Location(FleetCase):
    def test_ledger_and_fleet_state_live_under_okit_state_dir(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.state, "ledgers",
                                                    "codex.jsonl")))
        for sub in ("prompts", "results", "logs"):
            self.assertTrue(os.path.isdir(os.path.join(self.fleet_dir(), sub)),
                            "missing fleets/%s/%s" % (self.fleet, sub))

    def test_the_agent_cwd_is_clean_after_a_run(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.work,
                                capture_output=True, text=True)
        self.assertEqual(status.stdout.strip(), "",
                         "the launcher wrote into the agent's --cwd")

    def test_check_paths_refuses_the_ledger_and_a_rollout(self):
        loader = importlib.machinery.SourceFileLoader(
            "check_paths", os.path.join(H.ROOT, "bin", "check-paths"))
        spec = importlib.util.spec_from_loader("check_paths", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        # The ledger's real path: $OKIT_STATE_DIR defaults to
        # ~/.claude/orchestration-state, whose own component check-paths refuses.
        self.assertIsNotNone(
            module.check_path("ledgers/codex.jsonl"))
        self.assertIsNotNone(
            module.check_path("rollout-2026-01-01T00-00-00-%s.jsonl" % THREAD))


def ledger_row(fleet, item, attempt, **over):
    row = {
        "v": 1, "ts": "2026-09-22T10:00:00Z",
        "started_at": "2026-09-22T10:00:00Z",
        "attempt_id": "%s/%s/%d" % (fleet, item, attempt),
        "fleet": fleet, "item": item, "attempt": attempt,
        "seat": "build", "model": "gpt-5.6-luna", "effort": "xhigh",
        "escalated": False, "escalation_on": None, "escalation_reason": None,
        "thread_id": None, "cwd": "/tmp/work", "timeout_s": 1200,
        "outcome": "solved", "stop_reason": "completed",
        "usage": None, "usage_source": None, "attributed": False,
        "wall_s": 1.5, "exit_code": 0,
    }
    row.update(over)
    return row


class FoldAndStatus(FleetCase):
    def synth_ledger(self, rows, extra_lines=()):
        path = os.path.join(self.state, "ledgers", "codex.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row) + "\n")
            for line in extra_lines:
                handle.write(line + "\n")
        return path

    def test_fold_keeps_the_last_row_and_ignores_a_malformed_line(self):
        module = H.load_fleet()
        path = self.synth_ledger(
            [ledger_row("f1", "a", 1, outcome=None, stop_reason="in_progress"),
             ledger_row("f1", "a", 1, outcome="solved", ts="2026-09-22T11:00:00Z"),
             ledger_row("f1", "b", 1)],
            extra_lines=["{not json at all", ""],
        )
        folded = module.fold_ledger(path)
        self.assertEqual(sorted(folded), ["f1/a/1", "f1/b/1"])
        self.assertEqual(folded["f1/a/1"]["outcome"], "solved")
        self.assertEqual(folded["f1/a/1"]["ts"], "2026-09-22T11:00:00Z")

    def test_old_home_check_fields_remain_readable_and_priced(self):
        row = ledger_row("f1", "a", 1, usage=dict(USAGE), attributed=True,
                         codex_home_reads=["~/.codex/config.toml"], codex_home_violation=True)
        path = self.synth_ledger([row])
        fleet = H.load_fleet()
        budget = H.load_budget()
        for with_started_at in (False, True):
            folded = fleet.fold_ledger(path, with_started_at=with_started_at)["f1/a/1"]
            self.assertEqual(folded["codex_home_reads"], row["codex_home_reads"])
            self.assertTrue(folded["codex_home_violation"])
            priced = budget.price_attempt(folded, budget.load_budget_table(), fleet_module=fleet)
            self.assertEqual(priced["status"], "priced")
        proc = self.run_fleet(["--name", self.fleet, "--status"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["attributed_tokens"], USAGE)

    def test_status_sums_attributed_tokens_for_this_fleet_only(self):
        other = {k: v * 2 for k, v in USAGE.items()}
        self.synth_ledger([
            ledger_row("f1", "a", 1, usage=dict(USAGE),
                       usage_source="turn.completed", attributed=True),
            ledger_row("f1", "b", 1, usage=dict(USAGE),
                       usage_source="turn.completed", attributed=True),
            ledger_row("f1", "c", 1, outcome="abandoned", stop_reason="timeout",
                       attributed=False),
            ledger_row("f2", "z", 1, usage=other, usage_source="turn.completed",
                       attributed=True),
        ])
        proc = self.run_fleet(self.base_args() + ["--status"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        status = json.loads(proc.stdout)
        self.assertEqual(status["fleet"], self.fleet)
        self.assertEqual(status["attempts"], 3)
        self.assertEqual(status["unattributed_attempts"], 1)
        self.assertEqual(status["attributed_tokens"],
                         {k: v * 2 for k, v in USAGE.items()})
        self.assertEqual(set(status["threads"]), {"f1/a/1", "f1/b/1", "f1/c/1"})

    def test_fold_skips_rows_without_a_string_attempt_id(self):
        """49. Bad attempt ids skip in both views; a valid row is priced."""
        path = os.path.join(self.state, "fold-bad-ids.jsonl")
        valid = ledger_row("f1", "good", 1, usage=dict(USAGE), attributed=True)
        rows = [dict(valid, attempt_id=value) for value in ([], {}, 5, "")]
        with open(path, "w", encoding="utf-8") as handle:
            handle.writelines(json.dumps(row) + "\n" for row in rows + [valid])
        fleet = H.load_fleet()
        for with_started_at in (False, True):
            folded = fleet.fold_ledger(path, with_started_at=with_started_at)
            self.assertEqual(list(folded), ["f1/good/1"])
        budget = H.load_budget()
        table = budget.load_budget_table()
        priced = budget.price_attempt(folded["f1/good/1"], table, fleet_module=fleet)
        self.assertEqual(priced["status"], "priced")


class Resume(FleetCase):
    def test_resume_after_usage_limit_continues_numbering(self):
        """50. A usage-limit resume retains each run's row and usage."""
        stopped = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "error", "message": "You've hit your usage limit. Try later."})
        first = self.run_fleet(self.base_args(), STUB_STREAM=stopped, STUB_EXIT="1")
        self.assertEqual(first.returncode, 3, first.stderr)
        second = self.run_clean(self.base_args())
        self.assertEqual(second.returncode, 0, second.stderr)
        rows = self.rows()
        self.assertEqual(sorted(rows), ["f1/a/1", "f1/a/2"])
        self.assertEqual(rows["f1/a/1"]["stop_reason"], "usage_limit")
        self.assertIsNone(rows["f1/a/1"]["usage"])
        self.assertEqual(rows["f1/a/2"]["usage"], USAGE)
        self.assertIn("started_at", rows["f1/a/1"])
        self.assertIn("started_at", rows["f1/a/2"])

    def test_error_then_rerun_continues_numbering(self):
        """A later explicit run appends to the failed attempt."""
        failed = H.stream({"type": "thread.started", "thread_id": THREAD},
                          {"type": "error", "message": "failure"})
        first = self.run_fleet(self.base_args(), STUB_STREAM=failed, STUB_EXIT="1")
        self.assertEqual(first.returncode, 1, first.stderr)
        second = self.run_clean(self.base_args())
        self.assertEqual(second.returncode, 0, second.stderr)
        rows = self.rows()
        self.assertEqual(sorted(rows), ["f1/a/1", "f1/a/2"])
        self.assertEqual([rows["f1/a/%d" % n]["outcome"] for n in (1, 2)],
                         ["abandoned", "solved"])

    def test_rerun_does_not_retry_after_a_thread_starts(self):
        """A fresh run also stops when its thread reports failure."""
        stopped = H.stream({"type": "thread.started", "thread_id": THREAD},
                           {"type": "error", "message": "usage limit"})
        self.assertEqual(self.run_fleet(self.base_args(), STUB_STREAM=stopped,
                                        STUB_EXIT="1").returncode, 3)
        failed = H.stream({"type": "thread.started", "thread_id": THREAD},
                          {"type": "turn.failed", "error": {"message": "failed"}})
        proc = self.run_fleet(self.base_args(), STUB_STREAM=failed, STUB_EXIT="1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(sorted(self.rows()), ["f1/a/1", "f1/a/2"])

    def test_open_row_from_a_dead_run_is_not_overwritten(self):
        """50. A dead run's open attempt remains beside the resumed attempt."""
        os.makedirs(os.path.dirname(self.ledger), exist_ok=True)
        with open(self.ledger, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(ledger_row("f1", "a", 1, outcome=None,
                                               stop_reason="in_progress")) + "\n")
        proc = self.run_clean(self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        raw = H.read_ledger(self.ledger)
        # The seeded row stays first and untouched; the rerun appends its own
        # open and terminal rows for attempt 2.
        self.assertEqual(raw[0]["attempt_id"], "f1/a/1")
        self.assertIsNone(raw[0]["outcome"])
        self.assertEqual(raw[0]["stop_reason"], "in_progress")
        self.assertEqual({row["attempt_id"] for row in raw[1:]}, {"f1/a/2"})
        rows = self.rows()
        self.assertEqual(sorted(rows), ["f1/a/1", "f1/a/2"])
        self.assertIsNone(rows["f1/a/1"]["outcome"])
        self.assertEqual(rows["f1/a/2"]["outcome"], "solved")

    def test_numbering_is_per_fleet_and_item(self):
        """50. Other keys and invalid attempt values do not advance numbering."""
        bad_text = ledger_row("f1", "a", 7, attempt_id="f1/a/text")
        bad_text["attempt"] = "7"
        rows = [ledger_row("f1", "a", 1), ledger_row("f2", "a", 9),
                ledger_row("f1", "b", 8), bad_text]
        os.makedirs(os.path.dirname(self.ledger), exist_ok=True)
        with open(self.ledger, "w", encoding="utf-8") as handle:
            handle.writelines(json.dumps(row) + "\n" for row in rows)
        proc = self.run_clean(self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("f1/a/2", self.rows())
        self.assertNotIn("f1/a/10", self.rows())

    def test_numbering_ignores_a_bool_attempt(self):
        """50. A bool attempt value never seeds numbering, alone with no valid row."""
        bad_bool = ledger_row("f1", "a", 2, attempt_id="f1/a/bool")
        bad_bool["attempt"] = True
        os.makedirs(os.path.dirname(self.ledger), exist_ok=True)
        with open(self.ledger, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(bad_bool) + "\n")
        proc = self.run_clean(self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = self.rows()
        self.assertIn("f1/a/1", rows)
        self.assertNotIn("f1/a/2", rows)

    def test_an_item_with_a_result_file_is_skipped(self):
        self.write_items(["a", "b"])
        results = os.path.join(self.fleet_dir(), "results")
        os.makedirs(results)
        with open(os.path.join(results, "a.json"), "w", encoding="utf-8") as handle:
            json.dump(RESULT, handle)

        proc = self.run_clean(self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        records = self.records()
        self.assertEqual(len(records), 1, "the stub ran for the resumed item")
        self.assertEqual(records[0]["item"], "b")
        for key in self.rows():
            self.assertNotIn("/a/", key, "a resumed item wrote a ledger row")


class ProgressLines(FleetCase):
    def test_progress_one_prints_a_line_per_item(self):
        self.write_items(["a", "b"])
        proc = self.run_clean(self.base_args() + ["--progress", "1"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        progress_lines = [line for line in proc.stdout.splitlines()
                          if line.startswith("progress ")]
        self.assertEqual(len(progress_lines), 2, proc.stdout)
        # The summary line (json) must come after the progress lines.
        self.assertTrue(proc.stdout.strip().splitlines()[-1].startswith("{"))


class BadInputsAreClean(FleetCase):
    def test_missing_items_path_exits_cleanly(self):
        args = self.base_args()
        args[args.index(self.items_path)] = os.path.join(self.tmp.name, "nope.jsonl")
        proc = self.run_fleet(args)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertTrue(proc.stderr.startswith("codex-fleet: "), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_missing_template_path_exits_cleanly(self):
        args = self.base_args()
        args[args.index(self.template)] = os.path.join(self.tmp.name, "nope.txt")
        proc = self.run_fleet(args)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertTrue(proc.stderr.startswith("codex-fleet: "), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_json_items_exits_cleanly(self):
        path = os.path.join(self.tmp.name, "bad_items.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json\n")
        args = self.base_args()
        args[args.index(self.items_path)] = path
        proc = self.run_fleet(args)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertTrue(proc.stderr.startswith("codex-fleet: "), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_missing_schema_path_exits_cleanly(self):
        args = self.base_args() + ["--schema", os.path.join(self.tmp.name, "nope.json")]
        proc = self.run_fleet(args)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertTrue(proc.stderr.startswith("codex-fleet: "), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_json_schema_exits_cleanly(self):
        path = os.path.join(self.tmp.name, "bad_schema.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json\n")
        args = self.base_args() + ["--schema", path]
        proc = self.run_fleet(args)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertTrue(proc.stderr.startswith("codex-fleet: "), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


class StateDirExpansion(unittest.TestCase):
    def test_tilde_and_relative_values_are_expanded(self):
        module = H.load_fleet()
        original = os.environ.get("OKIT_STATE_DIR")
        try:
            os.environ["OKIT_STATE_DIR"] = "~/x"
            self.assertEqual(module.state_dir(), os.path.expanduser("~/x"))
        finally:
            if original is None:
                os.environ.pop("OKIT_STATE_DIR", None)
            else:
                os.environ["OKIT_STATE_DIR"] = original


class StdoutDrainPin(FleetCase):
    def test_grandchild_holding_stdout_does_not_block_the_launcher(self):
        start = time.monotonic()
        proc = self.run_fleet(self.base_args() + ["--timeout", "1"],
                              STUB_STREAM=clean_stream(), STUB_WRITE_OUT="1",
                              STUB_OUT_TEXT=json.dumps(RESULT),
                              STUB_HOLD_STDOUT_SECONDS="20")
        elapsed = time.monotonic() - start
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 10, "launcher blocked on the grandchild's stdout")
        row = self.row("a", 1)
        self.assertLess(row["wall_s"], 5)


class UnloggedRaiseBaseException(FleetCase):
    def test_keyboard_interrupt_still_writes_the_terminal_row(self):
        module = H.load_fleet()
        parser = module.build_parser()
        args = parser.parse_args(self.base_args())
        fleet = module.Fleet(args)

        def boom(lines):
            raise KeyboardInterrupt()

        original = module.parse_events
        module.parse_events = boom
        self.addCleanup(setattr, module, "parse_events", original)

        env = self.env(STUB_STREAM=clean_stream())
        original_environ = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(original_environ)))

        resolved = H.resolve(self.seat)
        with self.assertRaises(KeyboardInterrupt):
            fleet.run_attempt("a", 1, resolved, 5)

        row = self.row("a", 1)
        self.assertEqual(row["outcome"], "abandoned")
        self.assertEqual(row["stop_reason"], "launcher_error")


class DuplicateItemId(FleetCase):
    def test_duplicate_id_is_refused_before_any_attempt(self):
        self.write_items(["a", "b", "a"])
        proc = self.run_fleet(self.base_args())
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("codex-fleet: duplicate item id: a", proc.stderr)
        self.assertEqual(self.receipts()[0]["outcome"], "prelaunch_failed")
        self.assertFalse(os.path.exists(self.ledger))
        self.assertEqual(self.records(), [])


class InvalidItemId(FleetCase):
    def assert_invalid(self, bad_id):
        self.write_items([bad_id])
        proc = self.run_fleet(self.base_args())
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("codex-fleet: invalid item id: %s" % bad_id, proc.stderr)
        self.assertEqual(self.receipts()[0]["outcome"], "prelaunch_failed")
        self.assertFalse(os.path.exists(self.ledger))
        self.assertEqual(self.records(), [])

    def test_path_traversal_id_is_refused(self):
        self.assert_invalid("../x")

    def test_id_with_a_path_separator_is_refused(self):
        self.assert_invalid("a/b")

    def test_empty_id_is_refused(self):
        path = os.path.join(self.tmp.name, "items.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"id": "", "task": "do"}) + "\n")
        self.items_path = path
        proc = self.run_fleet(self.base_args())
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("codex-fleet: invalid item id: ", proc.stderr)
        self.assertEqual(self.receipts()[0]["outcome"], "prelaunch_failed")

    def test_a_dotted_dashed_underscored_id_is_accepted(self):
        self.write_items(["a.b-c_1"])
        proc = self.run_fleet(self.base_args() + ["--dry-run"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        prompt = os.path.join(self.fleet_dir(), "prompts", "a.b-c_1.txt")
        self.assertTrue(os.path.isfile(prompt), "dry run did not render the item")


class DryRunMode(FleetCase):
    def test_dry_run_renders_prompts_and_launches_nothing(self):
        self.write_items(["a", "b"])
        proc = self.run_fleet(self.base_args() + ["--dry-run"],
                              STUB_STREAM=clean_stream())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for item_id, task in (("a", "do a"), ("b", "do b")):
            path = os.path.join(self.fleet_dir(), "prompts", "%s.txt" % item_id)
            with open(path, "r", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "Task: " + task)
        self.assertEqual(self.records(), [], "dry run invoked the stub codex")
        self.assertFalse(os.path.isdir(os.path.join(self.fleet_dir(), "results")) and
                         os.listdir(os.path.join(self.fleet_dir(), "results")),
                         "dry run launched an attempt")
        self.assertEqual(self.rows(), {}, "dry run wrote a ledger row")

    def test_deleted_launch_directory_works_with_explicit_cwd(self):
        deleted_dir = os.path.join(self.tmp.name, "deleted-cwd")
        os.mkdir(deleted_dir)
        schema_path = os.path.join(self.tmp.name, "schema.json")
        with open(schema_path, "w", encoding="utf-8") as handle:
            json.dump({"type": "object", "required": ["ok"]}, handle)
        args = self.base_args() + ["--schema", schema_path, "--dry-run"]
        command = [
            "sh", "-c", 'cd "$1" && rmdir "$1" && shift && exec "$@"',
            "sh", deleted_dir, sys.executable, H.FLEET_BIN, *args,
        ]
        proc = subprocess.run(
            command, cwd=self.work, env=self.env(), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_deleted_launch_directory_without_cwd_is_a_usage_error(self):
        deleted_dir = os.path.join(self.tmp.name, "deleted-cwd")
        os.mkdir(deleted_dir)
        schema_path = os.path.join(self.tmp.name, "schema.json")
        with open(schema_path, "w", encoding="utf-8") as handle:
            json.dump({"type": "object", "required": ["ok"]}, handle)
        args = self.base_args()
        cwd_index = args.index("--cwd")
        del args[cwd_index:cwd_index + 2]
        args += ["--schema", schema_path, "--dry-run"]
        command = [
            "sh", "-c", 'cd "$1" && rmdir "$1" && shift && exec "$@"',
            "sh", deleted_dir, sys.executable, H.FLEET_BIN, *args,
        ]
        proc = subprocess.run(
            command, cwd=self.work, env=self.env(), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn(
            "codex-fleet: the current directory no longer exists; pass --cwd",
            proc.stderr,
        )
        self.assertNotIn("Traceback", proc.stderr)


class CollectMode(FleetCase):
    def test_collect_assembles_results_in_item_order_with_null_for_missing(self):
        self.write_items(["a", "b", "c"])
        results_dir = os.path.join(self.fleet_dir(), "results")
        os.makedirs(results_dir)
        with open(os.path.join(results_dir, "a.json"), "w", encoding="utf-8") as handle:
            json.dump(RESULT, handle)
        with open(os.path.join(results_dir, "c.json"), "w", encoding="utf-8") as handle:
            json.dump({"ok": False}, handle)
        out_path = os.path.join(self.tmp.name, "out.json")
        proc = self.run_fleet(self.base_args() + ["--collect", out_path])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("collected 2/3", proc.stdout)
        with open(out_path, "r", encoding="utf-8") as handle:
            collected = json.load(handle)
        self.assertEqual(collected, [
            {"id": "a", "result": RESULT},
            {"id": "b", "result": None},
            {"id": "c", "result": {"ok": False}},
        ])


class ConformsRejection(FleetCase):
    def run_with_schema(self, schema, final_message, name=None):
        schema_path = os.path.join(self.tmp.name, "schema.json")
        with open(schema_path, "w", encoding="utf-8") as handle:
            json.dump(schema, handle)
        events = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "item.completed",
             "item": {"type": "agent_message", "text": json.dumps(final_message)}},
            {"type": "turn.completed", "usage": dict(USAGE)},
        )
        return self.run_fleet(self.base_args(name=name) + ["--schema", schema_path],
                              STUB_STREAM=events, STUB_EXIT="0")

    def test_validator_errors_are_recorded_without_losing_usage(self):
        schemas = [
            {"type": "object", "properties": {"note": {"type": "string", "minLength": 1}}},
            {"anyOf": [{"type": "object"}, {"type": "null"}]},
            {"type": "array", "maxItems": 2},
            {"type": "number", "maximum": 10},
            {"type": "string", "format": "date"},
            {"type": "array", "uniqueItems": True},
            {"$ref": "#/$defs/missing"},
        ]
        for index, schema in enumerate(schemas):
            with self.subTest(schema=schema):
                name = "schema-%d" % index
                proc = self.run_with_schema(schema, RESULT, name=name)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("codex-fleet: output schema:", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                row = self.row("a", 1, fleet=name)
                self.assertEqual((row["outcome"], row["stop_reason"]), ("abandoned", "unparseable"))
                self.assertTrue(row["attributed"])
                self.assertEqual(row["usage"], USAGE)
                self.assertEqual(self.receipts(name)[0]["outcome"], "failed")
                self.assertFalse(os.path.exists(os.path.join(self.fleet_dir(name), "results", "a.json")))
        self.assertEqual(len(self.records()), len(schemas))

    def assert_rejected(self, proc):
        self.assertEqual(proc.returncode, 1, proc.stderr)
        one = self.row("a", 1)
        self.assertEqual(one["stop_reason"], "unparseable")
        self.assertEqual(len(self.records()), 1)
        self.assertIn("codex-fleet --resume f1", proc.stderr)
        result_path = os.path.join(self.fleet_dir(), "results", "a.json")
        self.assertFalse(os.path.isfile(result_path))

    def test_a_message_missing_a_required_key_is_rejected(self):
        schema = {"type": "object", "required": ["verdict"],
                  "properties": {"verdict": {"type": "string"}}}
        proc = self.run_with_schema(schema, {"other": True})
        self.assert_rejected(proc)

    def test_a_message_with_an_out_of_enum_value_is_rejected(self):
        schema = {"type": "object", "required": ["verdict"],
                  "properties": {"verdict": {"type": "string",
                                             "enum": ["yes", "no"]}}}
        proc = self.run_with_schema(schema, {"verdict": "maybe"})
        self.assert_rejected(proc)






class ResumeFleetHooks(hook_tests.HookCase):
    def test_resume_launches_produce_pickup_notices_with_and_without_printed_output(self):
        for index in range(8):
            name = "resumed-%d" % index
            flags = ["--resume", name]
            if index & 1:
                flags += ["--item", "a"]
            if index & 2:
                flags += ["--prompt", "Continue the task."]
            with self.subTest(flags=flags, printed=bool(index & 4)):
                command = hook_tests.shlex.join([hook_tests.FLEET] + flags)
                output = os.path.join(self.dir, name + ".output")
                printed = "codex-fleet: launch %s 2099-01-01T00:00:00Z" % name if index & 4 else ""
                launch = self.post("Bash", {"command": command}, {"outputFile": output, "stderr": printed})
                self.assertEqual(self.run_hook(launch), "")
                row = self.rows()[-1]
                self.assertEqual(row["id"], name)
                base = os.path.join(self.state, "fleets", name)
                self.assertEqual(row["fleet"], {"name": name, "state_path": base})
                self.assertEqual([f["name"] for f in self.in_flight()["fleets"]], [name])
                os.makedirs(os.path.join(base, "receipts"))
                with open(os.path.join(base, "receipts", "run.json"), "w", encoding="utf-8") as handle:
                    json.dump({"run_id": "%032x" % index, "launched_at": "2099-01-01T00:00:00Z",
                               "ended_at": "2099-01-01T00:00:01Z", "outcome": "failed"}, handle)
                event = self.post("Read", {}, {})
                notice = self.context(self.run_hook(event))
                self.assertIn("fleet %s ended (failed), uncollected" % name, notice)
                self.assertIn("--name " + name, notice)
                self.assertEqual(self.run_hook(event), "")
                self.assertEqual(self.in_flight()["fleets"], [])


class RowFieldSet(FleetCase):
    FIELDS = sorted([
        "v", "ts", "started_at", "attempt_id", "fleet", "item", "attempt", "seat", "model",
        "effort", "escalated", "escalation_on", "escalation_reason", "thread_id",
        "cwd", "timeout_s", "outcome", "stop_reason", "usage", "usage_source",
        "attributed", "wall_s", "exit_code", "timeout_reason",
        "codex_args", "network_reason", "thread_usage",
    ])

    def test_clean_run_rows_have_the_full_field_set(self):
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = H.read_ledger(self.ledger)
        self.assertGreater(len(rows), 0)
        for row in rows:
            self.assertEqual(sorted(row.keys()), self.FIELDS, row)

    def test_started_at_is_immutable(self):
        """48. Open, terminal and launcher-error rows keep the start."""
        proc = self.run_fleet(self.base_args(seat="review") +
                              ["--timeout", "1"],
                              STUB_STREAM=thread_only(), STUB_SLEEP_AFTER_THREAD="5")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        raw = H.read_ledger(self.ledger)
        attempt_rows = [row for row in raw if row["attempt_id"] == "f1/a/1"]
        started_at = attempt_rows[0]["started_at"]
        self.assertTrue(started_at)
        self.assertEqual(len(attempt_rows), 2)
        self.assertEqual([row["started_at"] for row in attempt_rows], [started_at] * 2)

        # A launcher error needs a spawned process: inject a raise into
        # the parse step after the stub has run.
        args = self.base_args()
        fleet = H.load_fleet()
        runner = fleet.Fleet(fleet.build_parser().parse_args(args))
        runner.base_resolved = H.resolve(self.seat)

        def boom(lines):
            raise RuntimeError("injected parse failure")

        original = fleet.parse_events
        fleet.parse_events = boom
        self.addCleanup(setattr, fleet, "parse_events", original)
        env = self.env(STUB_STREAM=clean_stream())
        previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        try:
            with self.assertRaises(RuntimeError):
                runner.run_attempt("a", 3, runner.base_resolved, 1200)
        finally:
            os.environ.clear()
            os.environ.update(previous)
        error_row = self.row("a", 3)
        self.assertEqual(error_row["stop_reason"], "launcher_error")
        started = datetime.fromisoformat(error_row["started_at"].replace("Z", "+00:00"))
        ts = datetime.fromisoformat(error_row["ts"].replace("Z", "+00:00"))
        self.assertIsNotNone(started.tzinfo)
        self.assertLessEqual(started, ts)

    def test_fold_started_at_view_preserves_default(self):
        """48. The opt-in view preserves the first start and the default raw row."""
        path = os.path.join(self.state, "fold.jsonl")
        first = ledger_row("f1", "a", 1, ts="2026-09-21T23:59:00Z",
                           started_at="2026-09-21T23:58:00Z")
        last = ledger_row("f1", "a", 1, ts="2026-09-22T02:00:00Z",
                          started_at="2026-09-22T01:59:00Z", outcome="abandoned")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(first) + "\n" + json.dumps(last) + "\n")
        fleet = H.load_fleet()
        self.assertEqual(fleet.fold_ledger(path)["f1/a/1"], last)
        view = fleet.fold_ledger(path, with_started_at=True)["f1/a/1"]
        self.assertEqual(view["started_at"], first["started_at"])
        self.assertEqual(view["outcome"], "abandoned")
        self.assertEqual(last["started_at"], "2026-09-22T01:59:00Z")
        del first["started_at"]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(first) + "\n" + json.dumps(last) + "\n")
        self.assertEqual(fleet.fold_ledger(path, with_started_at=True)["f1/a/1"]["started_at"],
                         first["ts"])

    def test_timeout_run_rows_have_the_full_field_set(self):
        proc = self.run_fleet(
            self.base_args(seat="review") + ["--timeout", "1"],
            STUB_STREAM=thread_only(), STUB_SLEEP_AFTER_THREAD="5")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rows = H.read_ledger(self.ledger)
        self.assertGreater(len(rows), 0)
        for row in rows:
            self.assertEqual(sorted(row.keys()), self.FIELDS, row)


class PlainErrorStopReason(FleetCase):
    def test_error_event_without_a_usage_marker_abandons_without_restarting(self):
        err_stream = H.stream(
            {"type": "thread.started", "thread_id": THREAD},
            {"type": "error", "message": "something odd happened"},
        )
        proc = self.run_fleet(self.base_args(), STUB_STREAM=err_stream, STUB_EXIT="1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        one = self.row("a", 1)
        self.assertEqual(one["stop_reason"], "error")
        self.assertEqual(one["outcome"], "abandoned")
        self.assertEqual(len(self.records()), 1)

    def test_an_error_codex_recovered_from_keeps_the_answer(self):
        """Codex logs each reconnect as an error, then finishes the turn."""
        limited = "Reconnecting... 2/5 (exceeded retry limit, last status: 429 Too Many Requests)"
        refused = "Reconnecting... 2/5 (unexpected status 403 Forbidden: Unknown error"
        for name, message, code, reason, expected in (
                ("limited", limited, "0", "completed", 0), ("refused", refused, "0", "completed", 0),
                ("exit1", refused, "1", "error", 1)):
            with self.subTest(name):
                recovered = H.stream({"type": "thread.started", "thread_id": THREAD},
                                     {"type": "error", "message": message},
                                     {"type": "turn.completed", "usage": USAGE})
                proc = self.run_fleet(self.base_args(name=name), STUB_STREAM=recovered, STUB_EXIT=code,
                                      STUB_WRITE_OUT="1", STUB_OUT_TEXT=json.dumps(RESULT))
                self.assertEqual(proc.returncode, expected, proc.stderr)
                self.assertEqual(self.row("a", 1, fleet=name)["stop_reason"], reason)
                result = os.path.join(self.fleet_dir(name), "results", "a.json")
                self.assertEqual(os.path.isfile(result), reason == "completed")


class UsageFieldPinBool(FleetCase):
    def test_a_bool_field_is_the_same_loud_failure(self):
        usage = dict(USAGE)
        usage["output_tokens"] = True
        proc = self.run_fleet(self.base_args(),
                              STUB_STREAM=clean_stream(usage=usage),
                              STUB_WRITE_OUT="1",
                              STUB_OUT_TEXT=json.dumps(RESULT))
        self.assertEqual(proc.returncode, 4, proc.stdout)
        self.assertIn("usage fields changed", proc.stderr)
        self.assertIn("output_tokens", proc.stderr)
        row = self.row("a", 1)
        self.assertEqual(row["stop_reason"], "usage_fields_changed")
        self.assertFalse(row["attributed"])
        self.assertEqual(row["outcome"], "abandoned")


# Regression for the first live run: a literal JSON object with single braces (e.g.
# 'Reply with {"answer": "ok"}. Item {id}.') makes string.Formatter().vformat raise
# ValueError: Invalid format specifier, which used to reach the thread pool uncaught.
BAD_TEMPLATE = 'Reply with {"answer": "ok"}. Item {id}.'


class TemplateRenderError(FleetCase):
    def _write_bad_template(self):
        with open(self.template, "w", encoding="utf-8") as handle:
            handle.write(BAD_TEMPLATE)

    def test_dry_run_reports_a_clean_template_error(self):
        self._write_bad_template()
        proc = self.run_fleet(self.base_args() + ["--dry-run"])
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("codex-fleet: template error for item a:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.records(), [])

    def test_run_refuses_and_writes_no_row(self):
        self._write_bad_template()
        proc = self.run_fleet(self.base_args())
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("codex-fleet: template error for item a:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.rows(), {})
        # The stub's own invocation record proves nothing was launched.
        self.assertEqual(self.records(), [])

    def test_run_attempt_raises_before_any_row(self):
        self._write_bad_template()
        module = H.load_fleet()
        fleet = module.Fleet(module.build_parser().parse_args(self.base_args()))
        with self.assertRaises(module.FleetError) as caught:
            fleet.run_attempt("a", 1, H.resolve(self.seat), 5)
        self.assertEqual(caught.exception.code, "TEMPLATE_ERROR")
        self.assertIn("template error for item a:", caught.exception.message)
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.records(), [])


class NoSpawnWritesNoRow(FleetCase):
    def _fleet(self):
        module = H.load_fleet()
        fleet = module.Fleet(module.build_parser().parse_args(self.base_args()))
        env = self.env(STUB_STREAM=clean_stream())
        previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(previous)))
        return module, fleet

    def test_a_popen_oserror_retries_once_and_stops_the_fleet(self):
        module, fleet = self._fleet()
        fleet.base_resolved = H.resolve(self.seat)
        with mock.patch.object(module.subprocess, "Popen",
                               side_effect=FileNotFoundError(2, "No such file", "codex")) as popen:
            with self.assertRaises(module.FleetError) as caught:
                fleet._run_item("a")
        self.assertEqual(popen.call_count, 2)
        self.assertEqual(caught.exception.code, "LAUNCH_ERROR")
        self.assertIn("could not start codex for item a:", caught.exception.message)
        self.assertTrue(fleet.stop.is_set())
        self.assertEqual(self.rows(), {})

    def test_a_stderr_file_that_cannot_open_writes_no_row(self):
        module, fleet = self._fleet()
        fleet._ensure_dirs()
        os.makedirs(os.path.join(self.fleet_dir(), "logs", "a.attempt1.stderr"))
        with self.assertRaises(module.FleetError) as caught:
            fleet.run_attempt("a", 1, H.resolve(self.seat), 5)
        self.assertEqual(caught.exception.code, "LAUNCH_ERROR")
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.records(), [])

    def test_an_interrupt_inside_popen_still_writes_the_row(self):
        module, fleet = self._fleet()
        resolved = H.resolve(self.seat)
        with mock.patch.object(module.subprocess, "Popen", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                fleet.run_attempt("a", 1, resolved, 5)
        row = self.row("a", 1)
        self.assertEqual(row["outcome"], "abandoned")
        self.assertEqual(row["stop_reason"], "launcher_error")

    def test_a_prompt_popen_refuses_writes_no_row(self):
        with open(self.items_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"id": "a", "task": "do \u0000 a"}) + "\n")
        proc = self.run_fleet(self.base_args())
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("codex-fleet: could not start codex for item a:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.records(), [])

    def test_an_oserror_or_valueerror_after_the_spawn_is_itself_and_writes_the_row(self):
        module, fleet = self._fleet()
        resolved = H.resolve(self.seat)
        original = module.parse_events
        self.addCleanup(setattr, module, "parse_events", original)
        for attempt, error in ((1, OSError(28, "No space left on device")),
                               (2, ValueError("bad event"))):
            with self.subTest(error=type(error).__name__):
                def boom(lines, error=error):
                    raise error

                module.parse_events = boom
                with self.assertRaises(type(error)) as caught:
                    fleet.run_attempt("a", attempt, resolved, 5)
                self.assertNotIsInstance(caught.exception, module.FleetError)
                self.assertFalse(fleet.stop.is_set())
                row = self.row("a", attempt)
                self.assertEqual(row["outcome"], "abandoned")
                self.assertEqual(row["stop_reason"], "launcher_error")
        self.assertEqual(len(self.records()), 2)

    def test_another_exception_before_the_spawn_is_itself_and_writes_no_row(self):
        module, fleet = self._fleet()
        resolved = H.resolve(self.seat)
        with mock.patch.object(fleet, "command", side_effect=TypeError("bug in command")):
            with self.assertRaises(TypeError) as caught:
                fleet.run_attempt("a", 1, resolved, 5)
        self.assertNotIsInstance(caught.exception, module.FleetError)
        self.assertFalse(fleet.stop.is_set())
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.records(), [])

    def test_fleet_directories_that_cannot_be_made_write_no_row(self):
        module, fleet = self._fleet()
        os.makedirs(os.path.dirname(self.fleet_dir()), exist_ok=True)
        with open(self.fleet_dir(), "w", encoding="utf-8") as handle:
            handle.write("a file where the fleet directory belongs\n")
        with self.assertRaises(module.FleetError) as caught:
            fleet.run_attempt("a", 1, H.resolve(self.seat), 5)
        self.assertEqual(caught.exception.code, "LAUNCH_ERROR")
        self.assertFalse(fleet.stop.is_set())
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.records(), [])

    def test_a_launch_error_on_one_worker_leaves_the_others_rows(self):
        def items(b_task):
            with open(self.items_path, "w", encoding="utf-8") as handle:
                for item_id, task in (("a", "do a"), ("b", b_task), ("c", "do c")):
                    handle.write(json.dumps({"id": item_id, "task": task}) + "\n")

        items("do \u0000 b")
        args = [a if a != "1" else "2" for a in self.base_args()]
        self.assertIn("2", args)
        proc = self.run_clean(args, STUB_SLEEP_AFTER_THREAD="2")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr.count("could not start codex for item b:"), 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        rows = self.rows()
        self.assertEqual(sorted(rows), ["f1/a/1"])
        self.assertEqual(rows["f1/a/1"]["outcome"], "solved")

        items("do b")
        proc = self.run_clean(args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rows = self.rows()
        self.assertEqual(sorted(rows), ["f1/a/1", "f1/b/1", "f1/c/1"])
        self.assertEqual({row["outcome"] for row in rows.values()}, {"solved"})

    def test_fleet_directories_that_cannot_be_made_end_the_cli_run_with_one_line(self):
        os.makedirs(os.path.dirname(self.fleet_dir()), exist_ok=True)
        with open(self.fleet_dir(), "w", encoding="utf-8") as handle:
            handle.write("a file where the fleet directory belongs\n")
        proc = self.run_clean()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr.count("codex-fleet: could not start codex for item a:"), 1,
                         proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.records(), [])

    def test_a_missing_codex_binary_ends_the_run_with_one_line(self):
        proc = self.run_fleet(self.base_args() + [
            "--codex-bin", os.path.join(self.tmp.name, "no-such-codex"),
            "--meter-used-percent", "0", "--meter-resets-at", "2026-09-25T12:00:00Z",
            "--meter-reason", "vendor display", "--now", "2026-09-22T12:00:00Z"])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("codex-fleet: could not start codex for item a:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.rows(), {})



class ResumedUsage(FleetCase):
    def test_resumes_price_deltas_and_retain_raw_thread_totals(self):
        first = dict(USAGE, input_tokens=61954, cached_input_tokens=40832, output_tokens=145)
        total = dict(first, input_tokens=82793, cached_input_tokens=61440, output_tokens=169)
        self.assertEqual(self.run_clean(STUB_STREAM=clean_stream(usage=first)).returncode, 0)
        # Another thread's totals must never become this thread's baseline.
        self.assertEqual(self.run_clean(self.base_args(name="other"),
                                        STUB_STREAM=clean_stream(THREAD_B)).returncode, 0)
        proc = self.run_clean(["--resume", self.fleet], STUB_STREAM=clean_stream(usage=total))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        delta = dict(USAGE, input_tokens=20839, cached_input_tokens=20608, output_tokens=24,
                     cache_write_input_tokens=0, reasoning_output_tokens=0)
        self.assertEqual(self.row("a", 1)["usage"], first)
        self.assertEqual(self.row("a", 1)["thread_usage"], first)
        self.assertEqual(self.row("a", 2)["usage"], delta)
        self.assertEqual(self.row("a", 2)["thread_usage"], total)
        # A third attempt subtracts the second total, never the second delta.
        proc = self.run_clean(["--resume", self.fleet], STUB_STREAM=clean_stream(usage=total))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.row("a", 3)["usage"], dict.fromkeys(USAGE, 0))
        status = self.run_fleet(["--name", self.fleet, "--status"])
        self.assertEqual(json.loads(status.stdout)["attributed_tokens"], total)

    def test_a_decreasing_thread_total_is_unattributed_and_keeps_raw_evidence(self):
        self.assertEqual(self.run_clean().returncode, 0)
        total = dict(USAGE, input_tokens=100)
        proc = self.run_clean(["--resume", self.fleet], STUB_STREAM=clean_stream(usage=total))
        self.assertEqual(proc.returncode, 4, proc.stderr)
        self.assertFalse(self.row("a", 2)["attributed"])
        self.assertEqual(self.row("a", 2)["thread_usage"], total)


class SingleAndReceipts(FleetCase):
    def test_resume_batch_item_uses_native_thread_and_the_priced_attempt_path(self):
        self.assertEqual(self.run_fleet(self.base_args(), STUB_STREAM=thread_only()).returncode, 1)
        proc = self.run_clean(["--resume", self.fleet, "--prompt", "Use the existing changes."])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[0], "exec")
        self.assert_permissions(argv)
        self.assertLess(argv.index('default_permissions="okit"'), argv.index("resume"))
        self.assertLess(argv.index("-C"), argv.index("resume"))
        self.assertEqual(argv[-2:], [THREAD, "Use the existing changes."])
        first, second = self.row("a", 1), self.row("a", 2)
        self.assertEqual((second["model"], second["effort"]), (first["model"], first["effort"]))
        self.assertEqual(second["thread_id"], THREAD)
        self.assertEqual(len(H.read_ledger(os.path.join(self.state, "ledgers", "preflight.jsonl"))), 2)
        self.assertIsNone(H.load_budget()._row_error(second))
        receipt = max(self.receipts(), key=lambda r: r["launched_at"])
        self.assertEqual(receipt["attempts"][0]["attempt_id"], "f1/a/2")

    def test_resume_single_defaults_to_continue_and_retains_overridden_profile(self):
        args = ["--kind", "build", "--prompt", "start", "--name", "ask", "--write",
                "--cwd", self.work, "--model", "luna", "--effort", "medium", "--reason", "fixture"]
        self.assertEqual(self.run_fleet(args, STUB_STREAM=clean_stream(text={"text": "question"})).
                         returncode, 0)
        for flags, effort in ((["--effort", "high", "--reason", "needs more depth"], "high"), ([], "high")):
            proc = self.run_fleet(["--resume", "ask"] + flags,
                                  STUB_STREAM=H.stream(*H.clean_events(THREAD, USAGE, effort)))
            self.assertEqual((proc.returncode, proc.stdout), (0, effort + "\n"), proc.stderr)
            argv = self.records()[-1]["argv"]
            self.assertEqual(argv[-2:], [THREAD, "Continue."])
            self.assert_permissions(argv, write=True)
            self.assertIn("model_reasoning_effort=" + effort, argv)
            self.assertNotIn("--output-schema", argv)
        self.assertEqual(self.row("item", 3, fleet="ask")["model"], "gpt-6-luna")
        status = self.run_fleet(["--name", "ask", "--status"])
        self.assertEqual(json.loads(status.stdout)["threads"]["ask/item/3"], THREAD)

    def test_resume_refusals_do_not_replace_an_existing_result(self):
        self.assertEqual(self.run_clean().returncode, 0)
        path = os.path.join(self.fleet_dir(), "results", "a.json")
        for flags, extra in ((["--model", "luna"], {}), (["--prompt", " "], {}),
                             (["--items", self.items_path], {}), ([], {"STUB_APP_EXIT": "1"})):
            proc = self.run_clean(["--resume", self.fleet] + flags, **extra)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), RESULT)
        self.assertEqual(len(self.records()), 1)

    def test_resume_missing_thread_or_multiple_items_is_a_clean_refusal(self):
        proc = self.run_clean(["--resume", "missing"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.write_items(["a", "b"])
        self.assertEqual(self.run_clean().returncode, 0)
        proc = self.run_clean(["--resume", self.fleet])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("--item", proc.stderr)
        self.assertEqual(len(self.records()), 2)

    def test_resume_without_a_new_started_event_never_restarts_the_thread(self):
        self.assertEqual(self.run_clean().returncode, 0)
        proc = self.run_fleet(["--resume", self.fleet], STUB_STREAM="", STUB_EXIT="1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.row("a", 2)["thread_id"], THREAD)
        self.assertEqual(len(self.records()), 2)
        self.assertIn("codex-fleet --resume f1", proc.stderr)
        receipt = max(self.receipts(), key=lambda r: r["launched_at"])
        with open(receipt["result_path"], encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [{"id": "a", "result": RESULT}])

    def test_failed_resumes_keep_the_finished_result_until_a_success_replaces_it(self):
        self.assertEqual(self.run_clean().returncode, 0)
        path = os.path.join(self.fleet_dir(), "results", "a.json")
        with open(path, "rb") as handle:
            original = handle.read()
        invalid = H.stream(*H.clean_events(THREAD, USAGE, "invalid"))
        for stream, code in ((thread_only(), "1"), (invalid, "0")):
            proc = self.run_fleet(["--resume", self.fleet], STUB_STREAM=stream, STUB_EXIT=code)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), original)
        replacement = {"ok": True, "note": "resumed"}
        proc = self.run_clean(["--resume", self.fleet], STUB_OUT_TEXT=json.dumps(replacement))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), replacement)

    def test_single_reused_name_refuses_without_replacing_inputs_or_result(self):
        args = ["--kind", self.seat, "--prompt", "first", "--name", "ask"]
        first = self.run_fleet(args, STUB_STREAM=clean_stream(text={"text": "first answer"}))
        self.assertEqual(first.returncode, 0, first.stderr)
        paths = [os.path.join(self.fleet_dir("ask"), name) for name in
                 ("single.items.jsonl", "results/item.json")]
        originals = []
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                originals.append(handle.read())
        receipts = self.receipts("ask")
        args[args.index("first")] = "second"
        second = self.run_fleet(args, STUB_STREAM=clean_stream(text={"text": "second answer"}))
        self.assertEqual(second.returncode, 2, second.stderr)
        self.assertEqual(second.stdout, "")
        self.assertIn("use a new name", second.stderr)
        self.assertNotIn("codex-fleet: launch", second.stderr)
        self.assertEqual(self.receipts("ask"), receipts)
        self.assertEqual(len(self.records()), 1)
        for path, original in zip(paths, originals):
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), original)

    def test_prompt_argument_and_stdin_use_priced_batch_path(self):
        self.assertEqual(self.run_clean().returncode, 0)
        budget = H.load_budget()
        price = budget.price_attempt(self.row("a", 1), budget.load_budget_table(),
                                     fleet_module=H.load_fleet())
        for mode in ("argument", "stdin"):
            with self.subTest(mode=mode):
                prompt = 'Read {literal}: line one\nline two'
                args = ["--kind", self.seat, "--cwd", self.work,
                        "--prompt", "-" if mode == "stdin" else prompt,
                        "--estimate-credits", "1", "--estimate-reason", "fixture"]
                if mode == "stdin":
                    args += ["--name", mode]
                env = self.env(STUB_STREAM=H.stream(*H.clean_events(THREAD, USAGE, "answer\nnext")))
                proc = subprocess.run([sys.executable, H.FLEET_BIN, *args], env=env, text=True,
                                      input=prompt if mode == "stdin" else None, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout, "answer\nnext\n")
                self.assertIn(prompt, self.records()[-1]["argv"][-1])
                name = H.read_ledger(self.ledger)[-1]["fleet"]
                row = self.row("item", 1, fleet=name)
                actual = budget.price_attempt(row, budget.load_budget_table(), fleet_module=H.load_fleet())
                self.assertEqual(actual["credits"], price["credits"])
                receipt = self.receipts(name)[0]
                self.assertIn("picked_up_at", receipt)
                self.assertEqual(receipt["outcome"], "solved")
                self.assertIn(self.state, receipt["collect"])

    def test_terminal_receipts_and_resume_ids(self):
        cases = [("solved", {}, 0), ("failed", {"STUB_EXIT": "1"}, 1),
                 ("timed_out", {"STUB_SLEEP_AFTER_THREAD": "5"}, 1),
                 ("prelaunch_failed", {}, 2)]
        for outcome, env, code in cases:
            with self.subTest(outcome=outcome):
                args = self.base_args(name=outcome, seat="missing" if code == 2 else "review")
                if outcome == "timed_out":
                    args += ["--timeout", "1"]
                proc = self.run_clean(args, **env)
                self.assertEqual(proc.returncode, code, proc.stderr)
                receipt = self.receipts(outcome)[0]
                self.assertEqual(receipt["outcome"], outcome)
                self.assertIn("codex-fleet: launch %s %s" %
                              (outcome, receipt["launched_at"]), proc.stderr)
                self.assertLessEqual(receipt["launched_at"], receipt["ended_at"])
                self.assertNotIn("picked_up_at", receipt)
                with open(receipt["result_path"], encoding="utf-8") as handle:
                    json.load(handle)
                os.rename(self.items_path, self.items_path + ".held")
                collected = subprocess.run(receipt["collect"], shell=True, env=self.env(),
                                           capture_output=True, text=True)
                os.rename(self.items_path + ".held", self.items_path)
                self.assertEqual(collected.returncode, 0, collected.stderr)
                self.assertIn("picked_up_at", self.receipts(outcome)[0])
        self.assertEqual(self.run_clean(self.base_args(name="solved")).returncode, 0)
        receipts = self.receipts("solved")
        self.assertEqual(len({r["run_id"] for r in receipts}), 2)

    def test_partial_and_failed_collection_does_not_mark_pickup(self):
        self.write_items(["a", "b"])
        proc = self.run_fleet(self.base_args(), STUB_STREAM=clean_stream(), STUB_STREAM_b=thread_only())
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.receipts()[0]["outcome"], "partial")
        with open(os.path.join(self.fleet_dir(), "results", "a.json"), "w", encoding="utf-8") as handle:
            handle.write("bad json")
        self.assertEqual(self.run_fleet(self.base_args() + ["--collect", self.template]).returncode, 2)
        self.assertNotIn("picked_up_at", self.receipts()[0])

    def test_single_validation_and_meter_preflight(self):
        for prompt, flags, code in [(" ", [], 2), ("read", [], 0),
                                    ("read", ["--meter-used-percent", "100", "--meter-resets-at",
                                              "2026-11-01T00:00:00Z", "--meter-reason", "fixture",
                                              "--now", "2026-10-27T00:00:00Z"], 3)]:
            proc = self.run_fleet(["--kind", self.seat, "--prompt", prompt,
                                   "--name", "invalid-" + str(code)] + flags,
                                  STUB_STREAM=clean_stream(text={"text": 42}))
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertEqual(self.receipts("invalid-" + str(code))[0]["outcome"],
                             "solved" if code == 0 else "prelaunch_failed")
        self.assertEqual(len(self.records()), 1)

    def test_sigterm_flushes_attempt_before_cancelled_receipt(self):
        script = """import os, signal, sys, fleet_helpers as H
m = H.load_fleet()
original = m.append_row
def append(path, row):
    original(path, row)
    if row.get('stop_reason') == 'in_progress':
        os.kill(os.getpid(), signal.SIGTERM)
m.append_row = append
sys.exit(m.main(sys.argv[1:]))
"""
        env = self.env(STUB_STREAM=thread_only(), STUB_SLEEP_AFTER_THREAD="30",
                       PYTHONPATH=os.path.join(H.ROOT, "tests"))
        args = self.base_args() + ["--estimate-credits", "1", "--estimate-reason", "fixture"]
        proc = subprocess.run([sys.executable, "-c", script, *args], env=env, timeout=10,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 130, proc.stderr)
        self.assertEqual(self.receipts()[0]["outcome"], "cancelled")
        self.assertTrue(self.rows())
        self.assertTrue(all(row["outcome"] is not None for row in self.rows().values()))


if __name__ == "__main__":
    unittest.main()
