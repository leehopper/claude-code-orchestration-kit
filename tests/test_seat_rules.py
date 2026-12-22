"""Routing policy mutations and the surviving rule registry."""
import importlib
import sys
import unittest

import seat_helpers as H


class RoutingRules(unittest.TestCase):
    def test_pinned_rules(self):
        self.assertEqual(H.raw_table()["rules"], {
            "subagent_forbid": [],
            "never_default_effort": ["max", "ultra"],
            "workflow_effort_cap": {"opus": "high", "fable": "high"},
            "agent_tool_aliases": ["sonnet", "opus", "haiku", "fable"],
        })

    def test_policy_mutations(self):
        changes = [
            lambda t: t["tiers"]["claude"].append("luna"),
            lambda t: t["tiers"]["codex"].remove("luna"),
            lambda t: t["tiers"]["codex"].append("missing"),
            lambda t: t["rules"]["subagent_forbid"].append("ghost"),
            lambda t: t["rules"]["agent_tool_aliases"].append("ghost"),
            lambda t: t["rules"]["agent_tool_aliases"].remove("haiku"),
            lambda t: t["rules"]["workflow_effort_cap"].update(ghost="high"),
            lambda t: t["rules"]["workflow_effort_cap"].update(opus="unknown"),
            lambda t: t["rules"]["subagent_forbid"].append("terra"),
            lambda t: t["rules"]["never_default_effort"].append("medium"),
            lambda t: t["task_kinds"]["judge"]["claude"].update(effort="xhigh"),
            lambda t: t["task_kinds"]["read"]["step_up"]["claude"].update(model="opus", effort="xhigh"),
        ]
        for change in changes:
            raw = H.raw_table()
            change(raw)
            with self.subTest(raw=raw["rules"]):
                self.assertTrue(H.seat().lint(raw))
                with self.assertRaises(H.seat().SeatError) as cm:
                    H.seat().check_table(raw)
                self.assertEqual(cm.exception.code, "INVALID_TABLE")

    def test_engine_mode_mutations(self):
        changes = [
            {"engine_mode": "unknown"},
            {"engine_mode_until": "2026-09-25T21:03:00Z"},
            {"engine_mode_until": "bad", "engine_mode_after": "both"},
            {"engine_mode_until": "2026-09-25T21:03:00", "engine_mode_after": "both"},
            {"engine_mode_until": "2026-09-25T21:03:00Z", "engine_mode_after": "unknown"},
            {"engine_mode_after": "unknown"},
        ]
        for change in changes:
            raw = dict(H.raw_table(), **change)
            with self.subTest(change=change):
                self.assertTrue(any(p.startswith("L2:") for p in H.seat().lint(raw)))
                with self.assertRaises(H.seat().SeatError):
                    H.seat().check_table(raw)


# Each surviving policy has a failing-when-broken test, including the shared consumers.
RULE_TESTS = {
    "subagent_forbid": "RoutingRules.test_policy_mutations",
    "never_default_effort": "RoutingRules.test_policy_mutations",
    "workflow_effort_cap": "RoutingRules.test_policy_mutations",
    "agent_tool_aliases": "RoutingRules.test_policy_mutations",
    "task_kinds": "test_kind:TaskKindRules.test_invalid_kind_profiles_and_missing_rates",
    "_doc": "test_seats_schema:OtherTopLevelShape.test_doc_wrong_type",
    "table_version": "test_seats_schema:SchemaMutations.test_table_version_2",
    "plugin": "test_seats_schema:OtherTopLevelShape.test_plugin_wrong_const",
    "engine_mode": "RoutingRules.test_engine_mode_mutations",
    "engine_modes": "test_seats_schema:OtherTopLevelShape.test_engine_modes_bad_engine_name",
    "models": "test_seats_schema:SchemaMutations.test_model_id_containing_bracket",
    "tiers": "RoutingRules.test_policy_mutations",
    "effort_order": "test_seats_schema:OtherTopLevelShape.test_effort_order_empty",
    "rules": "RoutingRules.test_pinned_rules",
    "notes": "test_seats_schema:OtherTopLevelShape.test_notes_missing_required_key",
    "rates": "test_seats_schema:BudgetSchema.test_rates_shape_mutations",
    "sizing": "test_seats_schema:BudgetSchema.test_sizing_shape_mutations",
    "handoff": "test_seats_schema:BudgetSchema.test_handoff_shape_mutations",
    "ledger": "test_codex_fleet:UsageFieldPin.test_required_fields_are_read_from_seats_json",
    "state_dir": "test_codex_fleet:Location.test_ledger_and_fleet_state_live_under_okit_state_dir",
}


class RuleRegistry(unittest.TestCase):
    def test_every_rule_and_top_level_key_is_mapped_to_a_test(self):
        raw = H.raw_table()
        self.assertEqual(set(raw) | set(raw["rules"]), set(RULE_TESTS))
        for key, spec in RULE_TESTS.items():
            with self.subTest(key=key):
                if ":" in spec:
                    name, spec = spec.split(":", 1)
                    module = importlib.import_module(name)
                else:
                    module = sys.modules[__name__]
                cls, method = spec.split(".")
                self.assertTrue(callable(getattr(getattr(module, cls), method)))


if __name__ == "__main__":
    unittest.main()
