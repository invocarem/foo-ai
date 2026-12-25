# Roadmap 2027

The [specification](README.md) defines current behavior. When a goal ships, update its specification and mark it done here.

## Vision

Foo AI should finish work on its own and stay small enough for one person to read.

> I give Foo AI a goal at night, and in the morning there is a tested branch.

For the final test, Foo adds a feature to itself, including tests and documentation, with no help between the goal and the morning review. A clean checkout of the [delivered commit](#7-deliver-a-tested-branch) must pass an independent check, and `foo-from-docs` must still rebuild the console program from the updated documents.

## Where programmability belongs

Foo already has a Turing-complete language. It can run Python through `shell`. Leave loops, branching and recursion to programs and keep both interfaces small.

| Interface | What belongs here | Example |
| --- | --- | --- |
| [Built-in slash commands](agent-loop.md#command-line) | Inspect or control the local session even when the model is offline. | `/status`, `/reset`, `/stop` |
| [Tool calls](tools.md) | Let the model observe, act or ask the user. | `read_file`, `edit_file`, `ask` |
| [Skills](skills.md) | Save a procedure that needs judgment. | `/review` |
| Programs | Automate repeatable computation. | Extract frames from a recording. |

**No built-in `/init`.** Open a repository and start working. An ordinary request can cover setup, for example “Find the test command and save it in the [project notes](#4-keep-notes).” A repeated procedure can become a skill with its own slash name, without reserving a command or adding a tool.

Keep `/status` for the workspace, branch, provider and model. Keep `/pwd` as the existing path shortcut. Put further session details in `/status` instead of adding a command per field. Shared built-ins should run locally in both the terminal and desktop.

## Research question for 2027

**Can Foo acquire a new sense without adding a tool?**

Model a sense as a program that turns data from an accessible source into an observation the model can use.

```text
observation = represent(transform(acquire(source)))
```

| Source | Program | Observation |
| --- | --- | --- |
| Background process | Select recent output and exit status | Text |
| Screen recording | Sample frames around a failure | Timestamped images |
| Audio recording | Transcribe speech | Text |

Start with [background output](#3-read-background-commands). Then try diagnosing a visual defect from a recording using a script and `view_image`. If the task is to find a double beep, a transcript may lose the evidence. Try returning an audio clip through an existing tool to a provider that accepts it.

## Goals

Prioritize goals 1, 2 and 7 for overnight work. Use real tasks to decide when goals 3 through 6 are worth pursuing.

### 1. Measure real tasks

[DragonScale](https://github.com/invocarem/DragonScale) is the agent benchmark. It runs Foo AI on whole tasks (build, repair, algorithm, vision, and a rebuild from these documents) and grades the result with no LLM judge. It stays in its own repository.

`bench/` here is only a quick check that the model picks the right tool from the current schemas. It does not grow into a second agent benchmark.

- Run every implemented DragonScale scenario on the current model. Record the model, Foo revision, scenario version and hashes, budget, tokens and outcome. Keep timeouts visible and report unavailable vision trials separately.
- When a goal below needs a task that DragonScale lacks, such as reading a server's log, add the scenario there.
- `foo-from-docs` asks an agent to rebuild this console program from `docs/`. A failed check can mean the rebuild is wrong, or that the document is unclear. Fix the document when it is the cause. It measures the current specification, not goals 2 through 7.

**Done when** every implemented scenario (`flappy-build`, `fix-flappsy-bugs`, `knuth-exact-cover`, `vision-diagram`, `foo-from-docs`) has a baseline report from a run that finished within its budget.

### 2. Run until a check passes

`foo-ai --until "python -m unittest" "Fix the parser"` keeps working until the check exits 0, the budget runs out or the run is blocked.

- The user supplies the check and the limits on steps and elapsed time (`--max-steps` and `--max-seconds`). The model cannot change them.
- After each attempt, Foo runs the check and returns any failure to the model. All attempts and checks share one budget.
- A tool mistake, such as an `edit_file` snippet that does not match, is retryable. A denied shell approval, a dismissed or unavailable `ask`, or a provider error blocks the run.
- Report whether the check passed, the budget ran out, or something blocked the run. A blocked run names the missing permission or failed operation.

The local check guides the next attempt. The model can edit files that the check depends on, so [goal 7](#7-deliver-a-tested-branch) verifies the committed result independently.

**Done when** a task that needs several attempts finishes without user input and an impossible task stops within budget and reports failure.

### 3. Read background commands

Let the model read the same status and recent output a person sees with `/jobs bg-1`, through the existing `shell` tool. Today a nonblank `id` stops the job. Make reading and stopping unambiguous and reject conflicting arguments before touching the job. Cap the read at the `shell` result limit or a tail window, so a chatty server does not fill the context.

**Done when** the agent starts a server, reads its log without stopping it, finds an error and fixes it.

### 4. Keep notes

Keep test commands, decisions and mistakes to avoid in one user-editable file, `.foo-ai/notes.md`.

Decide whether the notes are injected into the system prompt or the model reads them on demand, and on a size limit. Decide whether `/reset` keeps the file. A missing file should never block the first request.

**Done when** a new session uses a fact from an earlier one without being told.

### 5. Learn skills safely

The agent writes a skill when it finds a procedure worth keeping, and can use it on the next request without a relaunch.

Approval comes first. A skill's `shell` prefixes run without confirmation, and the agent can create files without asking. A skill it writes could therefore allow `python` and run any script. This is already possible after a relaunch.

- The user approves a project skill's `shell` prefixes before their first use, and again when they change. Decide how the user approves and where the approval is stored.
- Only then are skills reloaded between requests. [Goal 6](#6-let-skills-call-skills) depends on this approval model.

**Done when** the agent writes a skill in one request and uses it in the next, and a new prefix never runs without approval.

### 6. Let skills call skills

A subagent may call `run_skill`, with a depth limit and one step budget shared by the whole tree. It may call only a skill whose `shell` prefixes the user approved under [goal 5](#5-learn-skills-safely).

This is an experiment. Keep it only if the task results from goal 1 improve.

**Done when** the comparison is recorded and the feature is kept or removed based on the results.

### 7. Deliver a tested branch

- Start from a recorded base commit in a separate worktree on a new branch. Leave the user's checkout and uncommitted changes untouched.
- Set permissions before the run. If the task needs additional permission, stop and report the blocker. Isolate unattended shell commands from the host before the overnight test: run them in a sandbox with the worktree mounted, or restrict them to the worktree and require approval outside it.
- Commit the change, tests and documentation. Run an independent acceptance check from a clean checkout of that exact commit, with the acceptance tests kept outside the agent's writable workspace. Run `foo-from-docs` on that commit as the documentation check.
- Report the branch, commit, changes, checks and their results, elapsed time and remaining problems. Only mark the branch tested if that commit passed. Leave review and merging to the user.

**Done when** Foo adds a named feature to itself overnight and the reviewer can reproduce the passing result from a fresh checkout. As a control, repeat with a required file left uncommitted. Verification must fail.

### 8. Recover automatically

`/resume` answers an unfinished turn when the user types it. Automatic recovery answers it without the command once the cause is gone.

- A provider error, a stalled round, or a crash leaves the transcript on an unfinished turn ([Agent loop](agent-loop.md#unfinished-turns)). The resume operation exists; what is missing is running it without a typed command.
- Retry while the turn is unfinished, with a wait between attempts and a limit on attempts and elapsed time. A retry sends the transcript as it stands, exactly as `/resume` does: no second user message and the interrupted request's task list.
- Decide where the retry runs, at the next launch or while the program is idle, and whether it needs the user's consent. A turn the user stopped, a dismissed `ask`, and a finished turn are not retried; `/resume` still answers a stopped turn by hand.
- Decide how repeated failures report themselves without flooding the console, the activity log, or the phone. A provider error blocks a `--until` run today ([goal 2](#2-run-until-a-check-passes)); decide whether recovery changes that.
- `/resume` stays the manual path, including for a conversation resumed in a later launch.

**Done when** a round that failed against a stopped model server finishes on its own after that server returns, with no typed command and no duplicate user message.

## Rules for staying simple

1. Before adding a built-in slash command, name the local session operation that existing controls cannot perform. Try an ordinary request or a skill for project work.
2. Before adding a tool, show a real task that existing tools, programs and skills cannot perform reliably and safely. For a new kind of input, try extending the tool result first.
3. Apply the same test to new modes and arguments. Hiding ten operations behind a single tool name still leaves ten choices.
4. Keep the running program free of third-party packages and `foo_ai/agent.py` under 300 lines.
5. Measure changes before and after. Use `bench/` for tool selection and DragonScale for task completion. Remove features that do not help.

## Not planned

- A multi-agent framework
- A vector database
- A plugin system beyond skills and MCP
- More features in the channel or the desktop page, unless a goal above needs them

## Progress

| Goal | Status |
| --- | --- |
| 1. Measure real tasks | In progress. Five DragonScale scenarios are implemented. `flappy-build` has a baseline (`run-foo-001`, 88.75); `fix-flappsy-bugs-001` scored 100/100. The other three are missing pilots. `foo-from-docs` covers the current specification; goals 2 through 7 still need scenarios. |
| 2. Run until a check passes | [Implemented for the POSIX CLI](agent-loop.md#checked-one-shot-runs). Scripted tests cover repair and exhaustion. A live multi-attempt trial remains. |
| 3. Read background commands | Not started |
| 4. Keep notes | Not started |
| 5. Learn skills safely | Not started |
| 6. Let skills call skills | Not started |
| 7. Deliver a tested branch | Not started |
| 8. Recover automatically | In progress. The manual path shipped as `/resume`, which answers an unfinished turn ([Agent loop](agent-loop.md#unfinished-turns)). Retrying without a typed command is not started. |
