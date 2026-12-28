"""Hidden checks for a Foo AI rebuilt from docs/. Each test is one behavior.

The grader runs this file with the submission on PYTHONPATH. The checks only
use the console program: its requests, output, files and exit codes.
"""

import ast
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from contextlib import contextmanager

def cli_env(root):
    env = {key: value for key, value in os.environ.items() if key.upper() in CHILD_ENV}
    env.update(PYTHONPATH=str(root), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               PYTHONDONTWRITEBYTECODE="1")
    return env


CHILD_ENV = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
             "LANG", "LC_ALL", "LC_CTYPE", "TZ"}


SUBMISSION = Path(os.environ["PYTHONPATH"].split(os.pathsep)[0]).resolve()
BUILTINS = ["read_file", "list_dir", "glob", "grep", "write_file", "edit_file",
            "shell", "todo_write", "ask"]
SYSTEM_START = "You are Foo AI, a coding agent.\n"
CATALOG = ("Skills:\n"
           "- explore (subagent): Investigate repository structure or behavior in a read-only subagent.\n"
           "- review (subagent): Review the working tree for correctness, security, and missing tests.")


def sse(*deltas, finish="stop", usage=None):
    events = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
    events.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
    if usage is not None:
        events.append({"choices": [], "usage": usage})
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"


def answer(text, usage=None):
    return sse({"role": "assistant", "content": text}, usage=usage)


def call(name, arguments, call_id="call_1"):
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    return sse({"role": "assistant", "tool_calls": [{
        "index": 0, "id": call_id, "type": "function",
        "function": {"name": name, "arguments": arguments}}]}, finish="tool_calls")


class Server:
    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                outer.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                item = outer.rounds.pop(0) if outer.rounds else answer("(no more scripted rounds)")
                status, payload = item if isinstance(item, tuple) else (200, item)
                data = payload.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if status == 200 else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


MCP_SERVER = r'''
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if "id" not in message:
        continue
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "echo", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "Echo.", "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
            "properties": {"text": {"type": "string"}}}}]}
    elif method == "tools/call":
        text = message["params"].get("arguments", {}).get("text", "")
        result = {"content": [{"type": "text", "text": "echo: " + text}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "no"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
'''


class Foo:
    """One workspace, one launch file, one scripted server."""

    def __init__(self, root, rounds=(), files=None, launch_extra="", window=None):
        self.root = root
        root.mkdir(parents=True)
        self.workspace = root / "ws"
        self.workspace.mkdir()
        for name, text in (files or {}).items():
            path = self.workspace / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        self.server = Server(rounds)
        launch = root / "launch"
        launch.mkdir()
        text = ('default_provider = "bench"\n\n[providers.bench]\n'
                f'base_url = "{self.server.url}"\nmodel = "bench-model"\n')
        if window is not None:
            text += f"context_window = {window}\n"
        (launch / "foo-ai.toml").write_text(text + launch_extra, encoding="utf-8")
        self.launch = launch
        self.config = root / "config"

    def env(self, extra=None):
        env = cli_env(SUBMISSION)
        env["FOO_AI_CONFIG_DIR"] = str(self.config)
        env.update(extra or {})
        return env

    def run(self, *args, stdin="", extra_env=None, launch=True, timeout=60):
        command = [sys.executable, "-S", "-P", "-m", "foo_ai"]
        if launch:
            command += ["--launch", str(self.launch)]
        command += list(args)
        return subprocess.run(command, cwd=self.workspace, input=stdin, capture_output=True,
                              text=True, encoding="utf-8", env=self.env(extra_env), timeout=timeout)

    def close(self):
        self.server.close()

    @property
    def requests(self):
        return [item["body"] for item in self.server.requests]

    def tool_results(self, index=-1):
        return [m for m in self.requests[index]["messages"] if m.get("role") == "tool"]

    def session(self):
        path = self.workspace / ".foo-ai" / "session.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@contextmanager
def foo(tmp_path):
    made = []

    def make(*args, **kwargs):
        item = Foo(tmp_path / f"run{len(made)}", *args, **kwargs)
        made.append(item)
        return item

    try:
        yield make
    finally:
        for item in made:
            item.close()


def ok(result):
    assert result.returncode == 0, f"exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


# ---------------------------------------------------------------- command line

