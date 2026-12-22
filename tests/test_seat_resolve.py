"""Shared model and engine resolution, plus the retained validation CLI."""
import json
import os
import tempfile
import unittest

import seat_helpers as H


class EngineModeSourceTests(unittest.TestCase):
    """Section 4's engine_mode_source rule and acceptance 4 (expiry)."""

    UNTIL = "2026-09-25T21:03:00Z"

    def test_source_is_table_when_not_expired_and_no_explicit_mode(self):
        raw = H.raw_table()
        table = H.seat().resolve_table(raw, H.NOW, engine_mode=None)
        # The live table carries no engine_mode_until, so this can never be
        # "expired"; assert against the live table's own current mode rather
        # than a literal that goes stale on the next ruled values change.
        self.assertEqual(table["engine_mode"], raw["engine_mode"])
        self.assertEqual(table["engine_mode_source"], "table")

    def test_source_is_explicit_when_engine_mode_is_passed(self):
        raw = H.raw_table()
        table = H.seat().resolve_table(raw, H.NOW, engine_mode="both")
        self.assertEqual(table["engine_mode"], "both")
        self.assertEqual(table["engine_mode_source"], "explicit")

    def _expiring_raw(self):
        # A synthetic copy of the live table wired with an until/after pair,
        # since the live table (engine_mode "both", no until/after) cannot
        # exercise the expiry mechanism itself.
        return H.expiring_raw(until=self.UNTIL, after="both")

    def test_one_second_before_expiry_is_still_claude_only(self):
        raw = self._expiring_raw()
        table = H.seat().resolve_table(raw, "2026-09-25T21:02:59Z", engine_mode=None)
        self.assertEqual(table["engine_mode"], "claude_only")
        self.assertEqual(table["engine_mode_source"], "table")

    def test_exactly_at_expiry_reverts_to_engine_mode_after(self):
        raw = self._expiring_raw()
        table = H.seat().resolve_table(raw, self.UNTIL, engine_mode=None)
        self.assertEqual(table["engine_mode"], "both")
        self.assertEqual(table["engine_mode_source"], "expired")

    def test_after_expiry_stays_reverted(self):
        raw = self._expiring_raw()
        table = H.seat().resolve_table(raw, "2026-09-25T21:03:01Z", engine_mode=None)
        self.assertEqual(table["engine_mode"], "both")
        self.assertEqual(table["engine_mode_source"], "expired")

    def test_now_without_a_timezone_raises_invalid_table(self):
        raw = H.raw_table()
        with self.assertRaises(H.seat().SeatError) as cm:
            H.seat().resolve_table(raw, "2026-09-21T20:00:00", engine_mode=None)
        self.assertEqual(cm.exception.code, "INVALID_TABLE")

    def test_unknown_explicit_engine_mode_raises_invalid_table(self):
        raw = H.raw_table()
        with self.assertRaises(H.seat().SeatError) as cm:
            H.seat().resolve_table(raw, H.NOW, engine_mode="nonexistent_mode")
        self.assertEqual(cm.exception.code, "INVALID_TABLE")


class ValidationCLI(unittest.TestCase):
    def test_real_table_and_removed_commands(self):
        self.assertEqual(H.run_cli("validate").returncode, 0)
        for command in ("resolve", "table"):
            result = H.run_cli(command)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)

    def test_broken_missing_and_unparseable_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "table.json")
            for value in (None, "{bad", json.dumps(dict(H.raw_table(), engine_mode="unknown"))):
                if value is not None:
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(value)
                result = H.run_cli("validate", "--seats", path)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("INVALID_TABLE", result.stderr)

    def test_resolved_data_is_independent(self):
        raw = H.raw_table()
        table = H.resolved("both", raw=raw)
        table["task_kinds"]["read"]["codex"]["effort"] = "high"
        self.assertEqual(raw["task_kinds"]["read"]["codex"]["effort"], "medium")
        self.assertEqual(table["models"]["sol"], {"id": H.real_model_id("sol"), "engine": "codex"})
        self.assertFalse(set(table) & {"seats", "defaults", "loop"})


class KindPolicy(unittest.TestCase):
    def test_caps_and_dispatch(self):
        import fleet_helpers as FH
        kind = FH.load_budget()._load_kind_module()
        table = kind.resolve_table(H.raw_table(), H.NOW)
        for dispatch in ("workflow", "agent_tool"):
            pick = kind.resolve_kind(table, "judge", dispatch)
            self.assertEqual(pick["model_id"], H.real_model_id("opus"))
            self.assertEqual(pick["effort"], "high")
            self.assertEqual(pick["model_alias"], "opus" if dispatch == "agent_tool" else None)
        capped = kind.resolve_kind(table, "read", "workflow", "opus", "xhigh", "hard case")
        self.assertEqual((capped["effort"], capped["capped_from"]), ("high", "xhigh"))
        for dispatch, model, effort, code in (
                ("missing", None, None, "BAD_DISPATCH"),
                ("agent_tool", "luna", "high", "DISPATCH_MISMATCH"),
                ("codex", "fable", "high", "DISPATCH_MISMATCH")):
            with self.subTest(dispatch=dispatch, model=model):
                with self.assertRaises(kind.seat.SeatError) as cm:
                    kind.resolve_kind(table, "read", dispatch, model, effort,
                                      "hard case" if model else None)
                self.assertEqual(cm.exception.code, code)
        table["subagent_forbid"].append("luna")
        with self.assertRaises(kind.seat.SeatError) as cm:
            kind.resolve_kind(table, "read", "codex", "luna", "high", "fixed shape")
        self.assertEqual(cm.exception.code, "FORBIDDEN_MODEL")

    def test_frozen_legacy_profiles(self):
        import fleet_helpers as FH
        kind = FH.load_budget()._load_kind_module()
        groups = {
            ("luna", "medium"): "bulk_read",
            ("luna", "xhigh"): "recall recon_small review_lens refute_lens skeptic validator "
                               "fix_mechanical draft_routine records_draft",
            ("sol", "high"): "recon_large diagnose build_bounded fix_mid",
            ("sol", "xhigh"): "closure_lens red_team build_refactor fix_hard draft_structured final_judge",
        }
        expected = {name: profile for profile, names in groups.items() for name in names.split()}
        self.assertEqual(kind.LEGACY_PROFILES, expected)


if __name__ == "__main__":
    unittest.main()
