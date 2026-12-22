"""Pricing, ledger and Claude transcript contracts of bin/agent-budget."""
import copy
import datetime as dt
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fleet_helpers as FH
import seat_helpers as SH

ROOT = FH.ROOT
UTC = dt.timezone.utc
NOW_TEXT = "2026-09-22T12:00:00Z"
NOW = dt.datetime(2026, 9, 22, 12, tzinfo=UTC)
SINCE = dt.datetime(2026, 9, 15, tzinfo=UTC)
USAGE = {"input_tokens": 1200, "cached_input_tokens": 400, "cache_write_input_tokens": 100, "output_tokens": 300, "reasoning_output_tokens": 250}

def load_budget():
    """Call the shared loader, or defer missing-module failure to each test."""
    helper = getattr(FH, "load_budget", None)
    if helper is not None: return helper()
    path = os.path.join(ROOT, "bin", "agent-budget")
    if not os.path.isfile(path):
        raise AssertionError("bin/agent-budget does not exist yet")
    loader = importlib.machinery.SourceFileLoader("agent_budget", path)
    spec = importlib.util.spec_from_loader("agent_budget", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module); return module

def budget_table():
    p_source = "platform.claude.com/docs/en/about-claude/pricing, read 2026-09-22; no long-context tier for this model"
    old_source = "literal test rate for a retired model"
    codex_old = "learn.chatgpt.com/docs/pricing, read 2026-09-22"
    def codex_rate(i, c, o, source="literal test rate", assumption=None):
        return {"input": i, "cached_input": c, "output": o, "source": source,
                "assumption": assumption}
    def claude_rate(i, w5, w1, r, o, source=p_source, assumption=None):
        return {"input": i, "cache_write_5m": w5, "cache_write_1h": w1,
                "cache_read": r, "output": o, "source": source, "assumption": assumption}
    return {
        "models": {"sol": "gpt-6-sol", "astra": "gpt-6-astra"},
        "ledger": {"codex_fields": ["input_tokens", "cached_input_tokens",
            "cache_write_input_tokens", "output_tokens", "reasoning_output_tokens"]},
        "rates": {"_source": "literal test rates", "codex": {
            "gpt-6-sol": {"2026-09-22": codex_rate(50, 5, 250,
                "learn.chatgpt.com/docs/pricing, read 2026-09-22")},
            "gpt-6-astra": {"2026-09-11": codex_rate(250, 25, 1250, codex_old)},
            "gpt-5.6-sol": {"2026-09-11": codex_rate(100, 10, 500, codex_old,
                "Promotional price, available at least through 2026-11-21 per the card read 2026-09-22; append a new record when it changes")},
            "gpt-test": {"2026-09-01": codex_rate(1, 0.1, 2),
                         "2026-09-22": codex_rate(10, 1, 20)}},
            "claude": {
                "claude-sonnet-5": {"2026-09-22": claude_rate(2, 2.5, 4, 0.2, 10)},
                "claude-opus-5-5": {"2026-09-22": claude_rate(4, 5, 8, 0.2, 20)},
                "claude-opus-5": {"2026-09-22": claude_rate(5, 6.25, 10, 0.5, 25)},
                "claude-haiku-4-5": {"2026-09-22": claude_rate(1, 1.25, 2, 0.1, 5)},
                "claude-sonnet": {"2026-09-22": claude_rate(3, 3.75, 6, 0.3, 15,
                    old_source, "ASSUMPTION: family rate for a model no longer on the card")},
                "claude-test": {"2026-09-01": claude_rate(1, 1, 1, 1, 1, "literal test rate"),
                                "2026-09-15": claude_rate(100, 100, 100, 100, 100, "literal test rate")}}},
        "sizing": {"codex_window": {"credits_per_point": 73, "effective_from": "2026-09-22",
            "source": "literal test conversion", "status": "PROVISIONAL"},
            "history_days": 28, "min_solved_items": 3, "max_excluded_share": 0.2},
        "handoff": {
            "decision": "No call count or context size decides a handoff",
            "context_is": "input + cache_creation + cache_read of the session's latest message, deduped by message.id",
            "compaction": {
                "_source": "literal test points",
                "points": {"claude-fable-5-1": 967000, "claude-opus-5-5": 967000,
                           "claude-opus-5": 967000, "claude-sonnet-5": 967000}},
            "at_breakpoint": "after a successful git commit, one informational line: calls, context, headroom to compaction, last call cost, in-flight dispatches",
            "at_compaction": "snapshot in-flight dispatches before compaction, re-inject after; never block compaction"}}

def ledger_row(fleet="f", item="a", attempt=1, **changes):
    row = {"v": 1, "ts": "2026-09-22T10:00:00Z", "started_at": "2026-09-22T10:00:00Z", "attempt_id": "%s/%s/%d" % (fleet, item,
        attempt), "fleet": fleet, "item": item, "attempt": attempt, "seat": "build_bounded", "model": "gpt-6-sol", "effort": "xhigh",
        "escalated": False, "escalation_on": None, "escalation_reason": None, "thread_id": "11111111-1111-4111-8111-111111111111",
        "cwd": "/fixture/work", "timeout_s": 1200, "outcome": "solved", "stop_reason": "completed", "usage": dict(USAGE),
        "usage_source": "turn.completed", "attributed": True, "wall_s": 1.0, "exit_code": 0}
    row.update(changes); return row

def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows: handle.write(json.dumps(row, separators=(",", ":")) + "\n")
    return path

def claude_line(ident, *, ts="2026-09-22T10:00:00Z", model="claude-sonnet-5", inp=10, out=20, flat=0, read=0, split="missing",
    request=None, uuid=None, content="fixture message"):
    usage = {"input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": flat, "cache_read_input_tokens": read}
    if split != "missing":
        usage["cache_creation"] = split
    message = {"id": ident, "model": model, "usage": usage, "content": content}
    line = {"timestamp": ts, "message": message}
    if request is not None:
        line["requestId"] = request
    if uuid is not None:
        line["uuid"] = uuid
    return line

def transcript(root, relative, lines):
    path = os.path.join(root, relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n" if isinstance(line, str) else json.dumps(line) + "\n")
    return path

def codes(rows):
    return [row["code"] for row in rows]

_STATE = tempfile.TemporaryDirectory()
_STATE_GUARD = mock.patch.dict(os.environ, {"OKIT_STATE_DIR": _STATE.name})

def setUpModule():
    """Keep every report's transcript cache out of the real kit state dir."""
    _STATE_GUARD.start()

def tearDownModule():
    _STATE_GUARD.stop(); _STATE.cleanup()

class BudgetCase(unittest.TestCase):
    def budget(self):
        return load_budget()

    def report_args(self, module, tmp, ledger, now=NOW_TEXT):
        return module.build_parser().parse_args([ "--days", "7", "--now", now, "--ledger", ledger, "--projects", os.path.join(tmp,
            "projects"), "--fleet-root", os.path.join(tmp, "fleet-roots"), "--companion-state", os.path.join(tmp, "companion"),
            "--codex-sessions", os.path.join(tmp, "sessions"), "--json"])

    def run_report(self, module, tmp, ledger, now=NOW_TEXT):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--days", "7", "--now", now, "--ledger", ledger, "--projects", os.path.join(tmp, "projects"), "--fleet-root",
            os.path.join(tmp, "fleet-roots"), "--companion-state", os.path.join(tmp, "companion"), "--codex-sessions", os.path.join(tmp, "sessions"), "--json"]
        with mock.patch.object(module, "fleet_roots", return_value=[Path(tmp, "fleet-roots")]), \
                redirect_stdout(out), redirect_stderr(err):
            code = module.main(argv)
        return code, out.getvalue(), err.getvalue()

    def claude(self, module, projects, table=None, since=SINCE, now=NOW):
        return module.claude_tally(projects, since, now, table or budget_table())

