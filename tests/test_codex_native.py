"""D1 native harness boundaries, flags, plain output, activity and batch resume."""
import json
import os
import subprocess
import sys
import time

import fleet_helpers as H
from test_codex_fleet import FleetCase, RESULT, THREAD, THREAD_B, USAGE, clean_stream, thread_only


class NativeGit(FleetCase):
    def linked(self, branch="codex/test"):
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=x@example.test",
                        "commit", "-q", "--allow-empty", "-m", "fixture"], cwd=self.work, check=True)
        path = os.path.join(self.tmp.name, "linked")
        subprocess.run(["git", "worktree", "add", "-q", "-b", branch, path], cwd=self.work, check=True)
        return path

    def boundary(self, path, write=True):
        return H.load_fleet().native["GitBoundary"](path, write)

    def test_roots_exclude_main_tree_other_branches_detached_and_worktree_config(self):
        linked = self.linked("other")
        self.assertEqual(self.boundary(linked).roots, [])
        subprocess.run(["git", "checkout", "-q", "--detach"], cwd=linked, check=True)
        self.assertEqual(self.boundary(linked).roots, [])
        subprocess.run(["git", "checkout", "-q", "-b", "codex/allowed"], cwd=linked, check=True)
        self.assertEqual(len(self.boundary(linked).roots), 4)
        self.assertEqual(self.boundary(linked, False).roots, [])
        subprocess.run(["git", "checkout", "-q", "-b", "codex/main-tree"], cwd=self.work, check=True)
        self.assertEqual(self.boundary(self.work).roots, [])
        for value in ("true", "false"):
            subprocess.run(["git", "config", "extensions.worktreeConfig", value],
                           cwd=self.work, check=True)
            self.assertEqual(self.boundary(linked).roots, [])

    def test_nested_cwd_finds_the_linked_worktree_roots(self):
        linked = self.linked()
        nested = os.path.join(linked, "subdir")
        os.mkdir(nested)
        boundary = self.boundary(nested)
        self.assertEqual(len(boundary.roots), 4)



