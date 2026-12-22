
"""Synthesized hook inputs, dispatch state, pickup notices and compaction context."""
import datetime as dt
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from fleet_helpers import _load
from test_agent_budget import budget_table, claude_line, transcript

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "okit-hook")
FLEET = os.path.join(ROOT, "bin", "codex-fleet")
SESSION = "11111111-2222-4333-8444-555555555555"
UTC = dt.timezone.utc
ALARMS = {"PostToolUse": 8, "SubagentStop": 8, "PreCompact": 12, "SessionStart": 12}


def load_hook():
    return _load(HOOK, "okit_hook_under_test", "hooks/okit-hook does not exist")


class HookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.state = os.path.join(self.dir, "state with spaces")
        self.scratch = os.path.join(self.dir, "claude-tmp", SESSION, "scratchpad")
        self.main_transcript = transcript(self.dir, "projects/p/%s.jsonl" % SESSION, [
            claude_line("m1", model="claude-opus-5-5", inp=100, flat=2000, read=40000, out=10),
            claude_line("m2", model="claude-opus-5-5", inp=50, flat=1000, read=250000, out=20)])

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_AUTO_COMPACT_WINDOW"}
        env.update(OKIT_STATE_DIR=self.state, CLAUDE_PLUGIN_ROOT=ROOT, PYTHONDONTWRITEBYTECODE="1")
        env.update(extra)
        return env

    def base(self, event, **fields):
        payload = {"session_id": SESSION, "transcript_path": self.main_transcript, "cwd": self.dir,
                   "permission_mode": "default", "hook_event_name": event, "prompt_id": "p-1",
                   "scratchpad_dir": self.scratch}
        payload.update(fields)
        return payload

    def post(self, tool, tool_input, response, **fields):
        return self.base("PostToolUse", tool_name=tool, tool_input=tool_input, tool_response=response,
                         tool_use_id="toolu_01", duration_ms=fields.pop("duration_ms", 1200), **fields)

    def run_hook(self, payload, **env):
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        proc = subprocess.run([sys.executable, HOOK], input=stdin, capture_output=True, text=True,
                              env=self.env(**env), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("decision", proc.stdout)
        return proc.stdout

    def context(self, stdout):
        out = json.loads(stdout)
        self.assertEqual(set(out), {"hookSpecificOutput"})
        return out["hookSpecificOutput"]["additionalContext"]

    def rows(self):
        path = os.path.join(self.state, "dispatch", SESSION + ".jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def agent_launch(self, agent_id="a1", agent_type="orchestration-kit:build",
                     model="claude-sonnet-5-5", status="async_launched"):
        response = {"isAsync": True, "status": status, "agentId": agent_id, "description": "read the log",
                    "resolvedModel": model, "prompt": "PROMPT-TEXT-NEVER-LOGGED",
                    "outputFile": os.path.join(self.dir, "tasks", agent_id + ".output"),
                    "canReadOutputFile": True}
        if status == "completed":
            response = {"status": status, "agentId": agent_id, "content": [{"type": "text", "text": "ok"}],
                        "resolvedModel": model, "totalTokens": 10, "totalDurationMs": 5,
                        "totalToolUseCount": 1, "usage": {}}
        return self.post("Agent", {"prompt": "PROMPT-TEXT-NEVER-LOGGED", "description": "read the log",
                                   "subagent_type": agent_type}, response)

    def workflow_launch(self, run_id="wf_abc123", task_id="w1task"):
        return self.post("Workflow", {"scriptPath": "/x/pass-1.js"}, {
            "status": "async_launched", "taskId": task_id, "taskType": "local_workflow",
            "workflowName": "review-pass", "runId": run_id, "summary": "launched",
            "transcriptDir": os.path.join(self.dir, "projects/p", SESSION, "subagents/workflows", run_id),
            "scriptPath": "/x/pass-1.js"})

    def stop(self, agent_id, path, effort={"level": "low"}, agent_type="orchestration-kit:build",
             **fields):
        return self.base("SubagentStop", stop_hook_active=False, agent_id=agent_id, agent_type=agent_type,
                         agent_transcript_path=path, last_assistant_message="LAST-MESSAGE-NEVER-LOGGED",
                         background_tasks=[], session_crons=[], effort=effort, **fields)

    def agent_transcript(self, agent_id, run_id=None, model="claude-sonnet-5-5"):
        where = "subagents/workflows/%s" % run_id if run_id else "subagents"
        return transcript(self.dir, "projects/p/%s/%s/agent-%s.jsonl" % (SESSION, where, agent_id), [
            claude_line(agent_id + "-1", model=model),
            claude_line(agent_id + "-2", model="<synthetic>")])

    def in_flight(self, session_id=SESSION):
        with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": self.state}):
            return load_hook().in_flight({"session_id": session_id})


class DispatchLog(HookCase):
    def test_agent_launch_and_foreground_rows(self):
        self.assertEqual(self.run_hook(self.agent_launch()), "")
        self.assertEqual(self.run_hook(self.agent_launch("a2", status="completed")), "")
        launch, done = self.rows()
        self.assertEqual((launch["event"], launch["kind"], launch["id"]), ("launch", "agent", "a1"))
        self.assertEqual((launch["agent_type"], launch["model"]),
                         ("orchestration-kit:build", "claude-sonnet-5-5"))
        self.assertEqual(launch["output_file"], os.path.join(self.dir, "tasks", "a1.output"))
        self.assertEqual((done["event"], done["id"], done["agent_type"]),
                         ("done", "a2", "orchestration-kit:build"))
        self.assertNotIn("warn", launch)
        with open(os.path.join(self.state, "dispatch", SESSION + ".jsonl"), encoding="utf-8") as handle:
            self.assertNotIn("PROMPT-TEXT", handle.read())

    def test_workflow_launch_row(self):
        self.assertEqual(self.run_hook(self.workflow_launch()), "")
        row = self.rows()[0]
        self.assertEqual((row["kind"], row["id"], row["task_id"]), ("workflow", "wf_abc123", "w1task"))
        self.assertEqual(row["workflow_name"], "review-pass")
        self.assertEqual(row["output_file"],
                         os.path.join(os.path.dirname(self.scratch), "tasks", "w1task.output"))

    def test_subagent_stop_workflow_agent(self):
        path = self.agent_transcript("x1", "wf_abc123")
        for agent_id, effort in (("x1", {"level": "low"}), ("x2", "low"), ("x3", {"level": "high"})):
            self.assertEqual(self.run_hook(self.stop(agent_id, path, effort)), "")
        rows = self.rows()
        self.assertEqual([r["run_id"] for r in rows], ["wf_abc123"] * 3)
        self.assertEqual([r["model"] for r in rows], ["claude-sonnet-5-5"] * 3)
        self.assertEqual([r["effort"] for r in rows], ["low", "low", "high"])
        self.assertTrue(all("warn" not in row and "seat" not in row for row in rows))
        with open(os.path.join(self.state, "dispatch", SESSION + ".jsonl"), encoding="utf-8") as handle:
            self.assertNotIn("LAST-MESSAGE", handle.read())

    def test_dedupe_by_agent_id(self):
        path = self.agent_transcript("a1")
        self.run_hook(self.agent_launch())
        self.assertEqual([a["id"] for a in self.in_flight()["agents"]], ["a1"])
        self.run_hook(self.stop("a1", path))
        self.run_hook(dict(self.stop("a1", path), stop_hook_active=True))
        self.run_hook(self.stop("a1", path))
        self.assertEqual([r["event"] for r in self.rows()], ["launch", "done", "done", "done"])
        self.assertIsNone(self.rows()[1].get("run_id"))
        with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": self.state}):
            items = load_hook().fold({"session_id": SESSION})
        self.assertEqual(list(items), [("agent", "a1")])
        self.assertEqual(self.in_flight()["agents"], [])

    def test_stop_hook_active_still_records_done(self):
        # The hook never blocks, so a stop another hook prolonged still ends the agent.
        self.run_hook(self.agent_launch())
        self.run_hook(dict(self.stop("a1", self.agent_transcript("a1")), stop_hook_active=True))
        self.assertEqual([r["event"] for r in self.rows()], ["launch", "done"])
        self.assertEqual(self.in_flight()["agents"], [])


    def test_finished_workflow_leaves_in_flight(self):
        self.run_hook(self.workflow_launch())
        output = self.rows()[0]["output_file"]
        os.makedirs(os.path.dirname(output))
        with open(output, "w", encoding="utf-8") as handle:
            json.dump({"summary": "s", "logs": []}, handle)
        self.assertEqual([w["state"] for w in self.in_flight()["workflows"]], ["running"])
        with open(output, "w", encoding="utf-8") as handle:
            json.dump({"summary": "s", "result": []}, handle)
        self.assertEqual(self.in_flight()["workflows"], [])

    def test_headless_workflow_without_scratchpad(self):
        # Headless `claude -p` hook inputs carry no scratchpad_dir.
        launch = self.workflow_launch()
        del launch["scratchpad_dir"]
        self.assertEqual(self.run_hook(launch), "")
        self.assertNotIn("output_file", self.rows()[0])
        (workflow,) = self.in_flight()["workflows"]
        self.assertEqual((workflow["state"], workflow["output_file"]), ("state unknown", None))
        self.run_hook(self.base("PreCompact", trigger="auto", custom_instructions=None))
        text = self.context(self.run_hook(self.base("SessionStart", source="compact")))
        self.assertIn("- workflow review-pass run wf_abc123 task w1task (state unknown): "
                      "read its task output key result", text)

    def test_internal_agent_skipped(self):
        self.assertEqual(self.run_hook(self.stop("i1", self.agent_transcript("i1"), agent_type="")), "")
        self.assertEqual(self.rows(), [])

    def fleet_cmd(self, command, **fields):
        named = re.search(r"--name ([A-Za-z0-9][A-Za-z0-9._-]*)", command)
        printed = "codex-fleet: launch %s 2099-01-01T00:00:00.123456Z" % named[1] if named else ""
        return self.post("Bash", {"command": command, "description": "fleet"},
                         {"stdout": "", "stderr": printed, "interrupted": False}, **fields)

    def test_fleet_launch_parsed(self):
        args = "--name f1 --items items.jsonl --template t.txt --kind build"
        launch = self.fleet_cmd("%s %s --estimate-credits 3 2>&1 | tail -5" % (FLEET, args))
        self.assertEqual(self.run_hook(launch), "")
        for skipped in ("--dry-run", "--status", "--collect out.json", "--unknown", "--workers",
                        "--name ../bad", ""):
            self.run_hook(self.post("Bash", {"command": "%s %s %s" % (FLEET, args, skipped)},
                                    {"stderr": "rejected", "exitCode": 2, "outputFile": "/rejected.output"}))
        self.run_hook(self.fleet_cmd("%s --items items.jsonl --template t.txt" % FLEET))
        self.run_hook(self.fleet_cmd("%s %s" % (FLEET, args), agent_id="sub-1", agent_type="x"))
        self.run_hook(self.fleet_cmd("cd sub && bin/codex-fleet --name f2 --items i.jsonl --template t.txt"))
        self.run_hook(self.fleet_cmd("~/k/bin/codex-fleet --name f3 --items /abs/i --template /abs/t"))
        # An empty quoted argument is not a shell operator.
        for index in range(4, 8):
            command = '%s --name f%d --estimate-reason "" --items i --template t' % (FLEET, index)
            self.run_hook(self.fleet_cmd(command))
        rows = self.rows()
        self.assertEqual([r["id"] for r in rows], ["f%d" % i for i in range(1, 8)])
        self.assertEqual(rows[0]["fleet"]["state_path"], os.path.join(self.state, "fleets", "f1"))

        fleets = self.in_flight()["fleets"]
        self.assertEqual([f["name"] for f in fleets], ["f%d" % i for i in range(1, 8)])
        with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": self.state}):
            line = load_hook().breakpoint_line(self.base("PostToolUse"))
        for fleet in fleets:
            self.assertIn("fleet %s (running-or-unknown): %s" %
                          (fleet["name"], fleet["state_path"]), line)
    def test_terminal_fleet_notices_once_per_run_at_custom_state(self):
        command = "OKIT_STATE_DIR=%s %s --name f1 --items i --template t" % (shlex.quote(self.state), FLEET)
        launch = self.fleet_cmd(command)
        self.assertEqual(self.run_hook(launch), "")
        base = os.path.join(self.state, "fleets", "f1")
        os.makedirs(os.path.join(base, "receipts"))
        event = self.post("Read", {}, {})
        self.assertEqual(self.run_hook(event), "")  # Missing receipt means unknown.
        self.run_hook(self.base("PreCompact", trigger="auto"))
        for n, run_id in enumerate(("old", "bad_out", "bad_id", "path", "r1", "r2", "r3")):
            result = os.path.join(base, "collected.%032x.json" % n)
            receipt = {"run_id": "../INJECTED" if run_id == "bad_id" else "%032x" % n,
                       "launched_at": "2000-01-01T00:00:00Z" if run_id == "old" else
                       "2099-01-01T00:00:00.123456Z" if run_id.startswith("bad_") else
                       "2098-12-31T19:00:00.123456-05:00", "ended_at": "2099-01-01T00:00:01Z",
                       "outcome": "INJECTED" if run_id == "bad_out" else "failed",
                       "result_path": "/INJECTED" if run_id == "path" else result, "collect": "INJECTED"}
            if run_id == "r3":
                receipt["picked_up_at"] = receipt["ended_at"]
            with open(os.path.join(base, "receipts", run_id + ".json"), "w", encoding="utf-8") as handle:
                json.dump(receipt, handle)
            self.assertEqual(self.run_hook(dict(event, session_id="other-session")), "")
            self.assertEqual(self.run_hook(dict(event, agent_id="child")), "")
            if run_id == "old" or run_id.startswith("bad_"):
                self.assertTrue(self.in_flight()["fleets"])
                self.assertEqual(self.run_hook(event), "")
            elif run_id == "r3":
                self.assertEqual(self.run_hook(event), "")
            else:
                parent = self.base("SessionStart", source="compact" if run_id == "r1" else "resume")
                notice = self.context(self.run_hook(parent))
                self.assertIn("fleet f1 ended (failed), uncollected", notice)
                self.assertIn(shlex.join(["env", "OKIT_STATE_DIR=" + self.state, FLEET, "--name",
                                          "f1", "--collect", result]), notice)
                self.assertNotIn("INJECTED", notice)
                self.assertNotIn("running-or-unknown", notice)
                self.assertEqual(self.run_hook(event), "")
        self.assertEqual(self.in_flight()["fleets"], [])
        with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": self.state}):
            self.assertNotIn("fleet f1", load_hook().breakpoint_line(self.base("PostToolUse")))
        unlogged = os.path.join(self.state, "fleets", "refused", "receipts")
        os.makedirs(unlogged)
        receipt.pop("picked_up_at")
        receipt.update(run_id="f" * 32, state_path=os.path.dirname(unlogged), outcome="prelaunch_failed")
        with open(os.path.join(unlogged, "r4.json"), "w", encoding="utf-8") as handle:
            json.dump(receipt, handle)
        self.assertEqual(self.run_hook(event), "")



        notice = self.context(self.run_hook(self.fleet_cmd(command, session_id="other-session")))
        self.assertIn("fleet f1 ended (failed)", notice)
        self.assertEqual(self.run_hook(event), "")
    def test_nameless_prompt_logs_actual_custom_state(self):
        import fleet_helpers as H
        custom = os.path.join(self.dir, "custom state")
        stub = os.path.join(self.dir, "stub")
        H.make_stub(stub)
        args = ["--kind", "review", "--prompt", "read", "--estimate-credits", "1",
                "--estimate-reason", "fixture"]
        proc = H.run_fleet(args, H.make_env(stub, custom), cwd=self.dir)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        command = "OKIT_STATE_DIR=%s %s %s" % (shlex.quote(custom), FLEET, shlex.join(args))
        launch = self.fleet_cmd(command)
        launch["tool_response"].update(stdout=proc.stdout, stderr=proc.stderr)
        notice = self.context(self.run_hook(launch))
        (row,) = self.rows()
        self.assertTrue(row["id"].startswith("single-"))
        self.assertEqual(row["fleet"]["state_path"], os.path.join(custom, "fleets", row["id"]))
        self.assertIn("fleet %s ended (failed)" % row["id"], notice)
        output = os.path.join(os.path.dirname(self.scratch), "tasks", "bg.output")
        launch["session_id"] = "background-session"
        launch["tool_response"] = {"backgroundTaskId": "bg"}
        self.assertEqual(self.run_hook(launch), "")
        self.assertTrue(self.in_flight("background-session")["fleets"])
        os.makedirs(os.path.dirname(output), exist_ok=True)
        with open(output, "w", encoding="utf-8") as handle:
            handle.write(proc.stderr)
        event = self.base("SessionStart", source="resume", session_id="background-session")
        self.assertIn("fleet %s ended (failed)" % row["id"], self.context(self.run_hook(event)))
        self.assertEqual(self.run_hook(event), "")
    def test_notice_survives_interrupted_stdout(self):
        self.run_hook(self.fleet_cmd("%s --name f1 --items i --template t" % FLEET))
        base = os.path.join(self.state, "fleets", "f1", "receipts")
        os.makedirs(base)
        with open(os.path.join(base, "r.json"), "w", encoding="utf-8") as handle:
            json.dump({"run_id": "a" * 32, "launched_at": "2099-01-01T00:00:01Z", "ended_at": "later",
                       "outcome": "failed", "result_path": "/result", "collect": "collect"}, handle)
        event = self.post("Read", {}, {})
        for method in ("write", "flush"):
            output = mock.Mock()
            getattr(output, method).side_effect = KeyboardInterrupt
            with mock.patch.dict(os.environ, self.env()), mock.patch.object(sys, "stdout", output), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))):
                with self.assertRaises(SystemExit):
                    load_hook().main()
        self.assertIn("fleet f1 ended", self.context(self.run_hook(event)))
        self.assertEqual(self.run_hook(event), "")
