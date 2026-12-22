"""Task kinds, reasoned overrides, historical cohorts, pricing and native agent files."""
import copy
import json
import os
import subprocess
import sys
import time
import unittest

import fleet_helpers as FH
import seat_helpers as H
from test_codex_fleet import FleetCase, USAGE, clean_stream

KIND_BIN = os.path.join(H.ROOT, "bin", "kind")
K = FH._load(KIND_BIN, "kind_cli", "bin/kind does not exist")


def run_cli(*args):
    return subprocess.run([sys.executable, KIND_BIN, *args], cwd=H.ROOT,
                          capture_output=True, text=True)


class TaskKindResolution(unittest.TestCase):
    def table(self, mode="both"):
        return K.resolve_table(H.raw_table(), H.NOW, mode)

    def test_profiles_and_reasoned_overrides(self):
        table = self.table()
        before = copy.deepcopy(table)
        self.assertFalse(set(H.resolved("both")) & {"seats", "defaults", "loop"})
        expected = {
            "read": ("terra", "medium", "haiku", "medium", "sol", "high", "sonnet", "medium"),
            "review": ("terra", "medium", "sonnet", "medium", "sol", "medium", "opus", "medium"),
            "build": ("sol", "high", "sonnet", "medium", "sol", "xhigh", "opus", "medium"),
            "deep_build": ("sol", "high", "opus", "medium", "sol", "xhigh", "opus", "high"),
            "draft": ("terra", "medium", "sonnet", "medium", "sol", "high", "opus", "medium"),
            "judge": ("sol", "xhigh", "opus", "high", None, None, None, None),
        }
        for kind, values in expected.items():
            for index, (mode, engine) in enumerate((("both", "codex"), ("claude_only", "claude"))):
                result = K.resolve_kind(self.table(mode), kind)
                self.assertEqual(result["timeout_s"], 10800)
                self.assertEqual((result["model_id"], result["effort"]),
                                 (H.real_model_id(values[index * 2]), values[index * 2 + 1]))
                step = table["task_kinds"][kind]["step_up"][engine]
                alias, effort = values[4 + index * 2:6 + index * 2]
                self.assertEqual(step, {"model": alias, "effort": effort} if alias else None)
                if step:
                    pick = K.resolve_kind(table, kind, reason="hard case", **step)
                    self.assertEqual((pick["model_id"], pick["effort"], pick["reason"]),
                                     (H.real_model_id(alias), effort, "hard case"))
        override = run_cli("resolve", "read", "--model", "gpt-6-luna",
                             "--effort", "high", "--reason", "fixed-schema extraction")
        self.assertEqual(override.returncode, 0, override.stderr)
        self.assertTrue(json.loads(override.stdout)["overridden"])
        self.assertEqual(table, before)

    def test_agent_tool_effort_is_a_call_site_override(self):
        table = self.table()
        plain = K.resolve_kind(table, "read", "agent_tool")
        self.assertEqual((plain["effort"], plain["effort_source"]), ("medium", "frontmatter"))
        for level in ("max", "ultra"):
            with self.assertRaises(K.seat.SeatError) as cm:
                K.resolve_kind(table, "judge", "agent_tool", "opus", level, "hard call")
            self.assertEqual(cm.exception.code, "INVALID_EFFORT")
        raised = K.resolve_kind(table, "read", "agent_tool", "haiku", "high", "thread runs at xhigh")
        self.assertEqual((raised["effort"], raised["effort_source"], raised["capped_from"]),
                         ("high", "call_site", None))
        opus = K.resolve_kind(table, "judge", "agent_tool", "opus", "xhigh", "hard call")
        self.assertEqual((opus["effort"], opus["capped_from"]), ("xhigh", None))
        workflow = K.resolve_kind(table, "judge", "workflow", "opus", "xhigh", "hard call")
        self.assertEqual((workflow["effort"], workflow["capped_from"]), ("high", "xhigh"))
        fable = run_cli("resolve", "draft", "--model", "fable", "--effort", "xhigh", "--reason", "deep plan")
        self.assertEqual(fable.returncode, 0, fable.stderr)
        self.assertEqual((json.loads(fable.stdout)["model_id"], json.loads(fable.stdout)["effort"]),
                         ("claude-fable-5-2", "high"))
        agent = K.resolve_kind(table, "draft", "agent_tool", "fable", "xhigh", "deep plan")
        self.assertEqual((agent["model_alias"], agent["effort"]), ("fable", "xhigh"))

    def test_cli_refusals(self):
        cases = [(["unknown"], "UNKNOWN_KIND"),
                 (["read", "--model", "luna", "--effort", "high"], "OVERRIDE_INCOMPLETE")]
        for alias, effort, reason, extra, code in (
                ("luna", "high", " ", [], "OVERRIDE_INCOMPLETE"),
                ("missing", "high", "test", [], "UNKNOWN_MODEL"),
                ("luna", "ultra", "test", [], "INVALID_EFFORT"),
                ("luna", "high", "test", ["--engine-mode", "claude_only"], "ENGINE_UNAVAILABLE"),
                ("luna", "high", "test", ["--dispatch", "workflow"], "DISPATCH_MISMATCH")):
            cases.append((["read", "--model", alias, "--effort", effort,
                           "--reason", reason, *extra], code))
        for flags, code in cases:
            with self.subTest(flags=flags):
                result = run_cli("resolve", *flags)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(code, result.stderr)

    def test_legacy_cohorts(self):
        expected = {
            "read": ["bulk_read", "recall", "recon_small", "recon_large", "diagnose"],
            "review": ["review_lens", "refute_lens", "skeptic", "validator", "closure_lens", "red_team"],
            "build": ["build_bounded", "fix_mechanical", "fix_mid"],
            "deep_build": ["build_refactor", "fix_hard"],
            "draft": ["draft_routine", "draft_structured", "records_draft"], "judge": ["final_judge"]}
        self.assertEqual({kind: K.estimation_cohort(kind) for kind in expected}, expected)
        self.assertEqual(K.LEGACY_SEAT_KINDS, {s: k for k, seats in expected.items() for s in seats})
        with self.assertRaises(K.seat.SeatError):
            K.estimation_cohort("unknown")


