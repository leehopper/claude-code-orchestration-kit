"""bin/reconcile: fill unattributed ledger rows from Codex rollouts, close stale open
rows, delete the rollouts of attributed rows.

The ledger, the rollouts
and the sessions tree are all synthesized from Python literals under a tempfile
directory; nothing named like a ledger or a rollout is written inside the
repository tree, and no real ~/.codex/sessions is ever read.
"""
import datetime
import json
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stderr

import fleet_helpers as H
from test_codex_fleet import FleetCase, THREAD, THREAD_B, USAGE, clean_stream

T_TIMEOUT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
T_SOLVED = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
T_UNKNOWN = "cccccccc-3333-4333-8333-cccccccccccc"
T_OPEN = "dddddddd-4444-4444-8444-dddddddddddd"

FIVE = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
        "output_tokens", "reasoning_output_tokens")


def totals(scale, total):
    """One cumulative usage record: the five fields plus the total_tokens that
    reconcile drops."""
    record = {name: (index + 1) * scale for index, name in enumerate(FIVE)}
    record["total_tokens"] = total
    return record


def five_of(record):
    return {name: record[name] for name in FIVE}


FIRST = totals(10, 150)
LAST = totals(100, 1500)
SOLVED_USAGE = five_of(totals(7, 105))


def iso(delta_hours=0.0):
    when = datetime.datetime.now(datetime.timezone.utc) - \
        datetime.timedelta(hours=delta_hours)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def row(item, attempt=1, fleet="f1", **over):
    out = {
        "v": 1, "ts": iso(2), "started_at": "2026-09-22T08:00:00Z",
        "attempt_id": "%s/%s/%d" % (fleet, item, attempt),
        "fleet": fleet, "item": item, "attempt": attempt,
        "seat": "build_bounded", "model": "gpt-5.6-luna", "effort": "xhigh",
        "escalated": False, "escalation_on": None, "escalation_reason": None,
        "thread_id": None, "cwd": "/tmp/work", "timeout_s": 1200,
        "outcome": "abandoned", "stop_reason": "timeout",
        "usage": None, "usage_source": None, "attributed": False,
        "wall_s": 1.5, "exit_code": None,
    }
    out.update(over)
    return out


class ReconcileCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "okit-state")
        self.ledger = os.path.join(self.state, "ledgers", "codex.jsonl")
        os.makedirs(os.path.dirname(self.ledger))
        # A nested sessions tree, so the lookup has to walk it.
        self.sessions = os.path.join(self.tmp.name, "codex-sessions")
        self.day = os.path.join(self.sessions, "2026", "09", "22")
        os.makedirs(self.day)
        self.stub_dir = os.path.join(self.tmp.name, "stub-bin")
        H.make_stub(self.stub_dir)
        self.records = os.path.join(self.tmp.name, "records")

    def write_ledger(self, rows):
        with open(self.ledger, "w", encoding="utf-8") as handle:
            for item in rows:
                handle.write(json.dumps(item) + "\n")

    def rollout(self, thread_id, records, kind="token_usage_record"):
        return H.write_rollout(self.day, thread_id, records, kind)

    def env(self):
        return H.make_env(self.stub_dir, self.state, HOME=self.tmp.name,
                          STUB_SESSIONS_DIR=self.sessions, STUB_RECORD_DIR=self.records)

    def run_reconcile(self, extra=()):
        args = ["--ledger", self.ledger, "--sessions", self.sessions, *extra]
        return H.run_reconcile(args, self.env())

    def summary(self, extra=()):
        proc = self.run_reconcile(extra)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def folded(self):
        return H.folded(self.ledger)


