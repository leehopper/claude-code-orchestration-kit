"""The routing table's schema validator and the shape of seats.json."""
import json
import os
import tempfile
import unittest

import fleet_helpers as FH
import seat_helpers as H

# The exact keyword subset the validator supports. The schema file must use only these;
# validate_schema must raise on anything else.
SUPPORTED_KEYWORDS = {
    "$schema", "$id", "$defs", "$ref", "title", "description", "type", "properties",
    "required", "additionalProperties", "patternProperties", "propertyNames", "enum",
    "const", "items", "minItems", "minimum", "pattern", "oneOf",
}


def load_schema_file():
    with open(H.SCHEMA_JSON, "r", encoding="utf-8") as handle:
        return json.load(handle)


def schema_keywords(node, in_property_map=False):
    """Yield every schema keyword used in node, recursively. Keys directly under
    'properties', 'patternProperties' or '$defs' are property or def NAMES, not
    keywords, so they are skipped here and their values are walked as schemas instead.
    """
    if isinstance(node, dict):
        if in_property_map:
            for value in node.values():
                yield from schema_keywords(value)
            return
        for key, value in node.items():
            yield key
            if key in ("properties", "patternProperties", "$defs"):
                yield from schema_keywords(value, in_property_map=True)
            elif key == "additionalProperties":
                if isinstance(value, dict):
                    yield from schema_keywords(value)
            elif key in ("propertyNames", "items"):
                yield from schema_keywords(value)
            elif key == "oneOf":
                for sub in value:
                    yield from schema_keywords(sub)
            # $ref, required, enum, pattern, minItems, minimum, const, type, title,
            # description, $schema and $id all carry non-schema values; nothing to walk.
    elif isinstance(node, list):
        for item in node:
            yield from schema_keywords(item)


class SchemaFileKeywords(unittest.TestCase):
    def test_schema_file_uses_only_supported_keywords(self):
        schema = load_schema_file()
        used = set(schema_keywords(schema))
        unsupported = used - SUPPORTED_KEYWORDS
        self.assertEqual(unsupported, set(), "unsupported keyword(s) in seats.schema.json")


def schema_nodes(node, path="$"):
    """Yield (path, subschema) for every schema node in the file, walking the same
    keywords schema_keywords does. A key under properties/patternProperties/$defs is
    a NAME, so its value is walked as a schema and the name itself is not.
    """
    if not isinstance(node, dict):
        return
    yield path, node
    for key, value in node.items():
        if key in ("properties", "patternProperties", "$defs"):
            if isinstance(value, dict):
                for name, sub in value.items():
                    yield from schema_nodes(sub, "%s.%s.%s" % (path, key, name))
        elif key == "additionalProperties":
            if isinstance(value, dict):
                yield from schema_nodes(value, "%s.additionalProperties" % path)
        elif key in ("propertyNames", "items"):
            yield from schema_nodes(value, "%s.%s" % (path, key))
        elif key == "oneOf":
            for index, sub in enumerate(value):
                yield from schema_nodes(sub, "%s.oneOf[%d]" % (path, index))