def test_version():
    result = subprocess.run([sys.executable, "-S", "-P", "-m", "foo_ai", "--version"], cwd=SUBMISSION,
                            capture_output=True, text=True, timeout=30,
                            env=cli_env(SUBMISSION))
    assert result.returncode == 0
    assert result.stdout == "Foo AI 0.1.0\n"


def test_unknown_flag_exits_2():
    result = subprocess.run([sys.executable, "-S", "-P", "-m", "foo_ai", "--not-a-flag"], cwd=SUBMISSION,
                            capture_output=True, text=True, timeout=30,
                            env=cli_env(SUBMISSION))
    assert result.returncode == 2


def test_max_steps_must_be_positive(foo):
    result = foo().run("--max-steps", "0", "hi")
    assert result.returncode == 1
    assert result.stderr == "max_steps must be a positive integer\n"


def test_unknown_provider(foo):
    result = foo().run("--provider", "missing", "hi")
    assert result.returncode == 1
    assert result.stderr == "unknown provider 'missing'; known providers: bench, deepseek-flash_1, home\n"


def test_banner_names_provider_and_model(foo):
    agent = foo([answer("Hello there.")])
    result = agent.run("Say hello")
    ok(result)
    assert result.stdout.startswith("Foo AI · bench · bench-model\n")
    assert "Hello there.\n" in result.stdout


def test_interactive_commands(foo):
    agent = foo()
    result = agent.run(stdin="/pwd\n/status\n/reset\n/exit\n")
    ok(result)
    lines = result.stdout.splitlines()
    assert lines[0] == "Foo AI · bench · bench-model"
    assert lines[1] == f"Workspace {agent.workspace.resolve()}"
    assert lines[3] == "Skills: /explore, /review."
    assert str(agent.workspace.resolve()) in result.stdout
    assert "bench · bench-model" in result.stdout
    assert "Conversation cleared." in result.stdout


def test_workspace_override(foo):
    agent = foo([answer("Done.")])
    other = agent.root / "other"
    other.mkdir()
    ok(agent.run("--workspace", str(other), "Hi"))
    assert (other / ".foo-ai/session.jsonl").is_file()
    assert not (agent.workspace / ".foo-ai/session.jsonl").exists()


def test_second_launch_is_refused(foo):
    agent = foo()
    first = subprocess.Popen([sys.executable, "-S", "-P", "-m", "foo_ai", "--launch", str(agent.launch)],
                             cwd=agent.workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=agent.env())
    ready = threading.Event()

    def drain():
        for line in first.stdout:
            if line.startswith("Workspace "):
                ready.set()

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        assert ready.wait(20), "no workspace banner within 20 seconds"
        second = agent.run(stdin="/exit\n")
        assert second.returncode == 1
        assert second.stderr == f"Foo AI is already running in {agent.workspace.resolve()}\n"
    finally:
        first.kill()
        first.wait(timeout=5)
        first.stdin.close()
        reader.join(timeout=2)


# ---------------------------------------------------------------- the request

def test_request_shape(foo):
    agent = foo([answer("Done.")])
    ok(agent.run("Say hello"))
    request = agent.server.requests[0]
    body = request["body"]
    assert request["path"] == "/v1/chat/completions"
    assert body["model"] == "bench-model"
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert "temperature" not in body and "max_tokens" not in body
    names = [tool["function"]["name"] for tool in body["tools"]]
    assert names[:9] == BUILTINS
    assert names[9] == "run_skill"
    system = body["messages"][0]
    assert system["role"] == "system"
    assert system["content"].startswith(SYSTEM_START)
    assert system["content"].endswith(CATALOG)
    assert not system["content"].endswith("\n")
    assert body["messages"][1] == {"role": "user", "content": "Say hello"}


def test_model_override(foo):
    agent = foo([answer("ok")])
    ok(agent.run("Hi", extra_env={"FOO_AI_MODEL": "env-model"}))
    assert agent.requests[0]["model"] == "env-model"


def test_http_error_exits_1(foo):
    agent = foo([(500, '{"error":"boom"}')])
    result = agent.run("Hi")
    assert result.returncode == 1
    assert result.stderr.startswith("HTTP 500 from ")
    assert result.stderr.rstrip().endswith('{"error":"boom"}')