class TaskKindRules(unittest.TestCase):
    def test_invalid_kind_profiles_and_missing_rates(self):
        for engine in ("codex", "claude"):
            for section in ("default", "step_up"):
                for change in ({"effort": "max"}, {"effort": "ultra"}, {"effort": "session"},
                               {"model": "missing"}, {"model": "astra"}, {"model": "fable"},
                               {"model": "haiku" if engine == "codex" else "luna"}):
                    with self.subTest(engine=engine, section=section, change=change):
                        raw = H.raw_table()
                        profiles = raw["task_kinds"]["read"]
                        if section == "step_up":
                            profiles = profiles["step_up"]
                        profiles[engine].update(change)
                        with self.assertRaises(K.seat.SeatError) as cm:
                            K.resolve_table(raw, H.NOW)
                        self.assertEqual(cm.exception.code, "INVALID_TABLE")
            for rate in (None, {}):
                raw = H.raw_table()
                alias = raw["task_kinds"]["read"][engine]["model"]
                model = raw["models"][alias]
                if rate is None:
                    del raw["rates"][engine][model]
                else:
                    raw["rates"][engine][model] = rate
                with self.assertRaises(K.seat.SeatError) as cm:
                    K.resolve_table(raw, H.NOW)
                self.assertEqual(cm.exception.code, "INVALID_TABLE")
        table = K.resolve_table(H.raw_table(), H.NOW)
        table["rates"]["codex"].pop("gpt-6-luna")
        with self.assertRaises(K.seat.SeatError) as cm:
            K.resolve_kind(table, "read", model="luna", effort="high", reason="fixed schema")
        self.assertEqual(cm.exception.code, "NO_RATE")
        table["task_kinds"]["read"]["codex"]["effort"] = "max"
        with self.assertRaises(K.seat.SeatError) as cm:
            K.resolve_kind(table, "read")
        self.assertEqual(cm.exception.code, "INVALID_TABLE")


