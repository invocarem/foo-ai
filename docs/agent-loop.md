# Agent loop

`Agent.ask` takes one user string. It strips the string. An empty result returns immediately and writes nothing.

Otherwise it clears this request's task list, repairs unpaired tool calls, appends one user message, and takes up to the step budget model rounds. When that clear drops a non-empty list, publish the empty list. A subagent slash command clears the parent's list the same way before the child starts. `/reset` clears it too. An inline slash command clears it inside `ask`. The budget is `--max-steps` when that flag is present. Otherwise it is `max_steps` in `<workspace>/.foo-ai.toml` when that key is present. Otherwise it is `max_steps` in the launch `foo-ai.toml` when that key is present. Otherwise it is 200. In either config file, a boolean, a non-integer or a value below 1 fails before any server starts with `max_steps must be a positive integer`. The launch file prefixes that message with its path, and the workspace file with `.foo-ai.toml: `.

Each round does three things:

1. Fit the transcript to the context window. See [Context](context.md).
2. Stream one chat completion with the tool list captured at the start of this request. The list does not change between rounds.
3. Store the assistant message. If it has no tool calls, return its content, or `""` when there is no content. That is the answer. If it has tool calls, run each one in listed order, append a tool result, and take another round.

For Chat Completions, Foo holds back a possible leading `<｜DSML｜ calls>` or `<｜DSML｜ tool_calls>` block while streaming. If it contains a DSML invocation and the provider supplied no structured tool calls, Foo discards the reply and requests a correction on the next available step. Each correction uses a non-streaming request and one normal step. The correction note stays out of the saved transcript. Repeated malformed replies can consume the remaining step budget. A malformed reply on the last step raises an error. In the tool-free closing round, Foo emits the usual stop message instead. Foo never runs calls parsed from text. Use a fenced code block to show literal DSML examples.

Tool calls in one turn are not concurrent. An `error:` result does not skip the later calls in that turn. Each assistant message and each tool result is saved before the next call runs. See [Session](session.md) for the saved objects.

When the assistant message has no tool calls, the task list still has a `pending` or `in_progress` item, this request has not yet stored an `ask` result other than the headless fallback or an `error:`, and this request has appended fewer than two continuation notes, do not return yet. An accepted answer and a reused decision both count; the headless fallback does not. Append one user message and take another round. The note is `[todo] Your task list still has open items. Continue the work, update the list with todo_write, and do not give the final answer until every item is completed or you have removed it. If an open item is a decision only the user can make, call ask instead of assuming an answer.` followed by a newline and one line per open item, in list order: `- [{status}] {content}`. A completed item is not listed. The third final answer in the same request is returned even if items remain. The count resets at the start of the next request. The closing round after the step budget does not append a note.

When a tool result in the turn is the `ask` dismiss sentence from [Tools](tools.md), do not run the tool calls that follow it in that assistant message. For each of those calls, store `error: skipped because the user dismissed the question` and publish it the same way as a result that ran. Calls before the dismissed `ask` have already run. Then return the dismiss sentence. Do not take another model round.

A successful `todo_write` publishes the stored list to the sink. The CLI print is specified in [Tools](tools.md).

If every round within a positive `--max-steps` asks for tools, those tools have already run. Take one closing round. It sends no `tools` key. Fit and the usage line work the same way. Tool calls in that round are not run and are not stored. When its content is non-blank after strip, or it has no tool calls, store the assistant message with that content, empty or not, with no tool calls, and with no `output` items when tool calls were dropped, then return the content. When it has tool calls and the content is blank after strip, emit `Stopped: tool-call limit reached before a final answer.`

Only a direct call to an `Agent` constructed with `max_steps <= 0` can reach the zero-round case. For a nonempty request, `Agent.ask` saves the user message, makes no model call and emits `Stopped: tool-call limit reached before a final answer.` without saving an assistant message. The CLI rejects these values before constructing the agent.

## Automatic recovery