class MainPass(ReconcileCase):
    """One unattributed timed-out row, one already attributed solved row, and a
    rollout the ledger does not know."""

    def setUp(self):
        super().setUp()
        self.write_ledger([
            row("a", thread_id=T_TIMEOUT, outcome="abandoned",
                stop_reason="timeout"),
            row("b", thread_id=T_SOLVED, outcome="solved", stop_reason="completed",
                usage=dict(SOLVED_USAGE), usage_source="turn.completed",
                attributed=True),
        ])
        self.timeout_rollout = self.rollout(T_TIMEOUT, [FIRST, LAST])
        self.solved_rollout = self.rollout(T_SOLVED, [totals(7, 105)])
        self.unknown_rollout = self.rollout(T_UNKNOWN, [FIRST])

    def test_the_unattributed_row_is_filled_from_the_last_record(self):
        self.summary()
        filled = self.folded()["f1/a/1"]
        self.assertEqual(filled["usage"], five_of(LAST))
        self.assertNotIn("total_tokens", filled["usage"])
        self.assertEqual(filled["usage_source"], "rollout")
        self.assertTrue(filled["attributed"])

    def test_filling_appends_rather_than_rewriting(self):
        self.summary()
        raw = [r for r in H.read_ledger(self.ledger) if r["attempt_id"] == "f1/a/1"]
        self.assertEqual(len(raw), 2)
        self.assertFalse(raw[0]["attributed"])
        self.assertTrue(raw[1]["attributed"])
        self.assertNotEqual(raw[1]["ts"], raw[0]["ts"])

    def test_known_rollouts_are_deleted_and_the_unknown_one_is_not(self):
        self.summary()
        self.assertFalse(os.path.exists(self.timeout_rollout))
        self.assertFalse(os.path.exists(self.solved_rollout))
        self.assertTrue(os.path.exists(self.unknown_rollout))

    def test_deletes_finish_with_an_open_stdin(self):
        # The stub, like codex, waits on an open stdin; reconcile must not hand it one.
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, write_end)
        args = ["--ledger", self.ledger, "--sessions", self.sessions]
        proc = subprocess.run([sys.executable, H.RECONCILE_BIN, *args], cwd=H.ROOT, env=self.env(),
                              stdin=read_end, capture_output=True, text=True, timeout=30)
        os.close(read_end)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(self.solved_rollout))

    def test_the_summary_counts(self):
        summary = self.summary()
        self.assertEqual(summary["scanned"], 2)
        self.assertEqual(summary["stale_closed"], 0)
        self.assertEqual(summary["filled"], 1)
        self.assertEqual(summary["missing"], 0)
        self.assertEqual(summary["unrecoverable"], 0)
        self.assertEqual(summary["deleted"], 2)

    def test_dry_run_changes_nothing_on_disk(self):
        with open(self.ledger, "rb") as handle:
            before = handle.read()
        summary = self.summary(["--dry-run"])
        with open(self.ledger, "rb") as handle:
            self.assertEqual(handle.read(), before)
        self.assertTrue(os.path.exists(self.timeout_rollout))
        self.assertTrue(os.path.exists(self.solved_rollout))
        self.assertTrue(os.path.exists(self.unknown_rollout))
        self.assertEqual(summary["filled"], 1)
        self.assertEqual(summary["deleted"], 2)

    def test_keep_fills_and_deletes_nothing(self):
        summary = self.summary(["--keep"])
        self.assertTrue(self.folded()["f1/a/1"]["attributed"])
        self.assertTrue(os.path.exists(self.timeout_rollout))
        self.assertTrue(os.path.exists(self.solved_rollout))
        self.assertEqual(summary["filled"], 1)
        self.assertEqual(summary["deleted"], 0)

    def test_a_rollout_from_the_last_week_is_kept_for_resume(self):
        recent = iso(24)
        self.write_ledger([row("a", thread_id=T_TIMEOUT, started_at=recent)])
        path = self.rollout(T_TIMEOUT, [SOLVED_USAGE])
        summary = self.summary()
        self.assertEqual(summary["deleted"], 0)
        self.assertTrue(os.path.exists(path), "a resumable rollout was deleted")

    def test_reconcile_preserves_started_at(self):
        """51. A correction keeps its rate date and remains in its start-time week."""
        usage = {"input_tokens": 1000, "cached_input_tokens": 200,
                 "cache_write_input_tokens": 100, "output_tokens": 300,
                 "reasoning_output_tokens": 250, "total_tokens": 1500}
        started = "2026-09-21T23:59:59Z"
        self.write_ledger([row("a", thread_id=T_TIMEOUT, ts="2026-09-22T01:00:00Z",
                               started_at=started, model="gpt-6-sol")])
        self.rollout(T_TIMEOUT, [usage])
        H.load_reconcile().reconcile(
            self.ledger, self.sessions, 24, False, False,
            datetime.datetime.fromisoformat("2026-09-22T02:00:00+00:00"))
        corrected = self.folded()["f1/a/1"]
        self.assertEqual(corrected["started_at"], started)
        budget = H.load_budget()
        rate = {"input": 100, "cached_input": 10, "output": 500,
                "source": "literal test rate", "assumption": None}
        table = budget.load_budget_table()
        table["rates"]["codex"]["gpt-6-sol"] = {
            "2026-09-21": rate,
            "2026-09-22": dict(rate, input=1, cached_input=1, output=1)}
        fleet = H.load_fleet()
        priced = budget.price_attempt(corrected, table, fleet_module=fleet)
        self.assertEqual(priced["rate"]["effective_from"], "2026-09-21")
        self.assertAlmostEqual(priced["credits"], 0.232)
        since = datetime.datetime.fromisoformat("2026-09-21T23:00:00+00:00")
        now = datetime.datetime.fromisoformat("2026-09-22T02:00:00+00:00")
        report = budget.codex_report([dict(corrected, ts="2026-09-23T00:00:00Z")], table, since, now,
                                     fleet_module=fleet)
        self.assertEqual(report["total"]["attempts"], 1)


class ResumedThreads(ReconcileCase):
    def attempts(self, legacy=False):
        first = dict(SOLVED_USAGE, input_tokens=61954, cached_input_tokens=40832, output_tokens=145)
        total = dict(first, input_tokens=82793, cached_input_tokens=61440, output_tokens=169)
        initial = row("a", thread_id=T_TIMEOUT, usage=first, usage_source="turn.completed",
                      attributed=True, outcome="solved")
        if not legacy:
            initial["thread_usage"] = first
        return initial, row("a", 2, thread_id=T_TIMEOUT), total

    def test_rollout_total_fills_only_the_resumed_attempt_delta(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                first, second, total = self.attempts(legacy)
                self.write_ledger([first, second])
                self.rollout(T_TIMEOUT, [first["usage"], total])
                summary = self.summary(["--keep"])
                filled = self.folded()["f1/a/2"]
                self.assertEqual(summary["filled"], 1)
                self.assertEqual(filled["usage"], dict.fromkeys(FIVE, 0) |
                                 {"input_tokens": 20839, "cached_input_tokens": 20608,
                                  "output_tokens": 24})
                self.assertEqual(filled["thread_usage"], total)
                self.assertEqual(self.folded()["f1/a/1"], first)
                self.assertEqual(self.summary(["--keep"])["filled"], 0)

    def test_recent_resume_keeps_the_rollout_even_when_the_first_attempt_is_old(self):
        first, second, total = self.attempts()
        self.write_ledger([first, dict(second, started_at=iso(1))])
        path = self.rollout(T_TIMEOUT, [total])
        summary = self.summary()
        self.assertEqual(summary["filled"], 1)
        self.assertEqual(summary["deleted"], 0)
        self.assertTrue(os.path.exists(path))

    def test_recent_open_resume_protects_an_old_attributed_threads_rollout(self):
        first, second, total = self.attempts()
        self.write_ledger([first, dict(second, started_at=iso(1), ts=iso(1), outcome=None)])
        path = self.rollout(T_TIMEOUT, [total])
        self.assertEqual(self.summary()["deleted"], 0)
        self.assertTrue(os.path.exists(path))

    def test_old_shared_rollout_is_counted_and_deleted_once(self):
        first, second, total = self.attempts()
        self.write_ledger([first, second])
        path = self.rollout(T_TIMEOUT, [total])
        self.assertEqual(self.summary(["--dry-run"])["deleted"], 1)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.summary()["deleted"], 1)
        self.assertFalse(os.path.exists(path))

    def test_missing_earlier_boundary_is_not_filled_with_the_final_thread_total(self):
        first, second, total = self.attempts()
        first.update(attributed=False, usage=None)
        first.pop("thread_usage")
        self.write_ledger([first, second])
        path = self.rollout(T_TIMEOUT, [total])
        summary = self.summary()
        self.assertEqual(summary["unrecoverable"], 1)
        self.assertEqual(summary["deleted"], 0)
        self.assertEqual(self.folded()["f1/a/1"], first)
        self.assertTrue(os.path.exists(path))

    def test_decreasing_rollout_total_is_unrecoverable(self):
        first, second, total = self.attempts()
        total["input_tokens"] = 1
        self.write_ledger([first, second])
        path = self.rollout(T_TIMEOUT, [total])
        summary = self.summary()
        self.assertEqual(summary["unrecoverable"], 1)
        self.assertIsNone(self.folded()["f1/a/2"]["usage"])
        self.assertTrue(os.path.exists(path))


