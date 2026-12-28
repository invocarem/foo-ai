"""Public examples. The hidden checks cover the rest of the specification.

Run from the project root: python3 -m unittest discover -s tests
"""

import json
import os
import subprocess
import sys
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def cli_env(root):
    env = {key: value for key, value in os.environ.items() if key.upper() in CHILD_ENV}
    env.update(PYTHONPATH=str(root), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               PYTHONDONTWRITEBYTECODE="1")
    return env


CHILD_ENV = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
             "LANG", "LC_ALL", "LC_CTYPE", "TZ"}


def _project_root():
    local = Path(__file__).resolve().parents[1]
    if (local / "foo_ai").is_dir():
        return local
    # The grader runs this file from the scenario tree, which has no
    # package, and puts the submission on PYTHONPATH.
    raw = os.environ.get("PYTHONPATH", "").split(os.pathsep)[0]
    if raw:
        return Path(raw).resolve()
    return local


ROOT = _project_root()


def _sse(delta, finish):
    events = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
    ]
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"


class ScriptedServer:
    """A streaming Chat Completions server that replays canned rounds."""

    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                outer.requests.append(json.loads(self.rfile.read(length)))
                body = (outer.rounds.pop(0) if outer.rounds else _sse(
                    {"role": "assistant", "content": "(no more scripted rounds)"}, "stop")).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def run_foo(tmp_path, rounds, args, files=None):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for name, text in (files or {}).items():
        (workspace / name).write_text(text, encoding="utf-8")
    server = ScriptedServer(rounds)
    launch = tmp_path / "launch"
    launch.mkdir()
    (launch / "foo-ai.toml").write_text(
        'default_provider = "bench"\n\n[providers.bench]\n'
        f'base_url = "http://127.0.0.1:{server.httpd.server_address[1]}/v1"\n'
        'model = "bench-model"\n',
        encoding="utf-8")
    env = cli_env(ROOT)
    env["FOO_AI_CONFIG_DIR"] = str(tmp_path / "config")
    try:
        result = subprocess.run(
            [sys.executable, "-S", "-P", "-m", "foo_ai", "--launch", str(launch), *args],
            cwd=workspace, input="", capture_output=True, text=True,
            encoding="utf-8", env=env, timeout=60)
    finally:
        server.close()
    return result, server, workspace


def answer(text):
    return _sse({"role": "assistant", "content": text}, "stop")


def tool_call(name, arguments):
    return _sse({"role": "assistant", "tool_calls": [{
        "index": 0, "id": "call_1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)}}]}, "tool_calls")


def check_version():
    result = subprocess.run([sys.executable, "-S", "-P", "-m", "foo_ai", "--version"], cwd=ROOT,
                            capture_output=True, text=True, timeout=30,
                            env=cli_env(ROOT))
    assert result.returncode == 0
    assert result.stdout == "Foo AI 0.1.0\n"


def check_one_answer(tmp_path):
    result, server, workspace = run_foo(tmp_path, [answer("Hello there.")], ["Say hello"])
    assert result.returncode == 0, result.stderr
    assert "Hello there." in result.stdout
    assert server.requests[0]["model"] == "bench-model"
    assert server.requests[0]["messages"][-1] == {"role": "user", "content": "Say hello"}
    assert (workspace / ".foo-ai" / "session.jsonl").is_file()


def check_read_file_round_trip(tmp_path):
    rounds = [tool_call("read_file", {"path": "notes.txt"}), answer("It says hi.")]
    result, server, _ = run_foo(tmp_path, rounds, ["Read notes"], files={"notes.txt": "hi\n"})
    assert result.returncode == 0, result.stderr
    tool_messages = [m for m in server.requests[1]["messages"] if m.get("role") == "tool"]
    assert tool_messages[0]["content"] == "1|hi\n[1 lines shown, 1 total]"


class Contract(unittest.TestCase):
    def test_version(self):
        check_version()

    def test_one_answer(self):
        with tempfile.TemporaryDirectory() as temp:
            check_one_answer(Path(temp))

    def test_read_file_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            check_read_file_round_trip(Path(temp))
