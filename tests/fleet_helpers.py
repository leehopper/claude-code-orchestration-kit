"""Shared harness for the launcher tests: loads bin/codex-fleet and bin/reconcile,
builds the stub `codex`, synthesizes event streams and rollouts, and runs both
scripts as subprocesses with a hand-assembled environment.

Nothing here touches bin/codex-fleet or
bin/reconcile at import time: a missing script becomes an AssertionError inside the
test that needs it, the way seat_helpers.seat() does, so tests fail red instead of
erroring at collection.

Every fixture this module builds is synthesized from Python literals and written only
under a caller-supplied temporary directory; nothing named like a ledger
or a rollout is ever written inside the repository tree.
"""
import base64
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLEET_BIN = os.path.join(ROOT, "bin", "codex-fleet")
RECONCILE_BIN = os.path.join(ROOT, "bin", "reconcile")
BUDGET_BIN = os.path.join(ROOT, "bin", "agent-budget")
SEAT_BIN = os.path.join(ROOT, "bin", "seat")
SEATS_JSON = os.path.join(ROOT, "seats.json")

_FLEET_MODULE = None
_RECONCILE_MODULE = None
_BUDGET_MODULE = None


def _load(path, name, missing):
    if not os.path.isfile(path):
        raise AssertionError(missing)
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def load_fleet():
    """Load bin/codex-fleet as module 'codex_fleet' and cache it."""
    global _FLEET_MODULE
    if _FLEET_MODULE is None:
        _FLEET_MODULE = _load(FLEET_BIN, "codex_fleet",
                              "bin/codex-fleet does not exist yet")
    return _FLEET_MODULE


def load_reconcile():
    """Load bin/reconcile as module 'reconcile' and cache it."""
    global _RECONCILE_MODULE
    if _RECONCILE_MODULE is None:
        _RECONCILE_MODULE = _load(RECONCILE_BIN, "reconcile",
                                  "bin/reconcile does not exist yet")
    return _RECONCILE_MODULE


def load_budget():
    """Load bin/agent-budget as module 'agent_budget' and cache it."""
    global _BUDGET_MODULE
    if _BUDGET_MODULE is None:
        _BUDGET_MODULE = _load(BUDGET_BIN, "agent_budget",
                               "bin/agent-budget does not exist yet")
    return _BUDGET_MODULE


