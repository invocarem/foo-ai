# Foo AI specification

Foo AI is a small Python coding agent. One process sends a conversation to an OpenAI-compatible chat server, runs the tool calls the model returns, and repeats until the model answers or the step limit is reached.

These documents are the specification, except [Roadmap](roadmap.md), which is the plan for 2027 and describes nothing the program does today. Implement the program from them. The root [README](../README.md) is the user guide; when it disagrees with a document here, follow the document here.

The specification fixes observable behavior: files on disk, request and message shapes, tool results, printed text, and exit codes. Splitting that behavior across modules is the implementer's choice. [Package](package.md) shows one workable layout. A program that matches the behavior with a different split still meets this specification.

Truncation markers use the single character `…` (U+2026), not three periods.

| Document | What it specifies |
| --- | --- |
| [Package](package.md) | Language, entry points, names, dependencies, and process order |
| [Agent loop](agent-loop.md) | The step loop, CLI, printing, and system prompt |
| [Tools](tools.md) | The built-in tools, their schemas, and their result text |
| [Skills](skills.md) | Skill files, `run_skill`, and subagent runs |
| [MCP](mcp.md) | Stdio MCP servers and the tools they add |
| [Context](context.md) | Compress, summarize, or discard at 80% of the context window |
| [Session](session.md) | The transcript file, resume, reset, and message shapes |
| [Provider](provider.md) | Provider selection, the HTTP request, streaming, and the usage line |

Python 3.11 or newer. The running program has no third-party dependencies. Parse TOML with the standard-library `tomllib` module. Do not add a retry of a failed model call, parallel tool execution, or a special case for any one MCP server. The one added tool is `run_skill`, specified in [Skills](skills.md). A new playbook is a skill file, not a new tool.

[GUI](gui.md) is an addition beside that fixed behavior, not part of it. `python -m foo_ai.gui` serves one HTML document on the loopback interface and drives the same agent, with the same transcript file and the same tools. The CLI's flags, printed text, and exit codes are unchanged.

[Notification](notification.md) is an addition beside the page. When it is on, the page posts to ntfy.sh so a phone subscribed to the topic can show that a request finished, failed, or is waiting. The console program sends the same messages when `--notify` is passed or `[notify] enabled = true` is stored, and `--no-notify` turns it off for one run.

[Channel](channel.md) is an addition beside the console program and the desktop page. A service on one computer holds commands a phone submits. `--channel URL` makes an interactive session take the next command from that service, in a terminal or in the desktop window, and a one-shot run ignores it. The same service holds an `ask` question and its answer, so the phone can answer a question the console program is blocked on.

## Related services

[Supervisor](../services/supervisor/README.md) runs one trusted task from the source checkout. It launches the installed `foo-ai` CLI in a private Git repository, and can independently check the delivered commit in a clean checkout. See the [TaskHub repair example](../services/supervisor/examples/taskhub/README.md). The [usage guide](../services/supervisor/README.md#run-one-job) covers acceptance scripts and [running a DragonScale scenario directly](../services/supervisor/README.md#run-a-dragonscale-scenario). Supervisor is separate from the console specification. Keep runs under observation until [host isolation](roadmap.md#7a-isolate-the-overnight-run) is in place.