class BudgetRates(BudgetCase):
    def test_rate_arithmetic_preconditions(self):
        """3. Check semantic table constraints beyond the shared seat schema."""
        module = self.budget()
        table = module.load_budget_table()
        self.assertIn("codex", table["rates"])
        self.assertNotIn("now", __import__("inspect").signature( module.load_budget_table).parameters)

        raw = SH.raw_table()
        def changed(fn):
            value = copy.deepcopy(raw); fn(value); return value
        cases = [changed(lambda t, e=e: t["rates"].update({e: {}})) for e in ("codex", "claude")]
        model = next(iter(raw["rates"]["codex"]))
        date = next(iter(raw["rates"]["codex"][model]))
        unreferenced = next(m for m in raw["rates"]["codex"] if m not in set(raw["models"].values()))
        cases += [changed(lambda t: t["rates"]["codex"][model].update({ "2026-02-30": copy.deepcopy(t["rates"]["codex"][model][date])})),
            changed(lambda t: t["rates"]["codex"][model][date].update(input=float("inf"))),
            changed(lambda t: t["sizing"].update(max_excluded_share=1.5)), changed(lambda t: t["rates"]["codex"].pop(t["models"]["sol"])),
            changed(lambda t, u=unreferenced: t["rates"]["codex"].update({u: {}})),
            changed(lambda t: t["ledger"]["codex_fields"].remove("output_tokens"))]
        with tempfile.TemporaryDirectory() as tmp:
            for index, candidate in enumerate(cases):
                path = os.path.join(tmp, "table-%d.json" % index)
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(candidate, handle)
                with self.assertRaises(module.BudgetError) as caught:
                    module.load_budget_table(path)
                self.assertEqual(caught.exception.code, "INVALID_TABLE")
            valid_one = changed(lambda t: t["sizing"].update(max_excluded_share=1))
            path = os.path.join(tmp, "valid.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(valid_one, handle)
            self.assertEqual(module.load_budget_table(path)["sizing"]["max_excluded_share"], 1)
            schema_bad = changed(lambda t: t["sizing"].pop("_note"))
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(schema_bad, handle)
            with self.assertRaises(module.BudgetError) as caught:
                module.load_budget_table(path)
            self.assertEqual(caught.exception.exit_code, 2)
            self.assertEqual(caught.exception.code, "INVALID_TABLE")

            old_row = ledger_row(started_at="2026-09-01T00:00:00Z", ts="2026-09-01T00:00:00Z")
            ledger = write_jsonl(os.path.join(tmp, "ledger.jsonl"), [old_row])
            code, output, _ = self.run_report(module, tmp, ledger, "2026-09-01T12:00:00Z")
            self.assertEqual(code, 0)
            result = json.loads(output)
            self.assertEqual(result["codex"]["unpriced"][0]["code"], "NO_RATE")

    def test_full_id_and_effective_date(self):
        """4. Select full Codex ids by UTC start date, never by current aliases."""
        module = self.budget()
        table = module.load_budget_table()
        fleet = FH.load_fleet()
        expected_rates = {"gpt-6-sol": (50, 5, 250), "gpt-6-luna": (2.5, 0.25, 12.5)}
        for model, expected in expected_rates.items():
            before = ledger_row(model=model, started_at="2026-09-21T23:59:59Z")
            result = module.price_attempt(before, table, fleet_module=fleet)
            self.assertEqual(result["status"], "unpriced")
            self.assertIsNone(result["credits"])
            at = ledger_row(model=model, started_at="2026-09-22T00:00:00Z")
            result = module.price_attempt(at, table, fleet_module=fleet)
            self.assertEqual(result["rate"]["effective_from"], "2026-09-22")
            self.assertEqual(tuple(result["rate"]["rate"][key] for key in ("input", "cached_input", "output")), expected)
            offset = ledger_row(model=model, started_at="2026-09-22T01:00:00+02:00")
            self.assertEqual(module.price_attempt(offset, table, fleet_module=fleet)["status"], "unpriced")
        sol61_before = ledger_row(model="gpt-6.1-sol", started_at="2026-09-28T23:59:59Z")
        self.assertEqual(module.price_attempt(sol61_before, table, fleet_module=fleet)["status"], "unpriced")
        sol61_at = ledger_row(model="gpt-6.1-sol", started_at="2026-09-29T00:00:00Z")
        sol61 = module.price_attempt(sol61_at, table, fleet_module=fleet)
        self.assertEqual(sol61["rate"]["effective_from"], "2026-09-29")
        self.assertEqual(tuple(sol61["rate"]["rate"][key] for key in ("input", "cached_input", "output")),
                         (50, 2.5, 250))

        switch = budget_table()
        instant = lambda value: dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        self.assertEqual(module.rate_at(switch, "codex", "gpt-test", instant("2026-09-21T23:59:59Z"))["rate"]["input"], 1)
        self.assertEqual(module.rate_at(switch, "codex", "gpt-test", instant("2026-09-22T00:00:00Z"))["rate"]["input"], 10)
        for stamp, date in (("2026-09-21T23:59:59Z", "2026-09-01"), ("2026-09-22T00:00:00Z", "2026-09-22")):
            priced = module.price_attempt(ledger_row(model="gpt-test", started_at=stamp), switch, fleet_module=FH.load_fleet())
            self.assertEqual(priced["rate"]["effective_from"], date)
        self.assertIsNone(module.rate_at(switch, "codex", "gpt-test", instant("2026-08-31T23:59:59Z")))
        self.assertEqual(module.rate_at(switch, "codex", "gpt-test", instant("2026-09-25T00:00:00Z"))["rate"]["input"], 10)
        self.assertIsNone(module.rate_at(switch, "codex", "gpt-unknown", NOW))
        unknown = module.codex_report([ledger_row(model="gpt-unknown")], switch, SINCE, NOW,
                                      fleet_module=fleet)
        self.assertEqual(unknown["unpriced"][0]["code"], "NO_RATE")
        self.assertEqual(module.rate_at(switch, "codex", "gpt-6-sol", NOW)["rate"]["input"], 50)
        self.assertEqual(module.rate_at(switch, "codex", "gpt-5.6-sol", NOW)["rate"]["input"], 100)
        old_row = ledger_row(model="gpt-6-sol")
        old_price = module.price_attempt(old_row, switch, fleet_module=FH.load_fleet())["credits"]
        switch["models"]["sol"] = "gpt-5.6-sol"
        self.assertEqual(module.price_attempt(old_row, switch, fleet_module=FH.load_fleet())["credits"], old_price)

    def test_card_formula_and_units(self):
        """5. Assert all three card terms, containment warnings and exact units."""
        module = self.budget()
        table = budget_table()
        fleet = FH.load_fleet()
        base = ledger_row()
        result = module.price_attempt(base, table, fleet_module=fleet)
        self.assertAlmostEqual(result["terms"]["input"], 0.04, delta=1e-9)
        self.assertAlmostEqual(result["terms"]["cached_input"], 0.002, delta=1e-9)
        self.assertAlmostEqual(result["terms"]["output"], 0.075, delta=1e-9)
        self.assertAlmostEqual(result["credits"], 0.117, delta=1e-9)
        for change in ({"cache_write_input_tokens": 900}, {"reasoning_output_tokens": 900}):
            usage = dict(USAGE, **change)
            changed = module.price_attempt(ledger_row(usage=usage), table, fleet_module=fleet)
            self.assertAlmostEqual(changed["credits"], 0.117, delta=1e-9)
        # Cached and written tokens are disjoint parts of input,
        # so W=801 with C=400 breaks containment even though W alone is below I=1200.
        rows = [ledger_row("a", "w", usage=dict(USAGE, cache_write_input_tokens=801)), ledger_row("b", "r", usage=dict(USAGE,
            reasoning_output_tokens=301)), ledger_row("c", "both", usage=dict(USAGE, cache_write_input_tokens=801, reasoning_output_tokens=301))]
        codex = module.codex_report(rows, table, SINCE, NOW, fleet_module=fleet)
        write = "cached_input_tokens + cache_write_input_tokens > input_tokens"
        self.assertEqual([item["detail"] for item in codex["containment"]], [write,
            "reasoning_output_tokens > output_tokens", write + "; reasoning_output_tokens > output_tokens"])
        self.assertTrue(codex["total"]["complete"])
        self.assertAlmostEqual(codex["total"]["known_credits"], 0.351, delta=1e-9)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = write_jsonl(os.path.join(tmp, "ledger.jsonl"), rows)
            code, output, _ = self.run_report(module, tmp, ledger)
            self.assertEqual(code, 0)
            self.assertIn("USAGE_CONTAINMENT", json.loads(output)["warnings"])
        equal = module.price_attempt(ledger_row(usage=dict(USAGE, cache_write_input_tokens=800, reasoning_output_tokens=300)), table,
            fleet_module=fleet)
        self.assertIsNone(equal["containment"])

    def test_claude_prefix_and_write_terms(self):
        """6. Price every Claude token class with the longest dated prefix."""
        module = self.budget()
        table = budget_table()
        custom = budget_table()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            transcript(root, "p/s.jsonl", [claude_line("all", model="claude-opus-5-5", inp=11, out=23, flat=30, read=41,
                split={"ephemeral_5m_input_tokens": 13, "ephemeral_1h_input_tokens": 17}), claude_line("unknown", model="claude-unknown")])
            claude, _, _ = self.claude(module, root, custom)
            model = claude["by_model"][0]
            self.assertAlmostEqual(model["known_usd"], 0.0007132, delta=1e-9)
            self.assertEqual(model["cache_w_5m"], 13)
            self.assertEqual(model["cache_w_1h"], 17)
            self.assertEqual(claude["unpriced_calls"], 1)
            self.assertEqual((model["input"], model["out"], model["cache_r"]), (11, 23, 41))
        self.assertEqual((module.rate_at(table, "claude", "claude-opus-5-5-20260101", NOW)["rate"]["cache_write_5m"],
            module.rate_at(table, "claude", "claude-opus-5-5", NOW)["rate"]["cache_write_1h"],
            module.rate_at(table, "claude", "claude-opus-5", NOW)["rate"]["output"],
            module.rate_at(table, "claude", "claude-haiku-4-5-20251001", NOW)["key"],
            module.rate_at(table, "claude", "claude-sonnet-old", NOW)["key"]),
            (5, 8, 25, "claude-haiku-4-5", "claude-sonnet"))
        old_date = module.rate_at(table, "claude", "claude-sonnet-5", dt.datetime(2026, 1, 1, tzinfo=UTC))
        self.assertEqual(old_date["effective_from"], "2026-09-22")
        self.assertEqual(module.rate_at(table, "claude", "claude-test",
            dt.datetime(2026, 8, 1, tzinfo=UTC))["effective_from"], "2026-09-01")
        self.assertIsNone(module.rate_at(table, "claude", "claude-unknown", NOW))

    def test_points_and_calibration_reading(self):
        """7. Pin production card prices and 73 report credits per point."""
        module = self.budget()
        table = module.load_budget_table()
        fleet = FH.load_fleet()
        sonnet_rate = module.rate_at(table, "claude", "claude-sonnet-5-5", NOW)
        sonnet_price = tuple(sonnet_rate["rate"][key]
                             for key in ("input", "output", "cache_read"))
        self.assertEqual((sonnet_rate["key"], sonnet_price),
                         ("claude-sonnet-5-5", (2, 10, 0.2)))
        cut = dt.datetime(2026, 10, 7, 12, tzinfo=UTC)
        self.assertEqual(module.rate_at(table, "claude", "claude-sonnet-5-5", cut)["rate"]["cache_read"], 0.1)
        self.assertEqual(module.rate_at(table, "claude", "claude-sonnet-5", cut)["rate"]["cache_read"], 0.2)
        haiku = module.rate_at(table, "claude", "claude-haiku-5-5", cut)
        self.assertEqual((haiku["key"], haiku["rate"]["input"], haiku["rate"]["cache_read"],
                          haiku["rate"]["output"]), ("claude-haiku-5-5", 0.1, 0.01, 0.5))
        self.assertTrue(haiku["rate"]["assumption"].startswith("ASSUMPTION: "))
        at = lambda model, *when: module.rate_at(table, "claude", model, dt.datetime(*when, tzinfo=UTC))
        for name, prices, short in (("claude-opus-5-6", (4, 0.2, 20), "claude-opus-5"),
                                    ("claude-sonnet-5-6", (2, 0.1, 10), "claude-sonnet-5")):
            row = at(name, 2026, 12, 22)  # its own row and point, not the shorter prefix's
            self.assertEqual((row["key"], *(row["rate"][k] for k in ("input", "cache_read", "output"))),
                             (name, *prices))
            self.assertEqual([module._claude_point(table, m) for m in (name + "[1m]", short)],
                             [367000, 967000])
        self.assertEqual(at("claude-sonnet-5-5", 2026, 10, 6, 23, 59)["rate"]["cache_read"], 0.2)
        late = at("claude-sonnet-5-5", 2026, 10, 7)["rate"]
        self.assertEqual(late["cache_read"], 0.1)
        self.assertIsNone(late["assumption"])  # confirmed by claude.com/pricing
        self.assertEqual(at("claude-haiku-5-5-20261007", 2026, 10, 8)["key"], "claude-haiku-5-5")
        # Usage dated before a model's first row takes that first row.
        self.assertEqual(at("claude-haiku-5-5", 2026, 9, 1)["effective_from"], "2026-10-07")
        self.assertEqual(at("claude-sonnet-5-5", 2026, 9, 22)["effective_from"], "2026-09-28")
        astra = ledger_row(model="gpt-6-astra", usage={ "input_tokens": 2229048, "cached_input_tokens": 2077056,
            "cache_write_input_tokens": 0, "output_tokens": 45450, "reasoning_output_tokens": 0})
        sol = ledger_row(model="gpt-6-sol", item="sol", usage={ "input_tokens": 2108218, "cached_input_tokens": 1990144,
            "cache_write_input_tokens": 0, "output_tokens": 27465, "reasoning_output_tokens": 0})
        self.assertAlmostEqual(module.price_attempt(astra, table, fleet_module=fleet)[ "credits"], 146.7369, delta=1e-9)
        self.assertAlmostEqual(module.price_attempt(sol, table, fleet_module=fleet)[ "credits"], 22.72067, delta=1e-9)
        calibration = module.codex_report([astra, sol], table, SINCE, NOW, fleet_module=fleet)["total"]
        self.assertAlmostEqual(calibration["known_credits"], 169.45757, delta=1e-9)
        conversion = table["sizing"]["codex_window"]["credits_per_point"]
        self.assertEqual((conversion, 73 / conversion, 730 / conversion), (73, 1, 10))
        points = [ledger_row(item="one", usage={**USAGE, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 292000}),
                  ledger_row(item="ten", usage={**USAGE, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 2920000})]
        one_credits = module.price_attempt(points[0], table, fleet_module=fleet)["credits"]
        ten_credits = module.price_attempt(points[1], table, fleet_module=fleet)["credits"]
        self.assertAlmostEqual(one_credits / conversion, 1, delta=1e-9)
        self.assertAlmostEqual(ten_credits / conversion, 10, delta=1e-9)
        total = module.codex_report(points, table, SINCE, NOW, fleet_module=fleet)["total"]
        self.assertEqual((total["known_credits"], total["estimated_points"]), (803, 11))

class BudgetLedger(BudgetCase):
    def test_open_attempt_with_children_adds_no_priced_usage_or_child_attempts(self):
        module = self.budget()
        table = budget_table()
        child = dict(thread_id="child-fixture", model="gpt-6-astra", usage=dict(USAGE), attributed=True)
        parent = ledger_row(outcome=None, stop_reason="in_progress", subagents=[child])
        report = module.codex_report([parent], table, SINCE, NOW)
        total = report["total"]
        self.assertEqual(total["attempts"], 1)
        self.assertEqual(total["outcomes"]["open"], 1)
        self.assertEqual(sum(total["outcomes"].values()), 1)
        self.assertEqual(total["unattributed_attempts"], 1)
        self.assertEqual(total["known_credits"], 0)
        self.assertEqual(total["tokens"], dict.fromkeys(USAGE, 0))
        self.assertFalse(total["complete"])
        self.assertEqual([item["attempt_id"] for item in report["unattributed"]], [parent["attempt_id"]])
        for label in ("by_model", "by_seat_model"):
            with self.subTest(group=label):
                groups = report[label]
                own = next(group for group in groups if group["model"] == parent["model"])
                sub = next(group for group in groups if group["model"] == child["model"])
                self.assertEqual(own["attempts"], 1)
                self.assertEqual(own["outcomes"]["open"], 1)
                self.assertEqual(sub["attempts"], 0)
                self.assertEqual(sum(sub["outcomes"].values()), 0)
                self.assertEqual(sub["unattributed_attempts"], 0)
                self.assertEqual(sub["known_credits"], 0)
                self.assertEqual(sub["tokens"], dict.fromkeys(USAGE, 0))
                self.assertFalse(sub["complete"])
        task = report["task_cost_by_seat"][0]
        self.assertEqual(task["open_items"], 1)
        self.assertEqual(task["known_credits"], 0)
        self.assertFalse(task["complete"])

    def test_unknown_child_model_keeps_parent_spend_and_all_tokens_without_extra_attempts(self):
        module = self.budget()
        table = budget_table()
        parent = ledger_row()
        known = module.price_attempt(parent, table)["credits"]
        child = dict(thread_id="child-fixture", model="unknown-fixture-model",
                     usage=dict(USAGE), attributed=True)
        report = module.codex_report([dict(parent, subagents=[child])], table, SINCE, NOW)
        total = report["total"]
        self.assertEqual(total["attempts"], 1)
        self.assertEqual(total["outcomes"]["solved"], 1)
        self.assertEqual(sum(total["outcomes"].values()), 1)
        self.assertAlmostEqual(total["known_credits"], known)
        self.assertEqual(total["tokens"], {name: value * 2 for name, value in USAGE.items()})
        self.assertEqual(total["unpriced_attempts"], 1)
        self.assertFalse(total["complete"])
        self.assertEqual([(item["attempt_id"], item["code"]) for item in report["unpriced"]],
                         [(parent["attempt_id"], "NO_RATE")])
        for groups in (report["by_model"], report["by_seat_model"]):
            own = next(group for group in groups if group["model"] == parent["model"])
            sub = next(group for group in groups if group["model"] == child["model"])
            self.assertEqual(own["attempts"], 1)
            self.assertAlmostEqual(own["known_credits"], known)
            self.assertTrue(own["complete"])
            self.assertEqual(sub["attempts"], 0)
            self.assertEqual(sum(sub["outcomes"].values()), 0)
            self.assertEqual(sub["unpriced_attempts"], 0)
            self.assertEqual(sub["known_credits"], 0)
            self.assertEqual(sub["tokens"], USAGE)
            self.assertFalse(sub["complete"])
        task = report["task_cost_by_seat"][0]
        self.assertAlmostEqual(task["known_credits"], known)
        self.assertEqual(task["unknown_cost_attempts"], 1)
        self.assertFalse(task["complete"])

    def test_fold_before_window_and_price(self):
        """8. Fold each attempt once and retain its immutable first start time."""
        module = self.budget()
        fleet = FH.load_fleet()
        with tempfile.TemporaryDirectory() as tmp:
            first = ledger_row(started_at="2026-09-21T23:59:59Z", ts="2026-09-21T23:59:59Z", outcome=None, stop_reason="in_progress",
                usage=None, attributed=False)
            terminal = ledger_row(started_at="2026-09-22T00:05:00Z", ts="2026-09-22T00:05:00Z", outcome="timed_out", stop_reason="timeout")
            correction = ledger_row(started_at="2026-09-22T00:10:00Z", ts="2026-09-22T00:10:00Z")
            migrated = ledger_row(item="old", ts="2026-09-21T23:50:00Z")
            del migrated["started_at"]
            correction_old = dict(migrated, ts="2026-09-22T00:20:00Z", outcome="solved")
            path = write_jsonl(os.path.join(tmp, "ledger.jsonl"), [first, terminal, correction, migrated, correction_old])
            view = fleet.fold_ledger(path, with_started_at=True)
            self.assertEqual(view["f/a/1"]["started_at"], "2026-09-21T23:59:59Z")
            self.assertEqual(view["f/old/1"]["started_at"], "2026-09-21T23:50:00Z")
            args = self.report_args(module, tmp, path)
            with mock.patch.object(module, "_load_fleet_module", return_value=fleet), \
                    mock.patch.object(fleet, "fold_ledger", wraps=fleet.fold_ledger) as spy, \
                    mock.patch.object(module, "fleet_roots", return_value=[Path(tmp, "fleet-roots")]):
                result = module.build_report(args, now=NOW)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(str(spy.call_args.args[0]), path)
            self.assertEqual(spy.call_args.kwargs, {"with_started_at": True})
            self.assertEqual(result["codex"]["total"]["attempts"], 2)
            self.assertEqual(len(result["codex"]["unpriced"]), 2)
            self.assertTrue(all(item["started_at"].startswith("2026-09-21") for item in result["codex"]["unpriced"]))

    def test_spend_all_outcomes_and_unknowns(self):
        """9. Count all outcomes and leave missing usage unknown, never zero."""
        module = self.budget()
        rows = [ ledger_row(item="solved"), ledger_row(item="timeout", outcome="abandoned", stop_reason="timeout"),
            ledger_row(item="unreconciled", outcome="timed_out", stop_reason="timeout", usage=None, attributed=False),
            ledger_row(item="escalated", outcome="escalated", stop_reason="timeout"), ledger_row(item="abandoned", outcome="abandoned",
            stop_reason="launcher_error", usage=None, usage_source=None, attributed=False, thread_id=None, exit_code=None),
            ledger_row(item="open", outcome=None, stop_reason="in_progress", usage=None, attributed=False),
            ledger_row(item="partial", usage={"input_tokens": 100}, attributed=False)]
        codex = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        total = codex["total"]
        self.assertEqual(total["attempts"], 7)
        self.assertEqual(total["outcomes"], {"solved": 2, "escalated": 1, "timed_out": 1, "abandoned": 2, "open": 1})
        self.assertEqual(total["timeout_attempts"], 3)
        self.assertEqual(total["unattributed_attempts"], 4)
        self.assertAlmostEqual(total["known_credits"], 0.351, delta=1e-9)
        self.assertFalse(total["complete"])
        self.assertEqual(codes(codex["unattributed"]), ["UNATTRIBUTED"] * 4)
        self.assertEqual(len(codex["unattributed"]), 4)
        self.assertEqual(len(codex["invalid_rows"]), 0)

    def test_task_chain_scoring(self):
        """10. Score under the starting model and retain every attempt's spend."""
        module = self.budget()
        rows = [ ledger_row(item="win", attempt=1, model="gpt-6-sol", outcome="timed_out", stop_reason="timeout"),
            ledger_row(item="win", attempt=2, model="gpt-6-astra", outcome="solved", stop_reason="completed"), ledger_row(item="abandon",
            model="gpt-6-astra", outcome="abandoned", stop_reason="launcher_error", usage=None, attributed=False),
            ledger_row(item="solved-then-abandoned", attempt=1, model="gpt-6-astra", outcome="solved"), ledger_row(item="solved-then-abandoned", attempt=2,
            model="gpt-6-astra", outcome="abandoned", stop_reason="launcher_error", usage=None, attributed=False), ledger_row(item="zero", seat="other",
            model="gpt-6-astra", outcome="abandoned", stop_reason="launcher_error", usage=None, attributed=False), ]
        codex = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        by_seat_model = {(g["seat"], g["starting_model"]): g for g in codex["task_cost_by_seat_model"]}
        sol = by_seat_model[("build_bounded", "gpt-6-sol")]
        astra = by_seat_model[("build_bounded", "gpt-6-astra")]
        zero = by_seat_model[("other", "gpt-6-astra")]
        self.assertEqual(sol["items"], 1)
        self.assertEqual(sol["solved_items"], 1)
        self.assertEqual(sol["attempts"], 2)
        self.assertAlmostEqual(sol["known_credits"], 0.702, delta=1e-9)
        self.assertTrue(sol["complete"])
        self.assertEqual(astra["solved_items"], 0)
        self.assertEqual(astra["abandoned_items"], 2)
        self.assertIsNone(astra["credits_per_solved"])
        self.assertEqual(zero["solved_items"], 0)
        self.assertIsNone(zero["credits_per_solved"])
        actual_astra = {g["model"]: g for g in codex["by_model"]}["gpt-6-astra"]
        self.assertEqual(actual_astra["attempts"], 5)

    def test_incomplete_history_is_not_dropped(self):
        """11. A known subtotal never becomes a complete task cost."""
        module = self.budget()
        rows = [ ledger_row("f", "unknown-timeout", seat="s1", outcome="timed_out", stop_reason="timeout", usage=None,
            attributed=False), ledger_row("f", "gap", attempt=1, seat="s2"), ledger_row("f", "gap", attempt=3, seat="s2"), ledger_row("f", "open",
            seat="s3", outcome=None, stop_reason="in_progress", usage=None, attributed=False), ledger_row("f", "no-rate", seat="s4", model="gpt-no-rate"), ]
        groups = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())["task_cost_by_seat_model"]
        by_seat = {g["seat"]: g for g in groups}
        for seat in ("s1", "s2", "s3", "s4"):
            self.assertFalse(by_seat[seat]["complete"])
            self.assertIsNone(by_seat[seat]["credits_per_solved"])
        self.assertAlmostEqual(by_seat["s2"]["known_credits"], 0.234, delta=1e-9)
        self.assertEqual(by_seat["s2"]["incomplete_items"], 1)

    def test_invalid_final_attempt_taints_chain(self):
        module = self.budget()
        rows = [ledger_row("f", "bad", outcome="timed_out", stop_reason="timeout"),
                ledger_row("f", "bad", attempt=2, outcome="corrupt")]
        group = module.task_costs(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())[0]
        self.assertEqual(group["attempts"], 2)
        self.assertEqual(group["incomplete_items"], 1)
        self.assertEqual(group["unknown_cost_attempts"], 1)
        self.assertFalse(group["complete"])

    def test_invalid_final_attempt_excluded_from_estimate(self):
        module = self.budget()
        rows = [ledger_row("f", "bad", outcome="timed_out", stop_reason="timeout"),
                ledger_row("f", "bad", attempt=2, outcome="corrupt")]
        cohort = [ledger_row("good", str(i)) for i in range(3)] + rows
        estimate = module.estimate_fanout(cohort, budget_table(), "build_bounded", "gpt-6-sol", 1,
            NOW, fleet_module=FH.load_fleet())
        self.assertEqual(estimate["history"]["excluded_items"], 1)
        self.assertEqual(estimate["history"]["insufficient_reason"], "too_many_unknown")

    def test_window_boundaries_and_task_cohort(self):
        """12. Include both endpoints, exclude future starts and score by first start."""
        module = self.budget()
        since = dt.datetime(2026, 9, 15, tzinfo=UTC)
        now = dt.datetime(2026, 9, 22, tzinfo=UTC)
        rows = [ ledger_row("f", "at-since", model="gpt-6-astra", started_at="2026-09-15T00:00:00Z"), ledger_row("f", "at-now",
            model="gpt-6-astra", started_at="2026-09-22T00:00:00Z"), ledger_row("f", "before", model="gpt-6-astra", started_at="2026-09-14T23:59:59Z"), ledger_row("f", "future",
            model="gpt-6-astra", started_at="2026-09-22T00:00:01Z"), ledger_row("f", "old-chain", model="gpt-6-astra", started_at="2026-09-14T00:00:00Z"),
            ledger_row("f", "old-chain", attempt=2, model="gpt-6-astra", started_at="2026-09-16T00:00:00Z")]
        codex = module.codex_report(rows, budget_table(), since, now, fleet_module=FH.load_fleet())
        self.assertEqual(codex["total"]["attempts"], 3)
        groups = {(g["seat"], g["starting_model"]): g for g in codex["task_cost_by_seat_model"]}
        self.assertEqual(sum(g["items"] for g in groups.values()), 2)
        self.assertAlmostEqual(codex["total"]["known_credits"], 1.755, delta=1e-9)

    def test_bad_rows_listed_report_exits_0(self):
        """13. List malformed rows and usage without turning a report into exit 4."""
        module = self.budget()
        rows = [ ledger_row("f", "gap", attempt=2), ledger_row("f", "bad-id", attempt_id="not-the-attempt-id"), ledger_row("f", "bool",
            usage=dict(USAGE, input_tokens=True)), ledger_row("f", "negative", usage=dict(USAGE, output_tokens=-1)), ledger_row("f", "cached",
            usage=dict(USAGE, input_tokens=10, cached_input_tokens=11)), ]
        codex = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        self.assertEqual((codes(codex["invalid_rows"]).count("INVALID_ROW"),
                          codes(codex["invalid_rows"]).count("INVALID_USAGE")), (2, 3))
        self.assertEqual(codex["total"]["known_credits"], 0)
        gap_row = next(r for r in codex["invalid_rows"] if r["attempt_id"] == "f/gap/2")
        self.assertEqual(gap_row["detail"], "task missing attempt 1")
        field_table = budget_table()
        field_table["ledger"]["codex_fields"] = field_table["ledger"]["codex_fields"] + ["extra_tokens"]
        field_codex = module.codex_report([ledger_row("f", "field-check")], field_table, SINCE, NOW, fleet_module=FH.load_fleet())
        self.assertIn("INVALID_USAGE", codes(field_codex["invalid_rows"]))
        open_row = ledger_row("f", "open", outcome=None, stop_reason="in_progress", usage=None)
        open_codex = module.codex_report([open_row], budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        self.assertEqual(open_codex["total"]["tokens"]["input_tokens"], 0)
        self.assertFalse(open_codex["total"]["complete"])
        with tempfile.TemporaryDirectory() as tmp:
            malformed = write_jsonl(os.path.join(tmp, "bad-ledger.jsonl"), rows)
            code, _, _ = self.run_report(module, tmp, malformed)
            self.assertEqual(code, 0)
            ledger_dir = os.path.join(tmp, "ledger-directory")
            os.mkdir(ledger_dir)
            code, _, error = self.run_report(module, tmp, ledger_dir)
            self.assertEqual(code, 2)
            self.assertNotIn("Traceback", error)

    def test_resumed_chain_across_runs(self):
        """14. Charge each resumed attempt at its own date and keep start grouping."""
        module = self.budget()
        rows = [ ledger_row("f", "resume", attempt=1, model="gpt-test", started_at="2026-09-21T23:59:59Z", outcome="timed_out",
            stop_reason="usage_limit"), ledger_row("f", "resume", attempt=2, model="gpt-test", started_at="2026-09-22T00:00:00Z",
            outcome="solved"), ledger_row("f", "other-seat", attempt=1, model="gpt-test", seat="other", outcome="timed_out",
            stop_reason="usage_limit"), ledger_row("f", "other-seat", attempt=2, seat="different", model="gpt-test", outcome="solved"),
            ledger_row("f", "other-model", attempt=1, model="gpt-test", outcome="timed_out", stop_reason="usage_limit"), ledger_row("f",
            "other-model", attempt=2, model="gpt-6-astra", outcome="solved"), ]
        for index, row in enumerate(rows):
            row["usage"] = {"input_tokens": 100, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 100,
                "reasoning_output_tokens": 0}
            row["started_at"] = "2026-09-21T23:59:59Z" if row["attempt"] == 1 else "2026-09-22T00:00:00Z"
        codex = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        groups = {(g["seat"], g["starting_model"]): g for g in codex["task_cost_by_seat_model"]}
        main = groups[("build_bounded", "gpt-test")]
        self.assertEqual(main["solved_items"], 2)
        self.assertEqual(main["attempts"], 4)
        self.assertAlmostEqual(main["known_credits"], 0.1536, delta=1e-9)
        self.assertTrue(main["complete"])
        self.assertFalse(groups[("other", "gpt-test")]["complete"])
        self.assertEqual(groups[("build_bounded", "gpt-test")]["starting_model"], "gpt-test")

class BudgetClaude(BudgetCase):
    def test_repeated_message_id_prices_once(self):
        """15. Merge maxima on different fields for repeated content-block lines."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            transcript(root, "p/s.jsonl", [ claude_line("same", inp=100, out=10), claude_line("same", inp=80, out=20)])
            claude, sessions, _ = self.claude(module, root)
        self.assertAlmostEqual(claude["known_usd"], 0.0004, delta=1e-9)
        self.assertEqual(claude["by_model"][0]["input"], 100)
        self.assertEqual(claude["by_model"][0]["out"], 20)
        self.assertEqual(claude["by_model"][0]["msgs"], 1)
        self.assertEqual(sessions["n"], 1)

    def test_cross_file_role_and_fallbacks(self):
        """16. Dedup globally, assign role by path and isolate session-local context."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            transcript(root, "p/s.jsonl", [claude_line("dup", model="claude-opus-5-5", inp=100000)])
            transcript(root, "p/s/subagents/a.jsonl", [ claude_line("dup", model="claude-opus-5-5", inp=350000), claude_line(None, request="request-fallback",
                inp=10), claude_line(None, uuid="uuid-fallback", inp=20), claude_line(None, inp=30), claude_line("synthetic", model="<synthetic>", inp=999999)])
            claude, sessions, checks = self.claude(module, root)
        self.assertEqual([row["model"] for row in claude["by_model"]], ["claude-opus-5-5", "claude-sonnet-5"])
        by_model = {row["model"]: row for row in claude["by_model"]}
        self.assertEqual(by_model["claude-opus-5-5"]["msgs"], 1)
        self.assertEqual(by_model["claude-sonnet-5"]["msgs"], 3)
        self.assertAlmostEqual(claude["main_usd"], 1.4004, delta=1e-9)
        self.assertAlmostEqual(claude["sub_usd"], 0.00072, delta=1e-9)
        self.assertAlmostEqual(claude["known_usd"], 1.40112, delta=1e-9)
        self.assertEqual(claude["main_usd"] + claude["sub_usd"], claude["known_usd"])
        self.assertEqual(checks["cross_file_ids"], 1)
        self.assertEqual(checks["unkeyed"], 1)
        self.assertEqual(sessions["n"], 1)
        latest = sessions["latest"][0]
        self.assertEqual(latest["api_calls"], 1)
        self.assertEqual(latest["model"], "claude-opus-5-5")
        self.assertEqual(latest["context_tokens"], 100000)
        self.assertEqual(latest["max_context"], 100000)
        self.assertEqual(latest["compaction_point"], 967000)
        self.assertEqual(latest["headroom"], 867000)
        self.assertEqual(sessions["context_mean"], 100000)
        self.assertEqual(sessions["context_max"], 100000)

    def test_cache_ttl_merge_then_normalize(self):
        """17. Merge raw cache counters before one TTL normalization per identity."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            lines = [ claude_line("flat", flat=10), claude_line("remainder", flat=100, split={ "ephemeral_5m_input_tokens": 20,
                "ephemeral_1h_input_tokens": 30}), claude_line("repeat", flat=100), claude_line("repeat", flat=100,
                split={"ephemeral_1h_input_tokens": 100}), claude_line("reverse", flat=100, split={"ephemeral_1h_input_tokens": 100}),
                claude_line("reverse", flat=100), claude_line("partial", flat=100, split={"ephemeral_1h_input_tokens": 60}),
                claude_line("partial", flat=100, split={"ephemeral_1h_input_tokens": 100}), claude_line("bad-alone", flat=30, split="not-object"),
                claude_line("bad-then-good", flat=100, split="not-object"), claude_line("bad-then-good", flat=100,
                split={"ephemeral_1h_input_tokens": 100}), claude_line("null-split", flat=40, split=None), claude_line("bad-members", flat=100,
                split={ "ephemeral_5m_input_tokens": -1, "ephemeral_1h_input_tokens": True}), claude_line("cross", flat=100),
                claude_line("cross-reverse", flat=100, split={"ephemeral_1h_input_tokens": 100}),
                claude_line("contradict", flat=100, split={"ephemeral_5m_input_tokens": 100}),
                claude_line("contradict", flat=100, split={"ephemeral_1h_input_tokens": 100})]
            transcript(root, "p/s.jsonl", lines)
            transcript(root, "p/s/subagents/a.jsonl", [claude_line("cross", flat=100, split={"ephemeral_1h_input_tokens": 100}),
                claude_line("cross-reverse", flat=100)])
            transcript(root, "p/out-of-window.jsonl", [claude_line("stale", ts="2026-09-01T00:00:00Z", flat=100,
                split={"ephemeral_5m_input_tokens": 10})])
            claude, sessions, checks = self.claude(module, root)
        model = claude["by_model"][0]
        self.assertEqual(model["cache_w_5m"], 350)
        self.assertEqual(model["cache_w_1h"], 730)
        self.assertEqual(checks["cache_write_remainder"], 150)
        self.assertEqual(claude["invalid_usage_values"], 4)
        self.assertEqual(checks["other_conflicts"], 7)
        self.assertEqual(checks["cross_file_ids"], 2)
        self.assertEqual(checks["partial_output_ids"], 0)
        self.assertEqual(sessions["latest"][0]["context_tokens"], 210)

        # Each split-above-flat case is a single record in its own fixture: priced as the
        # split (writes = max(flat, a + b)), remainder 0, other_conflicts 1, partial_output_ids 0.
        above_flat_cases = (
            ("above-zero", 0, 30, 10, 40),
            ("above-fifty", 50, 40, 40, 80),
        )
        for ident, flat, five_m, one_h, writes in above_flat_cases:
            with self.subTest(ident=ident):
                with tempfile.TemporaryDirectory() as tmp_case:
                    case_root = os.path.join(tmp_case, "projects")
                    transcript(case_root, "p/s.jsonl", [claude_line(ident, flat=flat,
                        split={"ephemeral_5m_input_tokens": five_m, "ephemeral_1h_input_tokens": one_h})])
                    case_claude, _, case_checks = self.claude(module, case_root)
                case_model = case_claude["by_model"][0]
                self.assertEqual(case_model["cache_w_5m"], five_m)
                self.assertEqual(case_model["cache_w_1h"], one_h)
                self.assertEqual(case_model["cache_w_5m"] + case_model["cache_w_1h"], writes)
                self.assertEqual(case_checks["other_conflicts"], 1)
                self.assertEqual(case_checks["partial_output_ids"], 0)

        # The repeated-id pair (flat 100 with no nested object, then flat 100 with 1h 100) gives
        # the same 100-write, remainder-0 result in both orders, within one file and across two
        # files, and the same value in session context either way.
        def pair_case(same_file, first_has_split):
            no_split = claude_line("dup", flat=100)
            split_rec = claude_line("dup", flat=100, split={"ephemeral_1h_input_tokens": 100})
            first, second = (split_rec, no_split) if first_has_split else (no_split, split_rec)
            with tempfile.TemporaryDirectory() as tmp_pair:
                pair_root = os.path.join(tmp_pair, "projects")
                if same_file:
                    transcript(pair_root, "p/s.jsonl", [first, second])
                else:
                    transcript(pair_root, "p/s.jsonl", [first])
                    transcript(pair_root, "p/s/subagents/a.jsonl", [second])
                pair_claude, pair_sessions, _ = self.claude(module, pair_root)
            pair_model = pair_claude["by_model"][0]
            return pair_model["cache_w_5m"] + pair_model["cache_w_1h"], pair_sessions["latest"][0]["context_tokens"]

        for same_file in (True, False):
            for first_has_split in (True, False):
                with self.subTest(same_file=same_file, first_has_split=first_has_split):
                    writes, context = pair_case(same_file, first_has_split)
                    self.assertEqual(writes, 100)
                    self.assertEqual(context, 110)

    def test_usage_check_classification(self):
        """18. Classify duplicates only from their per-record normalized counters."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            lines = [ claude_line("rise", out=10), claude_line("rise", out=20), claude_line("decrease", out=20),
                claude_line("decrease", out=10), claude_line("input-change", inp=10), claude_line("input-change", inp=11), claude_line("model-change",
                model="claude-sonnet-5"), claude_line("model-change", model="claude-opus-5"), claude_line("equal", out=10), claude_line("equal",
                out=10), claude_line("flat-split", flat=100, out=10), claude_line("flat-split", flat=100, out=20,
                split={"ephemeral_5m_input_tokens": 100}), claude_line("flat-zero", flat=100, out=10), claude_line("flat-zero", flat=100, out=20,
                split={"ephemeral_5m_input_tokens": 0}), claude_line("flat-zero-equal", flat=100, out=10), claude_line("flat-zero-equal", flat=100,
                out=10, split={"ephemeral_5m_input_tokens": 0}), claude_line("flat-split-equal", flat=100, out=10),
                claude_line("flat-split-equal", flat=100, out=10, split={"ephemeral_5m_input_tokens": 100}), claude_line(None),
                claude_line("flat-h1", flat=100, out=10), claude_line("flat-h1", flat=100, out=20,
                split={"ephemeral_1h_input_tokens": 100}), claude_line("over", flat=0, split={"ephemeral_5m_input_tokens": 30}), claude_line("cross", out=10), ]
            transcript(root, "p/s.jsonl", lines)
            transcript(root, "p/s/subagents/a.jsonl", [claude_line("cross", out=20)])
            _, _, checks = self.claude(module, root)
        self.assertEqual((checks["partial_output_ids"], checks["other_conflicts"],
                          checks["cross_file_ids"], checks["unkeyed"]), (3, 5, 1, 1))
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            transcript(root, "p/s.jsonl", [claude_line("rise", out=5), claude_line("rise", out=50)])
            claude, _, checks = self.claude(module, root)
        self.assertEqual(checks["partial_output_ids"], 1)
        self.assertTrue(claude["complete"])
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            transcript(root, "p/s.jsonl", [claude_line("equal", model="claude-sonnet-5"),
                claude_line("equal", model="claude-opus-5")])
            _, _, checks = self.claude(module, root)
        self.assertEqual(checks["other_conflicts"], 0)

    def test_session_shape_and_handoff(self):
        """19. Pin session aggregation, medians, compaction crossings and the tabled points."""
        module = self.budget()
        def many(count, prefix, size=0):
            return [claude_line("%s-%03d" % (prefix, index), inp=size if index == count - 1 else 0, out=0) for index in range(count)]
        def boundary(uuid, trigger=None, pre_tokens=None):
            meta = {}
            if trigger is not None: meta["trigger"] = trigger
            if pre_tokens is not None: meta["preTokens"] = pre_tokens
            return {"type": "system", "subtype": "compact_boundary", "uuid": uuid, "compactMetadata": meta}

        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            for count in (129, 130, 194, 195):
                transcript(root, "p/calls-%d.jsonl" % count, many(count, "calls%d" % count))
            for size in (199999, 200000, 299999, 300000):
                transcript(root, "p/context-%d.jsonl" % size, [claude_line("ctx-%d" % size, inp=size, out=0)])
            transcript(root, "p/compacted.jsonl", [ claude_line("tie-b", model="claude-sonnet-5", inp=0, out=0), claude_line("tie-a",
                model="claude-haiku-4-5", inp=0, out=0), claude_line("compact", model="claude-opus-5", inp=10, out=0), claude_line("compact",
                model="claude-opus-5", inp=20, out=0)])
            _, sessions, _ = self.claude(module, root)
            latest = {Path(item["path"]).name: item for item in sessions["latest"]}
            compact = latest["compacted.jsonl"]
            self.assertEqual(compact["api_calls"], 3)
            self.assertEqual(compact["context_tokens"], 20)
            self.assertEqual(compact["model"], "claude-opus-5")
            self.assertEqual(sessions["calls_median"], 3)
            self.assertEqual(sessions["calls_max"], 195)
            self.assertEqual(sessions["lines_median"], 4)
            self.assertEqual(sessions["context_mean"], 1526)
            self.assertEqual(sessions["context_max"], 300000)

            # Compaction boundaries: auto and manual counted, another trigger and a missing trigger
            # counted in neither, a repeated uuid counted once, preTokens feeding max_context, and
            # none of it touching spend or call counts.
            boundary_root = os.path.join(tmp, "boundary-projects")
            lines = [claude_line("b1", model="claude-opus-5-5", inp=10, out=0),
                     boundary("u-auto", trigger="auto", pre_tokens=500000),
                     boundary("u-auto", trigger="auto", pre_tokens=500000),
                     boundary("u-manual", trigger="manual", pre_tokens=100),
                     boundary("u-other", trigger="something-else", pre_tokens=400000),
                     boundary("u-none", pre_tokens=300000),
                     claude_line("b2", model="claude-opus-5-5", inp=20, out=0)]
            transcript(boundary_root, "p/boundary.jsonl", lines)
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "1"}):
                boundary_claude, boundary_sessions, _ = self.claude(module, boundary_root)
            b_latest = boundary_sessions["latest"][0]
            self.assertEqual(b_latest["api_calls"], 2)
            self.assertEqual(boundary_claude["by_model"][0]["msgs"], 2)
            self.assertEqual(b_latest["compactions"], {"auto": 1, "manual": 1})
            self.assertEqual(boundary_sessions["compactions"], {"auto": 1, "manual": 1})
            self.assertEqual(b_latest["max_context"], 500000)
            self.assertEqual(b_latest["context_tokens"], 20)
            self.assertEqual(b_latest["model"], "claude-opus-5-5")
            self.assertEqual(b_latest["compaction_point"], 967000)
            self.assertEqual(b_latest["headroom"], 967000 - 20)

            # The driver model is the last call's, not the session majority.
            driver_root = os.path.join(tmp, "driver-projects")
            majority = [claude_line("m-%d" % i, model="claude-opus-5-5", inp=0, out=0) for i in range(3)]
            majority.append(claude_line("last", model="claude-haiku-4-5-20251001", inp=180000, out=0))
            transcript(driver_root, "p/majority.jsonl", majority)
            _, driver_sessions, _ = self.claude(module, driver_root)
            d_latest = driver_sessions["latest"][0]
            self.assertEqual(d_latest["model"], "claude-haiku-4-5-20251001")
            self.assertIsNone(d_latest["compaction_point"])
            self.assertIsNone(d_latest["headroom"])
            self.assertIsNone(driver_sessions["min_headroom"])

            # Boundary headroom at and past the tabled point, with the standard table.
            edge_root = os.path.join(tmp, "edge-projects")
            transcript(edge_root, "p/zero.jsonl", [claude_line("z", model="claude-opus-5-5", inp=967000, out=0)])
            transcript(edge_root, "p/negative.jsonl", [claude_line("n", model="claude-opus-5-5", inp=970000, out=0)])
            _, edge_sessions, _ = self.claude(module, edge_root)
            e_latest = {Path(item["path"]).name: item for item in edge_sessions["latest"]}
            self.assertEqual(e_latest["zero.jsonl"]["headroom"], 0)
            self.assertEqual(e_latest["negative.jsonl"]["headroom"], -3000)
            self.assertEqual(edge_sessions["min_headroom"], -3000)

            # [1m] suffix stripping, longest-prefix lookup, an unknown model, and a table edit
            # that proves points are read from the table, not hardcoded.
            table = budget_table()
            table["handoff"]["compaction"]["points"]["claude-opus-5-5"] = 900000
            table["handoff"]["compaction"]["points"]["claude-opus-5"] = 800000
            suffix_root = os.path.join(tmp, "suffix-projects")
            transcript(suffix_root, "p/one.jsonl", [claude_line("s1", model="claude-opus-5-5[1m]", inp=100, out=0)])
            transcript(suffix_root, "p/two.jsonl", [claude_line("s2", model="claude-opus-5-5", inp=100, out=0)])
            transcript(suffix_root, "p/three.jsonl", [claude_line("s3", model="claude-opus-5-5-20260101", inp=100, out=0)])
            transcript(suffix_root, "p/unknown.jsonl", [claude_line("s4", model="claude-unknown-model", inp=100, out=0)])
            _, suffix_sessions, _ = self.claude(module, suffix_root, table)
            s_latest = {Path(item["path"]).name: item for item in suffix_sessions["latest"]}
            for name in ("one.jsonl", "two.jsonl", "three.jsonl"):
                self.assertEqual(s_latest[name]["compaction_point"], 900000)
            self.assertIsNone(s_latest["unknown.jsonl"]["compaction_point"])
            self.assertIsNone(s_latest["unknown.jsonl"]["headroom"])

            table2 = budget_table()
            table2["handoff"]["compaction"]["points"]["claude-opus-5-5"] = 100000
            _, changed_sessions, _ = self.claude(module, suffix_root, table2)
            c_latest = {Path(item["path"]).name: item for item in changed_sessions["latest"]}
            self.assertEqual(c_latest["one.jsonl"]["compaction_point"], 100000)
            self.assertEqual(c_latest["one.jsonl"]["headroom"], 100000 - 100)
            self.assertNotEqual(changed_sessions["min_headroom"], suffix_sessions["min_headroom"])

    def test_transcript_window_and_errors(self):
        """20. Read old-mtime files, count bad inputs and keep transcript content private."""
        module = self.budget()
        table = budget_table()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects")
            path = transcript(root, "p/s.jsonl", [ claude_line("dated", ts="2026-09-10T00:00:00Z", model="claude-test", inp=10, out=1,
                content="SENTINEL-PRIVATE-CONTENT"), claude_line("dated", ts="2026-09-22T10:00:00Z", model="claude-test", inp=10, out=1,
                content="SENTINEL-PRIVATE-CONTENT"), claude_line("bad-time", ts="not-a-date", content="SENTINEL-PRIVATE-CONTENT"), "{broken json", ])
            os.utime(path, (946684800, 946684800))
            os.makedirs(os.path.join(root, "p", "unreadable.jsonl"))
            claude, _, _ = self.claude(module, root, table)
        self.assertAlmostEqual(claude["known_usd"], 0.000011, delta=1e-9)
        self.assertEqual(claude["invalid_timestamp_calls"], 1)
        self.assertEqual(claude["malformed_lines"], 1)
        self.assertGreaterEqual(claude["read_errors"], 1)
        self.assertNotIn("SENTINEL-PRIVATE-CONTENT", repr((claude,)))

    def tally_fixture(self, root):
        boundary = {"type": "system", "subtype": "compact_boundary", "uuid": "b1",
                    "compactMetadata": {"trigger": "manual", "preTokens": 5000}}
        transcript(root, "p/s/subagents/a.jsonl", [claude_line("s1", model="claude-opus-5", inp=7, out=3)])
        return transcript(root, "p/s.jsonl", [claude_line("m1", content="SENTINEL-PRIVATE-CONTENT"), boundary,
            "{broken json", claude_line("m2", ts="2026-09-10T00:00:00Z", content="SENTINEL-PRIVATE-CONTENT")])

    def test_tally_cache_reuse_and_invalidation(self):
        """20a. A per-file cache gives the uncached result, rereads only changed files, holds no content."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects"); cache = Path(tmp, "state", "cache", "claude-tally.json")
            path = self.tally_fixture(root)
            plain = self.claude(module, root)
            tally = lambda: module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache)
            self.assertEqual(tally(), plain)
            self.assertEqual(plain[0]["malformed_lines"], 1)
            self.assertEqual(plain[1]["compactions"], {"auto": 0, "manual": 1})
            self.assertNotIn("SENTINEL", cache.read_text(encoding="utf-8"))
            with mock.patch.object(module, "_claude_file", side_effect=AssertionError("read")):
                self.assertEqual(tally(), plain)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(claude_line("m3", inp=99)) + "\n")
            with mock.patch.object(module, "_claude_file", wraps=module._claude_file) as read:
                changed = tally()
            self.assertEqual([call.args[1] for call in read.call_args_list], ["p/s.jsonl"])
            self.assertEqual(changed, self.claude(module, root))
            self.assertNotEqual(changed, plain)

    def test_tally_cache_corrupt_is_ignored(self):
        """20b. An unreadable, foreign or ill-typed cache is ignored and rewritten, never trusted."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects"); cache = Path(tmp, "cache.json")
            self.tally_fixture(root)
            plain = self.claude(module, root)
            tally = lambda: module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache)
            tally(); good = json.loads(cache.read_text(encoding="utf-8"))
            bad_row = copy.deepcopy(good); bad_row["files"]["p/s.jsonl"]["r"][0][4] = "10"
            bad_errors = copy.deepcopy(good); bad_errors["files"]["p/s.jsonl"]["e"] = []
            bad = [bad_row, bad_errors, dict(good, v=1)]
            for where, index, value in (("r", 0, 5), ("r", -1, 2), ("r", -1, True),
                                        ("b", 0, "x"), ("b", 1, "5000"), ("b", 1, True)):
                broken = copy.deepcopy(good); broken["files"]["p/s.jsonl"][where][0][index] = value
                bad.append(broken)
            for text in ("{broken", "[]", json.dumps(dict(good, root="/elsewhere")), *map(json.dumps, bad)):
                cache.write_text(text, encoding="utf-8")
                self.assertEqual(tally(), plain)
                self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), good)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"OKIT_STATE_DIR": tmp}):
            self.assertEqual(module.tally_cache_path(), Path(tmp, "cache", "claude-tally.json"))

    def test_tally_cache_same_size_rewrite_misses(self):
        """20c. A same-size rewrite that restores mtime and inode still misses the cache (ctime moved)."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects"); cache = Path(tmp, "cache.json")
            path = transcript(root, "p/s.jsonl", [claude_line("m1", inp=11)])
            module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache)
            before = os.stat(path)
            transcript(root, "p/s.jsonl", [claude_line("m1", inp=99)])
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = os.stat(path)
            self.assertEqual((after.st_size, after.st_mtime_ns, after.st_ino),
                             (before.st_size, before.st_mtime_ns, before.st_ino))
            if after.st_ctime_ns == before.st_ctime_ns: self.skipTest("ctime did not advance")
            self.assertEqual(module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache),
                             self.claude(module, root))

    def test_tally_cache_wider_window_and_unsaved_cache(self):
        """20d. A cache written under one window serves a wider one; a failed save changes nothing."""
        module = self.budget()
        wide = dt.datetime(2026, 9, 1, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects"); cache = Path(tmp, "cache.json")
            self.tally_fixture(root)
            module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache)
            with mock.patch.object(module, "_claude_file", side_effect=AssertionError("read")):
                cached = module.claude_tally(root, wide, NOW, budget_table(), cache=cache)
            self.assertEqual(cached, self.claude(module, root, since=wide))
            self.assertNotEqual(cached, self.claude(module, root))
            Path(tmp, "blocker").write_text("", encoding="utf-8")
            blocked = Path(tmp, "blocker", "cache.json")
            self.assertEqual(module.claude_tally(root, SINCE, NOW, budget_table(), cache=blocked),
                             self.claude(module, root))

    def test_tally_cache_skips_unreadable_files(self):
        """20e. An unreadable file is never served from or written to the cache, and is read once readable."""
        if hasattr(os, "geteuid") and os.geteuid() == 0: self.skipTest("root reads mode 000 files")
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects"); cache = Path(tmp, "cache.json")
            path = self.tally_fixture(root)
            os.makedirs(os.path.join(root, "p", "dir.jsonl"))
            tally = lambda: module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache)
            tally(); os.chmod(path, 0)
            try:
                unreadable = tally()
                self.assertEqual(unreadable, self.claude(module, root))
                self.assertEqual(unreadable[0]["read_errors"], 2)
                self.assertEqual(set(json.loads(cache.read_text(encoding="utf-8"))["files"]),
                                 {"p/s/subagents/a.jsonl"})
            finally:
                os.chmod(path, 0o644)
            readable = tally()
            self.assertEqual(readable, self.claude(module, root))
            self.assertEqual(readable[0]["read_errors"], 1)
            self.assertIn("p/s.jsonl", json.loads(cache.read_text(encoding="utf-8"))["files"])

    def test_tally_cache_device_change_misses(self):
        """20f. A changed st_dev alone (size, mtime, ctime, inode equal) rereads the file."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "projects"); cache = Path(tmp, "cache.json")
            self.tally_fixture(root)
            plain = self.claude(module, root)
            tally = lambda: module.claude_tally(root, SINCE, NOW, budget_table(), cache=cache)
            tally()
            real = Path.stat
            def moved(self_, *args, **kwargs):
                st = real(self_, *args, **kwargs)
                if not str(self_).endswith(".jsonl"): return st
                return types.SimpleNamespace(st_size=st.st_size, st_mtime_ns=st.st_mtime_ns,
                    st_ctime_ns=st.st_ctime_ns, st_ino=st.st_ino, st_dev=st.st_dev + 1)
            with mock.patch.object(module, "_claude_file", wraps=module._claude_file) as read:
                tally(); self.assertEqual(read.call_count, 0)
            with mock.patch.object(Path, "stat", moved), \
                    mock.patch.object(module, "_claude_file", wraps=module._claude_file) as read:
                again = tally()
            self.assertEqual(sorted(call.args[1] for call in read.call_args_list),
                             ["p/s.jsonl", "p/s/subagents/a.jsonl"])
            self.assertEqual(again, plain)

    def test_build_report_writes_tally_cache(self):
        """20g. build_report feeds claude_tally the state-dir cache path, and the file holds no content."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "state"); root = os.path.join(tmp, "projects")
            self.tally_fixture(root)
            args = self.report_args(module, tmp, os.path.join(tmp, "missing.jsonl"))
            args.projects = root
            with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": state}), \
                    mock.patch.object(module, "fleet_roots", return_value=[]):
                self.assertFalse(module.tally_cache_path().exists())
                report = module.build_report(args, now=NOW)
                written = module.tally_cache_path()
            self.assertEqual(written, Path(state, "cache", "claude-tally.json"))
            text = written.read_text(encoding="utf-8")
            self.assertEqual(set(json.loads(text)["files"]), {"p/s.jsonl", "p/s/subagents/a.jsonl"})
            self.assertNotIn("SENTINEL", text)
            self.assertGreater(report["claude"]["known_usd"], 0)

class BudgetPreflight(BudgetCase):
    def history(self, count=3, *, seat="build_bounded", model="gpt-6-sol", usage=None):
        value = usage or {"input_tokens": 2920000, "cached_input_tokens": 0,
            "cache_write_input_tokens": 0, "output_tokens": 0, "reasoning_output_tokens": 0}
        return [ledger_row("history", "item-%d" % i, seat=seat, model=model, usage=dict(value))
                for i in range(count)]

    def meter(self, used, days=4, **changes):
        reset = (NOW + dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")
        value = {"status": "ok", "reason": None, "measured_at": NOW_TEXT,
            "plan": "test-plan", "window_days": 7, "used_percent": used,
            "resets_at": reset, "limit_reached": None, "remaining_points": None,
            "days_left": None, "pace_points": None}
        # Fill the derived fields the way codex_live does for a valid reading.
        if isinstance(used, (int, float)) and not isinstance(used, bool):
            value.update(remaining_points=100 - used, days_left=days,
                         pace_points=(100 - used) / days)
        value.update(changes)
        return value

    def checked(self, module, rows=None, live=None, directory=None, **options):
        fleet = FH.load_fleet()
        rows = self.history() if rows is None else rows
        folded = {row["attempt_id"]: row for row in rows}
        with mock.patch.object(module, "load_budget_table", return_value=budget_table()), \
                mock.patch.object(fleet, "fold_ledger", return_value=folded) as fold, \
                mock.patch.object(module, "codex_live", return_value=live or self.meter(92)), \
                tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(directory or tmp, "ledger.jsonl")
            result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"},
                options.pop("item_count", 5), now=NOW, ledger=path,
                fleet_module=fleet, **options)
            fold.assert_called_once_with(path, with_started_at=True)
            return result

    def test_refuse_above_remaining_with_numbers(self):
        """21. Refuse a 730-credit fan-out above the 8-point remaining window."""
        module = self.budget()
        result = self.checked(module, live=self.meter(92, 4))
        self.assertEqual((result["decision"], result["reason"], result["exit_code"]),
                         ("refuse", "WINDOW_EXCEEDED", 3))
        self.assertAlmostEqual(result["estimate_credits"], 730, delta=1e-9)
        self.assertAlmostEqual(result["estimate_points"], 10, delta=1e-9)
        self.assertAlmostEqual(result["live"]["remaining_points"], 8, delta=1e-9)
        self.assertAlmostEqual(result["live"]["pace_points"], 2, delta=1e-9)
        self.assertEqual(result["item_count"], 5)
        self.assertAlmostEqual(result["history"]["complete_credits"], 438, delta=1e-9)
        self.assertEqual(result["history"]["complete_solved"], 3)
        text = module.format_preflight(result)
        for literal in ("estimate=10.000 points (730.000 credits)", "remaining=8.000 points",
                        "pace=2.000 points/day", "history=438.000 credits/3 solved over 28d * 5 items = 730.000 credits",
                        "conversion=73.000 credits/point", "meter=live", "pending=5", "meter used=92",
                        "reset=2026-09-26T12:00:00Z", "days_left=4"):
            self.assertIn(literal, text)

    def test_warn_above_pace_and_allow_equalities(self):
        """22. Compare unrounded estimate, window and pace values inclusively."""
        module = self.budget()
        cases = [(self.meter(60, 5), "warn", "ABOVE_PACE"), (self.meter(90, 2), "warn", "ABOVE_PACE"),
                 (self.meter(60, 4), "allow", "WITHIN_WINDOW"), (self.meter(90, 1), "allow", "WITHIN_WINDOW"),
                 (self.meter(60, 4 + 1 / 86400), "warn", "ABOVE_PACE"), (self.meter(60, 4 - 1 / 86400), "allow", "WITHIN_WINDOW")]
        for reading, decision, reason in cases:
            result = self.checked(module, live=reading)
            self.assertEqual((result["decision"], result["exit_code"], result["reason"]), (decision, 0, reason))
        first = self.checked(module, live=self.meter(60, 5))
        self.assertIn("pace=8.000 points/day", module.format_preflight(first))
        rows = self.history(3, usage={"input_tokens": 2920000, "cached_input_tokens": 0,
            "cache_write_input_tokens": 0, "output_tokens": 0, "reasoning_output_tokens": 0})
        result = self.checked(module, rows, self.meter(90, 1), item_count=1)
        self.assertEqual(result["decision"], "allow")

    def test_history_threshold_and_manual_estimate(self):
        """23. Require a reasoned estimate below three solved chains and never lower history."""
        module = self.budget()
        required = self.checked(module, [], self.meter(0, 3))
        self.assertEqual((required["decision"], required["exit_code"]), ("estimate_required", 2))
        self.assertEqual(required["message"], "history insufficient; pass --estimate-credits and --estimate-reason")
        self.assertIn("agent-budget: hint: " + required["message"], module.format_preflight(required))
        self.assertIn("remaining=100.000 points; pace=33.333 points/day", module.format_preflight(required))
        unavailable = self.checked(module, [], {"status": "unavailable", "reason": "protocol"})
        self.assertEqual(unavailable["message"], "history insufficient; pass --estimate-credits and --estimate-reason; live meter unavailable; pass --meter-used-percent, --meter-resets-at and --meter-reason from the vendor's display")
        self.assertIn("agent-budget: hint: " + unavailable["message"], module.format_preflight(unavailable))
        result = self.checked(module, [], self.meter(0, 3), estimate_credits=10, estimate_reason="fixture")
        self.assertEqual(result["estimate_source"], "manual")
        self.assertEqual(result["estimate_credits"], 10)
        result = self.checked(module, self.history(3), self.meter(0, 3),
                              estimate_credits=1, estimate_reason="smaller")
        self.assertEqual(result["estimate_source"], "max(history,manual)")
        self.assertEqual(result["estimate_credits"], 730)
        table = budget_table(); table["sizing"]["min_solved_items"] = 4
        estimate = module.estimate_fanout(self.history(3), table, "build_bounded", "gpt-6-sol", 5, NOW,
                                           fleet_module=FH.load_fleet())
        self.assertEqual(estimate["history"]["insufficient_reason"], "too_few_solved")
        validate = module.validate_check_flags
        def flags(credits=None, reason=None):
            return validate(estimate_credits=credits, estimate_reason=reason,
                meter_used_percent=None, meter_resets_at=None, meter_reason=None, now=NOW)
        bad = [(1, None, "ESTIMATE_FLAGS_INCOMPLETE"), (None, "why", "ESTIMATE_FLAGS_INCOMPLETE"),
               (0, "why", "ESTIMATE_CREDITS_INVALID"), (-1, "why", "ESTIMATE_CREDITS_INVALID"),
               (float("inf"), "why", "ESTIMATE_CREDITS_INVALID"), (float("-inf"), "why", "ESTIMATE_CREDITS_INVALID"),
               (float("nan"), "why", "ESTIMATE_CREDITS_INVALID"),
               (True, "why", "ESTIMATE_CREDITS_INVALID"),
               (1e15 + 1, "why", "ESTIMATE_CREDITS_INVALID"), (1, "", "ESTIMATE_REASON_INVALID"),
               (1, "x" * 201, "ESTIMATE_REASON_INVALID")]
        for credits, reason, code in bad:
            with self.assertRaises(module.BudgetError) as caught: flags(credits, reason)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.exit_code, 2)
        self.assertEqual(flags(1, "x" * 200)["estimate_reason"], "x" * 200)
        self.assertEqual(flags(1e15, "x")["estimate_credits"], 1e15)
        two_solved = module.estimate_fanout(self.history(2), budget_table(), "build_bounded", "gpt-6-sol",
            5, NOW, fleet_module=FH.load_fleet())
        self.assertEqual(two_solved["history"]["insufficient_reason"], "too_few_solved")
        unavailable_estimate = self.checked(module, [], {"status": "unavailable", "reason": "protocol"})
        self.assertEqual((unavailable_estimate["decision"], unavailable_estimate["exit_code"]), ("estimate_required", 2))
        for other in ("gpt-6-astra",):
            no_match = module.estimate_fanout(self.history(3, model=other), budget_table(), "build_bounded",
                "gpt-6-sol", 1, NOW, fleet_module=FH.load_fleet())
            self.assertEqual(no_match["history"]["insufficient_reason"], "no_history")
        no_seat = module.estimate_fanout(self.history(3, seat="other"), budget_table(), "build_bounded",
            "gpt-6-sol", 1, NOW, fleet_module=FH.load_fleet())
        self.assertEqual(no_seat["history"]["insufficient_reason"], "no_history")
        self.assertEqual(module.estimate_fanout(self.history(3), budget_table(), "build_bounded",
            "gpt-6-sol", 5, NOW, estimate_credits=1, estimate_reason="lower", fleet_module=FH.load_fleet())[
            "estimate_credits"], 730)

    def test_estimate_excludes_unknown_cost_and_open_chains(self):
        """24. Exclude pending chains, count terminal unknown costs, and enforce the share."""
        module = self.budget(); table = budget_table(); rows = self.history(4)
        rows += [ledger_row("other", "open", outcome=None, stop_reason="in_progress", usage=None, attributed=False),
                 ledger_row("other", "unknown", outcome="timed_out", stop_reason="timeout", usage=None, attributed=False)]
        estimate = module.estimate_fanout(rows, table, "build_bounded", "gpt-6-sol", 2, NOW,
            pending_keys={("other", "open")}, fleet_module=FH.load_fleet())
        self.assertEqual((estimate["history"]["open_items"], estimate["history"]["excluded_items"]), (1, 1))
        self.assertIsNone(estimate["history"]["insufficient_reason"])
        self.assertAlmostEqual(estimate["history_credits"], 146 * 4 / 4 * 2, delta=1e-9)
        rows += [ledger_row("elsewhere", "unknown", outcome="abandoned", stop_reason="launcher_error", usage=None, attributed=False)]
        estimate = module.estimate_fanout(rows, table, "build_bounded", "gpt-6-sol", 2, NOW,
            fleet_module=FH.load_fleet())
        self.assertEqual(estimate["history"]["insufficient_reason"], "too_many_unknown")
        pending = module.estimate_fanout(rows, table, "build_bounded", "gpt-6-sol", 2, NOW,
            pending_keys={("other", "unknown")}, fleet_module=FH.load_fleet())
        self.assertEqual(pending["history"]["open_items"], 2)
        self.assertEqual(pending["history"]["excluded_items"], 1)
        self.assertIsNone(pending["history"]["insufficient_reason"])
        table["sizing"]["max_excluded_share"] = 0.5
        allowed = module.estimate_fanout(rows, table, "build_bounded", "gpt-6-sol", 2, NOW,
            fleet_module=FH.load_fleet())
        self.assertIsNone(allowed["history"]["insufficient_reason"])
        strict = module.codex_report(rows, table, SINCE, NOW, fleet_module=FH.load_fleet())
        self.assertTrue(any(g["credits_per_solved"] is None for g in strict["task_cost_by_seat_model"]))

        # A usage-limit-stopped chain in the current fan-out's pending keys counts as open,
        # not as unknown cost, even though the same row is unknown cost outside pending_keys.
        stopped = self.history(4) + [ledger_row("mine", "stopped", outcome="timed_out", stop_reason="usage_limit",
            usage=None, attributed=False)]
        without_pending = module.estimate_fanout(stopped, table, "build_bounded", "gpt-6-sol", 2, NOW,
            fleet_module=FH.load_fleet())
        self.assertEqual(without_pending["history"]["excluded_items"], 1)
        with_pending = module.estimate_fanout(stopped, table, "build_bounded", "gpt-6-sol", 2, NOW,
            pending_keys={("mine", "stopped")}, fleet_module=FH.load_fleet())
        self.assertEqual(with_pending["history"]["open_items"], 1)
        self.assertEqual(with_pending["history"]["excluded_items"], 0)

        # A complete but failed (unsolved) chain still enters complete_credits, not just complete_solved.
        failed_chain = self.history(3) + [ledger_row("mine", "failed", outcome="abandoned", stop_reason="launcher_died")]
        failed_estimate = module.estimate_fanout(failed_chain, table, "build_bounded", "gpt-6-sol", 1, NOW,
            fleet_module=FH.load_fleet())
        self.assertEqual(failed_estimate["history"]["complete_solved"], 3)
        self.assertGreater(failed_estimate["history"]["complete_credits"], 146 * 3)

        # too_many_unknown wins over too_few_solved when both conditions hold.
        both = self.history(1) + [ledger_row("mine", "u%d" % i, outcome="timed_out", stop_reason="timeout",
            usage=None, attributed=False) for i in range(4)]
        both_result = module.estimate_fanout(both, table, "build_bounded", "gpt-6-sol", 1, NOW,
            fleet_module=FH.load_fleet())
        self.assertEqual(both_result["history"]["insufficient_reason"], "too_many_unknown")

    def test_estimate_groups_by_starting_model(self):
        module = self.budget()
        rows = self.history(3, model="gpt-6-sol")
        for row in list(rows):
            row["outcome"] = "timed_out"
            row["stop_reason"] = "timeout"
            rows.append(ledger_row("history", row["item"], attempt=2, model="gpt-6-astra",
                usage=dict(row["usage"])))
        estimate = module.estimate_fanout(rows, budget_table(), "build_bounded", "gpt-6-sol", 5,
            NOW, fleet_module=FH.load_fleet())
        self.assertEqual(estimate["history"]["complete_solved"], 3)
        self.assertAlmostEqual(estimate["history_credits"], 4380, delta=1e-9)
        decision = module.evaluate_preflight(estimate, self.meter(95, 4), NOW)
        self.assertEqual(decision["decision"], "refuse")

    def test_open_chains_do_not_dilute_unknown_share(self):
        module = self.budget()
        rows = self.history(3)
        rows += [ledger_row("history", "unknown-%d" % i, attributed=False, usage=None)
                 for i in range(2)]
        rows += [ledger_row("history", "open-%d" % i, outcome=None, stop_reason="in_progress",
                 attributed=False, usage=None) for i in range(5)]
        estimate = module.estimate_fanout(rows, budget_table(), "build_bounded", "gpt-6-sol", 1,
            NOW, fleet_module=FH.load_fleet())
        self.assertEqual((estimate["history"]["open_items"], estimate["history"]["excluded_items"]), (5, 2))
        self.assertEqual(estimate["history"]["insufficient_reason"], "too_many_unknown")
        self.assertIsNone(estimate["estimate_credits"])

    def test_zero_cost_history_requires_manual_estimate(self):
        """25. Zero history needs an estimate, and subnormal positive estimates still refuse at 100%."""
        module = self.budget()
        zero = self.history(3, usage={"input_tokens": 0, "cached_input_tokens": 0,
            "cache_write_input_tokens": 0, "output_tokens": 0, "reasoning_output_tokens": 0})
        result = self.checked(module, zero, self.meter(100, 1))
        self.assertEqual((result["decision"], result["exit_code"], result["history"]["insufficient_reason"]),
                         ("estimate_required", 2, "zero_cost_history"))
        for options, reading in [({"estimate_credits": 5e-324, "estimate_reason": "tiny"}, self.meter(100, 1)),
                                 ({"estimate_credits": 5e-324, "estimate_reason": "tiny", "meter_used_percent": 100,
                                   "meter_resets_at": "2026-09-23T12:00:00Z", "meter_reason": "display"},
                                  {"status": "unavailable", "reason": "protocol"})]:
            result = self.checked(module, zero, reading, **options)
            self.assertEqual((result["decision"], result["reason"], result["exit_code"]),
                             ("refuse", "WINDOW_EXCEEDED", 3))

    def test_meter_unavailable_refuses(self):
        """26. Missing, malformed, stale and non-weekly live reads need an operator reading."""
        module = self.budget()
        for live in ({"status": "unavailable", "reason": reason, "measured_at": NOW_TEXT}
                     for reason in ("not_found", "timeout", "rpc_error", "protocol", "not_weekly", "stale_reset", "invalid_meter")):
            result = self.checked(module, live=live, estimate_credits=730, estimate_reason="fixture")
            self.assertEqual((result["decision"], result["reason"], result["exit_code"]),
                             ("unavailable", "METER_UNAVAILABLE", 2))
            self.assertIn("--meter-used-percent, --meter-resets-at and --meter-reason", result["message"])
            self.assertIn("agent-budget: hint: " + result["message"], module.format_preflight(result))
        result = self.checked(module, live=self.meter(100, 1), estimate_credits=730, estimate_reason="fixture")
        self.assertEqual((result["decision"], result["exit_code"]), ("refuse", 3))
        for bad_live in (self.meter(True, 4), self.meter(50, 8, used_percent=101)):
            bad_result = self.checked(module, live=bad_live, estimate_credits=730, estimate_reason="fixture")
            self.assertEqual((bad_result["decision"], bad_result["reason"], bad_result["exit_code"]),
                             ("unavailable", "METER_UNAVAILABLE", 2))

    def test_invalid_cohort_usage_is_excluded(self):
        """27. Invalid attributed usage is unknown cost only in its selected cohort."""
        module = self.budget(); rows = self.history(3)
        rows.append(ledger_row("other", "bad", seat="build_bounded", usage=dict(USAGE, cached_input_tokens=1300)))
        result = module.estimate_fanout(rows, budget_table(), "build_bounded", "gpt-6-sol", 1, NOW,
                                        fleet_module=FH.load_fleet())
        self.assertEqual(result["history"]["insufficient_reason"], "too_many_unknown")
        codex = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        self.assertIn("INVALID_USAGE", codes(codex["invalid_rows"]))
        outside = module.estimate_fanout(self.history(3) + [ledger_row("other", "bad", seat="other",
            usage=dict(USAGE, cached_input_tokens=1300))], budget_table(), "build_bounded", "gpt-6-sol", 1, NOW,
            fleet_module=FH.load_fleet())
        self.assertEqual((outside["history"]["excluded_items"], outside["history"]["insufficient_reason"]), (0, None))
        self.assertEqual(result["history"]["excluded_items"], 1)
        res = self.checked(module, rows, self.meter(0, 3), item_count=1)
        self.assertEqual((res["decision"], res["exit_code"]), ("estimate_required", 2))
        self.assertEqual(res["history"]["excluded_items"], 1)

    def test_operator_meter_validation(self):
        """28. Validate operator triples, reset horizon, percentages and safe reasons."""
        module = self.budget(); validate = module.validate_check_flags
        def call(p=None, reset=None, reason=None):
            return validate(estimate_credits=None, estimate_reason=None, meter_used_percent=p,
                            meter_resets_at=reset, meter_reason=reason, now=NOW)
        VALID_RESET = "2026-09-25T12:00:00Z"
        invalid = [(1, None, None, "METER_FLAGS_INCOMPLETE"), (1, VALID_RESET, None, "METER_FLAGS_INCOMPLETE"),
                   (None, VALID_RESET, "why", "METER_FLAGS_INCOMPLETE"), (float("nan"), VALID_RESET, "why", "METER_PERCENT_INVALID"),
                   (True, VALID_RESET, "why", "METER_PERCENT_INVALID"), (-1, VALID_RESET, "why", "METER_PERCENT_INVALID"),
                   (101, VALID_RESET, "why", "METER_PERCENT_INVALID"), (1, "2026-09-22T13:00:00", "why", "METER_RESET_INVALID"),
                   (1, "bad", "why", "METER_RESET_INVALID"), (1, VALID_RESET, " ", "METER_REASON_INVALID"),
                   (1, VALID_RESET, "x" * 201, "METER_REASON_INVALID"), (1, VALID_RESET, "bad\nreason", "METER_REASON_INVALID"),
                   (1, "2026-09-22T11:00:00Z", "why", "METER_RESET_INVALID"), (1, "2026-09-29T14:00:01Z", "why", "METER_RESET_INVALID"),
                   (None, VALID_RESET, None, "METER_FLAGS_INCOMPLETE"), (None, None, "why", "METER_FLAGS_INCOMPLETE"),
                   (1, VALID_RESET, "", "METER_REASON_INVALID")]
        for p, reset, reason, code in invalid:
            with self.assertRaises(module.BudgetError) as caught: call(p, reset, reason)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.exit_code, 2)
        with self.assertRaises(module.BudgetError) as caught: call(1, "2026-09-22T12:00:00Z", "why")
        self.assertEqual(caught.exception.code, "METER_RESET_INVALID")
        self.assertEqual(call(1, "2026-09-29T12:00:00Z", "why")["meter_used_percent"], 1)
        self.assertEqual(call(0, VALID_RESET, "vendor display")["meter_used_percent"], 0)
        # A just-reset window (20 min past 7 d) passes like the live path; days_left clamps to 7.
        fresh = dict(call(0, "2026-09-29T12:20:00Z", "vendor display"), estimate_credits=None)
        self.assertEqual(module.evaluate_preflight({}, None, NOW, operator=fresh)["operator_meter"]["days_left"], 7)

    def test_operator_meter_precedence(self):
        """29. A live reading wins ties, while operator readings can only tighten."""
        module = self.budget(); op = {"meter_used_percent": 92,
            "meter_resets_at": "2026-09-26T12:00:00Z", "meter_reason": "operator display"}
        result = self.checked(module, live={"status": "unavailable", "reason": "protocol", "measured_at": NOW_TEXT}, **op)
        self.assertEqual((result["decision"], result["meter_source"], result["meter_reason"], result["exit_code"]),
                         ("refuse", "operator", "operator display", 3))
        self.assertIn("operator_reason=operator display", module.format_preflight(result))
        result = self.checked(module, live=self.meter(92, 4), **dict(op, meter_used_percent=0))
        self.assertEqual((result["decision"], result["meter_source"], result["meter_reason"], result["operator_meter"]["reason"], result["exit_code"]),
                         ("refuse", "live", None, "operator display", 3))
        self.assertIn("operator_reason=operator display", module.format_preflight(result))
        result = self.checked(module, live=self.meter(0, 7), **op)
        self.assertEqual((result["decision"], result["meter_source"], result["meter_reason"], result["exit_code"]),
                         ("refuse", "operator", "operator display", 3)); self.assertNotEqual(result["estimate_source"], result["meter_source"])
        text = module.format_preflight(result)
        self.assertIn("source=history", text); self.assertIn("meter=operator", text)
        tied = self.checked(module, live=self.meter(92, 4), **op)
        self.assertEqual((tied["decision"], tied["meter_source"], tied["meter_reason"], tied["exit_code"]), ("refuse", "live", None, 3))
        self.assertEqual(tied["operator_meter"]["reason"], "operator display")
        plain = self.checked(module, live=self.meter(0, 7))
        self.assertIsNone(plain["meter_reason"]); self.assertIsNone(plain["operator_meter"]); self.assertNotIn("operator_reason=", module.format_preflight(plain))

    def test_operator_floor_from_log(self):
        """30. Apply the counted-record floor, latest-live epoch and 90-minute reset match."""
        module = self.budget()
        def record(p, now, *, decision="allow", source="live", reset="2026-09-29T12:00:00Z"):
            reading = {"status": "ok", "used_percent": p, "resets_at": reset}
            preflight = {"decision": decision, "live": reading if source == "live" else None,
                         "operator_meter": reading if source == "operator" else None}
            return {"v": 1, "fleet": "fixture", "now": now, "preflight": preflight}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "preflight.jsonl")
            write_jsonl(path, [record(95, "2026-09-22T11:00:00Z"), record(90, "2026-09-22T11:30:00Z", source="operator")])
            floor = module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC))
            # A record whose preflight is valid JSON but not an object is skipped, not fatal.
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"v": 1, "now": "2026-09-22T11:40:00Z", "preflight": "x"}) + "\n")
            self.assertEqual(module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC)), floor)
            self.assertEqual(floor["used_percent"], 95)
            self.assertEqual(floor["source"], "live")
            operator = {"meter_used_percent": 94, "meter_resets_at": "2026-09-29T12:00:00Z",
                        "meter_reason": "fixture"}
            with mock.patch.object(module, "read_preflight_floor", return_value=floor):
                below = self.checked(module, live={"status": "unavailable", "reason": "protocol"}, **operator)
            self.assertEqual((below["decision"], below["reason"], below["exit_code"]),
                             ("unavailable", "OPERATOR_BELOW_RECORD", 2))
            below_text = module.format_preflight(below)
            self.assertIn("95", below_text)
            self.assertIn("floor=95% at 2026-09-22T11:00:00Z (live)", below_text)
            passing = {"meter_used_percent": 95, "meter_resets_at": "2026-09-29T12:00:00Z", "meter_reason": "fixture"}
            with mock.patch.object(module, "read_preflight_floor", return_value=floor):
                at_floor = self.checked(module, live={"status": "unavailable", "reason": "protocol"}, **passing)
            self.assertNotEqual(at_floor["decision"], "unavailable")
            self.assertEqual(module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 13, 31, tzinfo=UTC)), None)
            write_jsonl(path, [record(95, "2026-09-22T11:00:00Z"), record(3, "2026-09-22T12:00:00Z", reset="2026-09-29T13:00:00Z")])
            floor = module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 13, tzinfo=UTC))
            self.assertEqual(floor["used_percent"], 3)
            for decision in ("error", "estimate_required", "unavailable"):
                write_jsonl(path, [record(95, "2026-09-22T11:00:00Z", decision=decision, source="operator")])
                self.assertIsNone(module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC)))
            write_jsonl(path, [record(95, "2026-09-22T11:00:00Z", decision="refuse")])
            self.assertEqual(module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC))["used_percent"], 95)
            write_jsonl(path, [record(95, "2026-09-22T11:00:00Z", decision="warn")])
            self.assertEqual(module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC))["used_percent"], 95)

            # With no live reading in the log, operator readings alone form the floor.
            write_jsonl(path, [record(40, "2026-09-22T11:00:00Z", source="operator"),
                                record(60, "2026-09-22T11:30:00Z", source="operator")])
            no_live_floor = module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC))
            self.assertEqual((no_live_floor["used_percent"], no_live_floor["source"]), (60, "operator"))
            with mock.patch.object(module, "read_preflight_floor", return_value=no_live_floor):
                mid = self.checked(module, live={"status": "unavailable", "reason": "protocol"},
                    meter_used_percent=50, meter_resets_at="2026-09-29T12:00:00Z", meter_reason="fixture")
            self.assertEqual((mid["decision"], mid["reason"], mid["exit_code"]),
                             ("unavailable", "OPERATOR_BELOW_RECORD", 2))

            # Missing, unreadable and malformed logs set no floor and never raise.
            self.assertIsNone(module.read_preflight_floor(os.path.join(tmp, "missing.jsonl"),
                dt.datetime(2026, 9, 29, 12, tzinfo=UTC)))
            unreadable_dir = os.path.join(tmp, "unreadable-log")
            os.mkdir(unreadable_dir)
            self.assertIsNone(module.read_preflight_floor(unreadable_dir, dt.datetime(2026, 9, 29, 12, tzinfo=UTC)))
            malformed_path = os.path.join(tmp, "malformed.jsonl")
            with open(malformed_path, "w", encoding="utf-8") as handle: handle.write("{bad\n")
            self.assertIsNone(module.read_preflight_floor(malformed_path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC)))
            with open(path, "wb") as handle:
                handle.write(json.dumps(record(95, "2026-09-22T11:00:00Z")).encode() + b"\n\xff\xfe bad\n")
            self.assertEqual(module.read_preflight_floor(path, dt.datetime(2026, 9, 29, 12, tzinfo=UTC))["used_percent"], 95)

    def test_check_fanout_returns_error_preflight(self):
        """31. Normalize bad tables, ledgers and shared-fold failures to one error result."""
        module = self.budget(); fleet = FH.load_fleet()
        failure = module.BudgetError(2, "INVALID_TABLE", "bad table")
        with mock.patch.object(module, "load_budget_table", side_effect=failure):
            result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 1,
                now=NOW, ledger="fixture-ledger", fleet_module=fleet)
        self.assertEqual((result["decision"], result["exit_code"], result["reason"]),
                         ("error", 2, "INVALID_TABLE"))
        for failure in (OSError("bad ledger"), fleet.FleetError("FOLD_FAILED", "fold failed"), ValueError("bad value"), KeyError("bad field"), AttributeError("bad reply")):
            with mock.patch.object(module, "load_budget_table", return_value=budget_table()), \
                    mock.patch.object(fleet, "fold_ledger", side_effect=failure) as fold:
                result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 1,
                    now=NOW, ledger="fixture-ledger", fleet_module=fleet)
                fold.assert_called_once_with("fixture-ledger", with_started_at=True)
            self.assertEqual((result["decision"], result["exit_code"]), ("error", 2))
            self.assertTrue(result["reason"])
            self.assertNotIn("\n", result["message"])
        with tempfile.TemporaryDirectory() as tmp:
            ledger_dir = os.path.join(tmp, "ledger-dir")
            os.mkdir(ledger_dir)
            with mock.patch.object(module, "load_budget_table", return_value=budget_table()):
                result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 1,
                    now=NOW, ledger=ledger_dir, fleet_module=fleet)
        self.assertEqual((result["decision"], result["exit_code"]), ("error", 2))
        seat = module._load_seat_module()
        with mock.patch.object(seat, "load_table", side_effect=seat.SeatError("SCHEMA_DEFECT", "bad schema")):
            result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 1,
                now=NOW, ledger="fixture-ledger", fleet_module=fleet)
        self.assertEqual((result["decision"], result["exit_code"], result["reason"]), ("error", 2, "INVALID_TABLE"))

    def test_check_counts_legacy_seat_row(self):
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "codex.jsonl")
            rows = self.history()
            for row in rows: row.pop("started_at")
            write_jsonl(path, rows)
            with mock.patch.object(module, "load_budget_table", return_value=budget_table()), \
                    mock.patch.object(module, "codex_live", return_value=self.meter(0, 3)):
                result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 1,
                    now=NOW, ledger=path, fleet_module=FH.load_fleet())
        self.assertEqual(result["history"]["complete_solved"], 3)
        self.assertEqual(result["decision"], "allow")

    def test_preflight_reads_only_required_sources(self):
        """32. Keep check mode isolated from optional sources and skip all reads at zero items.
        A live-ok check may read the Codex account (the meter cache write) and nothing else optional."""
        module = self.budget(); fleet = FH.load_fleet(); real = module._now
        with mock.patch.object(module, "claude_tally", side_effect=AssertionError), \
                mock.patch.object(module, "legacy_tally", side_effect=AssertionError), \
                mock.patch.object(module, "codex_account", side_effect=AssertionError), \
                mock.patch.object(module, "ccusage_check", side_effect=AssertionError), \
                mock.patch.object(module, "codex_live", side_effect=AssertionError) as live, \
                mock.patch.object(module, "read_preflight_floor", side_effect=AssertionError) as floor, \
                mock.patch.object(fleet, "fold_ledger", side_effect=AssertionError) as fold:
            result = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 0,
                now=NOW, fleet_module=fleet)
            live.assert_not_called(); floor.assert_not_called(); fold.assert_not_called()
        self.assertEqual((result["decision"], result["reason"], result["exit_code"]),
                         ("skip", "NO_PENDING_ITEMS", 0))
        self.assertIsNone(result["live"])
        with mock.patch.object(module, "claude_tally", side_effect=AssertionError), \
                mock.patch.object(module, "legacy_tally", side_effect=AssertionError), \
                mock.patch.object(module, "codex_account", return_value={"status": "ok",
                    "email": "fixture@example.test", "plan": "plus"}) as account, \
                mock.patch.object(module, "_now",
                    side_effect=lambda value=None: real(NOW if value is None else value)), \
                mock.patch.object(module, "ccusage_check", side_effect=AssertionError), \
                mock.patch.object(module, "read_preflight_floor", return_value=None) as floor:
            checked = self.checked(module, live=self.meter(0, 3))
            floor.assert_not_called(); account.assert_called(); reads = account.call_count
            checked = self.checked(module, live={"status": "unavailable", "reason": "protocol"},
                meter_used_percent=20, meter_resets_at="2026-09-25T12:00:00Z", meter_reason="display")
            floor.assert_called_once(); self.assertEqual(account.call_count, reads)
        self.assertEqual(checked["meter_source"], "operator")
        r = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 0, now=NOW,
            estimate_credits=1, fleet_module=fleet)
        self.assertEqual((r["decision"], r["reason"], r["exit_code"]),
                         ("error", "ESTIMATE_FLAGS_INCOMPLETE", 2))


class BudgetFamilyFallback(BudgetCase):
    """Short exact history falls back to same-seat, same-family rows at the requested rate."""
    history, meter, checked = BudgetPreflight.history, BudgetPreflight.meter, BudgetPreflight.checked

    def table(self):
        table = budget_table()
        # The requested model's only rate starts after the history rows (the gpt-6.1-sol case).
        table["rates"]["codex"]["gpt-6.1-sol"] = {"2026-09-22": {"input": 25, "cached_input": 2.5,
            "output": 125, "source": "literal test rate", "assumption": None}}
        return table

    def rows(self, count=3, model="gpt-6-sol", seat="build_bounded", fleet="history"):
        return [dict(row, fleet=fleet, attempt_id="%s/%s/1" % (fleet, row["item"]),
                     started_at="2026-09-20T10:00:00Z", ts="2026-09-20T10:00:00Z")
                for row in self.history(count, model=model, seat=seat)]

    def estimate(self, rows, model="gpt-6.1-sol", **options):
        return self.budget().estimate_fanout(rows, self.table(), "build_bounded", model, 1, NOW,
                                             fleet_module=FH.load_fleet(), **options)

    def test_family_rows_stand_in_and_are_labeled(self):
        result = self.estimate(self.rows())
        self.assertEqual((result["decision"], result["exit_code"]), ("allow", 0))
        self.assertEqual(result["estimate_source"], "family:gpt-6-sol")
        self.assertEqual(result["history"]["solved_items"], 3)
        manual = self.estimate(self.rows(), estimate_credits=1, estimate_reason="lower")
        self.assertEqual(manual["estimate_source"], "max(family:gpt-6-sol,manual)")

    def test_family_rows_are_priced_at_the_requested_rate(self):
        # 2,920,000 uncached input tokens per solved item: 73 credits at gpt-6.1-sol's 25,
        # not 146 at gpt-6-sol's own 50.
        self.assertAlmostEqual(self.estimate(self.rows())["estimate_credits"], 73, delta=1e-9)

    def test_exact_history_wins_when_sufficient(self):
        exact = self.rows(model="gpt-6.1-sol", fleet="exact")
        exact = [dict(row, started_at="2026-09-22T10:00:00Z") for row in exact]
        result = self.estimate(exact + self.rows(model="gpt-6-sol"))
        self.assertEqual(result["estimate_source"], "history")
        self.assertAlmostEqual(result["estimate_credits"], 73, delta=1e-9)
        self.assertEqual(result["history"]["items"], 3)

    def test_other_family_and_other_seat_never_stand_in(self):
        for rows in (self.rows(model="gpt-6-luna"), self.rows(model="gpt-6-astra"),
                     self.rows(seat="review_lens")):
            result = self.estimate(rows)
            self.assertEqual(result["decision"], "estimate_required")
            self.assertEqual(result["history"]["insufficient_reason"], "no_history")
            self.assertIsNone(result["estimate_source"])

    def test_preflight_line_names_the_family_source(self):
        module = self.budget()
        result = self.checked(module, self.history(3, model="gpt-5.6-sol"), self.meter(0, 4))
        self.assertEqual(result["estimate_source"], "family:gpt-5.6-sol")
        self.assertAlmostEqual(result["estimate_credits"], 730, delta=1e-9)
        self.assertIn("source=family:gpt-5.6-sol", module.format_preflight(result))


class BudgetSources(BudgetCase):
    def test_fleet_roots_env_cli_and_dedup(self):
        """fleet_roots() unmocked: cwd, CX_DIR, CX_FLEET_ROOTS split,
        --fleet-root extras and resolved-path dedup."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp, "home"); home.mkdir()
            cwd_dir = Path(tmp, "cwd"); cwd_dir.mkdir()
            cx_dir = Path(tmp, "cxdir"); cx_dir.mkdir()
            fleet_root_a = Path(tmp, "fra"); fleet_root_a.mkdir()
            fleet_root_b = Path(tmp, "frb"); fleet_root_b.mkdir()
            extra1 = Path(tmp, "extra1"); extra1.mkdir()
            extra2 = Path(tmp, "extra2"); extra2.mkdir()
            prev_cwd = os.getcwd()
            os.chdir(cwd_dir)
            try:
                base_env = {"HOME": str(home), "CX_DIR": str(cx_dir)}
                # No CX_FLEET_ROOTS: cwd, and CX_DIR/fleets.
                with mock.patch.dict(os.environ, base_env, clear=True):
                    roots = module.fleet_roots()
                self.assertIn((cwd_dir / "logs" / "codex-fleet").resolve(), roots)
                self.assertIn((cx_dir / "fleets").resolve(), roots)
                self.assertEqual(len(roots), len(set(roots)))

                # CX_FLEET_ROOTS set: pathsep-split roots are added.
                env_with_roots = dict(base_env, CX_FLEET_ROOTS=os.pathsep.join(
                    [str(fleet_root_a), "", str(fleet_root_b)]))
                with mock.patch.dict(os.environ, env_with_roots, clear=True):
                    roots2 = module.fleet_roots()
                self.assertIn(fleet_root_a.resolve(), roots2)
                self.assertIn(fleet_root_b.resolve(), roots2)

                # --fleet-root extras are appended alongside the env-derived roots.
                with mock.patch.dict(os.environ, env_with_roots, clear=True):
                    roots3 = module.fleet_roots([str(extra1), str(extra2)])
                self.assertIn(extra1.resolve(), roots3)
                self.assertIn(extra2.resolve(), roots3)
                self.assertIn(fleet_root_a.resolve(), roots3)

                # Duplicate/overlapping paths dedup to one resolved entry, in order.
                with mock.patch.dict(os.environ, env_with_roots, clear=True):
                    roots4 = module.fleet_roots([str(fleet_root_a), str(fleet_root_a) + os.sep])
                self.assertEqual(roots4.count(fleet_root_a.resolve()), 1)
            finally:
                os.chdir(prev_cwd)

    def test_live_stub_protocol_and_deadline(self):
        """33. Exercise app-server ordering, ids, window selection, malformed replies and deadline cleanup."""
        module = self.budget()
        server = '''#!/usr/bin/env python3
import json, os, sys, time
record = os.environ["STUB_APP_RECORD"]
open(os.environ["STUB_APP_PID"], "w").write(str(os.getpid()))
for raw in sys.stdin:
    message = json.loads(raw)
    with open(record, "a") as handle: handle.write(json.dumps(message) + "\\n")
    if message.get("id") == 0: print("{}", flush=True)
    if message.get("method") == "account/rateLimits/read":
        if os.environ.get("STUB_APP_EXIT"): sys.exit(0)
        print(json.dumps({"jsonrpc":"2.0", "method":"notice"}), flush=True)
        print(json.dumps({"jsonrpc":"2.0", "id":9, "result":{}}), flush=True)
        time.sleep(float(os.environ.get("STUB_APP_DELAY", "0")))
        reply = os.environ.get("STUB_APP_REPLY", "{}")
        if os.environ.get("STUB_APP_SPLIT"):
            sys.stdout.write(reply[:len(reply)//2]); sys.stdout.flush(); time.sleep(0.01)
            print(reply[len(reply)//2:], flush=True)
        else: print(reply, flush=True)
        if os.environ.get("STUB_APP_EXIT_AFTER"): sys.exit(0)
'''
        with tempfile.TemporaryDirectory() as tmp:
            codex = Path(tmp, "codex"); codex.write_text(server, encoding="utf-8"); codex.chmod(0o755)
            record = Path(tmp, "calls.jsonl"); pid_path = Path(tmp, "pid")
            def query(value, timeout=10, **extra):
                env = {"STUB_APP_RECORD": str(record), "STUB_APP_PID": str(pid_path),
                    "STUB_APP_REPLY": value, "STUB_APP_SPLIT": "", "STUB_APP_EXIT": "", "STUB_APP_DELAY": "0",
                    "STUB_APP_EXIT_AFTER": ""}
                env.update({key: str(value) for key, value in extra.items()})
                with mock.patch.dict(os.environ, env, clear=False):
                    return module.codex_live(str(codex), timeout=timeout, now=NOW)
            epoch = NOW.timestamp() + 3 * 86400
            reply = {"jsonrpc": "2.0", "id": 1, "result": {"rateLimits": {"planType": "test-plan",
                "primary": {"usedPercent": 12, "windowDurationMins": 10080, "resetsAt": epoch},
                "secondary": {"usedPercent": 99, "windowDurationMins": 60, "resetsAt": epoch}}}}
            primary = query(json.dumps(reply), STUB_APP_SPLIT="1")
            self.assertEqual((primary["status"], primary["used_percent"]), ("ok", 12))
            self.assertEqual(set(primary), {"status", "reason", "measured_at", "plan", "window_days",
                "used_percent", "resets_at", "limit_reached", "remaining_points", "days_left", "pace_points"})
            self.assertEqual(primary["plan"], "test-plan")
            calls = [json.loads(line) for line in record.read_text().splitlines()]
            self.assertEqual([call.get("method") for call in calls],
                             ["initialize", "initialized", "account/rateLimits/read"])
            self.assertEqual([calls[0]["id"], calls[2]["id"]], [0, 1])
            # The installed CLI's real shape: a weekly primary beside a null secondary.
            null_secondary = {"jsonrpc": "2.0", "id": 1, "result": {"rateLimits": {"planType": "pro",
                "primary": {"usedPercent": 6, "windowDurationMins": 10080, "resetsAt": epoch},
                "secondary": None, "rateLimitReachedType": None}}}
            live = query(json.dumps(null_secondary))
            self.assertEqual((live["status"], live["reason"], live["used_percent"]), ("ok", None, 6))
            self.assertEqual(calls[0]["params"]["clientInfo"], {"name": "agent-budget", "version": "0.3.0"})
            self.assertNotIn("id", calls[1])
            self.assertEqual(query(json.dumps(reply), STUB_APP_EXIT_AFTER="1")["status"], "ok")
            # A selector that never reports ready: the reply can only arrive through the
            # drain after the child exits, so dropping that drain fails here.
            class NeverReady:
                def register(self, *args, **kwargs): pass
                def select(self, timeout=None):
                    __import__("time").sleep(0.05); return []
                def close(self): pass
            with mock.patch.object(module.selectors, "DefaultSelector", NeverReady):
                self.assertEqual(query(json.dumps(reply), STUB_APP_EXIT_AFTER="1")["status"], "ok")
            reply["result"]["rateLimits"]["primary"]["windowDurationMins"] = 60
            reply["result"]["rateLimits"]["secondary"] = {"usedPercent": 13, "windowDurationMins": 10080, "resetsAt": epoch}
            self.assertEqual(query(json.dumps(reply))["used_percent"], 13)
            reply["result"]["rateLimits"]["secondary"]["windowDurationMins"] = 60
            self.assertEqual(query(json.dumps(reply))["reason"], "not_weekly")
            start = __import__("time").monotonic()
            timeout = query(json.dumps(reply), timeout=0.2, STUB_APP_DELAY="2")
            self.assertEqual(timeout["reason"], "timeout"); self.assertLessEqual(__import__("time").monotonic() - start, 1.7)
            with self.assertRaises(ProcessLookupError): os.kill(int(pid_path.read_text()), 0)
            delayed = query(json.dumps(reply), timeout=10, STUB_APP_DELAY="0.3")
            self.assertEqual(delayed["status"], "unavailable")
            reply["result"]["rateLimits"]["secondary"]["windowDurationMins"] = 10080
            delayed_ok = query(json.dumps(reply), timeout=10, STUB_APP_DELAY="0.3")
            self.assertEqual(delayed_ok["status"], "ok")
            self.assertEqual(query('{"jsonrpc":"2.0","id":1,"error":{"code":-1}}')["reason"], "rpc_error")
            self.assertEqual(query("{broken")["reason"], "protocol")
            for bad in (None, "x"):
                self.assertEqual(query(json.dumps({"id": 1, "result": bad}))["reason"], "protocol")
            self.assertEqual(query(json.dumps({"id": 1, "result": {"rateLimits": []}}))["reason"], "protocol")
            self.assertEqual(query(json.dumps({"id": 1, "result": {"rateLimits": {"primary": "x"}}}))["reason"], "protocol")
            self.assertEqual(query("{}", STUB_APP_EXIT="1")["status"], "unavailable")

            def with_primary(**overrides):
                bad_reply = copy.deepcopy(reply)
                bad_reply["result"]["rateLimits"]["primary"] = {"usedPercent": 12,
                    "windowDurationMins": 10080, "resetsAt": epoch}
                bad_reply["result"]["rateLimits"]["primary"].update(overrides)
                return query(json.dumps(bad_reply))

            bool_used = with_primary(usedPercent=True)
            self.assertEqual((bool_used["status"], bool_used["reason"]), ("unavailable", "invalid_meter"))
            over_used = with_primary(usedPercent=101)
            self.assertEqual((over_used["status"], over_used["reason"]), ("unavailable", "invalid_meter"))
            past_reset = with_primary(resetsAt=NOW.timestamp() - 60)
            self.assertEqual((past_reset["status"], past_reset["reason"]), ("unavailable", "stale_reset"))
            # A window reset early reports resetsAt past now + 7 d (2026-10-02: 20 min past, three
            # launches refused). Inside 2 h of slack the reading is ok with days_left clamped to 7.
            fresh = with_primary(usedPercent=0, resetsAt=NOW.timestamp() + 7 * 86400 + 1200)
            self.assertEqual((fresh["status"], fresh["days_left"], fresh["pace_points"]), ("ok", 7, 100 / 7))
            self.assertEqual(module._reading(fresh, NOW)["days_left"], 7)
            far_reset = with_primary(resetsAt=NOW.timestamp() + 7 * 86400 + 7260)
            self.assertEqual((far_reset["status"], far_reset["reason"]), ("unavailable", "invalid_meter"))
            late = NOW + dt.timedelta(days=7, seconds=7260)
            self.assertIsNone(module._reading(dict(fresh, resets_at=module._iso(late)), NOW))

            self.assertEqual(module.codex_live(str(Path(tmp, "absent")), now=NOW)["reason"], "not_found")

    def test_account_allowlist(self):
        """34. Read only the account allowlist and keep every planted secret sentinel out."""
        module = self.budget()
        import base64
        claims = {"email": "fixture@example.test", "excluded": "SENTINEL-EXCLUDED",
            "https://api.openai.com/auth": {"chatgpt_plan_type": "plus", "chatgpt_subscription_active_until": "2026-10-01T00:00:00Z",
            "organizations": [{"title": "org", "is_default": True, "api_key": "SENTINEL-ORG-KEY",
                               "extra": "SENTINEL-ORG-EXTRA"}], "secret": "SENTINEL-AUTH-SECRET"},
            "tokens": "SENTINEL-TOKEN", "private": "SENTINEL-PRIVATE"}
        token = "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".x"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "auth.json")
            path.write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {"id_token": token,
                    "access_token": "SENTINEL-ACCESS", "refresh_token": "SENTINEL-REFRESH"},
                                        "unread": "SENTINEL-FILE-EXTRA"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "SENTINEL-API-KEY"}): account = module.codex_account(path)
            self.assertEqual(set(account), {"status", "reason", "email", "auth_mode", "plan", "default_org",
                                           "org_count", "api_key_present", "active_until"})
            self.assertEqual((account["plan"], account["default_org"], account["org_count"], account["active_until"]),
                             ("plus", "org", 1, "2026-10-01"))
            self.assertEqual((account["email"], account["auth_mode"]), ("fixture@example.test", "chatgpt"))
            self.assertNotIn("SENTINEL", json.dumps(account))
            self.assertNotIn("eyJ", json.dumps(account))
            self.assertTrue(account["api_key_present"])
            args = ["--days", "7", "--now", NOW_TEXT, "--ledger", str(Path(tmp, "ledger.jsonl")),
                "--projects", str(Path(tmp, "projects")), "--fleet-root", str(Path(tmp, "fleets")),
                "--companion-state", str(Path(tmp, "companion")), "--codex-sessions", str(Path(tmp, "sessions")), "--account"]
            for suffix in (["--json"], []):
                stdout, stderr = io.StringIO(), io.StringIO()
                with mock.patch.dict(os.environ, {"CODEX_HOME": tmp, "HOME": tmp, "OPENAI_API_KEY": "SENTINEL-API-KEY"}), \
                        mock.patch.object(module, "fleet_roots", return_value=[]), \
                        redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(module.main(args + suffix), 0)
                combined = stdout.getvalue() + stderr.getvalue()
                self.assertNotIn("SENTINEL", combined)
                self.assertNotIn(token, combined)
                self.assertNotIn("eyJ", combined)
                if suffix:
                    self.assertEqual(set(json.loads(stdout.getvalue())["account"]), set(account))
            missing = module.codex_account(Path(tmp, "missing.json")); self.assertEqual((missing["status"], missing["reason"]), ("unavailable", "no_auth_file"))
            path.write_text(json.dumps({"auth_mode": "chatgpt"}), encoding="utf-8")
            partial = module.codex_account(path); self.assertEqual((partial["status"], partial["reason"]), ("partial", "no_id_token"))
            path.write_text(json.dumps({"tokens": {"id_token": "not.a-token"}}), encoding="utf-8")
            partial = module.codex_account(path); self.assertEqual((partial["status"], partial["reason"]), ("partial", "unreadable_claims"))

    def test_legacy_fleets_and_companion(self):
        """35. Aggregate only synthesized fleet, companion and matched rollout fixtures."""
        module = self.budget(); thread = "11111111-1111-4111-8111-111111111111"
        token_thread = "22222222-2222-4222-8222-222222222222"
        untokened_thread = "33333333-3333-4333-8333-333333333333"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "root"); old = root / "fleet-a" / "ledger.jsonl"
            write_jsonl(str(old), [{"ts": "2026-09-20T00:00:00Z", "tokens": 12, "wall_s": 2},
                {"ts": "2026-09-20T00:00:00Z", "tokens": "bad", "wall_s": 3},
                {"ts": "2026-09-20T00:00:00Z", "attempt_id": "f/a/1", "tokens": 1000}])
            companion = Path(tmp, "companion", "job", "state.json"); companion.parent.mkdir(parents=True)
            companion.write_text(json.dumps({"jobs": [{"threadId": thread, "startedAt": "2026-09-20T00:00:00Z",
                "completedAt": "2026-09-21T00:00:00Z"}]}), encoding="utf-8")
            companion2 = Path(tmp, "companion", "second", "state.json"); companion2.parent.mkdir(parents=True)
            companion2.write_text(json.dumps({"jobs": [{"threadId": token_thread, "startedAt": "2026-09-20T00:00:00Z",
                "completedAt": "2026-09-21T00:00:00Z"}]}), encoding="utf-8")
            duplicate = Path(tmp, "companion", "third", "state.json"); duplicate.parent.mkdir(parents=True)
            duplicate.write_text(json.dumps({"jobs": [{"threadId": token_thread, "startedAt": "2026-09-20T00:00:00Z",
                "completedAt": "2026-09-21T00:00:00Z"}]}), encoding="utf-8")
            untokened = Path(tmp, "companion", "fourth", "state.json"); untokened.parent.mkdir(parents=True)
            untokened.write_text(json.dumps({"jobs": [{"threadId": untokened_thread, "startedAt": "2026-09-20T00:00:00Z",
                "completedAt": None}]}), encoding="utf-8")
            sessions = Path(tmp, "sessions")
            def rollout(day, name, values):
                folder = sessions / "2026" / "09" / day; folder.mkdir(parents=True, exist_ok=True)
                with open(folder / name, "w", encoding="utf-8") as handle:
                    for stamp, total in values:
                        handle.write(json.dumps({"timestamp": stamp, "payload": {"type": "token_count",
                            "info": {"total_token_usage": total}}}) + "\n")
            before = {"input_tokens": 20, "cached_input_tokens": 5, "output_tokens": 2}
            after = {"input_tokens": 50, "cached_input_tokens": 10, "output_tokens": 7}
            rollout("20", "rollout-b-%s.jsonl" % token_thread,
                    [("2026-09-14T00:00:00Z", before), ("2026-09-20T00:00:00Z", after)])
            rollout("20", "rollout-unmatched-not-a-uuid.jsonl", [("2026-09-20T00:00:00Z", after)])
            new_ledger = Path(tmp, "new-ledger.jsonl")
            write_jsonl(str(new_ledger), [ledger_row(thread_id=thread)])
            with mock.patch("builtins.open", wraps=open) as opener:
                value = module.legacy_tally([root, root], Path(tmp, "companion"), Path(tmp, "sessions"), SINCE, NOW,
                    ledger=new_ledger, rows={"f/a/1": ledger_row(thread_id=thread)})
            for call in opener.call_args_list:
                self.assertNotIn("rollout-unmatched", str(call.args[0]) if call.args else "")
            self.assertEqual(value["fleet_rows"], 2)
            self.assertEqual(value["fleet_tokens"], 12)
            self.assertEqual(value["fleet_wall_s"], 2)
            self.assertEqual(value["fleet_unknown_rows"], 1)
            self.assertEqual(value["companion_jobs"], 2)
            self.assertEqual(value["companion_wall_s"], 86400)
            self.assertEqual(value["companion_tokens"], 30)
            self.assertEqual(value["companion_untokened"], 1)
            self.assertEqual(value["malformed_rows"], 0)
            args = self.report_args(module, tmp, str(new_ledger)); args.fleet_root = [str(root)]
            args.companion_state = str(Path(tmp, "companion")); args.codex_sessions = str(sessions)
            with mock.patch.object(module, "fleet_roots", return_value=[root]): report = module.build_report(args, now=NOW)
            self.assertIn("tokens-used basis; incomplete; excluded from credits", module.format_report(report, brief=True))
            self.assertAlmostEqual(report["codex"]["total"]["known_credits"], 0.117, delta=1e-9)
            self.assertNotEqual(value["fleet_tokens"], 12 + 1000)

    def test_ccusage_warn_only(self):
        """36. Compare imported Claude totals at strict divergence boundaries without changing exits."""
        module = self.budget(); claude = {"known_usd": 1.0}; until = NOW
        self.assertIsNone(module.ccusage_check(None, claude, SINCE, until))
        for amount in (1.01, 1.05, 1 / 0.95):
            value = module.ccusage_check(amount, claude, SINCE, until)
            self.assertFalse(value["diverged"])
        far = module.ccusage_check(1.06, claude, SINCE, until)
        self.assertTrue(far["diverged"])
        self.assertEqual((far["since"], far["until"]), ("2026-09-15T00:00:00Z", "2026-09-22T12:00:00Z"))
        self.assertAlmostEqual(far["delta_usd"], 0.06, delta=1e-9)
        below_absolute = module.ccusage_check(0.109, {"known_usd": 0.1}, SINCE, until)
        self.assertFalse(below_absolute["diverged"])
        above_absolute = module.ccusage_check(0.111, {"known_usd": 0.1}, SINCE, until)
        self.assertTrue(above_absolute["diverged"])
        # Just over 5 percent by a real margin (5.006 percent), not by one float step.
        self.assertTrue(module.ccusage_check(1.0527, claude, SINCE, until)["diverged"])
        # Exactly $0.01 and exactly 5 percent is at both strict thresholds: not diverged.
        self.assertFalse(module.ccusage_check(0.2, {"known_usd": 0.19}, SINCE, until)["diverged"])
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "missing.jsonl")
            argv = ["--days", "1", "--now", NOW_TEXT, "--ledger", ledger, "--projects", os.path.join(tmp, "projects"),
                "--fleet-root", os.path.join(tmp, "fleets"), "--companion-state", os.path.join(tmp, "companion"),
                "--codex-sessions", os.path.join(tmp, "sessions"), "--ccusage-usd", "1.06", "--json"]
            output = io.StringIO()
            with mock.patch.object(module, "fleet_roots", return_value=[]), redirect_stdout(output):
                self.assertEqual(module.main(argv), 0)
            cross = json.loads(output.getvalue())["ccusage"]
            self.assertEqual((cross["since"], cross["until"]), ("2026-09-21T12:00:00Z", NOW_TEXT))
            self.assertIn("CCUSAGE_DIVERGED", json.loads(output.getvalue())["warnings"])
            output, error = io.StringIO(), io.StringIO()
            with mock.patch.object(module, "fleet_roots", return_value=[]), redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(module.main(argv[:-1]), 0)
            self.assertIn("ccusage cross-check 2026-09-21T12:00:00Z .. " + NOW_TEXT, output.getvalue())
            self.assertIn("warning: CCUSAGE_DIVERGED", output.getvalue())