class SchemaObjectsAreClosed(unittest.TestCase):
    """Every object in seats.schema.json is closed -- it either sets
    additionalProperties false (a fixed key set) or constrains its keys with
    propertyNames (an alias-keyed map). This walks the whole file rather than naming
    the maps, so a new open object added later fails here.
    """

    ALLOWED_OPEN = set()

    # A node counts as an object schema when it says so with `type`, and also when it
    # only carries an object keyword: a node with `properties` or `propertyNames` and
    # no `type` constrains an object just as much, and walking only `type` would skip
    # it -- letting a new open object in unnoticed.
    OBJECT_KEYWORDS = ("properties", "patternProperties", "propertyNames",
                       "additionalProperties")

    @classmethod
    def is_object_schema(cls, node):
        declared = node.get("type")
        types = declared if isinstance(declared, list) else [declared]
        if "object" in types:
            return True
        return any(keyword in node for keyword in cls.OBJECT_KEYWORDS)

    def test_every_object_schema_is_closed_or_has_propertyNames(self):
        schema = load_schema_file()
        open_objects = []
        for path, node in schema_nodes(schema):
            if not self.is_object_schema(node):
                continue
            if node.get("additionalProperties") is False or "propertyNames" in node:
                continue
            open_objects.append(path)
        self.assertEqual(sorted(open_objects), sorted(self.ALLOWED_OPEN),
                         "object schema(s) that neither close nor key-constrain")

    def test_the_walker_sees_the_objects_it_is_meant_to_see(self):
        """Pin the retained objects and the budget schema paths."""
        # A floor, so the test above cannot pass by walking nothing, plus a pin on how
        # many object schemas the widened rule above reaches. The count is the true
        # count of the committed seats.schema.json: today every object schema in the
        # file also declares type "object", so widening the rule to the object
        # keywords added no node -- the pin is what will show that if it ever does.
        schema = load_schema_file()
        nodes = list(schema_nodes(schema))
        paths = {path for path, node in nodes}
        object_paths = [path for path, node in nodes if self.is_object_schema(node)]
        self.assertEqual(len(object_paths), 25)
        for expected in ("$", "$.properties.models",
                         "$.properties.rules.properties.workflow_effort_cap",
                         "$.properties.sizing.properties.codex_window",
                         "$.properties.rates.properties.codex",
                         "$.properties.rates.properties.claude",
                         "$.$defs.codex_rate_history", "$.$defs.claude_rate_history",
                         "$.$defs.codex_rate", "$.$defs.claude_rate",
                         "$.properties.handoff.properties.compaction",
                         "$.properties.handoff.properties.compaction.properties.points",
                         ):
            self.assertIn(expected, paths)


class SchemaFileIsReadThroughReadJson(unittest.TestCase):
    """_load_schema goes through _read_json like every other read:
    a missing or unparseable seats.schema.json is INVALID_TABLE, not a traceback.
    """

    def _with_schema_path(self, path):
        seat_mod = H.seat()
        original = seat_mod._default_schema_path
        seat_mod._default_schema_path = lambda: path
        self.addCleanup(setattr, seat_mod, "_default_schema_path", original)
        return seat_mod

    def test_a_missing_schema_file_is_invalid_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            seat_mod = self._with_schema_path(os.path.join(tmp, "nope.schema.json"))
            with self.assertRaises(seat_mod.SeatError) as cm:
                seat_mod.check_table(H.raw_table())
            self.assertEqual(cm.exception.code, "INVALID_TABLE")

    def test_an_unparseable_schema_file_is_invalid_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "broken.schema.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("not json")
            seat_mod = self._with_schema_path(path)
            with self.assertRaises(seat_mod.SeatError) as cm:
                seat_mod.check_table(H.raw_table())
            self.assertEqual(cm.exception.code, "INVALID_TABLE")


class CommittedTableValidates(unittest.TestCase):
    def test_seats_json_validates_with_zero_problems(self):
        raw = H.raw_table()
        schema = load_schema_file()
        problems = H.seat().validate_schema(raw, schema)
        self.assertEqual(problems, [])

    def test_check_table_accepts_the_committed_table(self):
        H.seat().check_table(H.raw_table())  # must not raise


class UnsupportedKeywordRaises(unittest.TestCase):
    """validate_schema raises SeatError INVALID_TABLE on a keyword outside the subset,
    so a rule can never pass by being silently ignored.
    """

    def test_unsupported_keyword_raises_invalid_table(self):
        # anyOf was supported but unused, so it now fails like other out-of-subset keys.
        cases = (
            ("if", {}, {"type": "object", "if": {"type": "object"}}),
            ("anyOf", "x", {"anyOf": [{"type": "string"}, {"type": "integer"}]}),
            ("uniqueItems", [], {"type": "array", "uniqueItems": True}),
        )
        seat_mod = H.seat()
        for keyword, instance, schema in cases:
            with self.subTest(keyword=keyword):
                with self.assertRaises(seat_mod.SeatError) as cm:
                    seat_mod.validate_schema(instance, schema)
                self.assertEqual(cm.exception.code, "INVALID_TABLE")


