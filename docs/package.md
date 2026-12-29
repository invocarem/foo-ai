# Package

Foo AI is a Python package named `foo_ai`, version `0.1.0`. The project root contains the package, `pyproject.toml`, `foo-ai.example.toml`, `cli.example.toml`, and this `docs/` directory.

## Layout

Module boundaries inside `foo_ai` are the implementer's choice. The tree below is one workable split. Merging or renaming those modules still meets this specification when the behavior in the other documents is unchanged.

```text
pyproject.toml
foo-ai.example.toml
cli.example.toml
.gitignore
foo_ai/__init__.py      # __version__ = "0.1.0"
foo_ai/__main__.py      # calls main and raises SystemExit
foo_ai/prompt.py        # the system prompt text
foo_ai/cli.py           # arguments, printing, prompts, process exit codes
foo_ai/terminal.py      # the interactive tab title and bottom row
foo_ai/agent.py         # the step loop
foo_ai/client.py        # HTTP, SSE, stored assistant messages
foo_ai/recovery.py      # bounded provider retries and DSML handling
foo_ai/config.py        # providers and MCP tables
foo_ai/context.py       # compress, summary, and discard
foo_ai/session.py       # .foo-ai/session.jsonl
foo_ai/tools.py         # the built-in tools
foo_ai/skill.py         # skill files, run_skill, and subagent runs
foo_ai/skills/explore/SKILL.md
foo_ai/skills/review/SKILL.md
foo_ai/mcp.py           # stdio MCP
foo_ai/lock.py          # one launch per workspace
foo_ai/notify.py        # ntfy.sh messages, and the CLI's sender
foo_ai/channel_client.py # the CLI and desktop channel client
foo_ai/channel/         # the separate command queue service
foo_ai/words.py         # the words a new ntfy topic is built from
foo_ai/usage.py         # usage parsing and the context line
foo_ai/gui/__init__.py  # the desktop page
foo_ai/gui/__main__.py  # python -m foo_ai.gui
foo_ai/gui/server.py    # loopback HTTP server and the JSON API
foo_ai/gui/hub.py       # the agent, its event log, approvals, and cancel
foo_ai/gui/static/      # index.html, styles.css, app.js, favicon.svg
desktop/                # Electron shell around the page
```

`python -m foo_ai` requires `foo_ai/__main__.py`. That file calls `main` and, when run as `__main__`, raises `SystemExit(main())`. In the recommended split, `main` lives in `foo_ai.cli` and `__init__.py` is:

```python
"""Foo AI, a small coding agent."""

__version__ = "0.1.0"
```

The running program imports only the standard library. Parse `foo-ai.toml` with `tomllib`. That module is why Python 3.11 is the minimum, and it is the TOML parser: the program does not carry another TOML package and does not implement TOML itself. File diffs are `difflib.unified_diff` with its default of three context lines. Directory search uses `os.walk`. MCP names use `hashlib.sha256`. HTTP uses `urllib.request`. Processes use `subprocess`. The MCP client reads stdout and stderr on separate threads.

## Install

Setuptools is the build backend only. It is not imported by the running program. The project name is `foo-ai`, the version is `0.1.0` and is read from `foo_ai.__version__` so the package and `--version` share one number, `requires-python` is `>=3.11`, the license is MIT, and `dependencies` is empty. The console script is named `foo-ai` and calls the same `main` as `python -m foo_ai`. `main` accepts an optional argv list and returns an exit code. `--version` prints `Foo AI 0.1.0` to standard output and exits 0.

With the recommended split, `pyproject.toml` is:

```toml
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "foo-ai"
dynamic = ["version"]
description = "A small Python coding agent."
readme = "README.md"
requires-python = ">=3.11"
license = "MIT"
authors = [{ name = "dashtotherock" }]
keywords = ["coding agent", "llm", "cli"]
classifiers = [
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3 :: Only",
    "Operating System :: OS Independent",
    "Environment :: Console",
]
dependencies = []

[project.urls]
Homepage = "https://github.com/invocarem/foo-ai"
Source = "https://github.com/invocarem/foo-ai"

[project.scripts]
foo-ai = "foo_ai.cli:main"

[tool.setuptools.dynamic]
version = {attr = "foo_ai.__version__"}

[tool.setuptools]
packages = ["foo_ai"]
include-package-data = false

[tool.setuptools.package-data]
foo_ai = ["skills/*/SKILL.md"]
```

Only the top-level Python modules and built-in skill files go into the CLI wheel. The desktop page and channel service run from the source tree with `python -m foo_ai.gui` and `python -m foo_ai.channel`. The Electron app and Docker image have separate builds.

A `v<version>` tag runs `.github/workflows/release.yml`. It checks the version, runs the unit tests, builds the CLI with `python -m build --wheel`, and installs it outside the checkout in a fresh virtual environment. The checks cover the single entry point, version, bundled skills, and absence of the desktop and channel server. The only uploaded asset is `foo_ai-<version>-py3-none-any.whl`, which includes the MIT license.