class NativeFlags(FleetCase):
    def test_flags_pass_as_individual_arguments_and_are_recorded(self):
        values = ["--enable=multi_agent", "--config=features.some_feature=true", "--search",
                  "--disable=goals", "--config=features.third=true"]
        flags = ["--codex-arg=" + value for value in values]
        proc = self.run_clean(self.base_args() + flags)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[0]["argv"]
        rest = [value for value in values if value != "--search"]
        self.assertEqual(argv[-len(rest)-1:-1], rest)
        self.assertLess(argv.index("--search"), argv.index("exec"))  # codex exec rejects it after
        rows = H.read_ledger(self.ledger)
        self.assertTrue(all(row["codex_args"] == values for row in rows))

    def test_kit_owned_flags_and_config_aliases_refuse_before_launch(self):
        module = H.load_fleet()
        forbidden = ["-m", "-mluna", "--model=x", "-s", "-sworkspace-write", "--sandbox=x",
                     "-a", "-anever", "--approve-for-me", "--ask-for-approval=never",
                     "--ignore-rules", "--dangerously-bypass-approvals-and-sandbox",
                     "-C", "-C/tmp", "--cd=/tmp", "-o", "-ofile", "--output-schema=x", "--json",
                     "--output-last-message=x", "--profile=x", "--full-auto", "--add-dir=/tmp",
                     "--yolo", "--oss", "--effort=high", "-cnotify=[\"sh\"]",
                     "--config=mcp_servers.x.command=sh", "-c=shell_environment_policy.inherit=all",
                     "--config=model_providers.p.base_url=http://proxy", "-copenai_base_url=x",
                     "-cmodel=features.x", "-cmcp_servers.x.command=features.x", "--enable",
                     "--enable=-cmodel=x", "-c", "features.x=true", "--image=x.png",
                     "--config=features.x=true -m luna"]
        for value in forbidden:
            with self.subTest(value=value):
                args = module.build_parser().parse_args(["--codex-arg=" + value])
                with self.assertRaises(ValueError):
                    module.native["validate_args"](args)
        for key in ("model", "model_reasoning_effort", "model_provider", "sandbox",
                    "sandbox_workspace_write.network_access", "approval_policy", "profile",
                    '"model"', '"sandbox_workspace_write".network_access', "default_permissions",
                    "permissions.okit.extends", "permissions.okit.filesystem",
                    "permissions.okit.network.enabled"):
            for flags in (["-c", key + "=x"], ["-c" + key + "=x"], ["-c=" + key + "=x"],
                          ["--config", key + "=x"], ["--config=" + key + "=x"]):
                with self.subTest(flags=flags):
                    args = module.build_parser().parse_args(["--codex-arg=" + f for f in flags])
                    with self.assertRaises(ValueError):
                        module.native["validate_args"](args)
        proc = self.run_clean(self.base_args() + ["--codex-arg=--model=luna"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.rows(), {})

    def test_network_requires_write_and_reason_and_is_recorded(self):
        for flags in (["--network"], ["--network", "--reason", "probe"],
                      ["--network", "--write"], ["--network", "--write", "--reason", " "]):
            proc = self.run_clean(self.base_args() + flags)
            self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(self.records(), [])
        proc = self.run_clean(self.base_args() + ["--network", "--write", "--reason", "fetch fixture"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_permissions(self.records()[0]["argv"], write=True, network=True)
        self.assertEqual(self.row("a", 1)["network_reason"], "fetch fixture")
        self.assertEqual(self.run_clean(self.base_args(name="offline") + ["--write"]).returncode, 0)
        self.assert_permissions(self.records()[-1]["argv"], write=True)
        self.assertIsNone(self.row("a", 1, fleet="offline")["network_reason"])

    def test_network_resume_requires_a_new_explicit_reason(self):
        self.assertEqual(self.run_clean(self.base_args() + ["--write"]).returncode, 0)
        proc = self.run_clean(["--resume", self.fleet, "--network"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(len(self.records()), 1)
        proc = self.run_clean(["--resume", self.fleet, "--network", "--reason", "download fixture"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.row("a", 2)["network_reason"], "download fixture")
        self.assert_permissions(self.records()[-1]["argv"], write=True, network=True)
        proc = self.run_clean(["--resume", self.fleet])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_permissions(self.records()[-1]["argv"], write=True)
        self.assertIsNone(self.row("a", 3)["network_reason"])

    def test_search_resume_goes_before_exec_and_is_recorded(self):
        self.assertEqual(self.run_clean().returncode, 0)
        proc = self.run_clean(["--resume", self.fleet, "--codex-arg=--search"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv.count("--search"), 1)
        self.assertLess(argv.index("--search"), argv.index("exec"))
        self.assertEqual(argv[argv.index("exec") + 1:].count("resume"), 1)
        self.assertEqual(self.row("a", 2)["codex_args"], ["--search"])


class NativeOutputAndResume(FleetCase):
    def test_single_plain_text_is_verbatim_and_has_no_schema_or_prompt_suffix(self):
        answer = "A native answer.\n{literal braces}\n"
        args = ["--name", "plain", "--kind", self.seat, "--prompt", "Use native tools."]
        proc = self.run_fleet(args, STUB_STREAM=H.stream(*H.clean_events(THREAD, USAGE, answer)))
        self.assertEqual((proc.returncode, proc.stdout), (0, answer + "\n"), proc.stderr)
        argv = self.records()[0]["argv"]
        self.assertNotIn("--output-schema", argv)
        self.assertEqual(argv[-1], "Use native tools.")
        self.assertIsNone(self.receipts("plain")[0]["context"]["schema"])

    def test_single_with_explicit_schema_returns_json_and_validates(self):
        schema = os.path.join(self.tmp.name, "schema.json")
        with open(schema, "w", encoding="utf-8") as handle:
            json.dump({"type": "object", "properties": {"ok": {"type": "boolean"},
                                                      "note": {"type": "string"}},
                       "required": ["ok", "note"], "additionalProperties": False}, handle)
        args = ["--name", "structured", "--kind", self.seat, "--prompt", "Return a result.",
                "--schema", schema]
        proc = self.run_clean(args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), RESULT)
        self.assertIn("--output-schema", self.records()[0]["argv"])
        proc = self.run_fleet(["--resume", "structured"], STUB_STREAM=clean_stream(text={"ok": "bad"}))
        self.assertEqual(proc.returncode, 1, proc.stderr)

    def test_batch_resume_selects_one_thread_preserves_siblings_and_prices_one(self):
        self.write_items(["a", "b"])
        proc = self.run_clean(STUB_STREAM_b=thread_only(THREAD_B), STUB_WRITE_OUT=None)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("codex-fleet --resume f1 --item b", proc.stderr)
        self.assertNotIn("codex exec resume", proc.stderr)
        path = os.path.join(self.fleet_dir(), "results", "a.json")
        with open(path, "rb") as handle:
            sibling = handle.read()
        proc = self.run_clean(["--resume", self.fleet, "--item", "b", "--prompt", "Finish b."])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.records()[-1]["argv"][-2:], [THREAD_B, "Finish b."])
        self.assertEqual(len(self.records()), 3)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), sibling)
        self.assertEqual(self.row("b", 2)["stop_reason"], "completed")
        self.assertNotIn("f1/a/2", self.rows())
        preflight = H.read_ledger(os.path.join(self.state, "ledgers", "preflight.jsonl"))
        self.assertEqual(len(preflight), 2)
        self.assertIsNone(H.load_budget()._row_error(self.row("b", 2)))

    def test_missing_item_refuses_without_launch(self):
        self.assertEqual(self.run_clean().returncode, 0)
        proc = self.run_clean(["--resume", self.fleet, "--item", "absent"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(len(self.records()), 1)

    def test_batch_items_keep_their_own_resume_contexts(self):
        self.write_items(["a", "b"])
        self.assertEqual(self.run_clean().returncode, 0)
        first = self.run_clean(["--resume", self.fleet, "--item", "a", "--write",
                                "--cwd", self.tmp.name])
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_clean(["--resume", self.fleet, "--item", "b"])
        self.assertEqual(second.returncode, 0, second.stderr)
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("-C") + 1], self.work)
        self.assert_permissions(argv)


class NativeActivity(FleetCase):
    def test_status_reports_silence_and_open_items_while_a_thread_runs(self):
        events = [{"type": "thread.started", "thread_id": THREAD},
                  {"type": "item.started", "item": {"id": "collab", "type": "collab_tool_call"}},
                  {"type": "item.started", "item": {"id": "cmd", "type": "command_execution",
                                                    "command": "sleep 3"}},
                  {"type": "item.completed", "item": {"id": "cmd", "type": "command_execution"}}]
        args = self.base_args() + ["--estimate-credits", "1", "--estimate-reason", "fixture"]
        env = self.env(STUB_STREAM=H.stream(*events), STUB_EVENT_DELAY="0.35")
        proc = subprocess.Popen([sys.executable, H.FLEET_BIN, *args], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        activity_path = os.path.join(self.fleet_dir(), "logs", "a.attempt1.jsonl.activity.json")
        deadline = time.monotonic() + 8
        activity = None
        saw_command = False
        while time.monotonic() < deadline:
            try:
                with open(activity_path, encoding="utf-8") as handle:
                    activity = json.load(handle)
                saw_command = saw_command or "cmd" in activity["open_items"]
                if saw_command and list(activity["open_items"]) == ["collab"] and proc.poll() is None:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        status = self.run_fleet(["--name", self.fleet, "--status"])
        self.assertEqual(status.returncode, 0, status.stderr)
        running = json.loads(status.stdout)["running"]["f1/a/1"]
        self.assertGreaterEqual(running["seconds_since_last_event"], 0)
        self.assertLess(running["seconds_since_last_event"], 5)
        self.assertEqual(running["open_items"], [{"id": "collab", "type": "collab_tool_call"}])
        proc.communicate(timeout=8)
        status = self.run_fleet(["--name", self.fleet, "--status"])
        self.assertEqual(json.loads(status.stdout)["running"], {})

    def test_item_updates_keep_only_uncompleted_items(self):
        record = H.load_fleet().native["record_event"]
        activity = {"last_event_at": 0, "open_items": {}}
        record(activity, {"type": "item.started", "item": {"id": "x", "type": "command_execution"}})
        item = {"id": "x", "type": "command_execution", "command": "git status"}
        record(activity, {"type": "item.updated", "item": item})
        self.assertEqual(activity["open_items"], {"x": item})
        record(activity, {"type": "item.completed", "item": item})
        self.assertEqual(activity["open_items"], {})