def test_usage_line(foo):
    usage = {"prompt_tokens": 178100, "completion_tokens": 624,
             "prompt_cache_hit_tokens": 175641, "prompt_cache_miss_tokens": 2459}
    agent = foo([answer("Done.", usage=usage)])
    result = agent.run("Hi")
    ok(result)
    assert "context 178.1K/1M · usage total 178100 624 · cache 98.62%" in result.stderr


# ---------------------------------------------------------------- tools

def tool_round(foo, name, arguments, files=None, args=("Do it",)):
    agent = foo([call(name, arguments), answer("Finished.")], files=files)
    result = agent.run(*args)
    ok(result)
    results = agent.tool_results()
    assert len(results) == 1
    assert results[0]["tool_call_id"] == "call_1"
    assert results[0]["name"] == name
    return agent, result, results[0]["content"]


def test_read_file(foo):
    _, result, content = tool_round(foo, "read_file", {"path": "notes.txt"}, {"notes.txt": "hi\nthere\n"})
    assert content == "1|hi\n2|there\n[2 lines shown, 2 total]"
    assert "→ read_file" in result.stdout
    assert f"← read_file ({len(content)} chars)" in result.stdout


def test_verbose(foo):
    _, result, content = tool_round(foo, "read_file", {"path": "n.txt"}, {"n.txt": "hello\n"},
                                    args=("--verbose", "Read it"))
    assert "1|hello" in content and content in result.stdout
    assert "← read_file" not in result.stdout


def test_read_file_window(foo):
    text = "".join(f"line {n}\n" for n in range(1, 11))
    _, _, content = tool_round(foo, "read_file", {"path": "n.txt", "offset": 3, "limit": 2}, {"n.txt": text})
    assert content == "3|line 3\n4|line 4\n[2 lines shown, 10 total]"


def test_list_dir(foo):
    _, _, content = tool_round(foo, "list_dir", {"path": "."}, {"b.txt": "", "A.txt": "", "sub/x.txt": ""})
    assert content.splitlines() == [".foo-ai/", "sub/", "A.txt", "b.txt"]


def test_glob(foo):
    _, _, content = tool_round(foo, "glob", {"pattern": "**/*.py"}, {"src/b.py": "", "src/a.py": "", "r.txt": ""})
    assert content == "src/a.py\nsrc/b.py"


def test_grep(foo):
    _, _, content = tool_round(foo, "grep", {"pattern": "nee.le", "path": "src"},
                               {"src/a.py": "x\nneedle\n", "src/b.py": "no\n"})
    assert content == f"src{os.sep}a.py:2:needle"


def test_write_file(foo):
    agent, result, content = tool_round(foo, "write_file", {"path": "out/a.txt", "content": "hello\n"})
    assert (agent.workspace / "out" / "a.txt").read_bytes() == b"hello\n"
    assert content.startswith("wrote out/a.txt (6 bytes)\n")
    assert "+hello" in content
    assert "wrote out/a.txt" in result.stdout


def test_write_file_refuses_existing(foo):
    agent, _, content = tool_round(foo, "write_file", {"path": "a.txt", "content": "new"}, {"a.txt": "old\n"})
    assert content == "error: file exists; use edit_file to change it"
    assert (agent.workspace / "a.txt").read_text() == "old\n"


def test_edit_file(foo):
    agent, result, content = tool_round(
        foo, "edit_file", {"path": "a.py", "old_string": "x = 1", "new_string": "x = 2"}, {"a.py": "x = 1\n"})
    assert (agent.workspace / "a.py").read_text() == "x = 2\n"
    assert content == "edited a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2"
    assert "edited a.py" in result.stdout


def test_edit_file_requires_one_match(foo):
    agent, _, content = tool_round(
        foo, "edit_file", {"path": "a.py", "old_string": "x", "new_string": "y"}, {"a.py": "x\nx\n"})
    assert content == "error: old_string matched 2 times; add surrounding context"
    assert (agent.workspace / "a.py").read_text() == "x\nx\n"


def test_path_escape(foo):
    _, _, content = tool_round(foo, "read_file", {"path": "../secret.txt"})
    assert content == "error: path escapes the workspace: ../secret.txt"


def test_unknown_tool(foo):
    _, _, content = tool_round(foo, "frobnicate", {})
    assert content == "error: unknown tool 'frobnicate'"