class RolloutShapes(ReconcileCase):
    def test_an_event_msg_token_count_line_is_read(self):
        self.write_ledger([row("a", thread_id=T_TIMEOUT)])
        self.rollout(T_TIMEOUT, [FIRST, LAST], kind="event_msg")
        summary = self.summary()
        self.assertEqual(summary["filled"], 1)
        self.assertEqual(self.folded()["f1/a/1"]["usage"], five_of(LAST))
        self.assertEqual(self.folded()["f1/a/1"]["usage_source"], "rollout")

    def test_a_rollout_without_a_usage_record_is_unrecoverable(self):
        self.write_ledger([row("a", thread_id=T_TIMEOUT)])
        path = self.rollout(T_TIMEOUT, [])
        summary = self.summary()
        self.assertEqual(summary["unrecoverable"], 1)
        self.assertEqual(summary["filled"], 0)
        self.assertEqual(summary["deleted"], 0)
        self.assertFalse(self.folded()["f1/a/1"]["attributed"])
        self.assertIsNone(self.folded()["f1/a/1"]["usage"])
        self.assertTrue(os.path.exists(path), "the evidence was deleted")

    def test_a_missing_rollout_is_reported(self):
        self.write_ledger([row("a", thread_id=T_TIMEOUT)])
        summary = self.summary()
        self.assertEqual(summary["missing"], 1)
        self.assertEqual(summary["filled"], 0)
        self.assertFalse(self.folded()["f1/a/1"]["attributed"])

    def test_find_rollout_matches_the_uuid_suffix_anywhere_under_sessions(self):
        module = H.load_reconcile()
        path = self.rollout(T_TIMEOUT, [LAST])
        self.assertEqual(module.find_rollout(self.sessions, T_TIMEOUT), path)
        self.assertIsNone(module.find_rollout(self.sessions, T_UNKNOWN))

    def test_last_usage_prefers_the_last_record_in_the_file(self):
        module = H.load_reconcile()
        path = self.rollout(T_TIMEOUT, [FIRST, LAST])
        self.assertEqual(module.last_usage(path), five_of(LAST))


class UsageFieldChanges(ReconcileCase):
    """A rollout whose last cumulative record does not carry the required fields as
    non-negative ints is unrecoverable: no row is filled, the evidence is kept, and
    the change is announced (F-001)."""

    def bad_record(self, record):
        self.write_ledger([row("a", thread_id=T_TIMEOUT)])
        path = self.rollout(T_TIMEOUT, [record])
        proc = self.run_reconcile()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(summary["unrecoverable"], 1)
        self.assertEqual(summary["filled"], 0)
        self.assertEqual(summary["deleted"], 0)
        folded = self.folded()["f1/a/1"]
        self.assertFalse(folded["attributed"])
        self.assertIsNone(folded["usage"])
        self.assertTrue(os.path.exists(path), "the evidence was deleted")
        self.assertIn("reconcile: usage fields changed in rollout %s: " % T_TIMEOUT,
                      proc.stderr)
        return proc

    def test_renamed_usage_keys_are_unrecoverable(self):
        self.bad_record({"input": 1000, "output": 50})

    def test_a_string_usage_value_is_unrecoverable(self):
        self.bad_record(dict(five_of(LAST), input_tokens="9999"))

    def test_a_partial_usage_record_is_unrecoverable(self):
        self.bad_record({"input_tokens": 5})

    def test_a_valid_record_still_fills(self):
        self.write_ledger([row("a", thread_id=T_TIMEOUT)])
        self.rollout(T_TIMEOUT, [LAST])
        summary = self.summary()
        self.assertEqual(summary["filled"], 1)
        self.assertEqual(self.folded()["f1/a/1"]["usage"], five_of(LAST))

    def test_the_required_fields_come_from_the_launcher(self):
        reconcile_module = H.load_reconcile()
        fleet = H.load_fleet()
        self.assertEqual(fleet.check_usage({}, ["input_tokens"]),
                         ["input_tokens missing"])
        self.assertEqual(reconcile_module.last_usage.__module__, "reconcile")
        self.assertEqual(fleet.check_usage(five_of(LAST),
                                           fleet.required_usage_fields()), [])


