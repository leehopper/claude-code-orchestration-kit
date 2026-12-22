"""Shared routing-table fixtures and the validation CLI runner."""
import copy
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEAT_BIN = os.path.join(ROOT, "bin", "seat")
SEATS_JSON = os.path.join(ROOT, "seats.json")
SCHEMA_JSON = os.path.join(ROOT, "seats.schema.json")

NOW = "2026-09-21T20:00:00Z"

_SEAT_MODULE = None
_RAW_CACHE = None


def seat():
    """Load bin/seat as module 'seat_cli' and cache it. Nothing here touches bin/seat
    at import time of this file: the load happens only when a test calls seat().
    """
    global _SEAT_MODULE
    if _SEAT_MODULE is None:
        if not os.path.isfile(SEAT_BIN):
            # A plain AssertionError, not an import error, so a test that calls seat()
            # before bin/seat exists fails red instead of crashing at collection.
            raise AssertionError("bin/seat does not exist yet")
        loader = importlib.machinery.SourceFileLoader("seat_cli", SEAT_BIN)
        spec = importlib.util.spec_from_loader("seat_cli", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        _SEAT_MODULE = module
    return _SEAT_MODULE


def raw_table():
    """A fresh deep copy of the parsed seats.json, so a test can mutate it freely."""
    global _RAW_CACHE
    if _RAW_CACHE is None:
        with open(SEATS_JSON, "r", encoding="utf-8") as handle:
            _RAW_CACHE = json.load(handle)
    return copy.deepcopy(_RAW_CACHE)


def resolved(mode, now=NOW, raw=None):
    return seat().resolve_table(raw if raw is not None else raw_table(), now, engine_mode=mode)


def real_model_id(alias):
    """The full model id the real seats.json currently binds to a models alias
    (e.g. "opus", "sol"), so a test pins the live table's value instead of a
    literal that goes stale on the next model bump.
    """
    return raw_table()["models"][alias]


def expiring_raw(until="2026-09-25T21:03:00Z", after="both"):
    """A fresh deep copy of raw_table() wired with engine_mode "claude_only" and
    an engine_mode_until/engine_mode_after pair, since the live table carries
    no such pair and cannot exercise the expiry/revert-clause mechanisms on
    its own. Used by tests/test_seat_resolve.py.
    """
    raw = raw_table()
    raw["engine_mode"] = "claude_only"
    raw["engine_mode_until"] = until
    raw["engine_mode_after"] = after
    return raw


def run_cli(*args, cwd=None):
    """Run bin/seat with the current interpreter. Never raises on a non-zero exit;
    the caller checks returncode and stdout/stderr itself.
    """
    return subprocess.run([sys.executable, SEAT_BIN, *args], cwd=cwd or ROOT,
                          capture_output=True, text=True)
