"""Contract tests for bin/evidence."""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVIDENCE_BIN = os.path.join(ROOT, "bin", "evidence")


def evidence():
    """Load the CLI only when a test requests it, so a missing file is a red test."""
    if not os.path.isfile(EVIDENCE_BIN):
        raise AssertionError("bin/evidence does not exist yet")
    loader = importlib.machinery.SourceFileLoader("evidence_cli", EVIDENCE_BIN)
    spec = importlib.util.spec_from_loader("evidence_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Evidence(unittest.TestCase):
    def git(self, repo, *args):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")}
        proc = subprocess.run(["git", "-C", repo, *args], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        return proc.stdout.decode("utf-8").strip()

    def init_repo(self, repo):
        os.makedirs(repo)
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")}
        proc = subprocess.run(["git", "init", "-q", repo], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.git(repo, "config", "user.name", "Evidence Test")
        self.git(repo, "config", "user.email", "evidence@example.invalid")

    def write(self, path, content):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)

    def commit(self, repo, message):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", message)
        return self.git(repo, "rev-parse", "HEAD")

    def tree(self, repo, revision):
        return self.git(repo, "rev-parse", revision + "^{tree}")

    def manifest(self, repo, tip, log_path, exit_code=0, patterns=None, argv=None):
        return {
            "v": 1,
            "gates": [{
                "id": "unit",
                "cwd": repo,
                "argv": argv if argv is not None else [sys.executable, "-c", "pass"],
                "patterns": patterns if patterns is not None else [],
                "log_path": log_path,
                "exit_code": exit_code,
                "tree": self.tree(repo, tip),
            }],
        }

    def write_json(self, path, value):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(value, handle)

    def call_main(self, module, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = module.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def call_cli(self, module, repo, base, parent, tip, manifest_path, out=None):
        argv = ["--repo", repo, "--base", base, "--parent", parent, "--tip", tip,
                "--gates", manifest_path]
        if out is not None:
            argv.extend(["--out", out])
        return self.call_main(module, argv)

    def assert_cli_error(self, result, code, exit_code):
        actual, stdout, stderr = result
        self.assertEqual(actual, exit_code, stderr)
        self.assertEqual(stdout, "")
        lines = stderr.splitlines()
        self.assertEqual(len(lines), 1, stderr)
        self.assertRegex(lines[0], r"^evidence: [A-Z_]+: .+$")
        self.assertTrue(lines[0].startswith("evidence: " + code + ": "), stderr)

    def empty_diff_repo(self, repo):
        self.init_repo(repo)
        self.write(os.path.join(repo, "README.txt"), b"synthetic repository\n")
        base = self.commit(repo, "base")
        return base, base

    def test_36_tree_files_counts_and_hashes(self):
        module = evidence()
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            self.init_repo(repo)
            self.write(os.path.join(repo, "change.txt"), b"old\nkeep\n")
            self.write(os.path.join(repo, "deleted.txt"), b"gone\n")
            self.write(os.path.join(repo, "binary.dat"), b"\x00old")
            os.symlink("target.txt", os.path.join(repo, "kind"))
            base = self.commit(repo, "base")

            self.write(os.path.join(repo, "change.txt"), b"new\nkeep\nadded\n")
            os.unlink(os.path.join(repo, "deleted.txt"))
            self.write(os.path.join(repo, "binary.dat"), b"\x00new!")
            os.unlink(os.path.join(repo, "kind"))
            self.write(os.path.join(repo, "kind"), b"target.txt")
            self.write(os.path.join(repo, "added.txt"), b"new\n")
            tip = self.commit(repo, "tip")

            log_path = os.path.join(tmp, "unit.log")
            self.write(log_path, b"no selected lines\n")
            manifest = self.manifest(repo, tip, log_path)
            result = module.collect_evidence(repo, base, base, tip, manifest)

            self.assertEqual(sorted(result), [
                "base", "clean", "counts", "files", "gates", "gates_passed", "parent",
                "repo", "tip", "tree", "v",
            ])
            self.assertEqual((result["v"], result["repo"], result["base"], result["parent"],
                              result["tip"], result["tree"], result["clean"],
                              result["gates_passed"]),
                             (1, repo, base, base, tip, self.tree(repo, tip), True, True))
            self.assertEqual([item["path"] for item in result["files"]], [
                "added.txt", "binary.dat", "change.txt", "deleted.txt", "kind",
            ])

            added = result["files"][0]
            self.assertEqual(added, {
                "path": "added.txt", "status": "A", "base_mode": None,
                "tip_mode": "100644", "base_sha256": None,
                "tip_sha256": hashlib.sha256(b"new\n").hexdigest(), "base_bytes": None,
                "tip_bytes": 4, "added_lines": 1, "deleted_lines": 0,
            })
            binary = result["files"][1]
            self.assertEqual(binary, {
                "path": "binary.dat", "status": "M", "base_mode": "100644",
                "tip_mode": "100644", "base_sha256": hashlib.sha256(b"\x00old").hexdigest(),
                "tip_sha256": hashlib.sha256(b"\x00new!").hexdigest(), "base_bytes": 4,
                "tip_bytes": 5, "added_lines": None, "deleted_lines": None,
            })
            self.assertEqual(result["files"][2], {
                "path": "change.txt", "status": "M", "base_mode": "100644",
                "tip_mode": "100644", "base_sha256": hashlib.sha256(b"old\nkeep\n").hexdigest(),
                "tip_sha256": hashlib.sha256(b"new\nkeep\nadded\n").hexdigest(),
                "base_bytes": 9, "tip_bytes": 15, "added_lines": 2, "deleted_lines": 1,
            })
            self.assertEqual(result["files"][3], {
                "path": "deleted.txt", "status": "D", "base_mode": "100644",
                "tip_mode": None, "base_sha256": hashlib.sha256(b"gone\n").hexdigest(),
                "tip_sha256": None, "base_bytes": 5, "tip_bytes": None,
                "added_lines": 0, "deleted_lines": 1,
            })
            self.assertEqual(result["files"][4], {
                "path": "kind", "status": "T", "base_mode": "120000",
                "tip_mode": "100644", "base_sha256": hashlib.sha256(b"target.txt").hexdigest(),
                "tip_sha256": hashlib.sha256(b"target.txt").hexdigest(), "base_bytes": 10,
                "tip_bytes": 10, "added_lines": 0, "deleted_lines": 0,
            })
            self.assertEqual(result["counts"], {
                "files": 5, "added_files": 1, "modified_files": 2, "deleted_files": 1,
                "type_changed_files": 1, "added_lines": 3, "deleted_lines": 2,
                "binary_files": 1, "tip_bytes": 34,
            })
            self.assertEqual(result["gates"], [{
                "id": "unit", "cwd": repo, "argv": [sys.executable, "-c", "pass"],
                "exit_code": 0, "tree": self.tree(repo, tip), "log_path": log_path,
                "log_sha256": hashlib.sha256(b"no selected lines\n").hexdigest(), "lines": [],
            }])

    def test_37_gate_lines_verbatim(self):
        module = evidence()
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            base, tip = self.empty_diff_repo(repo)
            logs = [
                b"TREE tree-id\nGATE unit\r\nFINAL complete\nOK (pass)\nFAILED old\n"
                b"Ran 2 tests\nMUTATIONS: 20\nignored\n",
                b"skip\nGATE alpha\r\nignored\n",
                b"no selected line\n",
            ]
            manifest = {"v": 1, "gates": []}
            for index, raw in enumerate(logs):
                log_path = os.path.join(tmp, "gate-%d.log" % index)
                self.write(log_path, raw)
                patterns = ["^GATE", "alpha"] if index == 1 else []
                manifest["gates"].append({
                    "id": "gate-%d" % index, "cwd": repo, "argv": ["synthetic-gate"],
                    "patterns": patterns, "log_path": log_path,
                    "exit_code": 0, "tree": self.tree(repo, tip),
                })

            result = module.collect_evidence(repo, base, base, tip, manifest)
            self.assertEqual(result["gates"][0]["lines"], [
                {"number": 1, "text": "TREE tree-id\n"},
                {"number": 2, "text": "GATE unit\r\n"},
                {"number": 3, "text": "FINAL complete\n"},
                {"number": 4, "text": "OK (pass)\n"},
                {"number": 5, "text": "FAILED old\n"},
                {"number": 6, "text": "Ran 2 tests\n"},
                {"number": 7, "text": "MUTATIONS: 20\n"},
            ])
            self.assertEqual(result["gates"][1]["lines"], [
                {"number": 2, "text": "GATE alpha\r\n"},
            ])
            self.assertEqual(result["gates"][2]["lines"], [])
            for index, raw in enumerate(logs):
                self.assertEqual(result["gates"][index]["log_sha256"],
                                 hashlib.sha256(raw).hexdigest())

    def test_38_evidence_exit_codes(self):
        module = evidence()
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            base, tip = self.empty_diff_repo(repo)
            log_path = os.path.join(tmp, "unit.log")
            self.write(log_path, b"OK pass\n")
            manifest = self.manifest(repo, tip, log_path)

            manifest_path = os.path.join(tmp, "manifest.json")
            self.write_json(manifest_path, manifest)
            code, stdout, stderr = self.call_cli(module, repo, base, base, tip, manifest_path)
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(len(stdout.splitlines()), 1)
            self.assertTrue(json.loads(stdout)["gates_passed"])

            failed_gate = json.loads(json.dumps(manifest))
            failed_gate["gates"][0]["exit_code"] = 4
            self.write_json(manifest_path, failed_gate)
            code, stdout, stderr = self.call_cli(module, repo, base, base, tip, manifest_path)
            self.assertEqual((code, stderr), (1, ""))
            self.assertFalse(json.loads(stdout)["gates_passed"])

            self.assert_cli_error(self.call_main(module, []), "USAGE", 2)

            bad_json = os.path.join(tmp, "bad-json.json")
            self.write(bad_json, b"{")
            self.assert_cli_error(self.call_cli(module, repo, base, base, tip, bad_json),
                                  "BAD_MANIFEST", 2)

            bad_pattern = json.loads(json.dumps(manifest))
            bad_pattern["gates"][0]["patterns"] = ["["]
            self.write_json(manifest_path, bad_pattern)
            self.assert_cli_error(self.call_cli(module, repo, base, base, tip, manifest_path),
                                  "BAD_PATTERN", 2)

            self.write_json(manifest_path, manifest)
            non_repo = os.path.join(tmp, "not-a-repo")
            os.mkdir(non_repo)
            self.assert_cli_error(self.call_cli(module, non_repo, base, base, tip, manifest_path),
                                  "GIT_ERROR", 3)

            dirty_path = os.path.join(repo, "untracked.txt")
            self.write(dirty_path, b"dirty\n")
            self.assert_cli_error(self.call_cli(module, repo, base, base, tip, manifest_path),
                                  "DIRTY_TREE", 3)
            os.unlink(dirty_path)

            stale = json.loads(json.dumps(manifest))
            stale["gates"][0]["tree"] = "0" * 40
            self.write_json(manifest_path, stale)
            self.assert_cli_error(self.call_cli(module, repo, base, base, tip, manifest_path),
                                  "STALE_TREE", 3)

            missing_log = json.loads(json.dumps(manifest))
            missing_log["gates"][0]["log_path"] = os.path.join(tmp, "missing.log")
            self.write_json(manifest_path, missing_log)
            self.assert_cli_error(self.call_cli(module, repo, base, base, tip, manifest_path),
                                  "LOG_IO", 3)

            bad_encoding = json.loads(json.dumps(manifest))
            bad_encoding["gates"][0]["log_path"] = os.path.join(tmp, "bad-encoding.log")
            self.write(bad_encoding["gates"][0]["log_path"], b"bad \xff\n")
            self.write_json(manifest_path, bad_encoding)
            self.assert_cli_error(self.call_cli(module, repo, base, base, tip, manifest_path),
                                  "LOG_ENCODING", 3)

            linked_repo = os.path.join(tmp, "gitlink-repo")
            self.init_repo(linked_repo)
            self.write(os.path.join(linked_repo, "README.txt"), b"base\n")
            linked_base = self.commit(linked_repo, "base")
            # A gitlink may name any non-null commit id; git refuses the all-zero id. An empty
            # directory at its path keeps the status clean (an uninitialized submodule).
            os.makedirs(os.path.join(linked_repo, "submodule"))
            self.git(linked_repo, "update-index", "--add", "--cacheinfo",
                     "160000,%s,submodule" % linked_base)
            # Commit the index as is: `git add -A` would drop a gitlink with no checkout.
            self.git(linked_repo, "commit", "-qm", "gitlink")
            linked_tip = self.git(linked_repo, "rev-parse", "HEAD")
            linked_manifest = self.manifest(linked_repo, linked_tip, log_path)
            self.write_json(manifest_path, linked_manifest)
            self.assert_cli_error(
                self.call_cli(module, linked_repo, linked_base, linked_base, linked_tip,
                              manifest_path), "UNSUPPORTED_TREE_ENTRY", 3)

            self.write_json(manifest_path, manifest)
            bad_out = os.path.join(tmp, "absent", "evidence.json")
            self.assert_cli_error(
                self.call_cli(module, repo, base, base, tip, manifest_path, bad_out),
                "OUTPUT_IO", 3)
            self.assertFalse(os.path.exists(bad_out))

    def test_39_evidence_never_runs_gates(self):
        module = evidence()
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            base, tip = self.empty_diff_repo(repo)
            marker = os.path.join(tmp, "gate-ran")
            script = os.path.join(tmp, "gate.py")
            self.write(script, b"import pathlib, sys\npathlib.Path(sys.argv[1]).write_text('ran')\n")
            log_path = os.path.join(tmp, "gate.log")
            self.write(log_path, b"OK recorded result\n")
            manifest = self.manifest(repo, tip, log_path, exit_code=7,
                                     argv=[sys.executable, script, marker])
            manifest_path = os.path.join(tmp, "manifest.json")
            self.write_json(manifest_path, manifest)

            code, stdout, stderr = self.call_cli(module, repo, base, base, tip, manifest_path)
            self.assertEqual((code, stderr), (1, ""))
            self.assertEqual(json.loads(stdout)["gates"][0]["exit_code"], 7)
            self.assertFalse(os.path.exists(marker), "evidence executed a gate argv")

    def test_40_output_atomic_and_idempotent(self):
        module = evidence()
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            base, tip = self.empty_diff_repo(repo)
            log_path = os.path.join(tmp, "unit.log")
            self.write(log_path, b"OK pass\n")
            manifest = self.manifest(repo, tip, log_path)
            manifest_path = os.path.join(tmp, "manifest.json")
            out_dir = os.path.join(tmp, "result")
            os.mkdir(out_dir)
            out = os.path.join(out_dir, "evidence.json")

            self.write_json(manifest_path, manifest)
            first = self.call_cli(module, repo, base, base, tip, manifest_path, out)
            self.assertEqual((first[0], first[2]), (0, ""))
            first_bytes = open(out, "rb").read()
            self.assertEqual(first_bytes, first[1].encode("utf-8"))
            self.assertEqual(sorted(os.listdir(out_dir)), ["evidence.json"])

            second = self.call_cli(module, repo, base, base, tip, manifest_path, out)
            self.assertEqual((second[0], second[2]), (0, ""))
            self.assertEqual(open(out, "rb").read(), first_bytes)

            changed = json.loads(json.dumps(manifest))
            changed["gates"][0]["argv"] = ["different-synthetic-command"]
            self.write_json(manifest_path, changed)
            different = self.call_cli(module, repo, base, base, tip, manifest_path, out)
            self.assert_cli_error(different, "OUTPUT_EXISTS", 3)
            self.assertEqual(open(out, "rb").read(), first_bytes)
            self.assertEqual(sorted(os.listdir(out_dir)), ["evidence.json"])


if __name__ == "__main__":
    unittest.main()
