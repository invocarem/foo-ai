# Foo AI

A small Python coding agent. It sends a system prompt and an OpenAI-style tool list to an OpenAI-compatible chat server, runs the tool calls, and sends the results back until the model answers. The behavior to implement is specified in [docs/README.md](docs/README.md).

The default provider is **home**. `--provider deepseek-flash_1` selects the DeepSeek API model `deepseek-flash`.

| | home | deepseek-flash_1 |
| --- | --- | --- |
| Address | `http://127.0.0.1:8100/v1` | `https://api.deepseek.com/v1` |
| Model | `DeepSeek-V4.1-Flash-1017` | `deepseek-flash` |
| Extra body | `chat_template_kwargs.reasoning_effort = "max"`, `thinking = true` | none |

Python 3.11 or newer. No third-party packages.

## Run

From this directory, in the project you want the agent to edit:

```sh
python -m foo_ai
```

One request:

```sh
python -m foo_ai "Summarize the files in this directory"
```

Print the version and exit:

```sh
python -m foo_ai --version
```

That prints `Foo AI 0.1.0`.

A second `foo-ai` in the same workspace does not start. It prints `Foo AI is already running in <workspace>` on standard error and exits 1, so a launch you forgot to close fails at once instead of hanging on its first prompt. The desktop page holds the same lock, so one workspace holds one session whichever program opened it. The lock is `.foo-ai/launch.lock`: the operating system releases it when the process exits, including after a crash, and a different workspace is a different lock. Two agents on one repository are two worktrees; see [Channel](#channel).

In supported terminals, the tab title identifies the workspace and the bottom row shows the working directory, Git branch when space permits, and whether Foo AI is ready or working. Use `/pwd` for the full workspace path or `/status` for the path, provider, model and current branch. These commands run locally. Set `FOO_AI_SIMPLE_PROMPT=1` to show the path above each prompt instead, for example if your terminal limits scrollback with a pinned footer; a `TERM=dumb` terminal does the same. Pipes and one-shot runs omit the display.

Optional install so the `foo-ai` command is on your path:

```sh
pip install -r requirements.txt
foo-ai
```

`requirements.txt` has no third-party packages. It installs this directory with `-e .`, which is the same as `pip install -e .`.

For a CLI-only install, download the `.whl` file from [GitHub Releases](https://github.com/invocarem/foo-ai/releases) and pass its path to `pipx`. Replace the version in this example with the one you downloaded.

```sh
pipx install ./foo_ai-0.1.0-py3-none-any.whl
foo-ai --version
```

You can also use `python -m pip install ./foo_ai-0.1.0-py3-none-any.whl` in a virtual environment. The wheel installs only `foo-ai`, including the built-in skills and the client for `--channel`. The [desktop app](#desktop-app) and [channel service](#channel) run separately.

If the model server goes offline during a request, Foo [retries automatically](docs/agent-loop.md#automatic-recovery). The CLI and desktop try up to five more times. Checked runs and the supervisor allow up to eight retries within their budgets. Ctrl-C or Stop cancels the wait. Reopening a workspace leaves unfinished work for `/resume`.

Inside the session, `/reset` archives the conversation and starts a new one. `/resume` answers the turn the transcript ends on when the model did not, after a server error, a stop, or Ctrl-C, without sending the message again. `/exit` quits. `/jobs` lists background commands and `/stop` stops them. `/explore how does config load` runs the built-in explore skill. `/review` runs the built-in review skill, and `/review focus on auth` passes that remainder as its task. The transcript is stored in `.foo-ai/session.jsonl` under the workspace and reloaded on the next launch. `--show-thinking` prints the model's reasoning. `--verbose` prints full tool output. `--yes` runs shell commands without asking, including a background start. Those three are saved defaults too: `[cli] thinking`, `[cli] verbose`, and `[cli] yes` in the settings file `--config` names, and `--no-show-thinking`, `--no-verbose`, and `--no-yes` turn one off for the run that names it. `--notify` posts the desktop page's ntfy.sh messages when a request finishes, fails, or waits for you; `[notify] enabled` in that settings file turns it on for every launch, and `--no-notify` turns it off for the run that names it. Set `[notify] topic` to the desktop topic to share a phone subscription. `--channel URL` takes the next interactive command from a channel service at that URL, and posts each turn so the page shows it, and puts its `ask` questions there so the phone answers them; a one-shot run ignores it. `[channel] url` in that settings file is the URL for a launch that names no `--channel`, and a named flag wins. The token is `--channel-token`, or `FOO_AI_CHANNEL_TOKEN`, or `[channel] token` in that settings file. See [Channel](#channel).

### CLI settings

Run `foo-ai` from any workspace. The CLI reads two optional files under `~/.config/foo-ai/cli/` and never creates or rewrites them.

| File | Example | Override |
| --- | --- | --- |
| `foo-ai.toml` | [Providers, MCP servers and step limits](foo-ai.example.toml) | `--launch PATH` accepts a file or its directory |
| `cli.local.toml` | [CLI preferences, notifications and channel](cli.example.toml) | `--config PATH` accepts a file |

The directory is `$XDG_CONFIG_HOME/foo-ai/cli/` when XDG is configured, or `%APPDATA%\foo-ai\cli\` on Windows. Setting `FOO_AI_CONFIG_DIR` overrides the base on either platform, so the CLI reads `$FOO_AI_CONFIG_DIR/cli/`. Missing files leave built-in defaults in effect.

To migrate, copy your existing files into the CLI directory. Keep API keys and tokens private. Use `--launch .` to keep reading the current directory's `foo-ai.toml` or `--config PATH` to keep reading a desktop settings file.

`--provider` or `FOO_AI_PROVIDER` chooses a name. `FOO_AI_BASE_URL`, `FOO_AI_MODEL`, and `FOO_AI_API_KEY` override the selected provider.

## Desktop app

Run the desktop page from a source checkout.

```sh
python -m foo_ai.gui
```

That serves the same agent as a page on the loopback interface and opens it in a browser. Use `--no-browser` to skip opening the browser. It takes `--workspace`, `--provider`, `--config`, `--max-steps`, `--show-thinking`, `--verbose`, `--yes`, `--host`, `--port`, `--channel`, and `--channel-token`, so it reads providers, the workspace, and the channel as the CLI does; a launch without `--workspace` opens the folder the page opened last, and `--config` names the settings file the page writes, and defaults to the user's configuration directory.

The page has a workspace pane, the transcript, and an activity pane. The answer streams into the transcript, each tool call is a card whose result stays folded, reasoning is a folded `thinking` block, and a shell command opens an amber bar with `Deny` and `Run`. A background command then stays in the left pane until it exits or the user stops it. A question from the `ask` tool opens a popup with its options and a line for your own answer, and the `todo_write` list shows in the left pane with a progress bar. Reloading the page shows that list again. The provider can be switched while idle and configured in settings, where its base URL, model, and API key are saved to a settings file of the page's own, beside the turn options; the local provider also edits its `chat_template_kwargs` reasoning fields there, and a cloud provider has none; the workspace can be opened from the page, or browsed for with its `Browse…` picker. `/pwd`, `/status`, `/reset`, `/resume`, `/exit`, `/jobs`, `/stop`, and a loaded skill as `/name arguments` work as they do at the prompt. Everything is served by the standard library: the program still has no third-party packages.

Settings can also turn on a phone notification through [ntfy.sh](https://ntfy.sh). The page makes a three-word topic when you leave the field blank and shows it, so subscribe to that topic in the ntfy app, and the phone is told when a request finishes, fails, or is waiting for an approval or a question. The console program sends the same four messages when `--notify` is passed or the settings file stores `[notify] enabled = true`, using the topic saved there. See [docs/notification.md](docs/notification.md).

`desktop/` wraps that page in an Electron window with a hidden title bar, so it opens as a desktop app rather than a tab:

```sh
cd desktop
npm install
npm start
```

Node is needed for the window only; `python -m foo_ai.gui` runs without it. On Linux, AppArmor usually blocks the sandbox Electron expects, and the AppImage also needs FUSE 2. See [docs/gui.md](docs/gui.md) for those steps, and for the API, the events, the guards, and the window's menu.

## Channel

Run the service in Docker or from a source checkout. A small service can hold the next command for an interactive session and show the exchange on a phone. It does not run the agent: it holds text. The page posts a command, the console program at its `>` prompt takes it and runs it, and the turn is posted back, so the phone reads the answer. A one-shot run ignores the channel, and a command waits until the session is back at the prompt.

```sh
scripts/run-channel-container.sh        # container, 0.0.0.0:8832, ten names
scripts/serve-channel.sh                # no Docker, 127.0.0.1:8832
python -m foo_ai.channel --token TOKEN  # the bare service, 127.0.0.1:8765
```

The first builds `services/channel/Dockerfile` and replaces the container `foo-ai-channel`, which Docker restarts after a reboot, so the service needs no unit of its own; `CHANNEL_SLOTS`, `CHANNEL_PORT`, `CHANNEL_PUBLISH`, and `CHANNEL_CONFIG_DIR` change its name count, port, published address, and queue directory.

The token is the only gate, and it is written once, in `cli.local.toml` beside this README, a name that `*.local.toml` keeps out of git:

```toml
[channel]
url = "http://127.0.0.1:8832"  # what scripts/serve-channel.sh listens on
token = "…"        # openssl rand -hex 32; at least 16 characters, no spaces
```

`cli.example.toml` beside this README is that file with every key and an empty value: copy it to `cli.local.toml` and fill in the url and the token.

`scripts/channel-token.sh` prints that value, and both scripts hand it to the service in `FOO_AI_CHANNEL_TOKEN`, which keeps it out of `ps`. A session takes its token from `--channel-token`, then `FOO_AI_CHANNEL_TOKEN`, then that table. The table is enough to join: `foo-ai --config cli.local.toml` reads `url` and needs no `--channel`, and a named `--channel` still wins for that run.

Open the service on the phone, paste the token once, and pick the session in `To`. Each interactive session — a console program or the desktop page — takes a name from the pool — `--slots` says how many may hold one at once, default 1 — and the id in `.foo-ai/channel-id` brings that name back after a restart, so one service on one port holds several agents, one per repository or computer. A console program joins with `--channel`, or with `[channel] url` from the settings file `--config` names. The desktop page joins with `--channel`, or from its settings sheet, which has a token field and saves `[channel] token` and `[channel] url`, so the next launch reads both again; a workspace switch keeps the name and moves the label, so the phone follows the folder that is open. The page says `Foo is waiting.`, `Foo is working.`, or `Foo needs you.` for the name you picked, and `Foo is not connected.` when that session is gone. The queue, the transcript, and the name map are `channel.jsonl`, `channel-log.jsonl`, and `channel-names.json` in the configuration directory, beside the settings file.

The page is a chat in the phone's browser, and it needs no app. A line you send is marked `You`, the answer is marked `Foo`, and a turn that failed is marked `Error`; the field at the bottom sends with `Send` or `Enter`, and `Shift+Enter` adds a line. `Sent.` above that field means the service stored the command, not that the session has taken it. The token field closes once the transcript loads and the `Token` button shows it again, and the page asks for new entries every 2 seconds, so nothing needs a reload. A question from the `ask` tool opens a card above that field, with its options and a line for your own answer, so a turn that waits for a choice can be finished from the phone; `Dismiss` tells the model to decide nothing and wait. An answer is drawn as markdown, so its tables, lists, and code read as tables, lists, and code.

A session on another computer points at the same service, `--channel http://<server>:8832` over Tailscale, or at a `cloudflared` quick tunnel for a phone that is off the tailnet; the tunnel name changes on every start, the token does not. Standard input is read whether or not it is a terminal, so a session fed by a pipe runs those lines and then keeps serving the channel. See [docs/channel.md](docs/channel.md) for the HTTP API, the files, and the service units.

## Tests

From this directory:

```sh
python -m unittest tests.test_foo_ai tests.test_gui tests.test_channel tests.test_terminal
```

The suite uses only the standard library. It does not call a model server; the desktop tests run the page's server on a free port with a scripted client.

## Tools

Set `vision = true` on a [vision-capable provider](docs/provider.md#vision) to enable [view_image](docs/tools.md#view_image). Ask the agent to inspect a workspace file such as `screenshots/login.png`.

`read_file`, `list_dir`, `glob`, `grep`, `edit_file`, `write_file`, `shell`, `todo_write`, and `ask`, plus `run_skill` when a skill is loaded. Paths stay inside `--workspace`, which defaults to the current directory. `foo-ai.toml` is read from `--launch` when that flag is set, and from the CLI settings directory otherwise. A repository can turn MCP servers on or off for itself with `.foo-ai.toml` in that workspace. The same file can set `max_steps` for that repository. `--max-steps` overrides the configured limit, which defaults to 200. [Subagent settings](docs/skills.md#subagent) in the launch file can lower the round limit and change reasoning effort for individual skills such as `review` and `explore`.

On POSIX systems, [repeat a task until a check passes](docs/agent-loop.md#checked-one-shot-runs) with one shared budget.

```sh
foo-ai --until "python -m unittest" --max-steps 80 --max-seconds 900 "Fix the parser"
```

The check runs directly in the workspace after each attempt. Use a trusted command and workspace. Shell commands requested by the model still need their usual approval.

For trusted tasks on Linux, the [supervisor](docs/supervisor.md) runs the agent and checks on a new branch in a private copy of the repository. **Commands retain your account’s filesystem and network access.** Run it from the Foo AI source checkout.

```sh
python3 -m foo_ai.supervisor --repo ~/code/my-project --task ~/tasks/parser.md \
    --until "python3 -m unittest discover -s tests" --max-seconds 28800 \
    --acceptance ~/tasks/parser-check.sh
```

The optional `--acceptance` script checks the delivered commit in a fresh checkout. Only a passing commit is marked tested. Read `report.txt` in the printed run directory and repeat the check with `python3 -m foo_ai.supervisor.verify RUN_DIRECTORY`. The [from-docs exercises](examples/README.md) run entirely from this checkout. Pick one to start a model run.

```sh
python3 examples/run.py foo-from-docs
python3 examples/run.py dragonscale-from-docs
python3 examples/run.py supervisor-from-docs
```

A skill is a `SKILL.md` playbook. The package ships `explore` and `review`. A file at `.foo-ai/skills/<name>/SKILL.md` adds a skill, or replaces the built-in of the same name, on the next launch. See [docs/skills.md](docs/skills.md).

`edit_file` replaces one exact span of raw file text and prints a diff. It fails when that span is missing or matches more than once. `write_file` creates a new file and fails if the path already exists. `shell` prints the command and waits for `y`, or `a`/`all` to approve the rest of the request, unless `--yes` is set. A foreground `shell` times out after 120 seconds and returns recent output. For long tests, builds or servers, `background: true` uses the same approval and returns a job id. The model can inspect recent output and status with `{"read":"bg-1"}` or wait up to 120 seconds for exit with `{"read":"bg-1","wait":30}`. You can inspect the same job with `/jobs bg-1`. Use `{"id":"bg-1"}` alone or `/stop bg-1` to stop or clear it. Reads and stops need no further approval. A skill shell can only run foreground commands. See [docs/tools.md](docs/tools.md). `todo_write` replaces the task list for the current request. While an item is still open, the agent keeps going, up to two reminders, unless this request already received an answer from `ask`. `ask` stops for a multiple-choice answer, and you can type your own. The same decision is not asked twice. `--yes` does not pick one. A non-interactive run tells the model to state an assumption and continue.

The launch command does not change. `foo-ai` and `foo-ai --provider deepseek-flash_1` are the same with or without MCP. A server in `foo-ai.toml` starts only when `enabled = true`, then its tools are added as `mcp__<name>__<tool>`. Leave it `false` in the launch file, and turn it on for one repository with `.foo-ai.toml` in that workspace. Restart after changing either file. See [docs/mcp.md](docs/mcp.md).

```toml
# lectio-latin-reader/.foo-ai.toml
[mcp.whitaker]
enabled = true
```

The launch file still holds the command:

```toml
[mcp.whitaker]
enabled = false
command = "docker"
args = ["exec", "-i", "whitaker-mcp", "python", "-u", "/app/whitaker_server.py"]
timeout_seconds = 120
```

Before each model request, Foo AI estimates the transcript in tokens. At 80% of the context window — 800,000 tokens on the default 1,000,000 window, printed `800K` — it compresses oversized tool results and, if that is not enough, summarizes earlier turns into the session. At the hard ceiling, 256 tokens under the window, it discards the oldest turns. The sample line `178.1K/1M` is 621.9K of room under that 80% line, so a session at 178.1K is left as it is. Assistant turns that remain in the transcript keep `reasoning_content`, which the thinking model requires.

Each request is a streaming `POST`. The URL is `base_url` with one trailing slash removed, then `/chat/completions` unless the URL already ends with that suffix. A provider with `api = "responses"` posts to `/responses` instead, so an OpenAI model can use a reasoning effort other than `none` together with tools. The request asks the server for token usage. Assistant turns are sent back with `reasoning_content`, and each tool call is followed by a `role: "tool"` result with the same `tool_call_id`.

When the server reports usage, Foo AI prints one line on standard error after that round, for example `context 178.1K/1M · usage total 178100 624 · cache 98.62%`. Context is input tokens against the model window. The two totals are input and output tokens. Cache is the prompt-cache hit rate.
