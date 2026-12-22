"""Synthetic status-line samples; no vendor or credential access."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("claude_pace", str(ROOT / "bin/claude-pace"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
PACE = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(PACE)
NOW = 1800000000


class ClaudePace(unittest.TestCase):
    def sample(self, used=60, at=NOW, reset=NOW + 302400):
        return {"at": at, "rate_limits": {"seven_day": {
            "used_percentage": used, "resets_at": reset}}}

    def run_pace(self, raw, stdin=False, env_path=False):
        with tempfile.TemporaryDirectory() as tmp:
            source, state = Path(tmp, "meter.json"), Path(tmp, "state")
            if raw is not None:
                source.write_text(raw, encoding="utf-8")
            env = {"OKIT_STATE_DIR": str(state), "CLAUDE_PACE_FILE": str(source)}
            args = ["--stdin"] if stdin else [] if env_path else [str(source)]
            output = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(PACE.time, "time", return_value=NOW), \
                    mock.patch("sys.stdin", io.StringIO(raw or "")), contextlib.redirect_stdout(output), \
                    mock.patch.object(PACE.os, "replace", wraps=os.replace) as replace:
                self.assertEqual(PACE.main(args), 0)
            replace.assert_called_once()
            self.assertEqual(list(state.glob(".claude-pace-*")), [])
            result = json.loads((state / "claude-pace.json").read_text(encoding="utf-8"))
            self.assertEqual(len(output.getvalue().splitlines()), 1)
            self.assertIn(result["state"], output.getvalue())
            self.assertEqual(set(result), {"observed_at", "used_percentage", "resets_at",
                                           "linear_percentage", "state"})
            return result

    def test_file_and_stdin_samples(self):
        cases = [(self.sample(), "ahead"), (self.sample(50), "on_pace"),
                 (self.sample(20), "on_pace"), (self.sample(at=NOW - 901), "unknown"),
                 (None, "unknown"), ("{broken", "unknown"), ({}, "unknown"),
                 (self.sample(at=NOW + 1), "unknown"), (self.sample(reset=NOW), "unknown"),
                 (self.sample(reset=NOW - 1), "unknown"), (self.sample(used=True), "unknown"),
                 (self.sample(used=float("nan")), "unknown"), (self.sample(used=101), "unknown"),
                 (self.sample(used=10 ** 400), "unknown"),
                 (self.sample(at=NOW - 900), "ahead"), ([], "unknown")]
        for stdin in (False, True):
            for sample, expected in cases:
                with self.subTest(stdin=stdin, sample=sample):
                    raw = sample if isinstance(sample, str) or sample is None else json.dumps(sample)
                    result = self.run_pace(raw, stdin)
                    self.assertEqual(result["state"], expected)
                    if expected != "unknown":
                        self.assertEqual(result["linear_percentage"], 50)
                        self.assertEqual(result["observed_at"], sample["at"])
                    else:
                        self.assertIsNone(result["used_percentage"])

    def test_environment_and_live_stdin(self):
        self.assertEqual(self.run_pace(json.dumps(self.sample()), env_path=True)["state"], "ahead")
        sample = self.sample()
        del sample["at"]
        self.assertEqual(self.run_pace(json.dumps(sample), stdin=True)["observed_at"], NOW)
        self.assertEqual(self.run_pace(json.dumps(sample["rate_limits"]), stdin=True)["state"], "ahead")
        result = self.run_pace(json.dumps(self.sample(reset=NOW + 604801)))
        self.assertEqual(result["linear_percentage"], 0)

    def test_new_week_and_old_reset(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"OKIT_STATE_DIR": tmp}), \
                mock.patch.object(PACE.time, "time", return_value=NOW), \
                contextlib.redirect_stdout(io.StringIO()):
            for reset, expected in ((NOW + 302400, NOW + 302400), (NOW + 604800, NOW + 604800),
                                    (NOW + 302400, NOW + 604800)):
                with mock.patch("sys.stdin", io.StringIO(json.dumps(self.sample(reset=reset)))):
                    PACE.main(["--stdin"])
                result = json.loads(Path(tmp, "claude-pace.json").read_text(encoding="utf-8"))
                self.assertEqual(result["resets_at"], expected)

    def test_empty_state_directory_uses_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd, state = os.getcwd(), Path(tmp, "default")
            try:
                os.chdir(tmp)
                with mock.patch.dict(os.environ, {"OKIT_STATE_DIR": ""}), \
                        mock.patch.object(PACE.Path, "expanduser", autospec=True,
                                          side_effect=lambda p: state if str(p).startswith("~") else p), \
                        mock.patch("sys.stdin", io.StringIO(json.dumps(self.sample()))), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(PACE.main(["--stdin"]), 0)
                self.assertTrue((state / "claude-pace.json").is_file())
                self.assertFalse(Path(tmp, "claude-pace.json").exists())
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