class BudgetOutput(BudgetCase):
    def test_rate_assumption_checks_child_rates_with_an_assumption_free_parent(self):
        module = self.budget()
        table = module.load_budget_table()
        now = dt.datetime(2026, 10, 27, 12, tzinfo=UTC)
        parent = ledger_row(model="gpt-6-astra", started_at="2026-10-27T11:00:00Z")
        self.assertIsNone(module.price_attempt(parent, table)["rate"]["rate"]["assumption"])
        cases = (((), False), (("gpt-6-astra",), False), (("gpt-6-sol",), True),
                 (("gpt-6-luna",), True), (("gpt-6.1-sol",), True),
                 (("gpt-6-sol", "unknown-fixture-model"), True))
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "ledger.jsonl")
            args = self.report_args(module, tmp, ledger, now="2026-10-27T12:00:00Z")
            with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": tmp}), \
                    mock.patch.object(module, "fleet_roots", return_value=[]):
                for models, expected in cases:
                    with self.subTest(models=models):
                        children = [dict(model=model, usage=dict(USAGE), attributed=True) for model in models]
                        write_jsonl(ledger, [dict(parent, subagents=children)])
                        report = module.build_report(args, now=now)
                        self.assertEqual("RATE_ASSUMPTION" in report["warnings"], expected)

    def test_rate_assumption_follows_call_date(self):
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            table = budget_table()
            table["rates"]["claude"]["claude-test"]["2026-09-01"]["assumption"] = "old fixture"
            root = os.path.join(tmp, "projects")
            transcript(root, "p/s.jsonl", [claude_line("old", ts="2026-09-14T12:00:00Z",
                model="claude-test")])
            args = self.report_args(module, tmp, os.path.join(tmp, "empty-ledger.jsonl"))
            args.days = 10
            with mock.patch.object(module, "load_budget_table", return_value=table), \
                    mock.patch.object(module, "fleet_roots", return_value=[]):
                report = module.build_report(args, now=NOW)
            self.assertIn("RATE_ASSUMPTION", report["warnings"])

    def test_report_json_shape_and_empty_report(self):
        """37. Pin the report's exact empty shape, sorted arrays and finite JSON values."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            args = self.report_args(module, tmp, os.path.join(tmp, "missing.jsonl"))
            with mock.patch.object(module, "fleet_roots", return_value=[]):
                report = module.build_report(args, now=NOW)
        self.assertEqual(set(report), {"v", "generated_at", "since", "until", "days", "basis", "conversion",
            "codex", "claude", "sessions", "checks", "legacy", "live", "account", "ccusage", "warnings"})
        self.assertEqual(list(report), ["v", "generated_at", "since", "until", "days", "basis", "conversion",
            "codex", "claude", "sessions", "checks", "legacy", "live", "account", "ccusage", "warnings"])
        self.assertEqual(report["since"], "2026-09-15T12:00:00Z")
        self.assertEqual((report["v"], report["days"], report["basis"]), (1, 7, "codex-card-v1+dedup-4term-path-1h"))
        self.assertEqual(set(report["codex"]), {"total", "by_seat", "by_model", "by_seat_model", "task_cost_by_seat",
            "task_cost_by_seat_model", "unattributed", "unpriced", "invalid_rows", "containment"})
        self.assertEqual(set(report["codex"]["total"]), {"seat", "model", "attempts", "outcomes", "timeout_attempts",
            "attributed_attempts", "unattributed_attempts", "unpriced_attempts", "invalid_attempts", "tokens",
            "known_credits", "estimated_points", "complete"})
        self.assertEqual(set(report["codex"]["total"]["outcomes"]), {"solved", "escalated", "timed_out", "abandoned", "open"})
        self.assertEqual(set(report["claude"]), {"known_usd", "main_usd", "sub_usd", "fable_usd", "fable_share", "complete",
            "unpriced_calls", "read_errors", "malformed_lines", "invalid_usage_values", "invalid_timestamp_calls", "by_model"})
        self.assertEqual(set(report["sessions"]), {"n", "calls_median", "calls_max", "lines_median", "context_mean",
            "context_max", "compactions", "min_headroom", "model_breakdown", "latest"})
        self.assertEqual(report["sessions"]["compactions"], {"auto": 0, "manual": 0})
        self.assertIsNone(report["sessions"]["min_headroom"])
        self.assertEqual(set(report["checks"]), {"partial_output_ids", "other_conflicts", "cross_file_ids", "unkeyed", "cache_write_remainder"})
        self.assertEqual(set(report["legacy"]), {"fleet_rows", "fleet_tokens", "fleet_wall_s", "fleet_unknown_rows",
            "companion_jobs", "companion_tokens", "companion_wall_s", "companion_untokened", "read_errors", "malformed_rows"})
        self.assertEqual(report["codex"]["total"]["tokens"], {"input_tokens": 0, "cached_input_tokens": 0,
            "output_tokens": 0, "reasoning_output_tokens": 0, "cache_write_input_tokens": 0})
        self.assertEqual(report["warnings"], ["PROVISIONAL_CONVERSION"])
        json.dumps(report, allow_nan=False)
        rows = [ledger_row("f", "z", seat="z-seat", model="gpt-5.6-sol"),
                ledger_row("f", "a", seat="a-seat", model="gpt-6-sol"),
                ledger_row("f", "chain", attempt=1, model="gpt-6-sol", outcome="timed_out", stop_reason="timeout"),
                ledger_row("f", "chain", attempt=2, model="gpt-6-astra")]
        priced = module.codex_report(rows, budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        self.assertEqual([g["seat"] for g in priced["by_seat"]], ["a-seat", "build_bounded", "z-seat"])
        spend_keys = {"seat", "model", "attempts", "outcomes", "timeout_attempts", "attributed_attempts",
            "unattributed_attempts", "unpriced_attempts", "invalid_attempts", "tokens", "known_credits",
            "estimated_points", "complete"}
        task_keys = {"seat", "starting_model", "items", "solved_items", "abandoned_items", "open_items",
            "incomplete_items", "attempts", "timeout_attempts", "unknown_cost_attempts", "known_credits",
            "complete", "credits_per_solved"}
        self.assertEqual(set(priced["by_seat"][0]), spend_keys)
        self.assertEqual(set(priced["task_cost_by_seat_model"][0]), task_keys)
        chain = next(g for g in priced["task_cost_by_seat_model"] if g["seat"] == "build_bounded")
        self.assertEqual((chain["starting_model"], chain["attempts"], chain["solved_items"]), ("gpt-6-sol", 2, 1))
        self.assertAlmostEqual(chain["known_credits"], 0.702, delta=1e-9)

    def test_text_full_brief_and_json(self):
        """38. Keep the literal summary layout, requested lines and JSON stdout clean."""
        module = self.budget()
        with tempfile.TemporaryDirectory() as tmp:
            args = self.report_args(module, tmp, os.path.join(tmp, "missing.jsonl"))
            with mock.patch.object(module, "fleet_roots", return_value=[]): report = module.build_report(args, now=NOW)
        report["account"] = {"status": "ok", "reason": None, "email": "fixture@example.test",
            "auth_mode": "chatgpt", "plan": "plus", "default_org": "org", "org_count": 1,
            "api_key_present": True, "active_until": "2026-10-01"}
        report["live"] = {"status": "ok", "reason": None, "measured_at": NOW_TEXT, "plan": "test-plan",
            "window_days": 7, "used_percent": 12.5, "resets_at": "2026-09-25T12:00:00Z",
            "limit_reached": None, "remaining_points": 87.5, "days_left": 3, "pace_points": 29.1666666667}
        report["ccusage"] = {"since": report["since"], "until": report["until"], "ccusage_usd": 1.06,
            "computed_usd": 1, "delta_usd": 0.06, "diverged": True}
        text = module.format_report(report)
        self.assertEqual(text.splitlines()[0], "AGENT-BUDGET 7d [codex-card-v1+dedup-4term-path-1h]: claude $0.00 API-equiv (main $0.00 | subagents $0.00; split 0.0%/0.0%; fable-family n/a; complete=True) | codex 0.000 credits ~0.000 points; attempts 0; unattributed 0; unpriced 0; invalid 0")
        self.assertEqual(text.splitlines()[1],
            "  claude sessions 7d: 0 main | calls median 0 max 0 | lines median 0 | context/call mean 0 max 0 | compactions auto 0 manual 0 | min headroom unknown")
        self.assertIn("claude session models: none", text)
        self.assertIn("tokens-used basis; incomplete; excluded from credits", text)
        self.assertIn("codex account: fixture@example.test auth_mode=chatgpt plan=plus default_org=org orgs=1 api_key=yes active_until=2026-10-01 status=ok", text)
        self.assertIn("codex live: plan=test-plan window=7d used=12.5% resets=2026-09-25T12:00:00Z", text)
        self.assertIn("ccusage cross-check %s .. %s: claude $1.00 vs ccusage $1.06; delta $0.06" % (report["since"], report["until"]), text)
        brief = module.format_report(report, brief=True)
        self.assertNotIn("codex task cost", brief)
        self.assertIn("legacy codex:", brief)
        self.assertIn("codex account:", brief); self.assertIn("codex live:", brief); self.assertIn("ccusage cross-check", brief)

        detailed = module.codex_report([ledger_row()], budget_table(), SINCE, NOW, fleet_module=FH.load_fleet())
        report_with_detail = dict(report); report_with_detail["codex"] = detailed
        full_detail_text = module.format_report(report_with_detail)
        brief_detail_text = module.format_report(report_with_detail, brief=True)
        self.assertIn("codex task cost", full_detail_text)
        self.assertNotIn("codex task cost", brief_detail_text)

        unavailable_report = dict(report)
        unavailable_report["live"] = {"status": "unavailable", "reason": "protocol", "measured_at": NOW_TEXT,
            "plan": None, "window_days": None, "used_percent": None, "resets_at": None, "limit_reached": None,
            "remaining_points": None, "days_left": None, "pace_points": None}
        self.assertIn("codex live: unavailable (protocol)", module.format_report(unavailable_report))

        partial_report = dict(report)
        partial_report["account"] = {"status": "partial", "reason": "no_id_token", "email": None,
            "auth_mode": "chatgpt", "plan": None, "default_org": None, "org_count": None,
            "api_key_present": False, "active_until": None}
        self.assertIn("reason=no_id_token", module.format_report(partial_report))
        with tempfile.TemporaryDirectory() as tmp:
            args = self.report_args(module, tmp, os.path.join(tmp, "missing.jsonl"))
            output = io.StringIO()
            with mock.patch.object(module, "fleet_roots", return_value=[]), redirect_stdout(output):
                self.assertEqual(module.main(["--days", "7", "--now", NOW_TEXT, "--ledger", args.ledger,
                    "--projects", args.projects, "--fleet-root", args.fleet_root[0], "--companion-state",
                    args.companion_state, "--codex-sessions", args.codex_sessions, "--json", "--brief"]), 0)
            self.assertEqual(len(output.getvalue().splitlines()), 1)
            self.assertEqual(json.loads(output.getvalue())["v"], 1)

    def test_cli_modes_errors_and_exits(self):
        """39. Reject bad and incompatible CLI forms cleanly and preserve exits 0, 2 and 3."""
        module = self.budget(); kind = module._load_kind_module(); out, err = io.StringIO(), io.StringIO()
        bad_args = [["--check"], ["--check", "--kind", "build"], ["--days", "nan"],
                    ["--now", "2026-09-22T12:00:00"], ["--check", "--kind", "build", "--item-count", "0", "--brief"],
                    ["--estimate-credits", "1"], ["--meter-used-percent", "1", "--meter-resets-at", "2026-09-25T12:00:00Z", "--meter-reason", "fixture"],
                    ["--live-timeout", "inf"], ["--check", "--kind", "build", "--item-count", "0",
                    "--live-timeout", "0"]]
        for argv in bad_args:
            out.seek(0); out.truncate(); err.seek(0); err.truncate()
            with redirect_stdout(out), redirect_stderr(err): code = module.main(argv)
            self.assertEqual(code, 2); self.assertNotIn("Traceback", err.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "missing-ledger.jsonl")
            report = ["--days", "1", "--now", NOW_TEXT, "--ledger", ledger, "--projects", os.path.join(tmp, "projects"),
                "--fleet-root", os.path.join(tmp, "fleet"), "--companion-state", os.path.join(tmp, "companion"),
                "--codex-sessions", os.path.join(tmp, "sessions"), "--json"]
            with mock.patch.object(module, "fleet_roots", return_value=[]), \
                    mock.patch.object(module, "_load_kind_module", return_value=kind), \
                    mock.patch.object(kind, "resolve_kind", side_effect=AssertionError("report resolved a seat")), \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(module.main(report), 0)
            self.assertFalse(os.path.exists(ledger))
            out.seek(0); out.truncate(); err.seek(0); err.truncate()
            with mock.patch.object(module, "_load_kind_module", return_value=kind), \
                    mock.patch.object(kind, "resolve_kind", side_effect=kind.seat.SeatError(
                        "DISPATCH_REFUSED", "fixture")), \
                    redirect_stdout(out), redirect_stderr(err):
                refused = module.main(["--check", "--kind", "claude_only", "--item-count", "0", "--now", NOW_TEXT])
            self.assertEqual(refused, 2); self.assertIn("agent-budget: DISPATCH_REFUSED: fixture", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())
            self.assertEqual(out.getvalue(), "")

            out.seek(0); out.truncate(); err.seek(0); err.truncate()
            with mock.patch.object(module, "_load_kind_module", return_value=kind), \
                    mock.patch.object(kind, "resolve_kind", side_effect=kind.seat.SeatError(
                        "DISPATCH_REFUSED", "fixture")), \
                    redirect_stdout(out), redirect_stderr(err):
                refused_json = module.main(["--check", "--kind", "claude_only", "--item-count", "0",
                    "--now", NOW_TEXT, "--json"])
            self.assertEqual(refused_json, 2)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["v"], 1)
            self.assertEqual(payload["error"]["exit_code"], 2)
            self.assertTrue(payload["error"]["code"]); self.assertTrue(payload["error"]["message"])

            history_rows = [ledger_row("history", "item-%d" % i, seat="build", model="gpt-6-luna",
                usage={"input_tokens": 58400000, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
                       "output_tokens": 0, "reasoning_output_tokens": 0}) for i in range(3)]
            check_ledger = write_jsonl(os.path.join(tmp, "check-ledger.jsonl"), history_rows)
            live_reading = {"status": "ok", "reason": None, "measured_at": NOW_TEXT, "plan": "test-plan",
                "window_days": 7, "used_percent": 92, "resets_at": (NOW + dt.timedelta(days=4)).isoformat().replace("+00:00", "Z"),
                "limit_reached": None, "remaining_points": None, "days_left": None, "pace_points": None}
            out.seek(0); out.truncate(); err.seek(0); err.truncate()
            with mock.patch.object(module, "_load_kind_module", return_value=kind), \
                    mock.patch.object(kind, "resolve_kind", return_value={"kind": "build", "model_id": "gpt-6-luna", "effort": "xhigh"}), \
                    mock.patch.object(module, "codex_live", return_value=live_reading), \
                    redirect_stdout(out), redirect_stderr(err):
                exceeded = module.main(["--check", "--kind", "build", "--item-count", "5",
                    "--now", NOW_TEXT, "--ledger", check_ledger, "--json"])
            self.assertEqual(exceeded, 3)

    def test_no_duplicate_core(self):
        """40. Spy on shared fold."""
        module = self.budget(); fleet = FH.load_fleet(); seat = module._load_seat_module()
        with mock.patch.object(seat, "load_table", wraps=seat.load_table) as load_table:
            try: module.load_budget_table()
            except module.BudgetError: pass
        load_table.assert_called_once_with(path=None)
        with mock.patch.object(fleet, "check_usage", wraps=fleet.check_usage) as check:
            module.price_attempt(ledger_row(), budget_table(), fleet_module=fleet)
        check.assert_called_once()
        with tempfile.TemporaryDirectory() as tmp:
            path = write_jsonl(os.path.join(tmp, "ledger.jsonl"), [ledger_row()])
            args = self.report_args(module, tmp, path)
            with mock.patch.object(module, "_load_fleet_module", return_value=fleet), \
                    mock.patch.object(fleet, "fold_ledger", wraps=fleet.fold_ledger) as fold, \
                    mock.patch.object(module, "fleet_roots", return_value=[]):
                try: module.build_report(args, now=NOW)
                except module.BudgetError: pass
            fold.assert_called_once_with(path, with_started_at=True)

def stamp(seconds):
    return (NOW + dt.timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")

class BudgetMeterCache(BudgetCase):
    """The cached live reading used after a transient live failure (meter fallback)."""
    history, meter, checked = BudgetPreflight.history, BudgetPreflight.meter, BudgetPreflight.checked
    UNAVAILABLE = {"status": "unavailable", "reason": "protocol", "measured_at": NOW_TEXT, "plan": None,
        "window_days": None, "used_percent": None, "resets_at": None, "limit_reached": None,
        "remaining_points": None, "days_left": None, "pace_points": None}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.codex_home = os.path.join(tmp.name, "codex-home")
        FH.write_codex_auth(self.codex_home)
        guard = mock.patch.dict(os.environ, {"OKIT_STATE_DIR": tmp.name, "PYTHONDONTWRITEBYTECODE": "1",
                                             "CODEX_HOME": self.codex_home})
        guard.start()
        self.addCleanup(guard.stop)
        self.dir = tmp.name

    def wall(self, module, at=NOW):
        """Pin the wall clock that a cache write compares the check instant against."""
        real = module._now
        return mock.patch.object(module, "_now",
                                 side_effect=lambda value=None: real(at if value is None else value))

    def cache_file(self):
        return os.path.join(self.dir, "meter-live.json")

    ACCOUNT = {"email": "fixture@example.test", "plan": "plus"}

    def write_cache(self, live, v=1, account=ACCOUNT):
        with open(self.cache_file(), "w", encoding="utf-8") as handle:
            json.dump({"v": v, "account": account, "live": live}, handle)

    def aged(self, seconds, used=0, days=4, **changes):
        """A real codex_live reading measured `seconds` before NOW."""
        return self.meter(used, days, **dict({"measured_at": stamp(-seconds)}, **changes))

    def fallback(self, module, reason="protocol", wall=NOW, **options):
        with self.wall(module, wall):
            return self.checked(module, live=dict(self.UNAVAILABLE, reason=reason), directory=self.dir,
                                **options)

    def log(self, result, now=NOW_TEXT):
        with open(os.path.join(self.dir, "preflight.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"v": 1, "fleet": "fixture", "now": now, "preflight": result}) + "\n")

    def test_live_reading_written_to_cache(self):
        """48. A live-ok reading near the wall clock is written atomically; anything else is not."""
        module = self.budget(); live = self.meter(0, 4)
        with self.wall(module):
            result = self.checked(module, live=live, directory=self.dir)
        self.assertEqual((result["decision"], result["warnings"]), ("allow", []))
        with open(self.cache_file(), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"v": 1, "account": self.ACCOUNT, "live": live})
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".meter-live-")], [])
        before = Path(self.cache_file()).read_bytes()
        with self.wall(module):
            self.fallback(module)
            self.checked(module, live=self.meter(True, 4), directory=self.dir)
        self.assertEqual(Path(self.cache_file()).read_bytes(), before)
        # A --now replay away from the wall clock never writes; skew up to 300 s still does.
        os.remove(self.cache_file())
        self.checked(module, live=live, directory=self.dir)
        with self.wall(module, NOW + dt.timedelta(seconds=301)):
            self.checked(module, live=live, directory=self.dir)
        self.assertFalse(os.path.exists(self.cache_file()))
        with self.wall(module, NOW - dt.timedelta(seconds=300)):
            self.checked(module, live=live, directory=self.dir)
        self.assertTrue(os.path.exists(self.cache_file()))
        # An older measurement never replaces a newer one.
        newer = self.meter(5, 4, measured_at=stamp(60))
        self.write_cache(newer)
        with self.wall(module):
            self.checked(module, live=live, directory=self.dir)
        with open(self.cache_file(), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["live"], newer)
        # A missing ledger directory is created; a failed write warns and keeps the decision.
        nested = os.path.join(self.dir, "fresh", "ledgers")
        with self.wall(module):
            self.checked(module, live=live, directory=nested)
        self.assertTrue(os.path.isfile(os.path.join(nested, "meter-live.json")))
        blocked = os.path.join(self.dir, "blocked")
        os.makedirs(os.path.join(blocked, "meter-live.json", "child"))
        with self.wall(module):
            failed = self.checked(module, live=live, directory=blocked)
        self.assertEqual((failed["decision"], failed["exit_code"], failed["warnings"]),
                         ("allow", 0, ["METER_CACHE_UNWRITTEN"]))
        self.assertEqual(sorted(os.listdir(blocked)), ["meter-live.json"])
        self.assertIn("agent-budget: warning: METER_CACHE_UNWRITTEN", module.format_preflight(failed))
        # The session-start report writes it right after its live read, and only with --live.
        os.remove(self.cache_file())
        ledger = write_jsonl(os.path.join(self.dir, "codex.jsonl"), [])
        args = self.report_args(module, self.dir, ledger)
        with self.wall(module), mock.patch.object(module, "codex_live", return_value=live) as read, \
                mock.patch.object(module, "fleet_roots", return_value=[]):
            report = module.build_report(args, now=NOW)
            read.assert_not_called()
            self.assertFalse(os.path.exists(self.cache_file()))
            args.live = True
            report = module.build_report(args, now=NOW)
        self.assertEqual(report["live"], live)
        with open(self.cache_file(), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["live"], live)
        args.ledger = os.path.join(blocked, "codex.jsonl")
        with self.wall(module), mock.patch.object(module, "codex_live", return_value=live), \
                mock.patch.object(module, "fleet_roots", return_value=[]):
            self.assertIn("METER_CACHE_UNWRITTEN", module.build_report(args, now=NOW)["warnings"])

    def test_cache_freshness_and_transient_reasons(self):
        """49. Use a cache aged -300 s to 7,200 s only after a timeout or protocol failure."""
        module = self.budget()
        for seconds, used in ((7200, True), (7201, False), (-300, True), (-301, False), (0, True)):
            self.write_cache(self.aged(seconds))
            result = self.fallback(module)
            expected = ("allow", "WITHIN_WINDOW", 0, "cached") if used else \
                ("unavailable", "METER_UNAVAILABLE", 2, None)
            got = (result["decision"], result["reason"], result["exit_code"], result["meter_source"])
            self.assertEqual(got, expected, seconds)
        # A reset that passed after the reading (a window rollover) is refused: still the operator's path.
        self.write_cache(self.aged(3600, resets_at=stamp(-60)))
        self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE")
        broken = [self.aged(60, status="unavailable"), self.aged(60, used_percent=True),
                  self.aged(60, measured_at="2026-09-22T11:59:00"), self.aged(60, measured_at=1790078340),
                  self.aged(60, used_percent=101), "not a reading"]
        for live in broken:
            self.write_cache(live)
            result = self.fallback(module)
            self.assertEqual((result["decision"], result["reason"]),
                             ("unavailable", "METER_UNAVAILABLE"), live)
        self.write_cache(self.aged(60), v=2)
        self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE")
        for text in ("{bad", "null", "[]", ""):
            Path(self.cache_file()).write_text(text, encoding="utf-8")
            self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE", text)
        os.remove(self.cache_file())
        self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE")
        os.mkdir(self.cache_file())
        self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE")
        os.rmdir(self.cache_file())
        # A plan, account or reset change is not transient: the cache could belong to another meter.
        self.write_cache(self.aged(60))
        for reason in ("timeout", "protocol"):
            self.assertEqual(self.fallback(module, reason)["meter_source"], "cached")
        for reason in ("not_found", "rpc_error", "not_weekly", "invalid_meter", "stale_reset", None):
            result = self.fallback(module, reason)
            self.assertEqual((result["decision"], result["reason"]),
                             ("unavailable", "METER_UNAVAILABLE"), reason)

    def test_cache_precedence_and_floor(self):
        """50. Live and operator readings win without reading the cache; the log floor still binds."""
        module = self.budget()
        self.write_cache(self.aged(60, used=0))
        op = {"meter_used_percent": 92, "meter_resets_at": "2026-09-26T12:00:00Z", "meter_reason": "display"}
        with mock.patch.object(module, "load_meter_cache", side_effect=AssertionError) as loader:
            live = self.checked(module, live=self.meter(92, 4), directory=self.dir)
            operator = self.fallback(module, **op)
            loader.assert_not_called()
        self.assertEqual((live["meter_source"], live["decision"]), ("live", "refuse"))
        self.assertEqual((operator["meter_source"], operator["decision"]), ("operator", "refuse"))
        for used, expected in ((95, ("refuse", "WINDOW_EXCEEDED", 3)), (70, ("warn", "ABOVE_PACE", 0)),
                               (50, ("allow", "WITHIN_WINDOW", 0))):
            self.write_cache(self.aged(60, used=used))
            result = self.fallback(module)
            self.assertEqual((result["decision"], result["reason"], result["exit_code"]), expected, used)
        self.write_cache(self.aged(60, used=90))
        reading = {"status": "ok", "used_percent": 95, "resets_at": "2026-09-26T12:00:00Z"}
        self.log({"decision": "allow", "estimate_points": 0, "live": reading, "operator_meter": None},
                 stamp(-3600))
        below = self.fallback(module)
        self.assertEqual((below["decision"], below["reason"], below["exit_code"], below["meter_source"]),
                         ("unavailable", "CACHE_BELOW_RECORD", 2, "cached"))
        self.assertEqual(below["floor"]["used_percent"], 95)
        self.assertIn("floor=95% at 2026-09-22T11:00:00Z (live)", module.format_preflight(below))
        # A row decided from the cache never moves the floor's live epoch.
        os.remove(os.path.join(self.dir, "preflight.jsonl"))
        self.write_cache(self.aged(60, used=10))
        cached = self.fallback(module)
        self.log(cached, stamp(10))
        floor_path = os.path.join(self.dir, "preflight.jsonl")
        self.assertIsNone(module.read_preflight_floor(floor_path, dt.datetime(2026, 9, 26, 12, tzinfo=UTC)))

    def test_cached_allows_count_pending_spend(self):
        """51. Approved spend logged since the reading is taken off it: one allow, then a refusal."""
        module = self.budget()
        options = {"item_count": 1, "estimate_credits": 803, "estimate_reason": "fixture"}
        self.write_cache(self.aged(600, used=80, days=1))
        # Rows older than the reading less the 2 h age limit, and rows that approved nothing, are not
        # pending spend.
        self.log({"decision": "allow", "estimate_points": 50}, stamp(-600 - 7201))
        for decision in ("refuse", "unavailable", "estimate_required", "error"):
            self.log({"decision": decision, "estimate_points": 50}, stamp(-60))
        self.log({"decision": "allow", "estimate_points": True}, stamp(-60))
        first = self.fallback(module, **options)
        self.assertEqual((first["decision"], first["exit_code"], first["cached_meter"]["pending_points"]),
                         ("allow", 0, 0))
        self.assertAlmostEqual(first["cached_meter"]["remaining_points"], 20, delta=1e-9)
        self.log(first)
        second = self.fallback(module, **options)
        self.assertEqual((second["decision"], second["reason"], second["exit_code"]),
                         ("refuse", "WINDOW_EXCEEDED", 3))
        self.assertAlmostEqual(second["cached_meter"]["pending_points"], 11, delta=1e-9)
        self.assertAlmostEqual(second["cached_meter"]["remaining_points"], 9, delta=1e-9)
        self.assertIn("pending=11.000", module.format_preflight(second))
        # A warn approves spend too, and the row at the window's edge counts.
        self.log({"decision": "warn", "estimate_points": 9}, stamp(-600 - 7200))
        self.assertEqual(self.fallback(module, **options)["cached_meter"]["remaining_points"], 0)
        # An unreadable log cannot be counted, so the check fails closed.
        os.remove(os.path.join(self.dir, "preflight.jsonl"))
        os.mkdir(os.path.join(self.dir, "preflight.jsonl"))
        self.assertEqual(self.fallback(module, **options)["decision"], "error")

    def test_corrupt_log_row_fails_closed_when_cache_in_use(self):
        """A torn or unparseable preflight row cannot be counted, so the cached check errors, not allows."""
        module = self.budget()
        options = {"item_count": 1, "estimate_credits": 803, "estimate_reason": "fixture"}
        good = {"v": 1, "fleet": "fixture", "now": NOW_TEXT,
                "preflight": {"decision": "allow", "estimate_points": 1}}
        rows = {"truncated json": '{"v": 1, "fleet": "fixt',
                "missing now": json.dumps({"v": 1, "preflight": good["preflight"]}),
                "naive now": json.dumps(dict(good, now="2026-09-26T12:00:00"))}
        for name, row in rows.items():
            with self.subTest(name):
                self.write_cache(self.aged(60, used=10))
                path = os.path.join(self.dir, "preflight.jsonl")
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("\n" + json.dumps(good) + "\n" + row + "\n")
                result = self.fallback(module, **options)
                self.assertEqual((result["decision"], result["exit_code"]), ("error", 2))
        # Blank lines alone are still skipped.
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n\n" + json.dumps(good) + "\n\n")
        self.assertEqual(self.fallback(module, **options)["decision"], "allow")

    def test_cached_decision_output(self):
        """52. Label the cached meter and its age first; suppress the meter hint when a cache is fresh."""
        module = self.budget()
        self.write_cache(self.aged(1830, used=20))
        result = self.fallback(module)
        text = module.format_preflight(result); first = text.splitlines()[0]
        self.assertIn("meter=cached age=30m; remaining=80.000 points; pace=20.000 points/day", first)
        self.assertIn("meter used=20%% reset=2026-09-26T12:00:00Z days_left=4.000 cached_at=%s pending=0.000"
                      % stamp(-1830), text)
        self.assertIn("agent-budget: warning: METER_CACHED", text)
        self.assertEqual(result["warnings"], ["METER_CACHED"])
        self.assertEqual(result["cached_meter"]["age_seconds"], 1830)
        live = self.checked(module, live=self.meter(20, 4), directory=self.dir)
        self.assertNotIn("age=", module.format_preflight(live).splitlines()[0])
        self.assertIsNone(live["cached_meter"])
        needed = self.fallback(module, rows=[])
        self.assertEqual(needed["decision"], "estimate_required")
        self.assertEqual(needed["message"],
                         "history insufficient; pass --estimate-credits and --estimate-reason")
        os.remove(self.cache_file())
        self.assertIn("live meter unavailable", self.fallback(module, rows=[])["message"])
        self.assertIsNone(module._error_preflight(ValueError())["cached_meter"])
        skip = module.check_fanout("build_bounded", {"model_id": "gpt-6-sol"}, 0, now=NOW)
        self.assertIsNone(skip["cached_meter"])

    def test_refresh_keeps_running_spend_pending(self):
        """54. A refresh after an approval keeps that fleet's spend pending: A at T0, refresh, B refuses."""
        module = self.budget()
        options = {"item_count": 1, "estimate_credits": 803, "estimate_reason": "fixture"}
        # A is approved at T0 = NOW - 30 m and is still running when the meter is read again.
        self.log({"decision": "allow", "estimate_points": 11}, stamp(-1800))
        # The refresh at T0 + 10 m (a live-ok check or a --live report) moves measured_at past A.
        self.write_cache(self.aged(1200, used=80, days=1))
        # At T0 + 30 m the live read fails transiently; A's 11 points still come off the 20 left.
        second = self.fallback(module, **options)
        self.assertEqual((second["decision"], second["reason"], second["exit_code"]),
                         ("refuse", "WINDOW_EXCEEDED", 3))
        self.assertAlmostEqual(second["cached_meter"]["pending_points"], 11, delta=1e-9)

    def test_cache_refused_away_from_wall_clock(self):
        """55. A --now replay more than 300 s from the wall clock cannot make a stale reading look fresh."""
        module = self.budget()
        self.write_cache(self.aged(60))
        for offset, source in ((300, "cached"), (-300, "cached"), (301, None), (-301, None)):
            result = self.fallback(module, wall=NOW + dt.timedelta(seconds=offset))
            self.assertEqual(result["meter_source"], source, offset)
        with self.wall(module, NOW + dt.timedelta(days=1)):
            self.assertIsNone(module.load_meter_cache(os.path.join(self.dir, "ledger.jsonl"), NOW))

    def test_cache_tied_to_codex_account(self):
        """56. The cache holds the login's email and plan; another login, or none, cannot use it."""
        module = self.budget()
        live = self.meter(0, 4)
        with self.wall(module):
            self.checked(module, live=live, directory=self.dir)
        with open(self.cache_file(), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["account"], self.ACCOUNT)
        self.assertEqual(self.fallback(module)["meter_source"], "cached")
        for email, plan in (("other@example.test", "plus"), ("fixture@example.test", "pro")):
            FH.write_codex_auth(self.codex_home, email, plan)
            self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE", (email, plan))
        FH.write_codex_auth(self.codex_home)
        for account in (None, {"email": "fixture@example.test"}, {"email": None, "plan": "plus"}):
            self.write_cache(self.aged(60), account=account)
            self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE", account)
        # With no login to read, nothing is written and no cache is used (fail closed).
        os.remove(os.path.join(self.codex_home, "auth.json"))
        self.write_cache(self.aged(60))
        self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE")
        self.write_cache(self.aged(60), account=None)
        self.assertEqual(self.fallback(module)["reason"], "METER_UNAVAILABLE")
        os.remove(self.cache_file())
        with self.wall(module):
            self.assertEqual(self.checked(module, live=live, directory=self.dir)["warnings"], [])
        self.assertFalse(os.path.exists(self.cache_file()))

    def test_pending_spend_lowers_cached_pace(self):
        """57. Pending spend lowers the cached pace too: 7 points warn only against the reduced pace."""
        module = self.budget()
        options = {"item_count": 1, "estimate_credits": 511, "estimate_reason": "fixture"}
        self.write_cache(self.aged(60, used=80, days=2))
        clear = self.fallback(module, **options)
        self.assertEqual((clear["decision"], clear["reason"]), ("allow", "WITHIN_WINDOW"))
        self.log({"decision": "allow", "estimate_points": 10}, stamp(-30))
        result = self.fallback(module, **options)
        self.assertEqual((result["decision"], result["reason"], result["exit_code"]), ("warn", "ABOVE_PACE", 0))
        self.assertAlmostEqual(result["cached_meter"]["remaining_points"], 10, delta=1e-9)
        self.assertAlmostEqual(result["cached_meter"]["pace_points"], 5, delta=1e-9)