class SessionNumbers(HookCase):
    def test_matches_agent_budget(self):
        hook, table = load_hook(), budget_table()
        budget = hook.budget()
        root = os.path.join(self.dir, "tally")
        compacted = transcript(root, "p/compacted.jsonl", [
            claude_line("tie-b", model="claude-sonnet-5", inp=0, out=0),
            claude_line("tie-a", model="claude-haiku-4-5", inp=0, out=0),
            claude_line("compact", model="claude-opus-5", inp=10, out=0),
            claude_line("compact", model="claude-opus-5", inp=20, out=0)])
        boundary = {"type": "system", "subtype": "compact_boundary", "uuid": "u",
                    "compactMetadata": {"trigger": "auto", "preTokens": 500000}}
        boundaried = transcript(root, "p/boundary.jsonl", [
            claude_line("b1", model="claude-opus-5-5", inp=10, out=0), boundary,
            claude_line("b2", model="claude-opus-5-5", inp=20, out=0)])
        _, sessions, _ = budget.claude_tally(root, dt.datetime(2026, 9, 15, tzinfo=UTC),
                                             dt.datetime(2026, 9, 22, 12, tzinfo=UTC), table)
        latest = {os.path.basename(item["path"]): item for item in sessions["latest"]}
        wraps = {name: mock.patch.object(budget, name, wraps=getattr(budget, name))
                 for name in ("_claude_record", "_merge_claude", "_claude_point")}
        mocks = {name: patcher.start() for name, patcher in wraps.items()}
        self.addCleanup(mock.patch.stopall)
        for path in (compacted, boundaried):
            numbers = hook.session_numbers(path, table)
            expected = latest[os.path.basename(path)]
            for key in ("api_calls", "context_tokens", "model", "compaction_point", "headroom"):
                self.assertEqual(numbers[key], expected[key], (path, key))
        self.assertTrue(all(m.called for m in mocks.values()))
        self.assertAlmostEqual(numbers["usd"], 20 * 4 / 1e6)