# The stub `codex`: first on PATH for every launcher run, so no test can reach a real
# Codex CLI.
STUB = '''#!/usr/bin/env python3
# Stand-in for the codex CLI. Records each invocation, replays a canned JSONL event
# stream, optionally sleeps, writes the -o file and a synthesized rollout, then exits.
import fcntl
import glob
import json
import os
import sys
import time

argv = sys.argv[1:]


def flag(name):
    if name in argv:
        index = argv.index(name)
        if index + 1 < len(argv):
            return argv[index + 1]
    return None


if argv == ["app-server"]:
    app_dir = os.environ.get("STUB_APP_RECORD_DIR")
    requests = []
    record_path = None
    if app_dir:
        os.makedirs(app_dir, exist_ok=True)
        counter = os.path.join(app_dir, "counter")
        with open(counter, "a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handle.seek(0)
            seen = handle.read().strip()
            number = int(seen) + 1 if seen else 1
            handle.seek(0)
            handle.truncate()
            handle.write(str(number))
            handle.flush()
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        record_path = os.path.join(app_dir, "%d.json" % number)

    def save_app_record():
        if record_path:
            with open(record_path, "w") as handle:
                json.dump({"argv": argv, "requests": requests}, handle)

    save_app_record()
    if os.environ.get("STUB_APP_EXIT") is not None:
        sys.exit(int(os.environ["STUB_APP_EXIT"]))
    for raw in sys.stdin:
        try:
            request = json.loads(raw)
        except ValueError:
            continue
        requests.append({"method": request.get("method"), "id": request.get("id")})
        save_app_record()
        if request.get("id") == 0:
            print(json.dumps({"jsonrpc": "2.0", "id": 0, "result": {}}), flush=True)
        elif request.get("id") == 1:
            delay = os.environ.get("STUB_APP_DELAY")
            if delay:
                time.sleep(float(delay))
            reply = os.environ.get("STUB_APP_REPLY")
            if reply is None:
                now = float(os.environ.get("STUB_APP_NOW", str(time.time())))
                reply = json.dumps({
                    "jsonrpc": "2.0", "id": 1,
                    "result": {"rateLimits": {"primary": {
                        "usedPercent": 0, "windowDurationMins": 10080,
                        "resetsAt": now + 3 * 24 * 60 * 60},
                        "planType": "test-plan"}}})
            print(reply, flush=True)
    sys.exit(0)


out_path = flag("-o")
item_id = None
if out_path:
    item_id = os.path.basename(out_path).split(".attempt")[0]

record_dir = os.environ.get("STUB_RECORD_DIR")
if record_dir:
    os.makedirs(record_dir, exist_ok=True)
    counter = os.path.join(record_dir, "counter")
    with open(counter, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.seek(0)
        seen = handle.read().strip()
        number = int(seen) + 1 if seen else 1
        handle.seek(0)
        handle.truncate()
        handle.write(str(number))
        handle.flush()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    try:
        is_tty = sys.stdin.isatty()
    except Exception:
        is_tty = False
    try:
        stdin_text = sys.stdin.read()
    except Exception:
        stdin_text = ""
    record = {
        "argv": argv,
        "cwd": os.getcwd(),
        "stdin_isatty": is_tty,
        "stdin": stdin_text,
        "item": item_id,
    }
    with open(os.path.join(record_dir, "%d.json" % number), "w") as handle:
        json.dump(record, handle)

if argv and argv[0] == "delete":
    if os.environ.get("STUB_DELETE_FAIL"):
        print("fixture delete failure", file=sys.stderr)
        sys.exit(7)
    if len(argv) != 3 or argv[2] != "--force":
        sys.exit(8)
    tree = {}
    for path in glob.glob(os.path.join(os.environ["STUB_SESSIONS_DIR"], "**", "rollout-*.jsonl"),
                          recursive=True):
        try:
            with open(path) as handle:
                meta = json.loads(handle.readline())["payload"]
            parent = meta.get("parent_thread_id")
            spawn = meta.get("source", {})
            if isinstance(spawn, dict):
                parent = spawn.get("subagent", {}).get("thread_spawn", {}).get("parent_thread_id", parent)
            tree[meta["id"]] = (path, parent)
        except (ValueError, KeyError):
            continue
    doomed = {argv[1]}
    while any(parent in doomed and child not in doomed for child, (_, parent) in tree.items()):
        doomed.update(child for child, (_, parent) in tree.items() if parent in doomed)
    for child in doomed:
        if child in tree:
            os.unlink(tree[child][0])
    sys.exit(0)

text = None
if item_id:
    text = os.environ.get("STUB_STREAM_" + item_id)
if text is None:
    text = os.environ.get("STUB_STREAM", "")
if out_path:
    text = text.replace("{{OUT}}", out_path)

rollout_dir = os.environ.get("STUB_ROLLOUT_DIR")
sleep_after = os.environ.get("STUB_SLEEP_AFTER_THREAD")

first = True
for line in text.splitlines():
    print(line, flush=True)
    if os.environ.get("STUB_EVENT_DELAY"):
        time.sleep(float(os.environ["STUB_EVENT_DELAY"]))
    if first:
        first = False
        if rollout_dir:
            try:
                event = json.loads(line)
            except ValueError:
                event = {}
            thread_id = event.get("thread_id")
            if thread_id:
                os.makedirs(rollout_dir, exist_ok=True)
                totals = json.loads(os.environ.get("STUB_ROLLOUT_TOTALS", "[]"))
                lines = [json.dumps({"type": "session_meta",
                                     "payload": {"id": thread_id}})]
                for total in totals:
                    lines.append(json.dumps(
                        {"type": "token_usage_record",
                         "payload": {"thread_token_usage": total}}))
                name = "rollout-2026-01-01T00-00-00-%s.jsonl" % thread_id
                with open(os.path.join(rollout_dir, name), "w") as handle:
                    handle.write("\\n".join(lines) + "\\n")
                for child in json.loads(os.environ.get("STUB_SUBAGENTS", "[]")):
                    meta = {"id": child["id"], "parent_thread_id": child.get("parent", thread_id)}
                    if child.get("model"):
                        meta["model"] = child["model"]
                    records = [{"type": "session_meta", "payload": meta},
                               {"type": "event_msg", "payload": {"type": "token_count", "info": {
                                   "total_token_usage": child["usage"]}}}]
                    name = "rollout-fixture-%s.jsonl" % child["id"]
                    with open(os.path.join(rollout_dir, name), "w") as handle:
                        for record in records:
                            handle.write(json.dumps(record) + "\\n")
        if sleep_after:
            time.sleep(float(sleep_after))

if os.environ.get("STUB_WRITE_OUT") and out_path:
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "w") as handle:
        handle.write(os.environ.get("STUB_OUT_TEXT", ""))

hold_seconds = os.environ.get("STUB_HOLD_STDOUT_SECONDS")
if hold_seconds:
    # F-004 fixture: a detached grandchild that inherits our stdout and holds it
    # open long after this process exits, simulating a process that escaped the
    # group and still holds the child's stdout.
    import subprocess as _subprocess
    _subprocess.Popen(
        [sys.executable, "-c", "import time,sys; time.sleep(%s)" % hold_seconds],
        stdout=sys.stdout, stderr=sys.stderr, start_new_session=True)

stderr_text = os.environ.get("STUB_STDERR")
if stderr_text:
    print(stderr_text, file=sys.stderr, flush=True)

sys.exit(int(os.environ.get("STUB_EXIT", "0")))
'''