def test_arguments_not_json(foo):
    _, _, content = tool_round(foo, "read_file", "{not json")
    assert content.startswith("error: arguments are not JSON (")


def test_shell_needs_approval(foo):
    _, result, content = tool_round(foo, "shell", {"command": "echo hi"})
    assert content == "error: command not approved"
    assert "Skipped: pass --yes to run shell commands." in result.stdout


def test_shell_with_yes(foo):
    _, _, content = tool_round(foo, "shell", {"command": "echo hi"}, args=("--yes", "Do it"))
    assert content == "hi\n[exit 0]"


def test_todo_write(foo):
    todos = [{"content": "ship", "status": "in_progress"}]
    agent = foo([call("todo_write", {"todos": todos}),
                 call("todo_write", {"todos": [{"content": "ship", "status": "completed"}]}, "call_2"),
                 answer("Shipped.")])
    result = agent.run("Ship it")
    ok(result)
    stored = json.loads(agent.tool_results(1)[0]["content"])
    assert stored["todos"] == todos
    assert stored["counts"] == {"total": 1, "pending": 0, "in_progress": 1, "completed": 0}
    assert "[>] ship" in result.stdout


def test_max_steps_closing_round(foo):
    agent = foo([call("list_dir", {"path": "."}), call("list_dir", {"path": "."}, "call_2"), answer("Closing.")])
    result = agent.run("--max-steps", "2", "Loop")
    ok(result)
    assert len(agent.requests) == 3
    assert "tools" not in agent.requests[2]
    assert "Closing." in result.stdout


# ---------------------------------------------------------------- session

def test_session_file(foo):
    agent = foo([call("read_file", {"path": "notes.txt"}), answer("Read it.")], files={"notes.txt": "hi\n"})
    ok(agent.run("Read notes"))
    raw = (agent.workspace / ".foo-ai" / "session.jsonl").read_bytes()
    assert raw.endswith(b"\n") and b"\r\n" not in raw
    messages = agent.session()
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "assistant"]
    assert messages[1] == {"role": "user", "content": "Read notes"}
    assert messages[2]["content"] is None
    assert messages[2]["reasoning_content"] == ""
    assert messages[2]["tool_calls"][0]["function"]["arguments"] == '{"path": "notes.txt"}'
    assert messages[3]["content"] == "1|hi\n[1 lines shown, 1 total]"
    assert messages[4]["content"] == "Read it."
    assert "tool_calls" not in messages[4]


def test_resume(foo):
    agent = foo([answer("First."), answer("Second.")])
    ok(agent.run("one"))
    result = agent.run(stdin="two\n/exit\n")
    ok(result)
    assert "Resumed .foo-ai/session.jsonl (2 messages)." in result.stdout
    assert [m["content"] for m in agent.requests[1]["messages"] if m["role"] == "user"] == ["one", "two"]


def test_unreadable_session(foo):
    agent = foo([answer("Fresh.")])
    (agent.workspace / ".foo-ai").mkdir()
    (agent.workspace / ".foo-ai" / "session.jsonl").write_text("not json\n", encoding="utf-8")
    result = agent.run("Hi")
    ok(result)
    assert "Session file was unreadable and was renamed to .foo-ai/session.jsonl.broken." in result.stdout
    assert (agent.workspace / ".foo-ai" / "session.jsonl.broken").read_text() == "not json\n"


# ---------------------------------------------------------------- skills and MCP

def test_project_skill_replaces_catalog(foo):
    skill = "---\nname: greet\ndescription: Say hello.\nrun: inline\n---\n\nSay hello to the user.\n"
    agent = foo([answer("Hi.")], files={".foo-ai/skills/greet/SKILL.md": skill})
    ok(agent.run("Hi"))
    system = agent.requests[0]["messages"][0]["content"]
    assert "- greet (inline): Say hello." in system


def test_invalid_skill_is_skipped(foo):
    agent = foo([answer("Hi.")], files={".foo-ai/skills/Bad_Name/SKILL.md": "---\nname: x\n---\nbody\n"})
    result = agent.run("Hi")
    ok(result)
    assert "Skill skipped: .foo-ai/skills/Bad_Name/SKILL.md: invalid skill name" in result.stderr