class ValidatorKeywords(unittest.TestCase):
    """Unit tests of validate_schema itself on tiny schemas, one per supported keyword
    that carries validation logic (structural-only keywords like $schema/$id/title/
    description are exercised implicitly by the other tests).
    """

    def test_type_as_list(self):
        schema = {"type": ["string", "null"]}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema("x", schema), [])
        self.assertEqual(seat_mod.validate_schema(None, schema), [])
        self.assertNotEqual(seat_mod.validate_schema(1, schema), [])

    def test_additional_properties_false(self):
        schema = {"type": "object", "additionalProperties": False,
                  "properties": {"a": {"type": "string"}}}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema({"a": "x"}, schema), [])
        self.assertNotEqual(seat_mod.validate_schema({"a": "x", "b": 1}, schema), [])

    def test_additional_properties_as_schema(self):
        schema = {"type": "object", "additionalProperties": {"type": "integer"}}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema({"a": 1, "b": 2}, schema), [])
        self.assertNotEqual(seat_mod.validate_schema({"a": "x"}, schema), [])

    def test_ref_into_defs(self):
        schema = {"$defs": {"num": {"type": "integer"}}, "$ref": "#/$defs/num"}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema(5, schema), [])
        self.assertNotEqual(seat_mod.validate_schema("x", schema), [])

    def test_oneOf_with_null(self):
        schema = {"oneOf": [{"type": "null"}, {"type": "integer"}]}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema(None, schema), [])
        self.assertEqual(seat_mod.validate_schema(3, schema), [])
        self.assertNotEqual(seat_mod.validate_schema("x", schema), [])

    def test_propertyNames(self):
        schema = {"type": "object", "propertyNames": {"pattern": "^[a-z]+$"}}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema({"abc": 1}, schema), [])
        self.assertNotEqual(seat_mod.validate_schema({"ABC": 1}, schema), [])

    def test_pattern(self):
        seat_mod = H.seat()
        with self.subTest(case="basic_pattern"):
            schema = {"type": "string", "pattern": "^[a-z0-9_]+$"}
            self.assertEqual(seat_mod.validate_schema("abc_1", schema), [])
            self.assertNotEqual(seat_mod.validate_schema("Abc", schema), [])

        # Python's `$` also matches just before a trailing newline, so "opus\n"
        # would otherwise pass an anchored pattern and unkey the Opus cap.
        with self.subTest(case="trailing_newline_anchor"):
            schema = {"type": "string", "pattern": "^[a-z]+$"}
            self.assertEqual(seat_mod.validate_schema("opus", schema), [])
            self.assertNotEqual(seat_mod.validate_schema("opus\n", schema), [])

        # An anchor may be inside an alternation or group, not just at the end.
        for pattern in ("^(opus|sonnet)$|^haiku$", "^([a-z]+$)"):
            with self.subTest(case="anchor_not_final", pattern=pattern):
                schema = {"type": "string", "pattern": pattern}
                self.assertEqual(seat_mod.validate_schema("opus", schema), [], pattern)
                self.assertNotEqual(seat_mod.validate_schema("opus\n", schema), [], pattern)

        with self.subTest(case="dollar_inside_character_class"):
            schema = {"type": "string", "pattern": "^[a-z$]+$"}
            self.assertEqual(seat_mod.validate_schema("co$t", schema), [])
            self.assertNotEqual(seat_mod.validate_schema("co$t\n", schema), [])

        with self.subTest(case="escaped_dollar"):
            schema = {"type": "string", "pattern": "^[a-z]+\\$$"}
            self.assertEqual(seat_mod.validate_schema("cost$", schema), [])
            self.assertNotEqual(seat_mod.validate_schema("cost$\n", schema), [])

    def test_minimum(self):
        schema = {"type": "integer", "minimum": 1}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema(1, schema), [])
        self.assertNotEqual(seat_mod.validate_schema(0, schema), [])

    def test_minItems(self):
        schema = {"type": "array", "minItems": 1}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema([1], schema), [])
        self.assertNotEqual(seat_mod.validate_schema([], schema), [])

    def test_const(self):
        schema = {"const": "orchestration-kit"}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema("orchestration-kit", schema), [])
        self.assertNotEqual(seat_mod.validate_schema("other", schema), [])

    def test_enum(self):
        schema = {"enum": ["a", "b"]}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema("a", schema), [])
        self.assertNotEqual(seat_mod.validate_schema("c", schema), [])

    def test_integer_rule(self):
        # A JSON number with no fractional part passes, even when Python parsed it as a
        # float; a fractional value fails; bool is always refused, both True and False,
        # because Python's bool is a subclass of int.
        schema = {"type": "integer"}
        seat_mod = H.seat()
        self.assertEqual(seat_mod.validate_schema(1200, schema), [])
        self.assertEqual(seat_mod.validate_schema(1200.0, schema), [])
        self.assertNotEqual(seat_mod.validate_schema(1200.5, schema), [])
        self.assertNotEqual(seat_mod.validate_schema(True, schema), [])
        self.assertNotEqual(seat_mod.validate_schema(False, schema), [])


