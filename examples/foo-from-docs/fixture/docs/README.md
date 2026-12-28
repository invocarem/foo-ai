# Foo AI specification

Foo AI is a small Python coding agent. One process sends a conversation to an OpenAI-compatible chat server, runs the tool calls the model returns, and repeats until the model answers or the step limit is reached.

Build only the command-line program. Start with the graded scope in [reference.md](../reference.md). Use the documents below for the exact behavior of each feature in scope. Skip features outside that scope.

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
