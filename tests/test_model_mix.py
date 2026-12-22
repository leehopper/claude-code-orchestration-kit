"""Synthesized transcript, dispatch and ledger coverage for the seven-day mix."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import test_agent_budget as T


class ModelMix(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.projects = self.root / "projects"
        self.ledger = self.root / "ledger.jsonl"
        self.dispatch = self.root / "state" / "dispatch"
        guard = mock.patch.dict(os.environ, {"OKIT_STATE_DIR": str(self.root / "state")})
        guard.start()
        self.addCleanup(guard.stop)
        self.mix = T.load_budget()._load(str(Path(T.ROOT, "bin/model-mix")), "test_model_mix_command")
        self.table = self.mix.B.load_budget_table()

    def transcript(self, relative, *rows):
        return T.transcript(str(self.projects), relative, rows)

    def dispatch_rows(self, *rows):
        T.write_jsonl(str(self.dispatch / "session.jsonl"), rows)

    def render(self, **kwargs):
        return self.mix.model_mix(projects=self.projects, ledger=self.ledger, now=T.NOW_TEXT, **kwargs)

    def test_paths_models_dedup_and_distinct_denominators(self):
        opus = self.table["models"]["opus"]
        main = T.claude_line("main", model=opus, inp=1, out=2, flat=3, read=4)
        self.transcript("p/session.jsonl", main, main)
        rows = []
        for ident, kind in (("g", "code-gauntlet:judge"), ("s", "orchestration-kit:review-lens"),
                            ("u", "general-purpose"), ("x", None)):
            turn = T.claude_line(ident, model=opus, inp=1, out=2, flat=3, read=4)
            self.transcript(f"p/session/subagents/workflows/wf_one/agent-{ident}.jsonl", turn, turn)
            if kind:
                rows += [dict(kind="agent", id=ident, agent_type=kind)] * 2
        self.dispatch_rows(*rows)
        sol = self.table["models"]["sol"]
        first = T.ledger_row(model=sol, outcome="escalated")
        second = T.ledger_row(attempt=2, model=sol)
        unknown = T.ledger_row(item="unknown", model="gpt-unlisted", attributed=False, usage=None)
        T.write_jsonl(str(self.ledger), [dict(first, outcome=None), first, second, second, unknown])
        result = self.render(full=True)
        line = result.splitlines()[0]
        self.assertIn("main-turns=1 subagent-calls=4 codex-attempts=3 solved-tasks=2", line)
        for path in ("driver", "gauntlet", "seated", "unseated", "other/unknown"):
            self.assertIn(path + "=10", line)
        self.assertIn("coverage=40/50 unknown-subagent-calls=1 other-turns=0", line)
        self.assertIn(opus + "=1/4/0", line)
        self.assertIn(sol + "=0/0/2", line)
        self.assertIn("unknown=0/0/1", line)
        self.assertIn("gpt-6.1-terra=0/0/0", line)
        for model in set(self.table["models"].values()) - {opus, sol}:
            self.assertIn(model + "=0/0/0", line)
        self.assertIn("unseated-Opus=1 attribution=incomplete", line)
        self.assertIn("driver input=1 cache_w_5m=3 cache_w_1h=0 cache_r=4 out=2", result)
        self.assertIn("cached_input_tokens=800", result)
        with mock.patch.object(self.mix.B, "_claude_file", side_effect=AssertionError("cache missed")):
            self.assertEqual(result, self.render(full=True))

    def test_codex_children_add_usage_without_attempts_or_unknown_attempts(self):
        parent = T.ledger_row(model="gpt-6-luna")
        child = {"thread_id": "child-fixture", "model": "gpt-6-astra",
                 "usage": parent["usage"], "attributed": True}
        T.write_jsonl(str(self.ledger), [dict(parent, subagents=[child])])
        rendered = self.render()
        self.assertIn("codex-attempts=1 solved-tasks=1", rendered)
        self.assertIn("gpt-6-luna=0/0/1", rendered)
        self.assertIn(self.table["models"]["astra"] + "=0/0/0", rendered)
        self.assertNotIn("gpt-6-astra=", rendered)
        self.assertIn("unknown=0/0/0", rendered)
        self.assertIn("attribution=complete", rendered)

    def test_mixed_agent_ids_unknown_models_and_conflicting_types(self):
        self.transcript("p/session/subagents/agent-m.jsonl",
                        T.claude_line("a", model=self.table["models"]["opus"]),
                        T.claude_line("b", model=self.table["models"]["sonnet"]))
        self.transcript("p/session/subagents/workflows/wf_two/agent-m.jsonl",
                        T.claude_line("a", model=self.table["models"]["opus"]))
        self.transcript("p/session/subagents/agent-x.jsonl", T.claude_line("x", model="?"))
        self.transcript("unexpected.jsonl", T.claude_line("other", model="unknown-model"))
        self.dispatch_rows(dict(kind="agent", id="m", agent_type="general-purpose"),
                           dict(kind="agent", id="x", agent_type="orchestration-kit:review-lens"),
                           dict(kind="agent", id="x", agent_type="code-gauntlet:review"))
        result = self.render()
        self.assertIn("main-turns=0 subagent-calls=2", result)
        self.assertIn("mixed-subagents=1 unseated-Opus=1", result)
        self.assertIn("unknown=0/1/0", result)
        self.assertIn("other/unknown=60 coverage=60/120 unknown-subagent-calls=1 other-turns=1", result)
        self.assertIn("attribution=incomplete", result)

    def test_complete_empty_window_errors_and_cli(self):
        self.transcript("p/session.jsonl", T.claude_line("old", ts="2026-09-01T10:00:00Z"))
        self.assertIn("attribution=complete", self.render())
        self.transcript("p/session.jsonl", "malformed", T.claude_line("bad-time", ts="invalid"))
        self.assertIn("attribution=incomplete", self.render())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.mix.main(["--projects", str(self.projects), "--ledger", str(self.ledger),
                                            "--now", T.NOW_TEXT, "--full"]), 0)
        self.assertTrue(out.getvalue().startswith("MODEL-MIX 7d "))
        self.assertIn("Tokens are observed usage", out.getvalue())

    def test_agent_budget_reports_leave_model_mix_on_demand(self):
        module = T.load_budget()
        args = ["--days", "1", "--projects", str(self.projects), "--ledger", str(self.ledger),
                "--now", T.NOW_TEXT, "--companion-state", str(self.root / "companion"),
                "--codex-sessions", str(self.root / "sessions")]
        for report_args in ([], ["--brief"]):
            out = io.StringIO()
            with self.subTest(brief="--brief" in report_args), \
                    mock.patch.object(module, "fleet_roots", return_value=[]), redirect_stdout(out):
                self.assertEqual(module.main(args + report_args), 0)
            self.assertNotIn("MODEL-MIX", out.getvalue())

    def test_pending_failure_and_solved_task_window(self):
        sol = self.table["models"]["sol"]
        rows = [T.ledger_row(item="open", model=sol, outcome=None),
                T.ledger_row(item="failure", model=sol, outcome="timed_out", stop_reason="timeout"),
                T.ledger_row(item="old", model=sol, outcome="escalated",
                             started_at="2026-09-01T10:00:00Z"),
                T.ledger_row(item="old", attempt=2, model=sol)]
        T.write_jsonl(str(self.ledger), rows)
        result = self.render()
        self.assertIn("codex-attempts=3 solved-tasks=0(starts-in-window)", result)
        self.assertIn(sol + "=0/0/3", result)
        self.assertIn("attribution=incomplete", result)

    def test_known_call_path_and_model_have_complete_coverage(self):
        self.transcript("p/session/subagents/agent-s.jsonl",
                        T.claude_line("s", model=self.table["models"]["sonnet"]))
        self.dispatch_rows(dict(kind="agent", id="s", agent_type="orchestration-kit:review-lens"))
        for session in ("driver", "gauntlet"):
            self.transcript(f"p/{session}.jsonl",
                            T.claude_line(session, model=self.table["models"]["sonnet"]))
        T.write_jsonl(str(self.root / "state/gauntlet/repo/run/session.json"), [{"session_id": "gauntlet"}])
        result = self.render()
        self.assertIn("seated=30", result)
        self.assertIn("driver=30 gauntlet=30", result)
        self.assertIn("coverage=90/90", result)
        self.assertIn("attribution=complete", result)

    def test_retired_rated_model_is_known_and_printed_only_with_usage(self):
        T.write_jsonl(str(self.ledger), [T.ledger_row(model="gpt-6-sol")])
        rendered = self.render()
        self.assertIn("gpt-6-sol=0/0/1", rendered)
        self.assertIn("unknown=0/0/0", rendered)
        self.assertIn("attribution=complete", rendered)
        self.assertNotIn("gpt-5.6-sol=", rendered)

    def test_malformed_ledger_cannot_claim_complete_attribution(self):
        for bad in ("{bad", "[]", "{}", '{"attempt_id": null}'):
            T.write_jsonl(str(self.ledger), [T.ledger_row(model=self.table["models"]["luna"])])
            self.assertIn("attribution=complete", self.render())
            with self.ledger.open("a", encoding="utf-8") as handle:
                handle.write(bad + "\n")
            self.assertIn("attribution=incomplete", self.render())

    def test_current_and_legacy_agents_keep_their_attribution(self):
        legacy = (
            "build-bounded", "build-refactor", "bulk-read", "closure-lens", "diagnose",
            "draft-routine", "draft-structured", "executor", "final-judge", "fix-hard",
            "fix-mechanical", "fix-mid", "fold", "gauntlet-review", "recall", "recon-large",
            "recon-small", "records-draft", "red-team", "refute-lens", "review-lens",
            "skeptic", "summarizer", "validator",
        )
        self.assertEqual(self.mix.LEGACY_AGENTS, legacy)
        names = ("read", "review", "build", "deep-build", "draft", "judge") + legacy
        rows = []
        for index, name in enumerate(names):
            ident = str(index)
            self.transcript(f"p/session/subagents/agent-{ident}.jsonl",
                            T.claude_line(ident, model=self.table["models"]["opus"]))
            rows.append(dict(kind="agent", id=ident, agent_type="orchestration-kit:" + name))
        self.dispatch_rows(*rows)
        result = self.render()
        self.assertIn("seated=900 unseated=0", result)
        self.assertIn("unseated-Opus=0 attribution=complete", result)


if __name__ == "__main__":
    unittest.main()