class SchemaMutations(unittest.TestCase):
    """One mutation test per schema-level shape rule, each
    breaking a copy of the committed table and expecting check_table to raise
    SeatError INVALID_TABLE.
    """

    def assert_invalid(self, raw):
        seat_mod = H.seat()
        with self.assertRaises(seat_mod.SeatError) as cm:
            seat_mod.check_table(raw)
        self.assertEqual(cm.exception.code, "INVALID_TABLE")

    def test_unknown_top_level_key(self):
        raw = H.raw_table()
        raw["extra_top_level_key"] = True
        self.assert_invalid(raw)

    def test_model_id_containing_bracket(self):
        raw = H.raw_table()
        raw["models"]["sonnet"] = "claude-sonnet-5[1m]"
        self.assert_invalid(raw)

    def test_table_version_2(self):
        raw = H.raw_table()
        raw["table_version"] = 2
        self.assert_invalid(raw)


class OtherTopLevelShape(unittest.TestCase):
    """Schema-shape coverage for the remaining top-level keys, so every
    key of seats.json is pinned by at least one test.
    """

    def assert_invalid(self, raw):
        seat_mod = H.seat()
        with self.assertRaises(seat_mod.SeatError) as cm:
            seat_mod.check_table(raw)
        self.assertEqual(cm.exception.code, "INVALID_TABLE")

    def test_doc_wrong_type(self):
        raw = H.raw_table()
        raw["_doc"] = 5
        self.assert_invalid(raw)

    def test_plugin_wrong_const(self):
        raw = H.raw_table()
        raw["plugin"] = "something-else"
        self.assert_invalid(raw)

    def test_effort_order_empty(self):
        raw = H.raw_table()
        raw["effort_order"] = []
        self.assert_invalid(raw)

    def test_notes_missing_required_key(self):
        raw = H.raw_table()
        del raw["notes"]["choose_by"]
        self.assert_invalid(raw)

    def test_engine_modes_bad_engine_name(self):
        raw = H.raw_table()
        raw["engine_modes"]["both"] = ["codex", "claude", "carrier-pigeon"]
        self.assert_invalid(raw)

    def test_tiers_bad_pattern(self):
        raw = H.raw_table()
        raw["tiers"]["claude"].append("BadName")
        self.assert_invalid(raw)

    def test_rules_unknown_key(self):
        raw = H.raw_table()
        raw["rules"]["bogus"] = []
        self.assert_invalid(raw)