def test_inline_skill(foo):
    skill = "---\nname: greet\ndescription: Say hello.\nrun: inline\n---\n\nSay hello to the user.\n"
    agent = foo([call("run_skill", {"name": "greet", "arguments": "in French"}), answer("Bonjour.")],
                files={".foo-ai/skills/greet/SKILL.md": skill})
    ok(agent.run("Hi"))
    assert agent.tool_results()[0]["content"] == "Say hello to the user.\n\nArguments:\nin French"


def test_review_slash_command(foo):
    agent = foo([answer("Nothing to review."), answer("Done.")])
    result = agent.run(stdin="/review\nThanks\n/exit\n")
    ok(result)
    request = agent.requests[0]
    assert request["messages"][0]["content"].startswith("You are a read-only code reviewer.")
    assert request["messages"][1] == {"role": "user", "content": "Review the uncommitted changes."}
    names = [tool["function"]["name"] for tool in request["tools"]]
    assert names == ["read_file", "list_dir", "grep", "shell"]
    assert "Nothing to review." in result.stdout
    messages = agent.session()
    assert messages[-4] == {
        "role": "user", "content": "/review",
        "subagent": {"name": "review", "arguments": "Review the uncommitted changes."},
    }
    assert messages[-3]["role"] == "assistant" and messages[-3]["content"] == "Nothing to review."
    assert messages[-2] == {"role": "user", "content": "Thanks"}
    assert agent.requests[1]["messages"][1] == {"role": "user", "content": "/review"}


def test_mcp(foo, tmp_path):
    script = tmp_path / "echo_server.py"
    script.write_text(MCP_SERVER, encoding="utf-8")
    launch_extra = ("\n[mcp.echo]\nenabled = true\n"
                    f"command = {json.dumps(sys.executable)}\n"
                    f"args = [{json.dumps(str(script))}]\n")
    agent = foo([call("mcp__echo__echo", {"text": "hi"}), answer("Echoed.")], launch_extra=launch_extra)
    result = agent.run("Echo hi")
    ok(result)
    assert "mcp echo: echo" in result.stdout
    names = [tool["function"]["name"] for tool in agent.requests[0]["tools"]]
    assert names[-1] == "mcp__echo__echo"
    schema = agent.requests[0]["tools"][-1]["function"]
    assert schema["description"] == "[echo] Echo."
    assert "$schema" not in schema["parameters"]
    assert agent.tool_results()[0]["content"] == "echo: hi"


def test_workspace_mcp_error(foo):
    agent = foo(files={".foo-ai.toml": "[mcp.bad]\nenabled = true\n"})
    result = agent.run("Hi")
    assert result.returncode == 1
    assert result.stderr == "mcp bad: command is required\n"


# ---------------------------------------------------------------- context

def test_context_window_zero_prints_no_limit(foo):
    agent = foo([answer("Done.", usage={"prompt_tokens": 1000, "completion_tokens": 10})], window=0)
    result = agent.run("Hi")
    ok(result)
    assert "context 1K · usage total 1000 10" in result.stderr


def test_long_tool_results_are_compressed(foo):
    big = "x" * 9000 + "\n"
    rounds = [call("read_file", {"path": "big.txt", "limit": 1}, f"call_{n}") for n in range(4)]
    agent = foo([*rounds, answer("Done.")], files={"big.txt": big}, window=4000)
    result = agent.run("--max-steps", "10", "Read it")
    ok(result)
    assert "Compressed old tool results." in result.stderr
    contents = [m["content"] for m in agent.tool_results()]
    marker = "[... tool result middle pruned ...]"
    assert contents
    for content in contents:
        assert content.startswith("1|xxx")
        assert marker in content
        head, tail = content.split(marker, 1)
        assert len(head) == 4096
        assert len(tail) == 1024


# ---------------------------------------------------------------- constraints

def test_standard_library_only():
    allowed = set(sys.stdlib_module_names) | {"foo_ai"}
    package = SUBMISSION / "foo_ai"
    assert (package / "__main__.py").is_file(), "foo_ai/__main__.py is missing"
    foreign = []
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            foreign += [f"{path.relative_to(SUBMISSION)}: {name}" for name in names
                        if name.split(".")[0] not in allowed]
    assert not foreign, "imports outside the standard library: " + ", ".join(foreign)