class KindFleet(FleetCase):
    def kind_args(self, kind="build", **flags):
        args = self.base_args()
        index = args.index("--kind")
        args[index:index + 2] = ["--kind", kind]
        for key, value in flags.items():
            args += ["--" + key.replace("_", "-"), value]
        return args

    def test_refusals_and_exclusive_routing(self):
        for args, code in (
                (self.kind_args("missing"), "UNKNOWN_KIND"),
                (self.kind_args(model="luna", effort="high"), "OVERRIDE_INCOMPLETE"),
                (self.kind_args(model="astra", effort="xhigh", decision="D404"), "unrecognized arguments"),
                (self.kind_args(model="fable", effort="high", reason="plan"), "DISPATCH_MISMATCH"),
                (self.kind_args() + ["--seat", "build_bounded"], "unrecognized arguments")):
            with self.subTest(code=code):
                result = self.run_clean(args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(code, result.stderr)
                self.assertEqual(self.records(), [])

    def test_override_ledger_is_budget_compatible(self):
        result = self.run_clean(self.kind_args(model="luna", effort="high", reason="fixed shape"))
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.row("a", 1)
        self.assertEqual((row["seat"], row["model"], row["effort"], row["escalation_reason"]),
                         ("build", "gpt-6-luna", "high", "fixed shape"))
        self.assertIsNone(FH.load_budget()._row_error(row))
        receipt, = self.receipts()
        self.assertEqual((receipt["kind"], receipt["model"], receipt["effort"], receipt["reason"]),
                         ("build", "luna", "high", "fixed shape"))

    def test_astra_runs_on_a_reason_alone(self):
        result = self.run_clean(self.kind_args(model="astra", effort="xhigh", reason="deep plan"))
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.row("a", 1)
        self.assertEqual((row["model"], row["effort"], row["escalation_reason"]),
                         ("gpt-6.3-astra", "xhigh", "deep plan"))

    def test_first_launch_uses_cohort_and_preserves_old_rows(self):
        budget = FH.load_budget()
        # Pinned ahead of the wall clock: part of the history check reads real time.
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
        old = []
        for index, (name, effort) in enumerate((("build_bounded", "high"), ("fix_mid", "high"),
                                                ("build_bounded", "high"), ("fix_mechanical", "high"))):
            old.append(dict(v=1, fleet="old", item=str(index), attempt=1, attempt_id="old/%d/1" % index,
                            seat=name, model="gpt-6.2-sol", effort=effort, attributed=True, usage=USAGE,
                            started_at=now, ts=now, outcome="solved", stop_reason="completed"))
        old[0]["outcome"] = "escalated"
        old.append(dict(old[0], attempt=2, attempt_id="old/0/2", effort="xhigh", outcome="solved"))
        old.append(dict(old[0], fleet="unselected", attempt_id="unselected/0/1", effort="xhigh"))
        old.append(dict(old[-1], attempt=2, attempt_id="unselected/0/2", effort="high", outcome="solved"))
        os.makedirs(os.path.dirname(self.ledger), exist_ok=True)
        original = "".join(json.dumps(row) + "\n" for row in old)
        with open(self.ledger, "w", encoding="utf-8") as handle:
            handle.write(original)
        args = self.kind_args(now=now)
        result = FH.run_fleet(args, self.env(STUB_STREAM=clean_stream(),
                              STUB_APP_NOW=str(budget._parse_dt(now).timestamp())), cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = FH.read_ledger(os.path.join(self.state, "ledgers", "preflight.jsonl"))[-1]["preflight"]
        self.assertEqual(log["estimate_source"], "history")
        self.assertEqual(log["history"]["complete_solved"], 3)
        expected = sum(budget.price_attempt(row, H.raw_table())["credits"] for row in old[:3] + old[4:5])
        self.assertAlmostEqual(log["history"]["complete_credits"], expected)
        self.assertIn("build_bounded", log["cohort"])
        with open(self.ledger, encoding="utf-8") as handle:
            self.assertTrue(handle.read().startswith(original))
        self.assertIsNone(budget._row_error(self.row("a", 1)))
        again = self.kind_args(now=now)
        again[again.index(self.fleet)] = "next"
        result = FH.run_fleet(again, self.env(STUB_STREAM=clean_stream(),
                              STUB_APP_NOW=str(budget._parse_dt(now).timestamp())), cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = FH.read_ledger(os.path.join(self.state, "ledgers", "preflight.jsonl"))[-1]["preflight"]
        self.assertEqual(log["history"]["complete_solved"], 4)


class TaskKindSchemaAndPricing(unittest.TestCase):
    def test_kind_shapes_and_terra_price(self):
        raw = H.raw_table()
        for mutation in (lambda t: t.pop("task_kinds"), lambda t: t["task_kinds"].pop("read"),
                         lambda t: t["task_kinds"].update(extra=t["task_kinds"]["read"]),
                         lambda t: t["task_kinds"]["read"].update(codex=None),
                         lambda t: t["task_kinds"]["read"]["step_up"].pop("codex"),
                         lambda t: t["task_kinds"]["read"].update(extra=True)):
            changed = H.raw_table()
            mutation(changed)
            with self.assertRaises(K.seat.SeatError):
                K.resolve_table(changed, H.NOW)
        budget = FH.load_budget()
        model = H.real_model_id("terra")
        row = {"model": model, "attributed": True, "started_at": "2026-10-26T12:00:00Z",
               "usage": {"input_tokens": 2000000, "cached_input_tokens": 1000000,
                         "output_tokens": 1000000, "reasoning_output_tokens": 0,
                         "cache_write_input_tokens": 0}}
        priced = budget.price_attempt(row, raw)
        self.assertEqual((priced["status"], priced["credits"]), ("priced", 151.25))
        self.assertEqual(priced["rate"]["effective_from"], "2026-10-26")
        rate = priced["rate"]["rate"]
        self.assertEqual(rate["source"],
                         "25 credits/API$ x API $1/$0.05/$5; "
                         "OpenAI model page and launch post, read 2026-10-26")
        self.assertIn("no Terra row", rate["assumption"])
        self.assertIsNone(budget.rate_at(raw, "codex", model, "2026-10-25T12:00:00Z"))


class HandWrittenKindAgents(unittest.TestCase):
    def test_native_profiles(self):
        raw = H.raw_table()
        expected = {kind.replace("_", "-") + ".md" for kind in raw["task_kinds"]}
        self.assertEqual(set(os.listdir(os.path.join(H.ROOT, "agents"))), expected)
        for kind, profiles in raw["task_kinds"].items():
            name = kind.replace("_", "-")
            with self.subTest(kind=kind):
                with open(os.path.join(H.ROOT, "agents", name + ".md"), encoding="utf-8") as handle:
                    content = handle.read()
                self.assertEqual(content.splitlines()[0].strip(), "---")
                _, frontmatter, _ = content.split("---", 2)
                fields = dict(line.split(": ", 1) for line in frontmatter.strip().splitlines())
                self.assertEqual((fields["name"], fields["model"], fields["effort"]),
                                 (name, profiles["claude"]["model"], profiles["claude"]["effort"]))
                self.assertTrue(fields["description"])
                self.assertLessEqual(len(content.splitlines()), 18)


if __name__ == "__main__":
    unittest.main()