Foo retries a [temporary provider failure](provider.md#request) during the active request. This covers model rounds, subagents, context summaries and closing answers. Resend the same messages and tool schemas. Preserve the task list and completed tool results. Do not append another user message, start a new agent turn, run a partial tool call or rerun a completed tool. Text already printed can remain visible. Discard partial output from the saved transcript and the answer published to the channel.

| Mode | Wait before each retry in seconds | Latest retry start |
| --- | --- | --- |
| Interactive CLI, one-shot or desktop | 1, 2, 4, 8, 15 | Within 60 seconds of the first failure |
| `--until` or supervisor | 1, 2, 4, 8, 15, 30, 60, 120 | Within 300 seconds of the first failure |

The schedule resets after a successful provider request. An integer `Retry-After` in seconds sets a minimum wait. If it would take the retry outside the window, propagate the failure. Each retry in a checked run spends one shared step. The run's original elapsed-time limit includes waits and remains in force. Ordinary agent retries stay within the interrupted round. A request already in flight keeps its socket stall bound, `--read-timeout` (300 seconds by default, 0 for no bound).

Print one status when recovery starts and one on success. Only the final outcome triggers a completion or failure notification. Ctrl-C or the page's Stop cancels the wait. A permanent error or exhausted recovery window follows the usual error path. The unfinished turn remains available for [manual resume](#unfinished-turns). Never automatically resume a stopped turn, a dismissed question, a completed turn or an old transcript at launch.

Ctrl-C during a tool aborts the remaining tools in that turn. The assistant message is already saved. The next request closes any tool call that has no result. See [Session](session.md).

## System prompt

The first transcript message is `role: "system"` with this content and no trailing newline:

```text
You are Foo AI, a coding agent.
Use the available tools when they help you complete the user's request.
Keep changes focused and responses concise.

Work practices: when the request names a specific approach, implement that. Keep scratch files out of the repository. Review what you changed before declaring done. Change existing files with edit_file, using exact raw text that matches once. Use write_file only to create files.

When a task takes more than a couple of steps, call todo_write with the full list before you edit, keep one item in_progress, mark items completed as you finish them, and do not give the final answer while any item is still open. If an open item is a decision only the user can make, call ask instead of assuming an answer. Call ask only for a decision you cannot settle from the request, the code, or a sensible default, such as approach, scope, or something hard to undo. Otherwise pick the default and say so. The user may type their own answer. Do not ask the same ambiguity again; the tool returns the accepted decision. Pass decision_id and new_evidence only to reopen it.

Reply in the same language as the user's latest message. Do not translate code, paths, or commands.

Workspace: {resolved path}
Tool paths are relative to that directory. The shell starts there.
```

`{resolved path}` is the resolved workspace path in the platform's usual string form. When at least one skill is loaded, append a blank line and the catalog from [Skills](skills.md). The full text still has no trailing newline. On resume, the stored system message is replaced with this text, catalog included. The summary call does not use this prompt. Its prompt is in [Context](context.md).

`run_skill` is one tool call in this loop. The child loop it starts is specified in [Skills](skills.md) and does not consume the parent’s `--max-steps` except during `--until`.

## Command line

```sh
python -m foo_ai
python -m foo_ai "Summarize the files in this directory"
foo-ai --yes "Run the unit tests"
```

The words of a one-shot prompt are joined with single spaces, then stripped by `ask`.

| Flag | Effect |
| --- | --- |
| `--workspace` | Directory tools may read and write. Defaults to the current directory, then resolved to an absolute path. |
| `--launch PATH` | The `foo-ai.toml` to read, or a directory that contains that file. Defaults to `cli/foo-ai.toml` under the [user configuration directory](package.md). A missing `foo-ai.toml` there changes nothing. A named path that cannot be read prints `cannot read {path}: {reason}` on standard error and exits 1 before any server starts. A file that cannot be parsed prints its path and the parser message and exits 1 the same way. A directory with no `foo-ai.toml` names that file in the message. |
| `--until CHECK` | Repeat a one-shot task until the shell check succeeds. Requires a nonblank check and prompt and POSIX interval timers. |
| `--max-seconds` | Positive integer elapsed seconds for `--until` only. Defaults to 1800. |
| `--max-steps` | Positive integer model-round limit. Overrides `max_steps` in the config files. For zero or a negative integer, print `max_steps must be a positive integer` followed by a newline on standard error and exit 1 before starting servers, opening a session or calling the model. Print nothing on standard output. |
| `--show-thinking` | Print `reasoning_content` as it streams, on standard error. Turns the `[cli]` `thinking` option on for this run. |
| `--no-show-thinking` | Print no reasoning, whatever the settings file stores. |
| `--verbose` | Print every tool result. Edits and new files print their result either way. Turns the `[cli]` `verbose` option on for this run. |
| `--no-verbose` | Print only the result summary, whatever the settings file stores. |
| `--yes` | Run shell commands without waiting for confirmation, including a background start. It does not answer `ask`, and a stop does not ask. Turns the `[cli]` `yes` option on for this run. |
| `--no-yes` | Ask before each shell command, whatever the settings file stores. |
| `--notify` | Post to ntfy.sh when a request finishes, fails, or waits for you. Turns the `[notify]` `enabled` option on for this run. See [Notification](notification.md). |
| `--no-notify` | Send nothing, whatever the settings file stores. Passing both flags is an argparse error. |
| `--channel URL` | Take the next interactive command from this service. The `[channel]` `url` in the settings file stands in when the flag is left off. A one-shot run ignores it. See [Channel](channel.md). |
| `--channel-token TOKEN` | The bearer token for `--channel`. Otherwise `FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in the settings file. |
| `--read-timeout SECONDS` | Give up on a round that sends nothing for this long. Defaults to 300; `0` waits forever. |
| `--config PATH` | The settings file the `[cli]` options, the `[notify]` switch and topic, and the `[channel]` url and token are read from. Defaults to `cli/cli.local.toml` under the user configuration directory. It does not change where providers come from. |
| `--provider` | Named provider to use. See [Provider](provider.md). |
| `--version` | Print `Foo AI 0.1.0` and exit 0. |

An unknown flag is an argparse error and exits 2. Naming both sides of one option, such as `--yes --no-yes`, is an argparse error too.

A second launch in the same workspace does not start. It prints

```text
Foo AI is already running in /path/to/workspace
```

on standard error and exits 1, before the configuration is read and before any MCP server starts. The lock is `<workspace>/.foo-ai/launch.lock`, and the path in the line is the resolved workspace. The process holds the lock for its life, the operating system releases it when the process exits, including after a crash, and another workspace is another lock. The desktop page holds the same lock, so one workspace holds one session whichever program opened it. A lock file that cannot be opened prints `cannot lock the workspace: {error}` and exits 1.

Interactive commands, compared after strip:

| Input | Effect |
| --- | --- |
| `/exit`, `/quit` | Leave the process with status 0. A background command is stopped first. |
| `/reset` | Archive the session file and start a new conversation. See [Session](session.md). A background command keeps running. |
| `/resume` | Answer the unfinished turn in the transcript without adding a user message. See [Unfinished turns](#unfinished-turns). |
| `/jobs` and `/jobs bg-1` | List background commands. See [Tools](tools.md). |
| `/stop` and `/stop bg-1` | Stop or clear background commands. See [Tools](tools.md). |
| `/pwd` | Print the resolved workspace path. |
| `/status` | Print the resolved workspace path, then `{provider name} · {model}`, then `Branch {branch}` when the workspace is on a branch. |
| `/<skill>` and `/<skill> arguments` | Run a loaded skill. See [Skills](skills.md). The first token must be the slash name. |
| empty line | Ignored. `ask` is not called. |

Anything else, including `/reset now`, `/resume now`, `/pwd now`, and `/status now`, is a user message. A `/jobs` or `/stop` line is the command in the table even when it carries an id, so it is not a user message. A one-shot prompt is always a user message, including when it begins with `/review`, `/jobs`, or `/stop`.

At a shell confirmation, `a` or `all` approves that command and every later shell command in the current request, including a background start. The next request asks again. A stop does not ask. See [Tools](tools.md).

### Unfinished turns

A turn is unfinished when the transcript ends on a user message with no answer, a tool result whose round never ran, or an assistant message whose tool calls have no result yet. A provider error, a stalled round, Ctrl-C, and the page's Stop all leave a transcript that way. A turn the user ended by dismissing an `ask` question is finished even though it also ends on a tool result. See [Tools](tools.md).

`/resume` answers it. The command runs the repair of [Session](session.md) first, so unpaired tool calls are closed as interrupted, then takes model rounds the way `ask` does, within the same step budget. It adds no user message and does not clear the task list: the interrupted request keeps the list it had. A fresh console process starts with an empty list, and a fresh page starts with the last list the transcript stored. The answer is stored and printed like any other, and the ready notification carries `/resume`.

When the last user message carries the [subagent record](session.md#message-shapes), `/resume` restarts the named child with the saved arguments and the currently loaded skill's restrictions. If the skill is missing or no longer a subagent, report an error and leave the turn pending.

Messages without that record resume as ordinary prompts, even when their text starts with `/review`. This includes one-shot prompts, rendered inline skills and older transcripts. To restart an interrupted skill from an older transcript, invoke the skill explicitly.

With a finished or empty transcript the command prints `Nothing to resume.` on standard output and sends nothing. A provider error during the resume prints as usual and leaves the turn unfinished, so the command can be given again.

The page's `POST /api/resume` does the same and answers `{"ok": false, "error": "nothing to resume"}` when there is nothing to answer, or `a request is running` while one runs. A channel command runs it as it runs a skill: the `/resume` line and the answer are posted. See [GUI](gui.md) and [Channel](channel.md).

### Checked one-shot runs

```sh
foo-ai --until "python -m unittest" --max-steps 80 --max-seconds 900 "Fix the parser"
```

After startup, start one elapsed-time budget covering all attempts, tools, approvals and checks. Each attempt calls `ask` in the same session. Parent and skill model rounds share one step limit across attempts. Context summaries and context-length retries are part of the current round. Skip the extra closing round. Check the work after a final answer or after the last available tool round, even when no steps remain.

Run the supplied command through the shell in the workspace with closed input. The user authorizes this check by supplying it. Model shell calls still follow the usual approval rules. The check is local and can execute code the model edited. It provides no independent verification or isolation.

On exit 0 print `Check passed` and exit 0. Otherwise report the exit code and last 20,000 bytes of merged output on standard error. If steps remain, repeat the original request in the next user message so its constraints survive context eviction. Include the check command, exit code and output from the latest failure only.

Ordinary tool mistakes are retryable. Denied shell approval, dismissed or unavailable `ask`, and provider failures that remain after any eligible recovery attempts, including failed summaries, stop with `Blocked` and the reason. Report `Budget exhausted` with the limiting flag when time or steps run out without a pass. Interrupt a running check on timeout or Ctrl-C, and kill its process group when the check exits, is interrupted or times out, so a child the check leaves behind does not outlive the attempt. A background wait counts against the same elapsed-time budget. On every exit from `--until`, stop and clear jobs the run started, leaving any earlier jobs alone.

Exit codes:

| Situation | Status |
| --- | --- |
| One-shot answer, `/exit`, `/quit`, EOF at the prompt, Ctrl-C at the prompt | 0 |
| Blocked or exhausted `--until` run, invalid check or limit | 1 |
| `ChatError` or Ctrl-C during a one-shot request, config error, Ctrl-C while MCP servers start | 1 |
| Second launch in the same workspace, lock file that cannot be opened | 1 |
| argparse error | 2 |

Ctrl-C during an interactive request prints a newline and `Interrupted.` on standard output, then returns to the prompt. It does not exit. Ctrl-C or EOF while waiting for the prompt prints a newline and exits 0. A one-shot Ctrl-C prints a newline and the exception text on standard error; `KeyboardInterrupt` has empty text, so that is only a blank line, then status 1.

`ChatError` in an interactive session prints a leading newline and the error on standard error, then the prompt returns. `ChatError` during a one-shot request prints the error on standard error with no leading newline and exits 1; it does not print the extra stdout newline.

## Turn options in the settings file

A launch reads `[cli]` from the settings file `--config` names, or from the default `cli/cli.local.toml`, before the first request. Each option the command line does not name comes from that table, so a saved option is on for every run:

```toml
[cli]
thinking = true
verbose = true
yes = false
```

`thinking` is the `--show-thinking` option, and `show-thinking` is read as the same key, so either spelling works. `verbose` and `yes` are their flags. Only a TOML boolean counts, and any other value leaves the option off. The page's `[page]` table is the page's own set of switches; a launch does not read it. A missing file or a missing table leaves the options off. A file that cannot be parsed, or a table of the wrong shape, prints its error once on standard error and the launch still runs, on its flags alone.

## What is printed

Startup order, after MCP connect:

1. Skill skip lines, on standard error, before the session note. See [Skills](skills.md).
2. The session note, only when load or a broken file produced one.
3. `Foo AI · {provider name} · {model}` on standard output.
4. One MCP line per enabled server, on standard output. Disabled servers print nothing. See [MCP](mcp.md).
5. Interactive only: `Workspace {resolved path}` and then `/exit to quit, /reset to clear the conversation, /resume to answer the unfinished turn, /jobs to list background commands, /stop to stop one, /pwd to print the workspace path, /status to show the provider, model and branch.` The path uses the platform's usual string form. When at least one skill is loaded, print `Skills: /explore, /review.` on the next line, with every loaded slash name in catalog order. A one-shot run does not print these lines.

The interactive prompt is a newline, then `> `. When the display is off in an interactive session, the prompt is a newline, `[{workspace path}]`, a newline, then `> `. See [Terminal display](#terminal-display).

A settings notice prints on standard error before the MCP servers start: a settings file that cannot be parsed prints its message once, whether or not a notification or a channel is on, and the launch continues with no stored `[cli]` options, no notification, and no channel. With notifications on, a file that parsed but stores no valid topic prints `notification has no topic`. See [Notification](notification.md). With a channel url from the flag or the table on an interactive run, a URL that fails the check prints `channel url must start with http:// or https://`, and a missing token prints `channel has no token`. See [Channel](channel.md).

The CLI prints stream events. It does not print `ask`'s return value a second time. The stop notice is delivered as one content event so it still appears.

In the table below, `--show-thinking`, `--verbose`, and `--yes` mean the option in force, whether the command line named it or `[cli]` stored it.

| Event | Where |
| --- | --- |
| Answer text | Standard output, each chunk as it arrives, with no added separator. Flush each chunk. |
| Reasoning | Standard error, each chunk, only with `--show-thinking`. |
| `\n→ {tool name}` | Standard output when the first non-empty name fragment for that tool call arrives. If `--show-thinking`, print a newline on standard error first. The executed name is the full concatenation, which can be longer than this line when the server splits the name. |
| Shell confirmation | Standard output, from the CLI, before the tool result. See [Tools](tools.md). |
| Foreground `shell` wait | Standard output, ten dots. One every 12 seconds, then the rest when the command ends or the 120 second limit is reached. See [Tools](tools.md). |
| `Auto-approve on for the rest of this request.` | Standard output when `a` or `all` answers a shell confirmation. See [Tools](tools.md). |
| `ask` choices | Standard output, from the CLI, before the tool result, only when stdin is a terminal. See [Tools](tools.md). |
| Task list | Standard output, when `todo_write` succeeds and when a clear drops a non-empty list. See [Tools](tools.md). |
| Result of `edit_file` and `write_file` | Standard output, always. |
| Result of a successful `shell` background start or stop | Standard output, always. A foreground `shell` result uses the `← shell` line below. |
| `/jobs` and `/stop` | Standard output. See [Tools](tools.md). |
| `/resume` with nothing to answer | Standard output: `Nothing to resume.` |
| `/pwd` and `/status` | Standard output. See the interactive commands table. |
| Full result of any tool | Standard output, with `--verbose`. |
| `← {tool name} ({N} chars)` | Standard output for the other tools when `--verbose` is off. `N` is the character length of the result string. A successful `shell` background start or stop is the full result above, not this line. |
| `\nCompressed old tool results.` | Standard error, when compression rewrites at least one stored tool result. |
| `\nSummarizing earlier turns.` | Standard error, when a summary call starts. |
| `\nSummary skipped: {ChatError}` | Standard error, when that call fails. |
| `\nDiscarded earlier turns.` | Standard error, when a discard at the hard ceiling drops stored turns. |
| `\ncontext 178.1K/1M · usage total 178100 624 · cache 98.62%` | Standard error, after a model round that reports usage. The summary call does not print one. A child round prefixes `[review] ` after the leading newline. |
| `\n[review] → read_file` | Standard output, a child tool name, only with `--verbose`. |
| `\n[review] {result}\n` | Standard output, a child tool result, only with `--verbose`. |
| MCP startup lines | Standard output, with the banner. |

After a successful one-shot answer or a successful interactive answer, print one extra newline on standard output. A failure prints on standard error and does not add that extra stdout newline.

Context in that usage line is the round's input tokens against the provider context window. The two totals are that round's input tokens and output tokens. Cache is the share of input tokens served from the prompt cache, and it is omitted when the server does not report cache fields. A round with no usage object prints nothing. The formula is in [Provider](provider.md).

## Terminal display

An interactive session with a workspace keeps a context bar when standard input and standard output are a terminal. On Windows, Git Bash hands a native program MSYS pty pipes instead of a console, named like `\msys-<id>-pty3-to-master-nat`; those count as a terminal even though `isatty` is false. A pipe, a redirect, and a one-shot run have no display.

The display is off when `TERM` is `dumb`, or when `FOO_AI_SIMPLE_PROMPT` is set to a value other than empty, `0`, or `false` (case-insensitive). On POSIX it is also off when `TERM` is unset. On Windows it is on for a console after VT processing is turned on, and for an MSYS pty pipe. When the display is off, an interactive session prints the simple prompt: a newline, `[{workspace path}]`, a newline, then `> `.

When the display is on, the session pushes the tab title with `\033[22;0t\033]0;Foo AI - {name}\007`, where `name` is the workspace folder name, or the path when it has none, and pops it with `\033[23;0t` when the session ends. The path, the name, and the branch replace a non-printable character with `?`.

The bottom row is row `rows`. Rows 1 to `rows - 1` are the scroll region, set with `\033[1;{rows-1}r`. A draw saves the cursor with `\0337`, clears the bottom row with `\033[{rows};1H\033[2K`, writes the line in reverse video as `\033[7m{line}\033[0m`, and restores the cursor with `\0338`. The first draw prints a newline and `\033[A` before that, so the row is made rather than overwritten. A draw after a resize clears the old row first with `\0337\033[r\033[{old};1H\033[2K\0338`, where `{old}` is the previous row number.

The line is ` {path} | {branch} | {state}` when it fits in `columns - 1` columns, leaving the last column empty so the line never wraps. Otherwise the branch is dropped and the line is ` {path} | {state}`, with the path cut from the left to `…{tail}` to fit. When the state and the ellipsis do not fit beside a path, the line is ` {state}`. A wide or fullwidth character counts as two columns. The path is the resolved workspace path.

`state` is `Ready` before the prompt and `Working` while a turn runs. On `Ready`, the branch is read with `git symbolic-ref --short -q HEAD` in the workspace with a one second timeout; a detached HEAD, a missing repository, a missing `git`, or a failure gives no branch.

When the terminal is smaller than 12 columns or 4 rows, or its size cannot be read, the display is not drawn and the prompt falls back to the simple prompt. An MSYS pty pipe does not answer `os.get_terminal_size`; the size is read with `stty size` over standard input instead.

On a Windows console, after console input, a cursor on the bottom row is moved back to the bottom margin with `\033[{rows-1};1H` and one line feed.