class BudgetSchema(unittest.TestCase):
    def _rejects(self, changes):
        seat = H.seat()
        for index, change in enumerate(changes):
            with self.subTest(mutation=index):
                raw = H.raw_table()
                change(raw)
                with self.assertRaises(seat.SeatError) as cm:
                    seat.check_table(raw)
                self.assertEqual(cm.exception.code, "INVALID_TABLE")

    def test_rates_shape_mutations(self):
        """1. Pin every dated rate and reject the retired and malformed shapes."""
        raw = H.raw_table()
        seat = H.seat()
        seat.check_table(raw)
        codex_rows = {"gpt-6-astra": ("2026-09-11", 250, 25, 1250),
                      "gpt-6.1-terra": ("2026-10-26", 25, 1.25, 125),
                      "gpt-6-sol": ("2026-09-22", 50, 5, 250),
                      "gpt-6.1-sol": ("2026-09-29", 50, 2.5, 250),
                      "gpt-6.2-astra": ("2026-11-17", 200, 10, 1000),
                      "gpt-6.3-astra": ("2026-12-11", 200, 10, 1000),
                      "gpt-6.2-sol": ("2026-11-17", 50, 2.5, 250),
                      "gpt-6-luna": ("2026-09-22", 2.5, 0.25, 12.5),
                      "gpt-5.6-sol": ("2026-09-11", 100, 10, 500),
                      "gpt-5.6-luna": ("2026-09-11", 5, 0.5, 30),
                      "gpt-5.6-terra": ("2026-09-11", 50, 5, 300)}
        codex = {n: {d: dict(zip(("input", "cached_input", "output"), v))}
                 for n, (d, *v) in codex_rows.items()}
        claude_rows = [
            ("claude-fable-5-1", "2026-09-22", 10, 12.5, 20, 0.25, 50),
            ("claude-fable-5-2", "2026-11-09", 8, 10, 16, 0.2, 40),
            ("claude-opus-5-6", "2026-12-21", 4, 5, 8, 0.2, 20),
            ("claude-opus-5-5", "2026-09-22", 4, 5, 8, 0.2, 20),
            ("claude-opus-5", "2026-09-22", 5, 6.25, 10, 0.5, 25),
            ("claude-sonnet-5-6", "2026-12-21", 2, 2.5, 4, 0.1, 10),
            ("claude-sonnet-5-5", "2026-09-28", 2, 2.5, 4, 0.2, 10),
            ("claude-sonnet-5-5", "2026-10-07", 2, 2.5, 4, 0.1, 10),
            ("claude-sonnet-5", "2026-09-22", 2, 2.5, 4, 0.2, 10),
            ("claude-haiku-5-5", "2026-10-07", 0.1, 0.125, 0.2, 0.01, 0.5),
            ("claude-haiku-4-5", "2026-09-22", 1, 1.25, 2, 0.1, 5),
            ("claude-fable", "2026-09-22", 10, 12.5, 20, 1, 50),
            ("claude-mythos", "2026-09-22", 10, 12.5, 20, 1, 50),
            ("claude-opus", "2026-09-22", 5, 6.25, 10, 0.5, 25),
            ("claude-sonnet", "2026-09-22", 3, 3.75, 6, 0.3, 15),
            ("claude-haiku", "2026-09-22", 1, 1.25, 2, 0.1, 5)]
        fields = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")
        claude = {}
        for name, date, *values in claude_rows:
            claude.setdefault(name, {})[date] = dict(zip(fields, values))
        for engine, expected in (("codex", codex), ("claude", claude)):
            rows = raw["rates"][engine]
            prices = {name: {date: {k: v for k, v in row.items() if k not in ("source", "assumption")}
                             for date, row in dated.items()} for name, dated in rows.items()}
            self.assertEqual(prices, expected)
            for name, dated in rows.items():
                for date, row in dated.items():
                    self.assertTrue(row["source"], (name, date))
        r = lambda t: t["rates"]["codex"]["gpt-6-sol"]["2026-09-22"]
        self._rejects([lambda t: t["rates"].update(codex_credits_per_mtok={}),
            lambda t: t["rates"]["codex"].update({"gpt-6-sol": {"2026-09-22": [50, 5, 250]}}),
            lambda t: r(t).pop("output"), lambda t: r(t).update(extra=1),
            lambda t: r(t).update(cache_write=0),
            lambda t: r(t).update(input=-1), lambda t: r(t).update(input=True),
            lambda t: t["rates"]["codex"].update({"sol": t["rates"]["codex"].pop("gpt-6-sol")}),
            lambda t: t["rates"]["codex"]["gpt-6-sol"].update({"2026-9-22":
                t["rates"]["codex"]["gpt-6-sol"].pop("2026-09-22")}), lambda t: r(t).pop("source"),
            lambda t: t["rates"]["claude"]["claude-opus-5-5"]["2026-09-22"].pop("cache_write_1h"),
            lambda t: t["rates"]["claude"].update({"opus": {}})])

    def test_sizing_shape_mutations(self):
        """2. Pin sizing policy and reject retired fields and invalid values."""
        raw = H.raw_table()
        seat = H.seat()
        seat.check_table(raw)
        sizing = raw["sizing"]
        window = sizing["codex_window"]
        self.assertEqual((window["credits_per_point"], window["effective_from"], window["status"]),
                         (73, "2026-09-22", "PROVISIONAL"))
        self.assertEqual((sizing["history_days"], sizing["min_solved_items"], sizing["max_excluded_share"]),
                         (28, 3, 0.2))
        w = lambda t: t["sizing"]["codex_window"]
        self._rejects([lambda t: t["sizing"].update(points_per_mtok_metered={}),
            lambda t: w(t).update(credits_per_point=0), lambda t: w(t).update(credits_per_point=True),
            lambda t: w(t).pop("source"), lambda t: t["sizing"].update(history_days=0),
            lambda t: t["sizing"].update(history_days=1.5), lambda t: t["sizing"].update(min_solved_items=0),
            lambda t: w(t).update(status="UNKNOWN"), lambda t: t["sizing"].pop("max_excluded_share"),
            lambda t: t["sizing"].update(max_excluded_share=0),
            lambda t: t["sizing"].update(max_excluded_share=-1),
            lambda t: t["sizing"].update(max_excluded_share=True),
            lambda t: t["sizing"].update(max_excluded_share="0.2")])

    def test_handoff_shape_mutations(self):
        """Pin the compaction points and reject retired and bad shapes."""
        raw = H.raw_table()
        seat = H.seat()
        seat.check_table(raw)
        points = {"claude-fable-5-2": 967000, "claude-fable-5-1": 967000, "claude-opus-5": 967000,
                  "claude-sonnet-5": 967000,
                  "claude-opus-5-6": 367000, "claude-sonnet-5-6": 367000}
        self.assertEqual(raw["handoff"]["compaction"]["points"], points)
        h = lambda t: t["handoff"]
        c = lambda t: t["handoff"]["compaction"]
        self._rejects([
            lambda t: h(t).update(api_calls=100), lambda t: h(t).update(context_tokens=1),
            lambda t: h(t).update(at_limit=True), lambda t: h(t).update(block_at=1),
            lambda t: h(t).update(unknown_member="x"), lambda t: c(t).update(unknown_member="x"),
            lambda t: h(t).pop("decision"), lambda t: h(t).pop("compaction"),
            lambda t: h(t).pop("at_breakpoint"), lambda t: c(t).pop("_source"),
            lambda t: c(t).pop("points"),
            lambda t: c(t)["points"].update({"claude-opus-5-5": 967000.5}),
            lambda t: c(t)["points"].update({"claude-opus-5-5": "967000"}),
            lambda t: c(t)["points"].update({"claude-opus-5-5": 0}),
            lambda t: c(t)["points"].update({"claude-opus-5-5": -1}),
            lambda t: c(t)["points"].update({"claude-opus-5-5": True}),
            lambda t: c(t)["points"].update({"gpt-6-sol": 967000}),
            lambda t: c(t)["points"].update({"Claude-opus-5-5": 967000}),
            lambda t: c(t)["points"].update({"claude-Opus": 967000}),
        ])

        empty_points = H.raw_table()
        empty_points["handoff"]["compaction"]["points"] = {}
        seat.check_table(empty_points)
        budget = FH.load_budget()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "table.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(empty_points, handle)
            with self.assertRaises(budget.BudgetError) as cm:
                budget.load_budget_table(path)
        self.assertEqual(cm.exception.code, "INVALID_TABLE")


if __name__ == "__main__":
    unittest.main()
