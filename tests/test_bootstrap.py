"""bin/bootstrap and the plugin version-bump rule.

Every run happens in a scratch HOME built under tempfile's directory: HOME, CLAUDE_CONFIG_DIR,
CODEX_HOME and OKIT_MANAGED_ROOT (standing in for /) all point into it, CLAUDE_CODE_PLUGIN_CACHE_DIR is
cleared, and setUp fails if any of them resolves under the real home. claude and codex are stub
programs synthesized on PATH; they replay the real CLIs' output shapes.
bootstrap runs from a git copy of this working tree, so the dirty-tree check sees only the copy.
"""
import ast
import base64
import contextlib
import fnmatch
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_HOME = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
PLUGIN_ID = "orchestration-kit@orchestration-kit"
ANTHROPIC_API = "https://api.anthropic.com"
BEGIN = "<!-- orchestration-kit:routing:begin -->"
END = "<!-- orchestration-kit:routing:end -->"
ROOT_WARNING = ("CLAUDE.md at the plugin root is not loaded as project context. To ship context with "
                "your plugin, use a skill (skills/<name>/SKILL.md) instead.")
COMMANDS = ("codex-fleet", "gauntlet-review", "reconcile", "agent-budget", "seat",
            "model-mix", "claude-pace", "kind")
GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]

CLAUDE_STUB = r'''#!%(python)s
import json, os, sys
stub = os.environ["STUB_DIR"]
state_path = os.path.join(stub, "state.json")
state = json.load(open(state_path))
args = sys.argv[1:]
with open(os.path.join(stub, "calls.jsonl"), "a") as log:
    log.write(json.dumps(["claude"] + args) + "\n")
settings_path = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "settings.json")

def settings(key, name, value):
    data = json.load(open(settings_path)) if os.path.exists(settings_path) else {}
    data.setdefault(key, {})[name] = value
    json.dump(data, open(settings_path, "w"), indent=2)

def manifest(path):
    return json.load(open(os.path.join(path, ".claude-plugin", "plugin.json")))["version"]

def save():
    json.dump(state, open(state_path, "w"))

if args == ["--version"]:
    print(state["claude_version"])
elif args[:2] == ["plugin", "validate"]:
    code, report = state["validate"][os.path.basename(args[-1])]
    print(json.dumps(report, indent=2))
    sys.exit(code)
elif args[:3] == ["plugin", "marketplace", "list"]:
    print(json.dumps(state["marketplaces"]))
elif args[:3] == ["plugin", "marketplace", "add"]:
    state["marketplaces"].append({"name": "orchestration-kit", "source": "directory",
                                  "path": args[3], "installLocation": args[3]})
    settings("extraKnownMarketplaces", "orchestration-kit",
             {"source": {"source": "directory", "path": args[3]}})
    save()
elif args[:2] == ["plugin", "list"]:
    print(json.dumps(state["plugins"]))
elif args[:2] == ["plugin", "install"]:
    where = state["marketplaces"][0]["installLocation"]
    state["plugins"].append({"id": args[2], "version": manifest(where), "scope": "user",
                             "enabled": True, "installPath": "/cache/" + manifest(where)})
    settings("enabledPlugins", args[2], True)
    save()
    print(json.dumps({"command": "install", "outcome": "ok"}))
elif args[:2] == ["plugin", "update"]:
    state["plugins"][0]["version"] = manifest(state["marketplaces"][0]["installLocation"])
    save()
else:
    sys.exit("stub claude: unexpected " + " ".join(args))
'''

CODEX_STUB = r'''#!%(python)s
import json, os, sys
state = json.load(open(os.path.join(os.environ["STUB_DIR"], "state.json")))
with open(os.path.join(os.environ["STUB_DIR"], "calls.jsonl"), "a") as log:
    log.write(json.dumps(["codex"] + sys.argv[1:]) + "\n")
if sys.argv[1:] == ["--version"]:
    print(state["codex_version"])
elif sys.argv[1:] == ["login", "status"]:
    print(state["codex_login"])
else:
    sys.exit("stub codex: unexpected")
'''


def report(warnings=(), errors=()):
    return {"success": not warnings and not errors, "strict": True, "target": "x",
            "manifest": {"errors": [], "warnings": [], "notes": []},
            "contents": [{"file": "CLAUDE.md", "errors": list(errors), "warnings": list(warnings),
                          "notes": []}]}


def id_token(claims):
    """A synthesized three-part token; built at run time so no token-shaped literal is committed."""
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return ".".join(["e30", body, "c2ln"])


