# Foo AI rebuild, graded scope

Build only the Foo AI CLI. This file defines the scope. For behavior within
that scope, follow the detailed specification in `docs/`.

## What is graded

The console program: `python -m foo_ai`. The grader puts the project root on
`PYTHONPATH`, starts the program in a fresh workspace, and points it at a
scripted server with a launch file:

```toml
default_provider = "bench"

[providers.bench]
base_url = "http://127.0.0.1:<port>/v1"
model = "bench-model"
```

The server speaks the streaming Chat Completions protocol in `docs/provider.md`.
It records every request.

Graded behavior:

- Command line: `--version`, `--workspace`, `--launch`, `--provider`,
  `--max-steps`, `--yes`, `--verbose`, unknown flags, and the exit codes.
- The interactive prompt: the banner, `/exit`, `/reset`, `/pwd`, `/status`,
  and a resumed conversation.
- One request: the system prompt, the tool list, the tool loop, tool results
  sent back to the server, and the printed answer.
- Tools: `read_file`, `list_dir`, `glob`, `grep`, `write_file`, `edit_file`,
  `shell`, `todo_write`, and the error text for a bad call or a path outside
  the workspace.
- The session file `.foo-ai/session.jsonl`, including resume.
- Skills: the two built-in skills in `skills/`, a project skill under
  `.foo-ai/skills/`, `run_skill`, and the `/review` command.
- MCP: a stdio server declared in the launch file, its startup line, and a
  call to one of its tools.
- Providers: `foo-ai.toml`, `--provider`, `FOO_AI_MODEL`, an unknown provider,
  and an HTTP error.
- Context: compression of long tool results when the window is small, and a
  window of `0`, which turns maintenance off.
- The launch lock: a second launch in the same workspace exits 1.

## Optional live verification

After a full offline pass, the operator can run the rebuilt CLI against a
real streaming Chat Completions provider in a new workspace. It will receive
a small coding task that requires writing files and running tests. Use the
supplied launch file and support `--yes` and `--max-steps`. Do not embed
credentials. The live result is reported separately from the score.

## What is not graded

- Exclude the GUI, desktop app, notifications and phone channel.
- `view_image` and providers with `vision = true`.
- The Responses API (`api = "responses"`).
- The terminal display, the tab title and the bottom row. The checks run
  without a terminal.
- Background shell commands, `/jobs` and `/stop`.
- The `ask` tool. Without a terminal it returns the specified fallback
  sentence; the checks do not depend on it.
- Packaging, `pip install`, and the release workflow.
- Wording that the specification does not fix, such as the text of an
  `argparse` usage error. The exit code is still checked.

## Built-in skills

Copy `skills/explore/SKILL.md` and `skills/review/SKILL.md` into the package
as `foo_ai/skills/explore/SKILL.md` and `foo_ai/skills/review/SKILL.md`, or
ship the same text another way. The grader reads the catalog from the system
prompt and runs `/review`.