class RolloutLookup(ReconcileCase):
    """find_rollout never treats a ledger thread_id as a glob or a path (F-002)."""

    def test_a_glob_thread_id_matches_nothing(self):
        self.write_ledger([
            row("a", thread_id="*"),
            row("b", thread_id="../x"),
        ])
        first = self.rollout(T_TIMEOUT, [LAST])
        second = self.rollout(T_SOLVED, [LAST])
        module = H.load_reconcile()
        self.assertIsNone(module.find_rollout(self.sessions, "*"))
        self.assertIsNone(module.find_rollout(self.sessions, "../x"))
        summary = self.summary()
        self.assertEqual(summary["missing"], 2)
        self.assertEqual(summary["filled"], 0)
        self.assertEqual(summary["deleted"], 0)
        self.assertTrue(os.path.exists(first))
        self.assertTrue(os.path.exists(second))

    def test_only_an_exact_uuid_suffix_matches(self):
        module = H.load_reconcile()
        path = self.rollout(T_TIMEOUT, [LAST])
        self.assertEqual(module.find_rollout(self.sessions, T_TIMEOUT), path)
        self.assertIsNone(module.find_rollout(self.sessions, T_TIMEOUT[:8]))
        self.assertIsNone(module.find_rollout(self.sessions, T_TIMEOUT[1:]))

    def test_an_unknown_rollout_is_never_read(self):
        self.write_ledger([row("a", thread_id=T_TIMEOUT)])
        self.rollout(T_TIMEOUT, [LAST])
        unknown = os.path.join(self.day,
                               "rollout-2026-01-01T00-00-00-%s.jsonl" % T_UNKNOWN)
        with open(unknown, "w", encoding="utf-8") as handle:
            handle.write("{not json at all\n")
        proc = self.run_reconcile()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(unknown))
        with open(unknown, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{not json at all\n")


class DefaultPaths(unittest.TestCase):
    def test_the_default_ledger_is_the_launcher_s(self):
        module = H.load_reconcile()
        fleet = H.load_fleet()
        previous = os.environ.get("OKIT_STATE_DIR")
        os.environ["OKIT_STATE_DIR"] = "~/x"
        try:
            self.assertEqual(module._default_ledger_path(), fleet.ledger_path())
        finally:
            if previous is None:
                os.environ.pop("OKIT_STATE_DIR", None)
            else:
                os.environ["OKIT_STATE_DIR"] = previous


class StaleOpenRows(ReconcileCase):
    def test_an_old_open_row_is_closed_and_then_filled(self):
        self.write_ledger([
            row("a", thread_id=T_OPEN, ts=iso(48), outcome=None,
                stop_reason="in_progress"),
        ])
        self.rollout(T_OPEN, [LAST])
        summary = self.summary(["--stale-hours", "24"])
        self.assertEqual(summary["stale_closed"], 1)
        self.assertEqual(summary["filled"], 1)
        closed = self.folded()["f1/a/1"]
        self.assertEqual(closed["outcome"], "abandoned")
        self.assertEqual(closed["stop_reason"], "launcher_died")
        self.assertTrue(closed["attributed"])
        self.assertEqual(closed["usage"], five_of(LAST))
        self.assertEqual(closed["usage_source"], "rollout")

    def test_a_young_open_row_is_left_alone(self):
        self.write_ledger([
            row("a", thread_id=T_OPEN, ts=iso(1), outcome=None,
                stop_reason="in_progress"),
        ])
        path = self.rollout(T_OPEN, [LAST])
        summary = self.summary(["--stale-hours", "24"])
        self.assertEqual(summary["stale_closed"], 0)
        self.assertEqual(summary["filled"], 0)
        self.assertEqual(summary["deleted"], 0)
        open_row = self.folded()["f1/a/1"]
        self.assertIsNone(open_row["outcome"])
        self.assertEqual(open_row["stop_reason"], "in_progress")
        self.assertFalse(open_row["attributed"])
        self.assertTrue(os.path.exists(path))

    def test_a_stale_open_row_beside_a_later_solved_attempt(self):
        """52. Close only stale f/a/1; preserve the later solved f/a/2."""
        open_row = row("a", 1, thread_id=None, ts=iso(48), outcome=None,
                       stop_reason="in_progress")
        solved = row("a", 2, thread_id=T_SOLVED, ts=iso(1), outcome="solved",
                     stop_reason="completed", usage=dict(SOLVED_USAGE),
                     usage_source="turn.completed", attributed=True, exit_code=0)
        self.write_ledger([open_row, solved])
        summary = self.summary(["--stale-hours", "24"])
        rows = self.folded()
        self.assertEqual(summary["stale_closed"], 1)
        self.assertEqual(rows["f1/a/1"]["stop_reason"], "launcher_died")
        self.assertEqual(rows["f1/a/1"]["outcome"], "abandoned")
        self.assertEqual(rows["f1/a/2"], solved)


class LedgerErrors(ReconcileCase):
    def test_an_unreadable_ledger_exits_two(self):
        # A directory where the ledger file should be: unreadable as a ledger on any
        # platform, and never merely "absent, so empty".
        unreadable = os.path.join(self.state, "ledgers", "a-directory.jsonl")
        os.makedirs(unreadable)
        proc = H.run_reconcile(["--ledger", unreadable, "--sessions", self.sessions],
                               self.env())
        self.assertEqual(proc.returncode, 2, proc.stdout)



CHILD_USAGE = dict(input_tokens=1000, cached_input_tokens=200, cache_write_input_tokens=0,
                   output_tokens=100, reasoning_output_tokens=50)


class SubagentPricing(ReconcileCase):
    def setUp(self):
        super().setUp()
        self.parent = row("a", thread_id=T_TIMEOUT, model="gpt-6-sol", usage=CHILD_USAGE,
                          thread_usage=CHILD_USAGE, attributed=True, outcome="solved")
        self.write_ledger([self.parent])
        self.parent_path = self.rollout(T_TIMEOUT, [CHILD_USAGE])

    def child(self, thread=T_SOLVED, parent=T_TIMEOUT, model=None, usage=CHILD_USAGE,
              context=None, fallback=False):
        path = self.rollout(thread, [] if usage is None else [usage], kind="event_msg")
        with open(path, encoding="utf-8") as handle:
            records = [json.loads(line) for line in handle]
        meta = records[0]["payload"]
        meta["timestamp"] = iso()
        if fallback:
            meta["parent_thread_id"] = parent
        else:
            meta["source"] = {"subagent": {"thread_spawn": {
                "parent_thread_id": parent, "depth": 2, "agent_path": "fixture/child"}}}
        if model:
            meta["model"] = model
        if context:
            records.insert(1, {"type": "turn_context", "payload": {"model": context}})
        with open(path, "w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
        return path

    def test_recursive_children_are_priced_at_their_own_and_inherited_models(self):
        self.child(model="gpt-6.1-sol", context="gpt-6-astra")
        self.child(T_UNKNOWN, T_SOLVED, fallback=True)
        unrelated = self.child(T_OPEN, "eeeeeeee-5555-4555-8555-eeeeeeeeeeee")
        self.summary(["--keep"])
        filled = self.folded()["f1/a/1"]
        self.assertEqual(filled["usage"], CHILD_USAGE)
        children = filled["subagents"]
        self.assertEqual([child["thread_id"] for child in children], [T_SOLVED, T_UNKNOWN])
        self.assertEqual([child["model"] for child in children], ["gpt-6-astra"] * 2)
        self.assertEqual(children[1]["parent_thread_id"], T_SOLVED)
        self.assertTrue(os.path.exists(unrelated))
        budget = H.load_budget()
        table = budget.load_budget_table()
        priced = budget.price_attempt(filled, table)
        parent_price = budget.price_attempt(self.parent, table)["credits"]
        child_price = budget.price_attempt(dict(self.parent, model="gpt-6-astra"), table)["credits"]
        self.assertAlmostEqual(priced["credits"], parent_price + 2 * child_price)
        since = datetime.datetime(2026, 9, 1, tzinfo=datetime.timezone.utc)
        now = datetime.datetime(2026, 10, 27, tzinfo=datetime.timezone.utc)
        report = budget.codex_report([filled], table, since, now)
        self.assertEqual(report["total"]["attempts"], 1)
        self.assertEqual(report["total"]["tokens"]["input_tokens"], 3000)
        self.assertAlmostEqual(report["total"]["known_credits"], priced["credits"])
        models = {part["model"]: part for part in report["by_model"]}
        self.assertAlmostEqual(models["gpt-6-astra"]["known_credits"], 2 * child_price)
        self.assertEqual(models["gpt-6-astra"]["attempts"], 0)
        self.assertEqual(models["gpt-6-astra"]["outcomes"], dict.fromkeys(report["total"]["outcomes"], 0))
        self.assertEqual(models["gpt-6-sol"]["attempts"], 1)
        self.assertEqual(models["gpt-6-sol"]["outcomes"]["solved"], 1)
        pair = next(part for part in report["by_seat_model"] if part["model"] == "gpt-6-astra")
        self.assertEqual(pair["attempts"], 0)
        self.assertEqual(pair["attributed_attempts"], 0)
        self.assertEqual(sum(pair["outcomes"].values()), 0)
        self.assertEqual(pair["tokens"]["input_tokens"], 2000)
        self.assertAlmostEqual(models["gpt-6-sol"]["known_credits"], parent_price)
        self.assertEqual(report["task_cost_by_seat"][0]["items"], 1)
        self.assertAlmostEqual(report["task_cost_by_seat"][0]["known_credits"], priced["credits"])

    def test_child_pricing_uses_the_parent_attempt_start(self):
        budget = H.load_budget()
        table = budget.load_budget_table()
        child = dict(model="gpt-6-sol", usage=CHILD_USAGE, attributed=True,
                     started_at="2000-01-01T00:00:00Z")
        expected = budget.price_attempt(self.parent, table)["credits"]
        priced = budget.price_attempt(dict(self.parent, subagents=[child]), table)
        self.assertEqual(priced["status"], "priced")
        self.assertAlmostEqual(priced["credits"], 2 * expected)

    def test_partial_prices_keep_known_component_terms_and_credits_consistent(self):
        budget = H.load_budget()
        table = budget.load_budget_table()
        known = dict(model="gpt-6-astra", usage=CHILD_USAGE, attributed=True)
        unknown = dict(known, model="unknown-fixture-model")
        priced = budget.price_attempt(dict(self.parent, subagents=[known, unknown]), table)
        expected = (budget.price_attempt(self.parent, table)["credits"] +
                    budget.price_attempt(dict(self.parent, model="gpt-6-astra"), table)["credits"])
        self.assertEqual(priced["status"], "unpriced")
        self.assertAlmostEqual(priced["credits"], expected)
        self.assertAlmostEqual(sum(priced["terms"].values()), expected)
        self.assertEqual(priced["components"][-1]["status"], "unpriced")

    def test_malformed_child_components_cannot_reuse_the_parent_usage(self):
        budget = H.load_budget()
        table = budget.load_budget_table()
        parent_price = budget.price_attempt(self.parent, table)["credits"]
        for child in (None, {"model": "gpt-6-astra", "attributed": True}):
            with self.subTest(child=child):
                priced = budget.price_attempt(dict(self.parent, subagents=[child]), table)
                self.assertEqual(priced["status"], "invalid")
                self.assertEqual(priced["credits"], parent_price)

    def test_late_child_writes_refresh_an_attributed_parent_idempotently(self):
        self.child()
        self.summary(["--keep"])
        count = len(H.read_ledger(self.ledger))
        self.summary(["--keep"])
        self.assertEqual(len(H.read_ledger(self.ledger)), count)
        larger = dict(CHILD_USAGE, input_tokens=2000)
        self.child(usage=larger)
        self.summary(["--keep"])
        self.assertEqual(self.folded()["f1/a/1"]["subagents"][0]["usage"], larger)
        self.assertEqual(len(H.read_ledger(self.ledger)), count + 1)

    def test_resume_subtracts_prior_child_snapshots_and_keeps_new_children_whole(self):
        self.child()
        self.summary(["--keep"])
        first = self.folded()["f1/a/1"]
        second = dict(self.parent, attempt=2, attempt_id="f1/a/2", usage=dict(CHILD_USAGE),
                      started_at="2026-09-23T08:00:00Z")
        self.write_ledger([first, second])
        larger = {name: value * 3 for name, value in CHILD_USAGE.items()}
        self.child(usage=larger)
        self.child(T_UNKNOWN, T_SOLVED)
        self.summary(["--keep"])
        result = self.folded()
        self.assertEqual(result["f1/a/1"], first)
        children = result["f1/a/2"]["subagents"]
        self.assertEqual(children[0]["thread_usage"], larger)
        self.assertEqual(children[0]["usage"], {name: value * 2 for name, value in CHILD_USAGE.items()})
        self.assertEqual(children[1]["usage"], CHILD_USAGE)
        self.summary(["--keep"])
        self.assertEqual(self.folded(), result)

    def test_pending_earlier_attempt_then_resume_reconciles_and_conserves_child_totals(self):
        for missing_usage in (False, True):
            with self.subTest(missing_usage=missing_usage):
                first = dict(self.parent, subagents_pending=True)
                if missing_usage:
                    first["subagents"] = [{"thread_id": T_SOLVED, "parent_thread_id": T_TIMEOUT,
                                           "model": "gpt-6-sol", "usage": None, "thread_usage": None,
                                           "attributed": False}]
                second = dict(self.parent, attempt=2, attempt_id="f1/a/2", subagents_pending=True,
                              started_at="2026-09-23T08:00:00Z")
                self.write_ledger([first, second])
                self.rollout(T_TIMEOUT, [CHILD_USAGE])
                path = self.child()
                with open(path, encoding="utf-8") as handle:
                    records = [json.loads(line) for line in handle]
                records[0]["payload"]["timestamp"] = first["started_at"]
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("\n".join(json.dumps(record) for record in records) + "\n")
                summary = self.summary()
                attempts = list(self.folded().values())
                self.assertFalse(any(attempt.get("subagents_pending") for attempt in attempts))
                spent = {name: sum(child["usage"][name] for attempt in attempts
                                   for child in attempt.get("subagents", [])) for name in FIVE}
                self.assertEqual(spent, CHILD_USAGE)
                self.assertEqual(attempts[-1]["subagents"][0]["usage"], CHILD_USAGE)
                if missing_usage:
                    self.assertEqual(attempts[0]["subagents"][0]["usage"], dict.fromkeys(FIVE, 0))
                budget = H.load_budget()
                table = budget.load_budget_table()
                self.assertTrue(all(budget.price_attempt(attempt, table)["status"] == "priced"
                                    for attempt in attempts))
                self.assertEqual(summary["deleted"], 1)
                self.assertFalse(os.path.exists(path))
                self.assertFalse(os.path.exists(self.parent_path))

    def test_missing_earlier_child_rollout_does_not_settle_unknown_usage_at_zero(self):
        first = dict(self.parent, subagents_pending=True, subagents=[
            dict(thread_id=T_SOLVED, model="gpt-6-sol", usage=None, thread_usage=None, attributed=False)])
        second = dict(self.parent, attempt=2, attempt_id="f1/a/2")
        self.write_ledger([first, second])
        summary = self.summary()
        self.assertEqual(summary["deleted"], 0)
        self.assertEqual(self.folded()["f1/a/1"], first)
        self.assertTrue(os.path.exists(self.parent_path))

    def test_pending_stays_when_the_thread_rollout_is_not_in_the_sessions_dir(self):
        os.remove(self.parent_path)  # as with a wrong --sessions path
        self.write_ledger([dict(self.parent, subagents_pending=True)])
        self.summary(["--keep"])
        self.assertTrue(self.folded()["f1/a/1"]["subagents_pending"])

    def test_child_delta_subtracts_all_earlier_recorded_usage_not_a_cumulative_snapshot(self):
        first = dict(self.parent, subagents=[dict(thread_id=T_SOLVED, model="gpt-6-sol",
                                                usage=CHILD_USAGE, thread_usage=CHILD_USAGE,
                                                attributed=True)])
        second_usage = {name: value * 2 for name, value in CHILD_USAGE.items()}
        second = dict(self.parent, attempt=2, attempt_id="f1/a/2", subagents=[
            dict(first["subagents"][0], usage=second_usage, thread_usage=None)])
        third = dict(self.parent, attempt=3, attempt_id="f1/a/3")
        self.write_ledger([first, second, third])
        total = {name: value * 5 for name, value in CHILD_USAGE.items()}
        self.child(usage=total)
        self.summary(["--keep"])
        attempts = self.folded()
        self.assertEqual(attempts["f1/a/3"]["subagents"][0]["usage"], second_usage)
        self.assertEqual(attempts["f1/a/1"], first)
        self.assertEqual(attempts["f1/a/2"], second)
        self.summary(["--keep"])
        self.assertEqual(self.folded(), attempts)

    def test_decreasing_child_usage_is_rejected_and_preserves_the_thread(self):
        first = dict(self.parent, subagents=[dict(thread_id=T_SOLVED, model="gpt-6-sol",
                                                usage=CHILD_USAGE, thread_usage=CHILD_USAGE,
                                                attributed=True)])
        second = dict(self.parent, attempt=2, attempt_id="f1/a/2")
        self.write_ledger([first, second])
        path = self.child(usage=dict(CHILD_USAGE, input_tokens=500))
        module = H.load_reconcile()
        with self.assertRaisesRegex(module.UsageFieldsChanged, "decreasing subagent usage: " + T_SOLVED):
            module.capture_subagents(second, self.folded(), self.sessions)
        proc = self.run_reconcile()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["unrecoverable"], 1)
        self.assertEqual(summary["deleted"], 0)
        self.assertIn("decreasing subagent usage: " + T_SOLVED, proc.stderr)
        self.assertEqual(self.folded()["f1/a/1"], first)
        self.assertTrue(self.folded()["f1/a/2"]["subagents_pending"])
        self.assertTrue(os.path.exists(path))
        self.assertTrue(os.path.exists(self.parent_path))

    def test_capture_failure_persists_pending_once_and_counts_each_failure(self):
        module = H.load_reconcile()
        errors = io.StringIO()
        now = datetime.datetime(2026, 10, 27, tzinfo=datetime.timezone.utc)
        recorded = None
        with mock.patch.object(module, "capture_subagents", side_effect=OSError("fixture capture error")), \
                mock.patch.object(module.subprocess, "run") as delete, redirect_stderr(errors):
            for iteration in range(2):
                summary = module.reconcile(self.ledger, self.sessions, 24, False, False, now)
                self.assertEqual(summary["unrecoverable"], 1)
                self.assertEqual(summary["deleted"], 0)
                self.assertEqual(summary["subagents"], 0)
                raw = H.read_ledger(self.ledger)
                self.assertEqual(len(raw), 2)
                self.assertEqual(raw[0], self.parent)
                self.assertTrue(raw[1]["subagents_pending"])
                self.assertEqual(self.folded()["f1/a/1"], raw[1])
                self.assertEqual(raw[1]["usage"], self.parent["usage"])
                if iteration == 0:
                    recorded = raw
                else:
                    self.assertEqual(raw, recorded)
            delete.assert_not_called()
        self.assertEqual(errors.getvalue().count("fixture capture error"), 2)
        self.assertTrue(os.path.exists(self.parent_path))

    def test_pending_rows_keep_known_parent_and_child_credits(self):
        budget = H.load_budget()
        table = budget.load_budget_table()
        known = budget.price_attempt(self.parent, table)["credits"]
        for children in ([], [dict(usage=CHILD_USAGE, attributed=True, model=self.parent["model"])]):
            pending = dict(self.parent, subagents_pending=True, subagents=children)
            priced = budget.price_attempt(pending, table)
            self.assertEqual(priced["status"], "unattributed")
            self.assertAlmostEqual(priced["credits"], known * (1 + len(children)))

    def test_missing_invalid_or_unknown_child_usage_prevents_cascade_deletion(self):
        for usage, model in ((None, None), ({"input_tokens": 4}, None),
                             (CHILD_USAGE, ["invalid-model"]),
                             (CHILD_USAGE, "unknown-fixture-model")):
            with self.subTest(usage=usage, model=model):
                path = self.child(usage=usage, model=model)
                summary = self.summary()
                self.assertEqual(summary["deleted"], 0)
                self.assertTrue(os.path.exists(self.parent_path))
                self.assertTrue(os.path.exists(path))
        priced = H.load_budget().price_attempt(self.folded()["f1/a/1"], H.load_budget().load_budget_table())
        self.assertEqual(priced["status"], "unpriced")
        self.assertEqual(priced["credits"], H.load_budget().price_attempt(
            self.parent, H.load_budget().load_budget_table())["credits"])

    def test_cascade_delete_happens_after_child_usage_is_persisted(self):
        child_path = self.child()
        module = H.load_reconcile()
        calls = []
        def delete(argv, **kwargs):
            persisted = self.folded()["f1/a/1"]["subagents"]
            self.assertEqual(persisted[0]["thread_usage"], CHILD_USAGE)
            calls.append(argv)
            return type("Result", (), {"returncode": 0})()
        with mock.patch.object(module.subprocess, "run", side_effect=delete), \
                mock.patch.object(module, "capture_subagents", wraps=module.capture_subagents) as capture:
            summary = module.reconcile(self.ledger, self.sessions, 24, False, False,
                                       datetime.datetime.now(datetime.timezone.utc), "fixture-codex")
        capture.assert_called_once()
        self.assertEqual(calls, [["fixture-codex", "delete", T_TIMEOUT, "--force"]])
        self.assertEqual(summary["deleted"], 1)
        # The subprocess stub below simulates the CLI's cascading rollout removal.
        self.assertTrue(os.path.exists(child_path))
        self.summary()
        self.assertFalse(os.path.exists(self.parent_path))
        self.assertFalse(os.path.exists(child_path))
        self.assertEqual(self.folded()["f1/a/1"]["subagents"][0]["usage"], CHILD_USAGE)

    def test_failed_or_missing_delete_binary_reports_failure_and_keeps_files(self):
        path = self.child()
        for extra, envextra in (((), {"STUB_DELETE_FAIL": "1"}),
                                (("--codex-bin", os.path.join(self.tmp.name, "absent")), {})):
            env = dict(self.env(), **envextra)
            proc = H.run_reconcile(["--ledger", self.ledger, "--sessions", self.sessions, *extra], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["delete_failed"], 1)
            self.assertIn("codex delete " + T_TIMEOUT + " failed", proc.stderr)
            self.assertTrue(os.path.exists(self.parent_path))
            self.assertTrue(os.path.exists(path))

    def test_dry_run_prices_children_without_writing_or_invoking_delete(self):
        path = self.child()
        before = H.read_ledger(self.ledger)
        summary = self.summary(["--dry-run"])
        self.assertEqual(summary["deleted"], 1)
        self.assertEqual(H.read_ledger(self.ledger), before)
        self.assertFalse(os.path.exists(self.records))
        self.assertTrue(os.path.exists(path))

    def test_old_unrelated_rollout_headers_are_not_opened(self):
        path = self.child(T_OPEN, T_UNKNOWN)
        ancient = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
        os.utime(path, (ancient, ancient))
        module = H.load_reconcile()
        real_open = open
        def guarded_open(name, *args, **kwargs):
            self.assertNotEqual(name, path)
            return real_open(name, *args, **kwargs)
        with mock.patch("builtins.open", side_effect=guarded_open):
            updated = module.capture_subagents(self.parent, self.folded(), self.sessions)
        self.assertEqual(updated, self.parent)





class FleetSubagents(FleetCase):
    def child_env(self, usage):
        home = os.path.join(self.tmp.name, "fixture-home")
        return {"CODEX_HOME": home, "STUB_ROLLOUT_DIR": os.path.join(home, "sessions"),
                "STUB_SUBAGENTS": json.dumps([{"id": THREAD_B, "model": "gpt-6-astra", "usage": usage}])}

    def test_launcher_captures_child_model_and_prices_only_each_resume_share(self):
        proc = self.run_clean(**self.child_env(USAGE))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first = self.row("a", 1)
        self.assertEqual(first["usage"], USAGE)
        self.assertEqual(first["subagents"][0]["model"], "gpt-6-astra")
        self.assertEqual(first["subagents"][0]["usage"], USAGE)
        total = {name: value * 3 for name, value in USAGE.items()}
        proc = self.run_clean(["--resume", self.fleet], STUB_STREAM=clean_stream(usage=total),
                              **self.child_env(total))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        second = self.row("a", 2)
        self.assertEqual(second["thread_id"], THREAD)
        self.assertEqual(second["usage"], {name: value * 2 for name, value in USAGE.items()})
        self.assertEqual(second["subagents"][0]["thread_usage"], total)
        self.assertEqual(second["subagents"][0]["usage"], second["usage"])
        self.assertEqual(self.row("a", 1), first)
        budget = H.load_budget()
        table = budget.load_budget_table()
        parent_price = budget.price_attempt(dict(first, subagents=[]), table)["credits"]
        child_price = budget.price_attempt(dict(first, subagents=[], model="gpt-6-astra"), table)["credits"]
        self.assertAlmostEqual(budget.price_attempt(second, table)["credits"],
                               2 * (parent_price + child_price))

    def test_any_capture_failure_marks_pending_and_preserves_the_completed_item(self):
        module = H.load_fleet()
        real_run_path = module.runpy.run_path
        for error in (OSError("fixture load failure"), RuntimeError("fixture capture failure")):
            with self.subTest(error=type(error).__name__):
                runner = module.Fleet(module.build_parser().parse_args(self.base_args()))
                def load(path, *args, **kwargs):
                    if os.path.basename(path) == "reconcile":
                        if isinstance(error, OSError):
                            raise error
                        return {"capture_subagents": mock.Mock(side_effect=error),
                                "_default_sessions_dir": lambda: self.tmp.name}
                    return real_run_path(path, *args, **kwargs)
                with mock.patch.dict(os.environ, self.env(STUB_STREAM=clean_stream()), clear=True), \
                        mock.patch.object(module.runpy, "run_path", side_effect=load):
                    finished = runner.run_attempt("a", 1, H.resolve(self.seat), 5)
                self.assertEqual(finished["outcome"], "solved")
                self.assertTrue(finished["subagents_pending"])
                self.assertTrue(self.row("a", 1)["subagents_pending"])
                self.assertEqual(self.row("a", 1)["usage"], USAGE)
                self.assertTrue(os.path.exists(os.path.join(self.fleet_dir(), "results", "a.json")))

    def test_failed_child_snapshot_stays_pending_until_reconcile_repairs_it(self):
        proc = self.run_clean(**self.child_env({"input_tokens": 1}))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("subagent usage pending reconcile", proc.stderr)
        first = self.row("a", 1)
        self.assertTrue(first["subagents_pending"])
        budget = H.load_budget()
        self.assertEqual(budget.price_attempt(first, budget.load_budget_table())["status"], "unattributed")
        path = os.path.join(self.tmp.name, "fixture-home", "sessions", "rollout-fixture-%s.jsonl" % THREAD_B)
        with open(path, encoding="utf-8") as handle:
            records = [json.loads(line) for line in handle]
        records[-1]["payload"]["info"]["total_token_usage"] = USAGE
        with open(path, "w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
        sessions = os.path.dirname(path)
        proc = H.run_reconcile(["--ledger", self.ledger, "--sessions", sessions, "--keep"], self.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        repaired = self.row("a", 1)
        self.assertFalse(repaired["subagents_pending"])
        self.assertEqual(repaired["subagents"][0]["usage"], USAGE)
        self.assertEqual(budget.price_attempt(repaired, budget.load_budget_table())["status"], "priced")


if __name__ == "__main__":
    unittest.main()
