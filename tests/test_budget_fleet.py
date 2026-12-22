"""Fleet-side enforcement of the agent budget contract."""
import contextlib, datetime as dt, io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

import fleet_helpers as H


NOW = "2026-09-22T12:00:00Z"
NOW_UNIX = "1790078400"
RESET_UNIX = 1790337600
USAGE = {"input_tokens": 1200, "cached_input_tokens": 400,
         "cache_write_input_tokens": 100, "output_tokens": 300,
         "reasoning_output_tokens": 250}


def app_reply(used, reset=RESET_UNIX):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"rateLimits": {
        "primary": {"usedPercent": used, "windowDurationMins": 10080,
                    "resetsAt": reset}, "planType": "test-plan"}}})


def clean_stream(thread):
    return H.stream(*H.clean_events(thread, USAGE, "{\"ok\": true}"))


def usage_limit_stream():
    return H.stream({"type": "thread.started", "thread_id": "33333333-3333-4333-8333-333333333333"},
                    {"type": "turn.failed", "error": {"message": "usage limit"}})


class BudgetFleet(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stub_dir = os.path.join(self.tmp.name, "stub-bin")
        H.make_stub(self.stub_dir)
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.state)
        guard = mock.patch.dict(os.environ, {"OKIT_STATE_DIR": self.state})
        guard.start()
        self.addCleanup(guard.stop)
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

    def env(self, name, state=None, **extra):
        extra.setdefault("STUB_RECORD_DIR", os.path.join(self.tmp.name, "exec", name))
        extra.setdefault("STUB_APP_RECORD_DIR", os.path.join(self.tmp.name, "app", name))
        extra.setdefault("STUB_APP_NOW", NOW_UNIX)
        extra.setdefault("STUB_APP_REPLY", app_reply(0))
        extra.setdefault("STUB_STREAM", clean_stream("77777777-7777-4777-8777-777777777777"))
        extra.setdefault("STUB_WRITE_OUT", "1")
        extra.setdefault("STUB_OUT_TEXT", "{\"ok\": true}")
        return H.make_env(self.stub_dir, state or self.state, **extra)

    def base_args(self, name="fleet", workers=1, now=NOW):
        args = ["--name", name, "--items", self.items_path, "--template", self.template,
                "--kind", "build", "--cwd", self.work, "--workers", str(workers)]
        if now is not None:
            args += ["--now", now]
        return args

    def run_fleet(self, args, name, state=None, **envextra):
        return H.run_fleet(args, self.env(name, state, **envextra), cwd=self.work)

    def run_binary(self, binary, args, name, state=None, **envextra):
        return subprocess.run([sys.executable, binary, *args], cwd=self.work,
                              env=self.env(name, state, **envextra), capture_output=True, text=True)

    def records(self, kind, name):
        directory = os.path.join(self.tmp.name, kind, name)
        if not os.path.isdir(directory):
            return []
        paths = [os.path.join(directory, entry) for entry in os.listdir(directory)
                 if entry.endswith(".json")]
        rows = []
        for path in sorted(paths, key=lambda path: int(os.path.basename(path)[:-5])):
            with open(path, "r", encoding="utf-8") as handle:
                rows.append(json.load(handle))
        return rows

    def log_rows(self, state=None):
        path = os.path.join(state or self.state, "ledgers", "preflight.jsonl")
        if not os.path.isfile(path):
            return []
        with open(path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def create_result(self, name, item, state=None):
        directory = os.path.join(state or self.state, "fleets", name, "results")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, item + ".json"), "w", encoding="utf-8") as handle: json.dump({"ok": True}, handle)

    def copy_kit(self, directory, broken_budget=False):
        root = os.path.join(directory, "kit")
        bindir = os.path.join(root, "bin")
        os.makedirs(bindir)
        for name in ("codex-fleet", "codex_native.py", "seat", "kind"):
            shutil.copy2(os.path.join(H.ROOT, "bin", name), os.path.join(bindir, name))
        for name in ("seats.json", "seats.schema.json"):
            shutil.copy2(os.path.join(H.ROOT, name), os.path.join(root, name))
        budget = os.path.join(bindir, "agent-budget")
        if broken_budget:
            with open(budget, "w", encoding="utf-8") as handle:
                handle.write("if broken syntax\n")
        else:
            H.load_budget()
            shutil.copy2(H.BUDGET_BIN, budget)
        return root, os.path.join(bindir, "codex-fleet")

    def assert_no_dispatch(self, name):
        self.assertEqual(self.records("exec", name), [])

    def assert_one_diagnostic(self, proc, prefix):
        lines = [line for line in proc.stderr.splitlines() if line.startswith(("codex-fleet:", "agent-budget:"))
                 and not line.startswith("codex-fleet: launch ")]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith(prefix), lines[0])
        self.assertNotIn("Traceback", proc.stderr)

    def direct_run(self, name, **envextra):
        module = H.load_fleet()
        args = module.build_parser().parse_args(self.base_args(name))
        args.estimate_credits, args.estimate_reason = 10000, "test excess"
        args.meter_used_percent, args.meter_resets_at, args.meter_reason = None, None, None
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            with mock.patch.dict(os.environ, self.env(name, **envextra), clear=True):
                code = module.Fleet(args).run()
        return code, output.getvalue(), errors.getvalue()

    def instrumented_env(self, name, state, order_path, **extra):
        wrapper_dir = os.path.join(self.tmp.name, "wrapper-" + name)
        os.makedirs(wrapper_dir)
        wrapper = os.path.join(wrapper_dir, "codex")
        with open(wrapper, "w", encoding="utf-8") as handle:
            handle.write("""#!/usr/bin/env python3
import json, os, sys
if sys.argv[1:] != ["app-server"]:
    path=os.environ["PREFLIGHT_PATH"]; count=sum(1 for row in open(path) if row.strip()) if os.path.isfile(path) else 0
    open(os.environ["ORDER_PATH"], "a").write(json.dumps({"preflight_rows": count}) + "\\n")
os.execv(os.environ["STUB_CODEX"], [os.environ["STUB_CODEX"], *sys.argv[1:]])
""")
        os.chmod(wrapper, 0o755)
        ledger_dir = os.path.join(state, "ledgers")
        extra.update({
            "PATH": wrapper_dir + os.pathsep + self.stub_dir + os.pathsep + "/usr/bin:/bin",
            "ORDER_PATH": order_path,
            "PREFLIGHT_PATH": os.path.join(ledger_dir, "preflight.jsonl"),
            "STUB_CODEX": os.path.join(self.stub_dir, "codex"),
        })
        return self.env(name, state, **extra)

    def test_live_fleet_refused_before_dispatch(self):
        """42. Fleet.run refuses an excess estimate before any item dispatch."""
        code, _stdout, stderr = self.direct_run("refused")
        self.assertEqual(code, 3, stderr)
        self.assertIn("estimate=136.986 points (10000.000 credits)", stderr)
        self.assertIn("remaining=100.000 points", stderr)
        self.assertEqual(len(self.records("app", "refused")), 1)
        requests = self.records("app", "refused")[0]["requests"]
        self.assertEqual(requests, [{"method": "initialize", "id": 0}, {"method": "initialized", "id": None}, {"method": "account/rateLimits/read", "id": 1}])
        self.assert_no_dispatch("refused")
        self.assertEqual(len(self.log_rows()), 1)
        self.assertEqual(self.log_rows()[0]["preflight"]["decision"], "refuse")
        self.assertFalse(os.path.exists(os.path.join(self.state, "fleets", "refused")))
        self.assertFalse(os.path.exists(os.path.join(self.state, "ledgers", "codex.jsonl")))

    def test_override_starting_model_names_preflight(self):
        """A reasoned override names its own model in preflight."""
        default = H.resolve("build")
        model = "gpt-6-luna"
        self.assertNotEqual(default["model_id"], model)
        module = H.load_fleet()
        name = "escalated-preflight"
        args = module.build_parser().parse_args(
            self.base_args(name) + ["--model", "luna", "--effort", "high", "--reason", "fixed shape"])
        args.estimate_credits, args.estimate_reason = 10000, "test excess"
        args.meter_used_percent, args.meter_resets_at, args.meter_reason = None, None, None
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            with mock.patch.dict(os.environ, self.env(name), clear=True):
                code = module.Fleet(args).run()
        stderr = errors.getvalue()
        self.assertEqual(code, 3, stderr)
        first_line = stderr.splitlines()[0]
        self.assertIn("model=%s" % model, first_line)
        self.assertNotIn("model=%s" % default["model_id"], first_line)

    def test_pace_warning_runs(self):
        """43. A pace warning checks once per fleet, not per item, and warns before exec."""
        self.write_items(["a", "b", "c"])
        for workers in (1, 3):
            name = "pace-%d" % workers
            order = os.path.join(self.tmp.name, name + "-order.jsonl")
            state = os.path.join(self.tmp.name, name + "-state")
            os.makedirs(state)
            env = self.instrumented_env(name, state, order, STUB_APP_REPLY=app_reply(90))
            proc = H.run_fleet(self.base_args(name, workers) + [
                "--estimate-credits", "300", "--estimate-reason", "pace fixture"],
                env, cwd=self.work)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("agent-budget: WARN: ", proc.stderr)
            self.assertIn("estimate=4.110 points (300.000 credits)", proc.stderr)
            self.assertEqual(len(self.records("app", name)), 1)
            log_rows = self.log_rows(state)
            self.assertEqual(len(log_rows), 1)
            self.assertEqual(log_rows[0]["preflight"]["item_count"], 3)
            self.assertEqual(len(self.records("exec", name)), 3)
            with open(order, "r", encoding="utf-8") as handle:
                order_rows = [json.loads(line) for line in handle]
            self.assertEqual(len(order_rows), 3)
            self.assertTrue(all(row["preflight_rows"] == 1 for row in order_rows),
                            order_rows)
            rows = H.read_ledger(os.path.join(state, "ledgers", "codex.jsonl"))
            self.assertTrue(any(row["fleet"] == name for row in rows), rows)

    def test_preflight_modes_and_resume(self):
        """44. Non-run modes skip meter reads; resumes check only pending chains."""
        for mode in ("--dry-run", "--status", "--collect"):
            name = "mode-" + mode[2:]
            args = self.base_args(name)
            if mode == "--collect":
                args += [mode, os.path.join(self.tmp.name, "collected-" + name + ".json")]
            else:
                args.append(mode)
            proc = self.run_fleet(args, name)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(self.records("app", name), [])

        self.create_result("all-resumed", "a")
        proc = self.run_fleet(self.base_args("all-resumed"), "all-resumed")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.records("app", "all-resumed"), [])
        self.assertEqual(self.log_rows(), [])

        self.write_items(["a", "b"])
        self.create_result("partial", "a")
        proc = self.run_fleet(self.base_args("partial") + [
            "--estimate-credits", "300", "--estimate-reason", "one pending"], "partial")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.records("exec", "partial")), 1)
        partial_log = self.log_rows()[-1]["preflight"]
        self.assertEqual(partial_log["item_count"], 1)
        self.assertEqual(partial_log["estimate_credits"], 300)
        self.write_items(["a", "b"])
        first = self.run_fleet(self.base_args("stopped-resume", now=None) + [
            "--estimate-credits", "1", "--estimate-reason", "resume"],
            "stopped-first", STUB_STREAM_a=usage_limit_stream(), STUB_EXIT=1,
            STUB_APP_NOW=None, STUB_APP_REPLY=None)
        self.assertEqual(first.returncode, 3, first.stderr)
        second = self.run_fleet(self.base_args("stopped-resume", now=None) + [
            "--estimate-credits", "1", "--estimate-reason", "resume"],
            "stopped-second", STUB_STREAM=clean_stream(
                "44444444-4444-4444-8444-444444444444"),
            STUB_WRITE_OUT=1, STUB_OUT_TEXT="{\"ok\": true}",
            STUB_APP_NOW=None, STUB_APP_REPLY=None)
        self.assertEqual(second.returncode, 0, second.stderr)
        resume_log = self.log_rows()[-1]["preflight"]["history"]
        self.assertEqual(resume_log["open_items"], 1)
        self.assertEqual(resume_log["excluded_items"], 0)
        self.write_items(["a"])
        refused = self.run_fleet(self.base_args("resolver-first") + [
            "--engine-mode", "claude_only", "--estimate-credits", "1",
            "--estimate-reason", "resolver fixture"], "resolver-first")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("ENGINE_UNAVAILABLE", refused.stderr)
        self.assertEqual(self.records("app", "resolver-first"), [])

    def test_live_failures_propagate_exit_codes(self):
        """45. Preflight, loader, usage-limit and exec failures keep their exit codes."""
        H.load_budget()
        unavailable = self.run_fleet(self.base_args("unavailable") + [
            "--estimate-credits", "1", "--estimate-reason", "meter"], "unavailable",
            STUB_APP_REPLY="malformed reply")
        self.assertEqual(unavailable.returncode, 2, unavailable.stderr)
        self.assert_no_dispatch("unavailable")
        malformed = self.run_fleet(self.base_args("null-result") + [
            "--estimate-credits", "1", "--estimate-reason", "meter"], "null-result",
            STUB_APP_REPLY=json.dumps({"id": 1, "result": None}))
        self.assertEqual(malformed.returncode, 2, malformed.stderr)
        self.assertIn("METER_UNAVAILABLE", malformed.stderr)
        self.assertNotIn("Traceback", malformed.stderr)
        self.assert_no_dispatch("null-result")

        missing = self.run_fleet(self.base_args("missing-estimate"), "missing-estimate")
        self.assertEqual(missing.returncode, 2, missing.stderr)
        self.assertIn("agent-budget: hint: history insufficient; pass --estimate-credits and --estimate-reason", missing.stderr)
        self.assert_no_dispatch("missing-estimate")

        copy_dir = os.path.join(self.tmp.name, "invalid-table")
        root, binary = self.copy_kit(copy_dir)
        table_path = os.path.join(root, "seats.json")
        with open(table_path, "r", encoding="utf-8") as handle:
            table = json.load(handle)
        table["sizing"]["max_excluded_share"] = 1.5
        with open(table_path, "w", encoding="utf-8") as handle:
            json.dump(table, handle)
        invalid_state = os.path.join(self.tmp.name, "invalid-state")
        os.makedirs(invalid_state)
        invalid = self.run_binary(binary, self.base_args("invalid-table") + [
            "--estimate-credits", "1", "--estimate-reason", "table"],
            "invalid-table", invalid_state)
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assert_one_diagnostic(invalid, "agent-budget: ERROR: INVALID_TABLE:")
        self.assertEqual(self.records("exec", "invalid-table"), [])

        directory_state = os.path.join(self.tmp.name, "directory-ledger-state")
        os.makedirs(os.path.join(directory_state, "ledgers", "codex.jsonl"))
        directory = self.run_fleet(self.base_args("directory-ledger") + [
            "--estimate-credits", "1", "--estimate-reason", "ledger"],
            "directory-ledger", directory_state)
        self.assertEqual(directory.returncode, 2, directory.stderr)
        self.assert_one_diagnostic(directory, "agent-budget: ERROR: ")
        lines = [line for line in directory.stderr.splitlines()
                if line.startswith(("codex-fleet:", "agent-budget:"))
                and not line.startswith("codex-fleet: launch ")]
        self.assertRegex(lines[0], r"^agent-budget: ERROR: [A-Z_]+: ")
        self.assertNotIn("INVALID_TABLE", directory.stderr)
        self.assertEqual(self.records("exec", "directory-ledger"), [])
        broken_root, broken_binary = self.copy_kit(
            os.path.join(self.tmp.name, "broken-loader"), broken_budget=True)
        for mode in ("run", "--dry-run", "--status", "--collect"):
            name = "broken-main-" + mode.replace("-", "")
            args = self.base_args(name) + ["--estimate-credits", "1",
                                           "--estimate-reason", "loader"]
            if mode != "run":
                args.append(mode)
                if mode == "--collect":
                    args.append(os.path.join(self.tmp.name, name + ".json"))
            proc = self.run_binary(broken_binary, args, name)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertEqual([line for line in proc.stderr.strip().splitlines()
                              if not line.startswith("codex-fleet: launch ")],
                             ["codex-fleet: agent-budget unavailable: SyntaxError"])
            self.assertEqual(self.records("exec", name), [])
            self.assertEqual(self.records("app", name), [])

        direct = self.run_binary(broken_binary, self.base_args("broken-run-no-flags"),
                                 "broken-run-no-flags")
        self.assertEqual(direct.returncode, 2, direct.stderr)
        self.assertEqual([line for line in direct.stderr.strip().splitlines()
                          if not line.startswith("codex-fleet: launch ")],
                         ["codex-fleet: agent-budget unavailable: SyntaxError"])
        self.assertEqual(self.records("exec", "broken-run-no-flags"), [])
        self.assertEqual(self.records("app", "broken-run-no-flags"), [])
        limit = self.run_fleet(self.base_args("usage-limit") + [
            "--estimate-credits", "1", "--estimate-reason", "limit"], "usage-limit",
            STUB_STREAM_a=usage_limit_stream(), STUB_EXIT=1)
        self.assertEqual(limit.returncode, 3, limit.stderr)
        failed = self.run_fleet(self.base_args("exec-failure") + [
            "--estimate-credits", "1", "--estimate-reason", "exec"], "exec-failure",
            STUB_STREAM=clean_stream("66666666-6666-4666-8666-666666666666"),
            STUB_EXIT=1)
        self.assertEqual(failed.returncode, 1, failed.stderr)

    def test_preflight_log_written_before_exec(self):
        """46. Every non-skip decision logs before exec and handles log failures."""
        for name, credits, used in (("log-allow", "1", 0), ("log-warn", "300", 90)):
            state = os.path.join(self.tmp.name, name + "-state")
            os.makedirs(state)
            order = os.path.join(self.tmp.name, name + "-order.jsonl")
            env = self.instrumented_env(name, state, order, STUB_APP_REPLY=app_reply(used))
            proc = H.run_fleet(self.base_args(name) + [
                "--estimate-credits", credits, "--estimate-reason", "log order"],
                env, cwd=self.work)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(order, "r", encoding="utf-8") as handle:
                order_rows = [json.loads(line) for line in handle]
            self.assertEqual(order_rows[0], {"preflight_rows": 1})
            entry = self.log_rows(state)[0]
            self.assertEqual(set(entry), {"v", "fleet", "now", "preflight"})
            self.assertEqual(entry["v"], 1)
            self.assertEqual(entry["fleet"], name)
            self.assertEqual(entry["now"], NOW)
            self.assertEqual(set(entry["preflight"]), {
                "basis", "exit_code", "decision", "reason", "message", "seat", "model",
                "item_count", "history", "history_credits", "manual_credits", "estimate_source",
                "estimate_reason", "estimate_credits", "estimate_points", "conversion",
                "meter_source", "meter_reason", "live", "operator_meter", "floor", "warnings",
            "cached_meter", "cohort"})

        state = os.path.join(self.tmp.name, "log-refuse-state")
        os.makedirs(state)
        refusal = self.run_fleet(self.base_args("log-refuse") + [
            "--estimate-credits", "10000", "--estimate-reason", "refuse"],
            "log-refuse", state, STUB_APP_REPLY=app_reply(0))
        self.assertEqual(refusal.returncode, 3, refusal.stderr)
        self.assertEqual(len(self.log_rows(state)), 1)
        self.assertEqual(self.log_rows(state)[0]["preflight"]["decision"], "refuse")
        self.assertEqual(self.records("exec", "log-refuse"), [])

        skip_state = os.path.join(self.tmp.name, "log-skip-state")
        os.makedirs(skip_state)
        self.create_result("log-skip", "a", skip_state)
        skip = self.run_fleet(self.base_args("log-skip"), "log-skip", skip_state)
        self.assertEqual(skip.returncode, 0, skip.stderr)
        self.assertEqual(self.log_rows(skip_state), [])

        for outcome, expected in (("allow", 2), ("warn", 2), ("refuse", 3)):
            name = "log-fail-" + outcome
            state = os.path.join(self.tmp.name, name + "-state")
            os.makedirs(os.path.join(state, "ledgers", "preflight.jsonl"))
            credits = {"allow": "1", "warn": "300", "refuse": "10000"}[outcome]
            proc = self.run_fleet(self.base_args(name) + [
                "--estimate-credits", credits, "--estimate-reason", "log failure"],
                name, state, STUB_APP_REPLY=app_reply(90 if outcome == "warn" else 0))
            self.assertEqual(proc.returncode, expected, proc.stderr)
            if outcome in ("allow", "warn"):
                self.assertIn(
                    "codex-fleet: preflight log not written: IsADirectoryError",
                    proc.stderr)
                self.assertNotIn(
                    "codex-fleet: warning: preflight log not written:", proc.stderr)
            else:
                self.assertIn(
                    "codex-fleet: warning: preflight log not written: IsADirectoryError",
                    proc.stderr)
                self.assertNotIn(
                    "codex-fleet: preflight log not written: IsADirectoryError",
                    proc.stderr.replace(
                        "codex-fleet: warning: preflight log not written: "
                        "IsADirectoryError", ""))
            self.assertEqual(self.records("exec", name), [])

    def test_template_error_refuses_before_the_meter_or_any_launch(self):
        """Every pending prompt renders before the preflight, so one bad
        item stops the fleet with no meter read, no preflight record, no launch of
        the items that do render, and no ledger row."""
        path = os.path.join(self.tmp.name, "items.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"id": "a", "n": 1}) + "\n")
            handle.write(json.dumps({"id": "b", "n": "not a number"}) + "\n")
        self.items_path = path
        with open(self.template, "w", encoding="utf-8") as handle:
            handle.write("Task {n:d}")
        proc = self.run_fleet(self.base_args("render-first", workers=2) + [
            "--estimate-credits", "1", "--estimate-reason", "bootstrap"], "render-first")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("codex-fleet: template error for item b:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.records("app", "render-first"), [])
        self.assertEqual(self.records("exec", "render-first"), [])
        self.assertEqual(self.log_rows(), [])
        self.assertEqual(H.read_ledger(os.path.join(self.state, "ledgers", "codex.jsonl")), [])

    def test_operator_meter_flags_on_the_fleet(self):
        """47. Fleet validates operator triples in every mode and logs fallback readings."""
        for mode in ("run", "--dry-run", "--status", "--collect"):
            for invalid_kind in ("incomplete", "invalid"):
                name = "meter-%s-%s" % (mode.replace("-", ""), invalid_kind)
                args = self.base_args(name)
                if mode != "run":
                    args.append(mode)
                    if mode == "--collect":
                        args.append(os.path.join(self.tmp.name, name + ".json"))
                if invalid_kind == "incomplete":
                    args += ["--meter-used-percent", "10"]
                else:
                    args += ["--meter-used-percent", "101", "--meter-resets-at",
                             "2026-09-25T12:00:00Z", "--meter-reason", "bad reading"]
                proc = self.run_fleet(args, name)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertNotIn("unrecognized arguments", proc.stderr)
                self.assert_one_diagnostic(proc, "codex-fleet:")
                self.assertEqual(self.records("app", name), [])
                self.assertEqual(self.records("exec", name), [])

        fallback = self.run_fleet(self.base_args("operator-fallback") + [
            "--estimate-credits", "1", "--estimate-reason", "bootstrap",
            "--meter-used-percent", "0", "--meter-resets-at", "2026-09-25T12:00:00Z",
            "--meter-reason", "vendor display at noon"], "operator-fallback",
            STUB_APP_REPLY="malformed reply")
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertEqual(len(self.records("app", "operator-fallback")), 1)
        preflight = self.log_rows()[-1]["preflight"]
        self.assertEqual(preflight["meter_source"], "operator")
        self.assertEqual(preflight["meter_reason"], "vendor display at noon")
        self.assertEqual(preflight["operator_meter"]["reason"], "vendor display at noon")
        self.assertEqual(len(self.records("exec", "operator-fallback")), 1)

    def test_cached_meter_replays_the_incident(self):
        """53. After a recent live read, a malformed reply dispatches on the cache; a stale cache refuses."""
        cache = os.path.join(self.state, "ledgers", "meter-live.json")
        H.write_codex_auth(os.path.join(self.state, ".codex"))  # HOME is the state directory
        flags = ["--estimate-credits", "1", "--estimate-reason", "cache"]
        replay = self.run_fleet(self.base_args("cache-replay") + flags, "cache-replay")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertFalse(os.path.exists(cache))
        seed = self.run_fleet(self.base_args("cache-seed", now=None) + flags, "cache-seed",
                              STUB_APP_NOW=None, STUB_APP_REPLY=None)
        self.assertEqual(seed.returncode, 0, seed.stderr)
        with open(cache, "r", encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual((stored["v"], stored["live"]["status"]), (1, "ok"))

        cached = self.run_fleet(self.base_args("cache-used", now=None) + flags, "cache-used",
                                STUB_APP_REPLY="malformed reply")
        self.assertEqual(cached.returncode, 0, cached.stderr)
        self.assertRegex(cached.stderr.splitlines()[1], r"^agent-budget: ALLOW: .* meter=cached age=\d+m; ")
        self.assertIn("agent-budget: warning: METER_CACHED", cached.stderr)
        self.assertEqual(len(self.records("exec", "cache-used")), 1)
        logged = self.log_rows()[-1]["preflight"]
        self.assertEqual((logged["meter_source"], logged["live"]["reason"]), ("cached", "protocol"))
        self.assertAlmostEqual(logged["cached_meter"]["pending_points"], 1 / 73, delta=1e-9)

        stale = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=7201)
        stored["live"]["measured_at"] = stale.strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(cache, "w", encoding="utf-8") as handle:
            json.dump(stored, handle)
        refused = self.run_fleet(self.base_args("cache-stale", now=None) + flags, "cache-stale",
                                 STUB_APP_REPLY="malformed reply")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("METER_UNAVAILABLE", refused.stderr)
        self.assert_no_dispatch("cache-stale")