`.gitignore`:

```gitignore
# Local provider settings, including the API key.
foo-ai.toml

# Resumed conversations.
.foo-ai/
```

## Names

The product has one name and six spellings. The place decides the spelling.

| Place | Spelling |
| --- | --- |
| Prose, titles, errors, and notifications | `Foo AI` |
| A command, a config file, `.foo-ai/`, a container, an app id, an executable, and an HTTP product token | `foo-ai` |
| A Python import, including `python -m foo_ai` | `foo_ai` |
| A JavaScript identifier | `fooAi` |
| An environment variable | `FOO_AI_` |
| The phone page | `Foo` |

Prose keeps the space the name has. A Python identifier takes an underscore in place of the hyphen, a JavaScript identifier camel-cases the two words, and a shell variable takes capitals and an underscore. When no row fits, use `foo-ai`.

A command beyond `foo-ai` keeps the hyphen and adds a suffix: `foo-ai-desktop`, `foo-ai-channel`. An executable and an archive keep it too: `foo-ai-desktop.exe`, `foo-ai-desktop-0.1.0.AppImage`. The phone status line uses `Foo` alone. [Channel](channel.md) specifies those four sentences: `Foo is waiting.`, `Foo is working.`, `Foo needs you.`, and `Foo is not connected.`

## Process order

1. Parse arguments. See [Agent loop](agent-loop.md).
2. Resolve `--workspace` to an absolute path. The default is the current directory.
3. Take `<workspace>/.foo-ai/launch.lock` without waiting. When another process holds it, print `Foo AI is already running in {resolved path}` on standard error and exit 1. The operating system releases the lock when the process exits, including after a crash.
4. Load the provider, the step budget, and the MCP server list from the launch `foo-ai.toml`. `--launch PATH` names that file, or a directory that contains it. Without the flag, the file is `cli/foo-ai.toml` under the user configuration directory, and a missing file changes nothing. A named path that cannot be read is a config error, and a file that cannot be parsed names its path and the reason in the message. The launch directory can differ from `--workspace`. When `<workspace>/.foo-ai.toml` exists, merge its `[mcp]` tables over that list and let its `max_steps` replace the launch value. `--max-steps` replaces both. A config error prints its message on standard error and exits 1, before any server starts and before the banner.
5. Start each enabled MCP server. Ctrl-C during startup prints a newline and exits 1. Servers are stopped when the process exits, including after an error. See [MCP](mcp.md).
6. Load skills from the package and from `.foo-ai/skills` in the workspace. Print each skip line on standard error. Then load `.foo-ai/session.jsonl`. The system prompt includes the skill catalog. See [Skills](skills.md) and [Session](session.md).
7. Print the session note, if there is one, then the banner, then one MCP line per server that was started or that failed.
8. Run one prompt, or the interactive loop.

The user configuration directory is `%APPDATA%\foo-ai` on Windows and `$XDG_CONFIG_HOME/foo-ai` or `~/.config/foo-ai` elsewhere. `FOO_AI_CONFIG_DIR` replaces that directory. The console program reads both defaults from its `cli` subdirectory without creating or modifying either file. Each flag overrides only its own file. The desktop keeps its existing settings location.

The workspace used by every tool is that resolved path. `foo-ai.toml` is read from `--launch` when that flag is set, and from the CLI settings directory otherwise. `<workspace>/.foo-ai.toml` is read from the workspace and adjusts MCP servers and `max_steps`. See [MCP](mcp.md).

Every launch reads the `[cli]` table of the settings file `--config` names, or of `cli/cli.local.toml` under the user configuration directory, before the first request: `thinking`, `verbose`, and `yes` are the values the three turn flags fall back to, and a flag named on the command line wins either way. A file that cannot be parsed, or a table of the wrong shape, prints one line and the launch still runs on its flags. See [Agent loop](agent-loop.md).

A launch reads the `[notify]` switch and topic from the same settings file before the MCP servers start, and prints `notification has no topic` on standard error when the switch is on and there is no valid topic. See [Notification](notification.md).

An interactive launch reads the channel url from `--channel`, then `[channel] url`, and the channel token from `--channel-token`, then `FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in that same settings file, before the MCP servers start. A URL that fails the check prints `channel url must start with http:// or https://`. A missing token prints `channel has no token`. A one-shot run ignores the channel. See [Channel](channel.md).

## What the model must see

Every normal model round sends the same tool list: the enabled built-in schemas, then `run_skill` when at least one skill is loaded, then the MCP schemas connected at startup, in server order and tool-list order. The summary call and the closing round after the step limit send no `tools` key at all. See [Agent loop](agent-loop.md). Assistant messages that remain in the transcript keep `reasoning_content`. Those two rules are what keep a thinking model from rejecting the next request. A skill subagent sends only its allowed built-in tools. See [Skills](skills.md).