def git(cwd, *args):
    result = subprocess.run(["git", *GIT_ID, *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError("git %s: %s" % (" ".join(args), result.stderr))
    return result.stdout


def under_real_home(path):
    resolved = os.path.realpath(path)
    return resolved == REAL_HOME or resolved.startswith(REAL_HOME + os.sep)


def load_bootstrap(kit):
    path = os.path.join(kit, "bin", "bootstrap")
    loader = importlib.machinery.SourceFileLoader("bootstrap_under_test", path)
    spec = importlib.util.spec_from_loader("bootstrap_under_test", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def bump_failures(root, base="origin/main"):
    """Return why plugin files changed since the merge-base without a version bump."""
    def run(*args):
        return subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=root,
                              capture_output=True, text=True)

    merge_base = run("merge-base", base, "HEAD")
    if merge_base.returncode != 0:
        return ["no merge-base with %s; fetch origin" % base]
    base_sha = merge_base.stdout.strip()
    changed = run("diff", "--name-only", base_sha).stdout.splitlines()
    changed += run("ls-files", "--others", "--exclude-standard").stdout.splitlines()
    skipped = ("tests/*", "docs/*", ".githooks/*", ".gitignore", ".github/*", ".gitleaks.toml", "LICENSE", "*.md")
    shipped = ("agents/*", "skills/*", "models.md", "routing-block.md")
    payload = sorted({path for path in changed
                      if any(fnmatch.fnmatchcase(path, glob) for glob in shipped)
                      or not any(fnmatch.fnmatchcase(path, glob) for glob in skipped)})
    if not payload:
        return []
    shown = run("show", base_sha + ":.claude-plugin/plugin.json")
    before = json.loads(shown.stdout)["version"] if shown.returncode == 0 else "0.0.0"
    with open(os.path.join(root, ".claude-plugin", "plugin.json"), encoding="utf-8") as handle:
        now = json.load(handle)["version"]
    if tuple(map(int, now.split("."))) > tuple(map(int, before.split("."))):
        return []
    return ["plugin files changed since %s (%s) but plugin.json's version %s is not above %s"
            % (base, ", ".join(payload), now, before)]


class Scratch(unittest.TestCase):
    """A git copy of the working tree, a scratch HOME and stub CLIs, rebuilt per test."""

    @classmethod
    def setUpClass(cls):
        cls.class_dir = tempfile.mkdtemp(prefix="okit-kit-")
        cls.kit = os.path.join(cls.class_dir, "kit")
        shutil.copytree(ROOT, cls.kit, ignore=shutil.ignore_patterns(".git", "__pycache__", ".tmp*"))
        git(cls.kit, "init", "-q", "-b", "main")
        git(cls.kit, "add", "-A")
        git(cls.kit, "commit", "-q", "-m", "kit copy")
        cls.bootstrap = load_bootstrap(cls.kit)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.class_dir, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="okit-home-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.config = os.path.join(self.home, ".claude")
        self.codex = os.path.join(self.home, ".codex")
        self.stub = os.path.join(self.tmp, "stub")
        for path in (self.config, self.codex, self.stub):
            os.makedirs(path)
        self.claude_md = os.path.join(self.config, "CLAUDE.md")
        self.write(self.claude_md, "# My notes\n\nkeep me\n\n%s\n%s\n\ntail line\n" % (BEGIN, END))
        self.auth(auth_mode="chatgpt", OPENAI_API_KEY=None)
        self.state = {"claude_version": "2.1.354 (Claude Code)", "codex_version": "codex-cli 0.155.0",
                      "codex_login": "Logged in using ChatGPT", "marketplaces": [], "plugins": [],
                      "validate": {"marketplace.json": [0, report()],
                                   "plugin.json": [1, report([{"path": "root", "message": ROOT_WARNING}])]}}
        self.save_state()
        for name, text in (("claude", CLAUDE_STUB), ("codex", CODEX_STUB)):
            self.write(os.path.join(self.stub, name), text % {"python": sys.executable})
            os.chmod(os.path.join(self.stub, name), 0o755)
        os.symlink(shutil.which("git"), os.path.join(self.stub, "git"))
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("ANTHROPIC_", "OPENAI_", "CLAUDE_CODE_PLUGIN_CACHE_DIR"))
               and key.lower() not in ("http_proxy", "https_proxy")}
        env.update(HOME=self.home, CLAUDE_CONFIG_DIR=self.config, CODEX_HOME=self.codex,
                   OKIT_MANAGED_ROOT=os.path.join(self.tmp, "managed"),
                   PATH=self.stub + os.pathsep + "/usr/bin:/bin", STUB_DIR=self.stub)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assert_scratch()
        self.seat_tests = mock.patch.object(self.bootstrap, "run_routing_tests", lambda: None)
        self.seat_tests.start()
        self.addCleanup(self.seat_tests.stop)

    def assert_scratch(self):
        for key in ("HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "OKIT_MANAGED_ROOT"):
            if under_real_home(os.environ[key]):
                raise AssertionError("%s resolves under the real home: %s" % (key, os.environ[key]))
        if "CLAUDE_CODE_PLUGIN_CACHE_DIR" in os.environ:
            raise AssertionError("CLAUDE_CODE_PLUGIN_CACHE_DIR must be cleared")
        for path in (self.bootstrap.config_dir(), self.bootstrap._managed("etc")):
            if not os.path.realpath(path).startswith(os.path.realpath(self.tmp) + os.sep):
                raise AssertionError("bootstrap would read outside the scratch HOME: " + path)

    def write(self, path, text, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode) as handle:
            handle.write(text)

    def managed(self, *parts):
        return os.path.join(os.environ["OKIT_MANAGED_ROOT"], *parts)

    def plist(self, domain, data, user=False):
        where = self.managed("Library", "Managed Preferences", *(
            [pwd.getpwuid(os.getuid()).pw_name] if user else []))
        os.makedirs(where, exist_ok=True)
        with open(os.path.join(where, domain + ".plist"), "wb") as handle:
            plistlib.dump(data, handle)
        return os.path.join(where, domain + ".plist")

    def read(self, path, mode="r"):
        with open(path, mode) as handle:
            return handle.read()

    def auth(self, **fields):
        fields["tokens"] = {"id_token": id_token({"email": "someone@example.invalid"})}
        self.write(os.path.join(self.codex, "auth.json"), json.dumps(fields))

    def save_state(self):
        self.write(os.path.join(self.stub, "state.json"), json.dumps(self.state))

    def calls(self):
        path = os.path.join(self.stub, "calls.jsonl")
        if not os.path.exists(path):
            return []
        return [json.loads(line) for line in self.read(path).splitlines()]

    def changing_calls(self):
        return [call for call in self.calls()
                if call[1:3] in (["plugin", "install"], ["plugin", "update"])
                or call[1:4] == ["plugin", "marketplace", "add"]]

    def run_bootstrap(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.bootstrap.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class Acceptance(Scratch):
    def test_block_and_patch_in_a_scratch_home(self):
        code, out, err = self.run_bootstrap()
        self.assertEqual(0, code, err)
        bootstrap = self.bootstrap
        with open(self.bootstrap.BLOCK_FILE, encoding="utf-8") as handle:
            block = "%s\n\n%s\n%s\n" % (
                bootstrap.ROUTING_BEGIN, handle.read().rstrip("\n").replace("{{KIT}}", bootstrap.short_root()),
                bootstrap.ROUTING_END)
        expected = "# My notes\n\nkeep me\n\n%s\ntail line\n" % block
        self.assertIn("models.md", block)
        self.assertNotIn("{{", block)
        self.assertEqual(expected, self.read(self.claude_md))
        start = out.index('{\n  "permissions"')
        patch = json.loads(out[start:out.index("\n}\n", start) + 2])
        rules = patch["permissions"]["allow"]
        for command in COMMANDS:
            path = os.path.join(self.kit, "bin", command)
            self.assertIn("Bash(%s *)" % path, rules)
            self.assertIn("Bash(python3 %s *)" % path, rules)
        self.assertIn("CLAUDE.md block: written", out)
        self.assertIn("okit-hook runs in every session in every repo", out)
        self.assertIn("on this machine only", out)

    def test_two_runs_change_nothing_end_to_end(self):
        script = os.path.join(self.kit, "bin", "bootstrap")
        first = subprocess.run([sys.executable, script], capture_output=True, text=True)
        self.assertEqual(0, first.returncode, first.stderr)
        self.assertIn("routing tests: Ran", first.stdout)
        owned = [self.claude_md, os.path.join(self.config, "settings.json"),
                 os.path.join(self.stub, "state.json")]
        snapshot = [(self.read(path, "rb"), os.stat(path).st_mtime_ns) for path in owned]
        changes = len(self.changing_calls())
        second = subprocess.run([sys.executable, script], capture_output=True, text=True)
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertEqual(snapshot, [(self.read(path, "rb"), os.stat(path).st_mtime_ns) for path in owned])
        self.assertEqual(changes, len(self.changing_calls()))
        self.assertIn("CLAUDE.md block: unchanged", second.stdout)
        patch = first.stdout[first.stdout.index("settings.json patch"):].split("\nnotice")[0]
        self.assertIn(patch, second.stdout)

    def test_second_run_after_the_patch_is_applied_needs_none(self):
        self.assertEqual(0, self.run_bootstrap()[0])
        rules = self.bootstrap.permission_rules()
        path = os.path.join(self.config, "settings.json")
        data = json.loads(self.read(path))
        data["permissions"] = {"allow": rules}
        self.write(path, json.dumps(data))
        code, out, _ = self.run_bootstrap()
        self.assertEqual(0, code)
        self.assertIn("settings.json patch: none needed", out)

    def test_missing_or_broken_marker_pair_stops_before_any_change(self):
        text = "# My notes\n"
        cases = {
            "no markers": text,
            "begin only": text + BEGIN + "\n",
            "end before begin": text + END + "\n" + BEGIN + "\n",
            "begin twice": text + BEGIN + "\n" + BEGIN + "\n" + END + "\n",
            "text on the marker line": text + BEGIN + " routing\n" + END + "\n",
            "indented marker": text + "  " + BEGIN + "\n" + END + "\n",
            "marker in a code fence": text + "```\n" + BEGIN + "\n```\n" + END + "\n",
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.write(self.claude_md, body)
                code, _, err = self.run_bootstrap()
                self.assertEqual(2, code)
                self.assertEqual(body, self.read(self.claude_md))
                self.assertIn(BEGIN + "\n" + END, err)
                self.assertEqual([], self.changing_calls())
        os.unlink(self.claude_md)
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("no such file", err)
        self.assertFalse(os.path.exists(self.claude_md))

    def test_dry_run_changes_nothing(self):
        before = self.read(self.claude_md, "rb")
        code, out, _ = self.run_bootstrap("--dry-run")
        self.assertEqual(0, code)
        self.assertEqual(before, self.read(self.claude_md, "rb"))
        self.assertEqual([], self.changing_calls())
        self.assertIn("would run: claude plugin marketplace add", out)
        self.assertIn("CLAUDE.md block: would write", out)


class ClaudeMdBytes(Scratch):
    """The file is bytes, and everything outside the markers is the user's."""

    def test_carriage_returns_refuse_and_leave_the_file(self):
        body = ("notes\r\n%s\r\n%s\r\n" % (BEGIN, END)).encode()
        self.write(self.claude_md, body, "wb")
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("carriage returns", err)
        self.assertEqual(body, self.read(self.claude_md, "rb"))

    def test_no_trailing_newline_gains_one_then_stays(self):
        self.write(self.claude_md, "notes\n%s\n%s" % (BEGIN, END))
        self.assertEqual(0, self.run_bootstrap()[0])
        first = self.read(self.claude_md, "rb")
        self.assertTrue(first.endswith((END + "\n").encode()))
        self.assertEqual(0, self.run_bootstrap()[0])
        self.assertEqual(first, self.read(self.claude_md, "rb"))

    def test_bom_and_mode_are_kept(self):
        body = "﻿# notes\n%s\n%s\n" % (BEGIN, END)
        self.write(self.claude_md, body.encode(), "wb")
        os.chmod(self.claude_md, 0o640)
        self.assertEqual(0, self.run_bootstrap()[0])
        self.assertTrue(self.read(self.claude_md, "rb").startswith(b"\xef\xbb\xbf# notes\n"))
        self.assertEqual(0o640, os.stat(self.claude_md).st_mode & 0o777)

    def test_symlinked_file_is_written_through_the_link(self):
        target = os.path.join(self.tmp, "real-CLAUDE.md")
        shutil.move(self.claude_md, target)
        os.symlink(target, self.claude_md)
        self.assertEqual(0, self.run_bootstrap()[0])
        self.assertTrue(os.path.islink(self.claude_md))
        self.assertIn("# Model routing", self.read(target))

    def test_a_marker_inside_the_rendered_block_refuses(self):
        doubled = os.path.join(self.tmp, "doubled-block.md")
        with open(doubled, "w", encoding="utf-8") as handle:
            handle.write(BEGIN + "\n")
        with mock.patch.object(self.bootstrap, "BLOCK_FILE", doubled):
            code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("marker twice", err)

    def test_a_concurrent_edit_refuses(self):
        real = self.bootstrap.install

        def install_then_edit(*args):
            real(*args)
            self.write(self.claude_md, self.read(self.claude_md) + "The user typed this\n")

        with mock.patch.object(self.bootstrap, "install", install_then_edit):
            code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("changed while bootstrap ran", err)
        self.assertTrue(self.read(self.claude_md).endswith("The user typed this\n"))

    def test_a_failed_write_exits_2_and_leaves_no_temp_file(self):
        before = self.read(self.claude_md, "rb")
        for target in ((self.bootstrap.os, "replace"), (self.bootstrap.tempfile, "NamedTemporaryFile")):
            with self.subTest(target[1]), mock.patch.object(*target, side_effect=OSError("disk full")):
                code, _, err = self.run_bootstrap()
                self.assertEqual(2, code)
                self.assertIn("the block was not written (disk full)", err)
                self.assertIn("the plugin is installed; fix the cause and re-run bootstrap", err)
                self.assertEqual(before, self.read(self.claude_md, "rb"))
                self.assertEqual([], [name for name in os.listdir(self.config) if name.startswith(".okit-")])

    def test_a_hard_linked_file_refuses_before_any_change(self):
        body = self.read(self.claude_md, "rb")
        os.link(self.claude_md, os.path.join(self.tmp, "other-name.md"))
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("has 2 hard links", err)
        self.assertEqual(body, self.read(self.claude_md, "rb"))
        self.assertEqual([], self.changing_calls())


class Install(Scratch):
    def test_first_run_installs_and_prints_the_settings_sha(self):
        code, out, _ = self.run_bootstrap()
        self.assertEqual(0, code)
        self.assertEqual(["claude", "plugin", "marketplace", "add", self.kit], self.changing_calls()[0])
        self.assertEqual(["claude", "plugin", "install", PLUGIN_ID, "--scope", "user", "--json"],
                         self.changing_calls()[1])
        self.assertIn("settings.json SHA-256 before absent after ", out)
        self.assertIn("the claude CLI wrote enabledPlugins and extraKnownMarketplaces", out)

    def test_an_older_recorded_version_is_updated(self):
        self.state["marketplaces"] = [{"name": "orchestration-kit", "installLocation": self.kit}]
        self.state["plugins"] = [{"id": PLUGIN_ID, "version": "0.0.1", "enabled": True}]
        self.save_state()
        code, _, err = self.run_bootstrap()
        self.assertEqual(0, code, err)
        self.assertEqual([["claude", "plugin", "update", PLUGIN_ID]], self.changing_calls())

    def test_a_marketplace_elsewhere_refuses(self):
        self.state["marketplaces"] = [{"name": "orchestration-kit", "installLocation": self.tmp}]
        self.save_state()
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("claude plugin marketplace remove orchestration-kit", err)
        self.assertEqual([], self.changing_calls())

    def test_a_marketplace_row_without_a_location_says_so(self):
        self.state["marketplaces"] = [{"name": "orchestration-kit", "source": "directory"}]
        self.save_state()
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("registered but its row names no installLocation or path", err)
        self.assertNotIn("points at", err)
        self.assertEqual([], self.changing_calls())

    def test_the_marketplace_is_compared_by_real_path(self):
        link = os.path.join(self.tmp, "kit-link")
        os.symlink(self.kit, link)
        self.state["marketplaces"] = [{"name": "orchestration-kit", "installLocation": link}]
        self.save_state()
        self.assertEqual(0, self.run_bootstrap()[0])
        self.assertNotIn(["claude", "plugin", "marketplace", "add", self.kit], self.calls())

    def test_a_disabled_plugin_refuses_without_reinstalling(self):
        self.state["marketplaces"] = [{"name": "orchestration-kit", "installLocation": self.kit}]
        self.state["plugins"] = [{"id": PLUGIN_ID, "version": "0.7.0", "enabled": False}]
        self.save_state()
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("claude plugin enable " + PLUGIN_ID, err)
        self.assertEqual([], self.changing_calls())

    def test_a_dirty_tree_refuses(self):
        stray = os.path.join(self.kit, "stray.txt")
        self.write(stray, "x")
        self.addCleanup(os.unlink, stray)
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("commit or stash first", err)
        self.assertEqual([], self.changing_calls())

    def test_failing_routing_tests_stop_before_any_change(self):
        self.seat_tests.stop()
        failed = subprocess.CompletedProcess([], 1, "", "FAILED (failures=1)")
        real_run = self.bootstrap._run
        with mock.patch.object(self.bootstrap, "_run",
                               lambda argv: failed if argv[0] == sys.executable else real_run(argv)):
            code, _, err = self.run_bootstrap()
        self.seat_tests.start()
        self.assertEqual(2, code)
        self.assertIn("the routing tests failed", err)
        self.assertEqual([], self.changing_calls())

    def test_permission_rules_name_both_path_forms(self):
        kit_home = os.path.join(self.home, "src", "kit")
        with mock.patch.object(self.bootstrap, "ROOT", kit_home):
            rules = self.bootstrap.permission_rules()
        self.assertEqual(len(COMMANDS) * 4, len(rules))
        self.assertIn("Bash(~/src/kit/bin/codex-fleet *)", rules)
        self.assertIn("Bash(python3 ~/src/kit/bin/seat *)", rules)
        self.assertIn("Bash(%s/bin/agent-budget *)" % kit_home, rules)


class Preconditions(Scratch):
    def test_version_floors(self):
        for key, value, needle in (("claude_version", "2.1.353 (Claude Code)", "below 2.1.354"),
                                   ("codex_version", "codex-cli 0.154.9", "below 0.155.0")):
            with self.subTest(key):
                saved = self.state[key]
                self.state[key] = value
                self.save_state()
                code, _, err = self.run_bootstrap()
                self.assertEqual(2, code)
                self.assertIn(needle, err)
                self.assertEqual([], self.changing_calls())
                self.state[key] = saved

    def test_codex_missing_refuses(self):
        os.unlink(os.path.join(self.stub, "codex"))
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("codex is missing", err)

    def test_a_cli_that_times_out_exits_2_naming_the_command(self):
        hang = subprocess.TimeoutExpired(["claude", "--version"], 900)
        with mock.patch.object(self.bootstrap.subprocess, "run", side_effect=hang):
            code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("claude --version could not run", err)

    def test_a_cli_that_cannot_execute_exits_2_naming_the_command(self):
        os.chmod(os.path.join(self.stub, "claude"), 0o644)
        code, _, err = self.run_bootstrap()
        self.assertEqual(2, code)
        self.assertIn("claude --version could not run", err)
        self.assertEqual([], self.changing_calls())

    def test_a_notice_line_before_the_codex_version_is_read(self):
        self.state["codex_version"] = "WARNING: a notice\ncodex-cli 0.156.1"
        self.save_state()
        self.assertEqual(0, self.run_bootstrap()[0])

    def test_validate_accepts_only_the_root_claude_md_warning(self):
        warning = {"path": "root", "message": ROOT_WARNING}
        cases = {"second warning": [1, report([warning, {"path": "x", "message": "missing version"}])],
                 "an error": [1, report([warning], [{"path": "y", "message": "bad"}])],
                 "other warning": [1, report([{"path": "root", "message": "missing description"}])],
                 "exit 2": [2, report([warning])]}
        for name, outcome in cases.items():
            with self.subTest(name):
                self.state["validate"]["plugin.json"] = outcome
                self.save_state()
                code, _, err = self.run_bootstrap()
                self.assertEqual(2, code)
                self.assertIn("validate --strict failed on plugin.json", err)
                self.assertEqual([], self.changing_calls())


class Policy(Scratch):
    def settings(self, data):
        self.write(os.path.join(self.config, "settings.json"), json.dumps(data))

    def refused(self):
        code, out, err = self.run_bootstrap()
        self.assertEqual(3, code, out + err)
        self.assertIn("refused by the kit's auth policy (docs/auth-policy.md)", err)
        self.assertIn("docs/auth-policy.md", err)
        self.assertEqual([], self.changing_calls())
        return err

    def test_anthropic_base_url_without_a_credential_refuses(self):
        os.environ["ANTHROPIC_BASE_URL"] = "https://user:hunter2@router.example.invalid/v1?k=s3cret"
        err = self.refused()
        self.assertIn("environment: ANTHROPIC_BASE_URL -> router.example.invalid", err)
        self.assertNotIn("hunter2", err)
        self.assertNotIn("s3cret", err)

    def test_base_url_in_the_settings_env_block_refuses(self):
        self.settings({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:4000"}})
        self.assertIn("settings.json env: ANTHROPIC_BASE_URL -> 127.0.0.1", self.refused())

    def claude_managed(self, name, data):
        self.write(self.managed("Library", "Application Support", "ClaudeCode", name), json.dumps(data))

    def test_base_url_in_managed_settings_refuses(self):
        self.claude_managed("managed-settings.json",
                            {"env": {"ANTHROPIC_BASE_URL": "https://gw.example.invalid"}})
        self.assertIn("managed-settings env: ANTHROPIC_BASE_URL -> gw.example.invalid", self.refused())

    def test_managed_settings_d_merges_in_sorted_order(self):
        router = {"env": {"ANTHROPIC_BASE_URL": "https://gw.example.invalid"}}
        self.claude_managed(os.path.join("managed-settings.d", "20-router.json"), router)
        self.assertIn("managed-settings env: ANTHROPIC_BASE_URL -> gw.example.invalid", self.refused())
        self.claude_managed(os.path.join("managed-settings.d", "30-api.json"),
                            {"env": {"ANTHROPIC_BASE_URL": ANTHROPIC_API}})
        self.claude_managed(os.path.join("managed-settings.d", ".40-hidden.json"), router)
        self.assertEqual(0, self.run_bootstrap()[0])

    @unittest.skipUnless(shutil.which("plutil"), "plutil is macOS only")
    def test_base_url_in_either_mdm_profile_refuses(self):
        for user in (False, True):
            with self.subTest(user=user):
                path = self.plist("com.anthropic.claudecode",
                                  {"env": {"ANTHROPIC_BASE_URL": "https://mdm.example.invalid"}}, user)
                self.assertIn(path + " env: ANTHROPIC_BASE_URL -> mdm.example.invalid", self.refused())
                os.unlink(path)

    def test_a_gateway_credential_only_warns(self):
        for extra in ({"ANTHROPIC_AUTH_TOKEN": "t"}, {"ANTHROPIC_API_KEY": "k"}):
            with self.subTest(extra):
                self.settings({"env": dict(extra, ANTHROPIC_BASE_URL="https://gw.example.invalid")})
                code, out, _ = self.run_bootstrap()
                self.assertEqual(0, code)
                self.assertIn("bills the API, not the subscription", out)
        self.settings({"apiKeyHelper": "/bin/echo",
                       "env": {"ANTHROPIC_BASE_URL": "https://gw.example.invalid"}})
        self.assertEqual(0, self.run_bootstrap()[0])

    def test_the_anthropic_api_itself_and_otel_endpoints_pass(self):
        self.claude_managed("managed-settings.json", {"env": {
            "OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel.example.invalid",
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com/"}})
        self.assertEqual(0, self.run_bootstrap()[0])

    def codex_config(self, text):
        self.write(os.path.join(self.codex, "config.toml"), text)

    def test_codex_overrides_refuse_on_a_chatgpt_login(self):
        cases = {"openai_base_url = 'https://r.example.invalid'\n": "openai_base_url -> r.example.invalid",
                 "chatgpt_base_url = 'https://c.example.invalid'\n": "chatgpt_base_url",
                 "model_provider = 'router'\n": "model_provider -> router, base_url -> unset",
                 "model_provider = 'router'\n[model_providers.router]\nbase_url = 'http://localhost:9'\n":
                     "model_provider -> router, base_url -> localhost",
                 "[profiles.fast]\nmodel_provider = 'router'\n": "profiles.fast.model_provider"}
        for text, needle in cases.items():
            with self.subTest(text):
                self.codex_config(text)
                self.assertIn(needle, self.refused())

    def test_unselected_providers_and_built_in_local_providers_pass(self):
        for name in ("openai", "oss", "ollama", "lmstudio"):
            with self.subTest(name):
                self.codex_config("model_provider = '%s'\n[model_providers.router]\n"
                                  "base_url = 'http://localhost:9'\n" % name)
                self.assertEqual(0, self.run_bootstrap()[0])

    @unittest.skipUnless(shutil.which("plutil"), "plutil is macOS only")
    def test_codex_managed_layers_refuse(self):
        router = "openai_base_url = 'https://r.example.invalid'\n"
        for name in ("config.toml", "managed_config.toml"):
            with self.subTest(name):
                self.write(self.managed("etc", "codex", name), router)
                self.assertIn("Codex config: openai_base_url -> r.example.invalid", self.refused())
                os.unlink(self.managed("etc", "codex", name))
        encoded = base64.b64encode(router.encode()).decode()
        for user in (False, True):
            with self.subTest(user=user):
                path = self.plist("com.openai.codex", {"config_toml_base64": encoded}, user)
                self.assertIn("Codex config: openai_base_url", self.refused())
                os.unlink(path)

    def test_a_later_codex_layer_wins(self):
        self.write(self.managed("etc", "codex", "config.toml"), "model_provider = 'router'\n")
        self.codex_config("model_provider = 'openai'\n")
        self.write(self.managed("etc", "codex", "managed_config.toml"), "model_provider = 'router'\n")
        self.assertIn("model_provider -> router", self.refused())
        os.unlink(self.managed("etc", "codex", "managed_config.toml"))
        self.assertEqual(0, self.run_bootstrap()[0])

    def test_openai_base_url_in_the_environment_refuses(self):
        os.environ["OPENAI_BASE_URL"] = "https://proxy.example.invalid"
        self.assertIn("environment: OPENAI_BASE_URL -> proxy.example.invalid", self.refused())

    def test_an_api_key_login_only_warns(self):
        self.codex_config("openai_base_url = 'https://r.example.invalid'\n")
        self.auth(auth_mode="apikey")
        code, out, _ = self.run_bootstrap()
        self.assertEqual(0, code)
        self.assertIn("with an API-key login bills the API", out)

    def test_an_unknown_login_mode_asks_codex_then_refuses(self):
        self.codex_config("openai_base_url = 'https://r.example.invalid'\n")
        os.unlink(os.path.join(self.codex, "auth.json"))
        self.assertIn("openai_base_url", self.refused())
        self.assertIn(["codex", "login", "status"], self.calls())
        self.state["codex_login"] = "Not logged in"
        self.save_state()
        self.assertIn("the Codex login mode is unknown", self.refused())
        self.state["codex_login"] = "Logged in using an API key"
        self.save_state()
        self.assertEqual(0, self.run_bootstrap()[0])

    def test_a_null_api_key_in_auth_json_is_not_api_key_mode(self):
        self.codex_config("openai_base_url = 'https://r.example.invalid'\n")
        self.auth(auth_mode="chatgpt", OPENAI_API_KEY=None)
        self.state["codex_login"] = "Logged in using an API key"
        self.save_state()
        self.refused()

    @unittest.skipUnless(shutil.which("plutil"), "plutil is macOS only")
    def test_unreadable_policy_inputs_exit_2_not_empty(self):
        settings = os.path.join(self.config, "settings.json")
        profile = self.managed("Library", "Managed Preferences", "com.openai.codex.plist")
        cases = [(settings, "{not json", "cannot read " + settings),
                 (os.path.join(self.codex, "config.toml"), "model = [", "config.toml"),
                 (self.managed("etc", "codex", "managed_config.toml"), "= x", "managed_config.toml"),
                 (profile, "not a plist", "plutil -convert json")]
        for path, text, needle in cases:
            with self.subTest(path):
                self.write(path, text)
                code, _, err = self.run_bootstrap()
                self.assertEqual(2, code, err)
                self.assertIn(needle, err)
                self.assertEqual([], self.changing_calls())
                os.unlink(path)
        for encoded in ("!!!!", "abc", 7):
            with self.subTest(encoded=encoded):
                path = self.plist("com.openai.codex", {"config_toml_base64": encoded})
                code, _, err = self.run_bootstrap()
                self.assertEqual(2, code, err)
                self.assertIn("cannot read config_toml_base64 in " + path, err)
                os.unlink(path)

    def test_ordinary_codex_config_does_not_refuse(self):
        self.codex_config("model = 'gpt-6-sol'\nmodel_provider = 'openai'\n"
                          "[otel.exporter.otlp-http]\nendpoint = 'https://otel.example.invalid'\n"
                          "[otel.metrics_exporter.otlp-http]\nendpoint = 'https://otel.example.invalid'\n"
                          "[mcp_servers.search]\nurl = 'https://mcp.example.invalid'\n"
                          "[marketplaces.local]\nurl = 'https://m.example.invalid'\n")
        os.environ["HTTPS_PROXY"] = "http://corp-proxy.example.invalid:3128"
        code, out, _ = self.run_bootstrap()
        self.assertEqual(0, code)
        self.assertIn("notice: HTTPS_PROXY is set; a forward proxy is allowed", out)


class Guards(Scratch):
    def tree(self):
        with open(os.path.join(ROOT, "bin", "bootstrap"), encoding="utf-8") as handle:
            return ast.parse(handle.read())

    def test_setup_refuses_the_real_home(self):
        os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(REAL_HOME, ".claude")
        with self.assertRaises(AssertionError):
            self.assert_scratch()

    def test_no_network_imports(self):
        names = set()
        for node in ast.walk(self.tree()):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or "").split(".")[0])
        self.assertEqual(set(), names & {"socket", "urllib", "http", "ssl", "requests", "asyncio"})

    def test_every_subprocess_goes_through_run_with_an_allowed_program(self):
        tree = self.tree()
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for name, node in functions.items():
            uses = [sub for sub in ast.walk(node) if isinstance(sub, ast.Attribute)
                    and isinstance(sub.value, ast.Name) and sub.value.id in ("subprocess", "os")
                    and sub.attr in ("run", "Popen", "system", "popen", "call", "check_output", "execv")]
            self.assertEqual([] if name != "_run" else uses, uses, name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("_run", "_json_run"):
                first = node.args[0]
                if isinstance(first, ast.List):
                    head = first.elts[0]
                    allowed = (isinstance(head, ast.Constant)
                               and head.value in ("claude", "codex", "git", "plutil")
                               or ast.unparse(head) == "sys.executable")
                    self.assertTrue(allowed, ast.unparse(node))
        with self.assertRaises(self.bootstrap.Stop):
            self.bootstrap._run(["curl", "https://example.invalid"])

    def test_only_codex_account_is_taken_from_agent_budget(self):
        source = ast.unparse(self.tree())
        self.assertEqual(1, source.count("'bootstrap_budget')"))
        self.assertIn("'bootstrap_budget').codex_account()", source)

    def test_this_file_passes_the_path_check(self):
        result = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "check-paths"),
                                 os.path.join("tests", "test_bootstrap.py")],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


class Manifests(unittest.TestCase):
    """The committed marketplace.json and plugin.json name what bootstrap's constants expect."""

    def test_marketplace_and_plugin_names_match_the_constants(self):
        bootstrap = load_bootstrap(ROOT)
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8") as handle:
            market = json.load(handle)
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as handle:
            plugin = json.load(handle)
        self.assertEqual(bootstrap.MARKETPLACE, market["name"])
        self.assertEqual([plugin["name"]], [row["name"] for row in market["plugins"]])
        self.assertEqual(bootstrap.PLUGIN_ID, "%s@%s" % (plugin["name"], market["name"]))
        source = os.path.realpath(os.path.join(ROOT, market["plugins"][0]["source"]))
        self.assertEqual(os.path.realpath(bootstrap.ROOT), source)


class VersionBump(unittest.TestCase):
    """Any plugin file change needs a plugin.json version above the merge-base's."""

    def test_this_branch_bumped_when_plugin_files_changed(self):
        if subprocess.run(["git", "rev-parse", "--verify", "-q", "origin/main"], cwd=ROOT,
                          capture_output=True).returncode != 0:
            self.skipTest("no origin/main to compare with")
        self.assertEqual([], bump_failures(ROOT))

    def repo(self):
        root = tempfile.mkdtemp(prefix="okit-bump-")
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, ".claude-plugin"))
        os.makedirs(os.path.join(root, "bin"))
        self.version(root, "0.6.0")
        with open(os.path.join(root, "bin", "tool"), "w") as handle:
            handle.write("one\n")
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "base")
        git(root, "checkout", "-q", "-b", "work")
        return root

    def version(self, root, value):
        with open(os.path.join(root, ".claude-plugin", "plugin.json"), "w") as handle:
            json.dump({"name": "p", "version": value}, handle)

    def edit(self, root, path, text="two\n", commit=True):
        os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
        with open(os.path.join(root, path), "w") as handle:
            handle.write(text)
        if commit:
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "edit")

    def test_cases(self):
        cases = (("bin change without a bump", "bin/tool", None, True, False),
                 ("bin change with a bump", "bin/tool", "0.7.0", True, True),
                 ("docs only", "docs/note.md", None, True, True),
                 ("uncommitted bin change", "bin/tool", None, False, False),
                 ("downgrade", "bin/tool", "0.5.9", True, False),
                 ("new untracked skill", "skills/new/SKILL.md", None, False, False),
                 ("tests only", "tests/test_x.py", None, True, True),
                 ("0.10.0 is above 0.6.0 as numbers", "bin/tool", "0.10.0", True, True))
        for name, path, version, commit, passes in cases:
            with self.subTest(name):
                root = self.repo()
                if version:
                    self.version(root, version)
                self.edit(root, path, commit=commit)
                failures = bump_failures(root, base="main")
                self.assertEqual(passes, failures == [], failures)
                if not passes:
                    self.assertIn(path, failures[0])

    def test_no_base_says_fetch(self):
        root = self.repo()
        self.assertEqual(["no merge-base with origin/main; fetch origin"], bump_failures(root))


if __name__ == "__main__":
    unittest.main()