def make_stub(directory):
    """Write the stub `codex` into directory and return its path."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "codex")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(STUB)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


def stream(*events):
    """JSONL text (one object per line, trailing newline) from dicts or raw strings."""
    lines = []
    for event in events:
        lines.append(event if isinstance(event, str) else json.dumps(event))
    return "\n".join(lines) + "\n"


def clean_events(thread_id, usage, text):
    """The three events of a completed turn: thread.started, one agent_message item,
    turn.completed carrying usage."""
    return [
        {"type": "thread.started", "thread_id": thread_id},
        {"type": "item.completed",
         "item": {"type": "agent_message", "text": text}},
        {"type": "turn.completed", "usage": dict(usage)},
    ]


def rollout_lines(thread_id, totals, kind="token_usage_record"):
    """The rollout shape: a session_meta line carrying the thread id, then
    one cumulative usage record per entry of totals. kind picks the record shape:
    'token_usage_record' or the 'event_msg'/'token_count' form.
    """
    lines = [json.dumps({"type": "session_meta",
                         "payload": {"id": thread_id, "cwd": "/placeholder",
                                     "originator": "codex_cli_rs"}})]
    for total in totals:
        if kind == "token_usage_record":
            lines.append(json.dumps({"type": "token_usage_record",
                                     "payload": {"thread_token_usage": dict(total)}}))
        else:
            lines.append(json.dumps({"type": "event_msg",
                                     "payload": {"type": "token_count",
                                                 "info": {"total_token_usage":
                                                          dict(total)}}}))
    return lines


def write_rollout(sessions_dir, thread_id, totals, kind="token_usage_record",
                  stamp="2026-01-01T00-00-00"):
    """Write one rollout file under sessions_dir and return its path."""
    os.makedirs(sessions_dir, exist_ok=True)
    path = os.path.join(sessions_dir, "rollout-%s-%s.jsonl" % (stamp, thread_id))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(rollout_lines(thread_id, totals, kind)) + "\n")
    return path


def make_env(stub_dir, state_dir, **extra):
    """A whole environment, assembled by hand: nothing is inherited that could reach a
    real codex, a real ledger or a real ~/.codex. The stub directory is first on PATH.
    """
    env = {
        "PATH": stub_dir + os.pathsep + "/usr/bin" + os.pathsep + "/bin",
        "HOME": state_dir,
        "OKIT_STATE_DIR": state_dir,
    }
    for key, value in extra.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def run_fleet(args, env, cwd=None):
    """Run bin/codex-fleet with the current interpreter and exactly the given env."""
    if not os.path.isfile(FLEET_BIN):
        raise AssertionError("bin/codex-fleet does not exist yet")
    return subprocess.run([sys.executable, FLEET_BIN, *args], cwd=cwd or ROOT,
                          env=dict(env), capture_output=True, text=True)


def run_reconcile(args, env=None):
    """Run bin/reconcile with the current interpreter and exactly the given env."""
    if not os.path.isfile(RECONCILE_BIN):
        raise AssertionError("bin/reconcile does not exist yet")
    return subprocess.run([sys.executable, RECONCILE_BIN, *args], cwd=ROOT,
                          env=dict(env if env is not None else {"PATH": "/usr/bin:/bin"}),
                          capture_output=True, text=True)


def read_ledger(path):
    """Every row of the ledger, in file order."""
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def folded(path):
    """The last row per attempt_id. The harness's own fold, so a test of the
    launcher's fold_ledger is not checked against itself.
    """
    out = {}
    for row in read_ledger(path):
        out[row["attempt_id"]] = row
    return out


def resolve(kind, engine_mode="both", cwd=None):
    """What `bin/kind resolve <kind> --dispatch codex` prints, parsed. Tests derive
    expected model ids and efforts from this rather than hard-coding them.
    """
    args = [sys.executable, os.path.join(ROOT, "bin", "kind"), "resolve", kind, "--dispatch", "codex"]
    if engine_mode:
        args += ["--engine-mode", engine_mode]
    proc = subprocess.run(args, cwd=cwd or ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError("bin/kind refused %s: %s" % (kind, proc.stderr.strip()))
    return json.loads(proc.stdout)


def write_codex_auth(codex_home, email="fixture@example.test", plan="plus"):
    """Write a local Codex login (auth.json with an unsigned id_token) that codex_account reads."""
    claims = {"email": email, "https://api.openai.com/auth": {"chatgpt_plan_type": plan}}
    token = "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".x"
    os.makedirs(codex_home, exist_ok=True)
    with open(os.path.join(codex_home, "auth.json"), "w", encoding="utf-8") as handle:
        json.dump({"auth_mode": "chatgpt", "tokens": {"id_token": token}}, handle)