class BreakpointLine(HookCase):
    def git(self, *args, date=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        if date:
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        subprocess.run(["git", "-C", self.repo] + list(args), check=True, capture_output=True, env=env)

    def commit(self, name, date=None):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as handle:
            handle.write(name)
        self.git("add", name)
        self.git("commit", "-q", "-m", name, date=date)

    def bash(self, command, **fields):
        return self.post("Bash", {"command": command}, {"stdout": "", "stderr": "", "interrupted": False},
                         cwd=self.repo, **fields)

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.dir, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q")

    def test_line_after_successful_commit_only(self):
        self.commit("old", date="2020-01-01T00:00:00Z")
        self.assertEqual(self.run_hook(self.bash("git commit -m nothing || true")), "")
        self.commit("new")
        self.assertEqual(self.run_hook(self.bash("git status && git diff")), "")
        self.assertEqual(self.run_hook(self.bash("git add -A && git commit -m x", agent_id="s1")), "")
        line = self.context(self.run_hook(self.bash("git add -A && git commit -m x")))
        self.assertEqual(line, "okit breakpoint: 2 calls, context 251k, claude-opus-5-5 compaction point "
                               "967k (headroom 715k), last call $0.06; in flight: none")
        self.assertNotIn("\n", line)
        # A parallel Bash call in the same message sees the same new HEAD: one line per commit.
        self.assertEqual(self.run_hook(self.bash("git commit -m again || true")), "")

    def test_line_needs_git_commit_that_moved_head(self):
        self.commit("new")
        self.assertEqual(self.run_hook(self.bash("pytest -k commit; git log --grep commit")), "")
        self.git("reset", "-q", "--hard", "HEAD")
        self.assertEqual(self.run_hook(self.bash("git commit -m nothing || true")), "")
        self.commit("next")
        self.assertTrue(self.context(self.run_hook(self.bash("git -C . commit -m next"))))

    def test_line_names_in_flight_and_env_note(self):
        for index in range(6):
            self.run_hook(self.agent_launch("a%d" % index))
        self.run_hook(self.workflow_launch())
        self.commit("new")
        stdout = self.run_hook(self.bash("git commit -am y"), CLAUDE_CODE_AUTO_COMPACT_WINDOW="500000")
        line = self.context(stdout)
        self.assertIn("CLAUDE_CODE_AUTO_COMPACT_WINDOW=500000 is set (not used)", line)
        self.assertIn("in flight: agent a0 (orchestration-kit:build), "
                      "agent a1 (orchestration-kit:build)", line)
        self.assertTrue(line.endswith(" +2 more"), line)

    def test_line_degrades_without_numbers(self):
        self.run_hook(self.agent_launch())
        garbage = os.path.join(self.dir, "garbage.jsonl")
        with open(garbage, "w", encoding="utf-8") as handle:
            handle.write("not json\n")
        for index, path in enumerate((os.path.join(self.dir, "missing.jsonl"), garbage)):
            self.commit("c%d" % index)
            line = self.context(self.run_hook(self.bash("git commit -am c", transcript_path=path)))
            self.assertEqual(line, "okit breakpoint: session numbers unknown; "
                                   "in flight: agent a1 (orchestration-kit:build)")
        unknown = transcript(self.dir, "projects/p/unknown.jsonl", [
            claude_line("u1", model="claude-unknown-9", inp=100, flat=2000, read=40000, out=10)])
        self.commit("c2")
        line = self.context(self.run_hook(self.bash("git commit -am c", transcript_path=unknown)))
        self.assertEqual(line, "okit breakpoint: 1 calls, context 42k, claude-unknown-9 has no tabled "
                               "compaction point (headroom unknown), last call unknown; in flight: agent a1 "
                               "(orchestration-kit:build)")


class Compaction(HookCase):
    def snapshot_path(self):
        return os.path.join(self.state, "compaction", SESSION + ".json")

    def pre_compact(self, **env):
        return self.run_hook(self.base("PreCompact", trigger="auto", custom_instructions=None), **env)

    def test_snapshot_never_blocks(self):
        self.run_hook(self.agent_launch())
        with open(os.path.join(self.state, "dispatch", SESSION + ".jsonl"), "a", encoding="utf-8") as handle:
            handle.write('not json\n{"kind": ["x"], "id": 1}\n{"id": "no-kind"}\n')
        self.assertEqual(self.pre_compact(), "")
        with open(self.snapshot_path(), encoding="utf-8") as handle:
            snapshot = json.load(handle)
        self.assertEqual([a["id"] for a in snapshot["agents"]], ["a1"])
        self.assertEqual((snapshot["session_id"], snapshot["trigger"]), (SESSION, "auto"))
        blocked = os.path.join(self.dir, "a-file")
        with open(blocked, "w", encoding="utf-8") as handle:
            handle.write("x")
        self.assertEqual(self.pre_compact(OKIT_STATE_DIR=blocked), "")
        self.assertEqual(self.run_hook("not json at all"), "")

    def test_session_start_compact_reinjects(self):
        start = self.base("SessionStart", source="compact", model="claude-opus-5-5")
        self.assertEqual(self.run_hook(start), "")
        self.run_hook(self.agent_launch())
        self.run_hook(self.workflow_launch())
        command = "%s --name f1 --items items.jsonl --template t" % FLEET
        self.run_hook(self.post("Bash", {"command": command},
                                {"stderr": "codex-fleet: launch f1 2099-01-01T00:00:00Z"}))
        self.assertIn("fleet f1 (running-or-unknown)", self.context(self.run_hook(start)))
        self.pre_compact()
        with open(self.snapshot_path(), encoding="utf-8") as handle:
            snapshot = json.load(handle)
        self.assertEqual(self.run_hook(dict(start, source="startup")), "")
        text = self.context(self.run_hook(start))
        self.assertTrue(text.startswith("okit: dispatches in flight before compaction:\n"))
        self.assertEqual(len(text.splitlines()), 4)
        agent = snapshot["agents"][0]
        self.assertIn("- agent a1 type orchestration-kit:build: read the log; output %s"
                      % agent["output_file"], text)
        workflow = snapshot["workflows"][0]
        self.assertIn("run wf_abc123 task w1task (state unknown): read %s key result"
                      % workflow["output_file"], text)
        (fleet,) = snapshot["fleets"]
        self.assertIn("- fleet f1 (running-or-unknown): " + fleet["state_path"], text)
        self.assertFalse(os.path.exists(self.snapshot_path()))


        self.assertIn("fleet f1 (running-or-unknown)", self.context(self.run_hook(start)))
class NoBlocking(HookCase):
    def test_no_output_ever_blocks(self):
        path = self.agent_transcript("a1")
        fixtures = [self.agent_launch(), self.agent_launch(agent_type=None), self.workflow_launch(),
                    self.stop("a1", path), dict(self.stop("a1", path), agent_type="orchestration-kit:x"),
                    self.stop("a2", os.path.join(self.dir, "missing.jsonl"), effort=None),
                    self.base("PreCompact", trigger="manual", custom_instructions="keep it"),
                    self.base("SessionStart", source="compact"), self.base("SessionStart", source="startup"),
                    self.post("Agent", {}, "a string result"), self.post("Workflow", {}, None),
                    self.post("Bash", {"command": "git commit -m 'unclosed"}, {}),
                    self.base("Stop"), {}, [], "", "{"]
        for payload in fixtures:
            stdout = self.run_hook(payload)
            if stdout:
                self.assertEqual(set(json.loads(stdout)["hookSpecificOutput"]),
                                 {"hookEventName", "additionalContext"})
            if isinstance(payload, dict) and payload.get("hook_event_name") in ("SubagentStop", "PreCompact"):
                self.assertEqual(stdout, "", payload)

    def test_hang_ends_at_the_alarm(self):
        # The hook's alarm is scaled to 1s; a hanging step must end in exit 0, no output, well before 60s.
        script = ("import json, signal, sys, time\nsys.path.insert(0, %r)\nfrom test_hooks import load_hook\n"
                  "hook, real, asked = load_hook(), signal.alarm, []\n"
                  "signal.alarm = lambda s: asked.append(s) or real(min(s, 1))\n"
                  "setattr(hook, sys.argv[1], lambda *a: time.sleep(60))\n"
                  "try:\n    hook.main()\nfinally:\n    sys.stderr.write(json.dumps(asked))\n"
                  % os.path.dirname(os.path.abspath(__file__)))
        cases = (("append", self.agent_launch(), [ALARMS["PostToolUse"], 0]),
                 ("in_flight", self.base("PreCompact", trigger="auto"),
                  [ALARMS["PostToolUse"], ALARMS["PreCompact"], 0]))
        for hang, payload, asked in cases:
            start = time.monotonic()
            proc = subprocess.run([sys.executable, "-c", script, hang], input=json.dumps(payload),
                                  capture_output=True, text=True, env=self.env(), timeout=20)
            self.assertLess(time.monotonic() - start, 10, hang)
            self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)
            self.assertEqual(json.loads(proc.stderr), asked, hang)


if __name__ == "__main__":
    unittest.main()
