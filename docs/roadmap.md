# Roadmap 2027

The [specification](README.md) defines current behavior. When a goal ships, update its specification and mark it done here.

## Vision

Foo AI should finish work on its own and stay small enough for one person to read.

> I give Foo AI a goal at night, and in the morning there is a tested branch.

For the final test, Foo adds a feature to itself, including tests and documentation, with no help between the goal and the morning review. A clean checkout of the [delivered commit](#7b-prove-the-delivered-commit) must pass an independent check, and `foo-from-docs` must still rebuild the console program from the updated documents.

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

## How a goal is built

A goal does not need a finished design before work starts. One or two sentences are enough.

1. Foo drafts the document change and a few acceptance checks. The user reviews and approves them.
2. Commit the approved document and checks. Then Foo works with `--until` until those checks pass, the budget runs out, or the run is blocked. Keep a copy of the approved checks outside the workspace.
3. If a check fails because the code does not match the document, fix the code. If it fails because the document is unclear or omits a case, Foo may clarify the document. Each clarification is its own commit with a reason. Foo may not weaken an approved check, remove a failing assertion, or change the goal.
4. If the document asks for something impossible, or the goal itself seems wrong, stop and ask.
5. In the morning, run the original approved checks on the final commit and read the document diff.

Use this process for the remaining goals, starting with [goal 7b](#7b-prove-the-delivered-commit).

## Research question for 2027

**Can Foo acquire a new sense without adding a tool?** This is a side track. Overnight work does not depend on it.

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

Goals 1–3 and 7a are complete for trusted tasks. See [Progress](#progress) for the trial results.

1. **Next up is [goal 7b](#7b-prove-the-delivered-commit).** Reproduce a trusted self-change and rebuild the CLI from its delivered docs under observation.
2. Complete [goal 7c](#7c-isolate-the-host) before unattended runs.
3. [Goal 8](#8-recover-automatically) addresses model-server failures that currently end a `--until` run.
4. Pursue goals [4](#4-keep-notes), [5](#5-learn-skills-safely) and [6](#6-let-skills-call-skills) only if overnight runs show they are needed.

### 1. Measure real tasks

[DragonScale](https://github.com/invocarem/DragonScale) is the agent benchmark. It runs Foo AI on whole tasks (build, repair, algorithm, vision, and CLI rebuilds from specifications) and grades the result with no LLM judge. It stays in its own repository.

`evals/` here is only a quick check that the model picks the right tool from the current schemas. It does not grow into a second agent benchmark.

- Run every implemented DragonScale scenario on the current model. Record the model, Foo revision, scenario version and hashes, budget, tokens and outcome. Keep timeouts visible and report unavailable vision trials separately.
- When a goal below needs a task that DragonScale lacks, such as reading a server's log, add the scenario there.
- `foo-from-docs` asks an agent to rebuild this console program from `docs/`. A failed check can mean the rebuild is wrong, or that the document is unclear. Fix the document when it is the cause. It measures the current specification, not goals 2 through 8.
- `dragonscale-from-docs` measures the ability to implement an offline benchmark from its specification. Independent controls check the rebuilt CLI against known submissions and interrupted runs.

**Done when** every implemented scenario (`flappy-build`, `fix-flappsy-bugs`, `knuth-exact-cover`, `vision-diagram`, `foo-from-docs`, `dragonscale-from-docs`, `debug-running-server`) has a baseline report from a run that finished within its budget.

#### Baseline runs

All runs below used `DeepSeek-V4.1-Flash-1214`. Scenario hashes, reports and dispatch records are in `~/DragoScaleRuns/<label>/`. The Foo revision is the checkout head at the run's start time.

The dispatch records for `fix-flappsy-bugs-001` and `vision-001` show exit 0 but omit the time limits. Both runs count as completed baselines. Their original budgets cannot be verified from those records.

| Run | Foo revision | Budget | Model time | Tokens | Outcome |
| --- | --- | ---: | ---: | ---: | --- |
| `flappy-build-001` | `6b3d552` | 5200s | 4227s | 19,291,200 | 98.75 PASS |
| `fix-flappsy-bugs-001` | `e97dbdb` | not recorded | 809s | 2,179,106 | 100 PASS |
| `knuth-exact-cover-003` | `6b3d552` | 5400s | 2511s | 6,341,159 | 96 PASS (100 on regrade) |
| `vision-001` | `e97dbdb` | not recorded | 443s | 524,551 | 100 PASS |
| `foo-from-docs-004` | `6c102a5` | 5800s | 3980s | 23,647,652 | 97.8 FAIL, within budget |
| `dragonscale-from-docs-002` | `638da09` | 5800s | 2734s | 7,872,223 | 100 PASS |
| `debug-running-server-001` | `638da09` | 3600s | 297s | 547,512 | 100 PASS |

### 2. Run until a check passes

`foo-ai --until "python -m unittest" "Fix the parser"` keeps working until the check exits 0, the budget runs out or the run is blocked.

- The user supplies the check and the limits on steps and elapsed time (`--max-steps` and `--max-seconds`). The model cannot change them.
- After each attempt, Foo runs the check and returns any failure to the model. All attempts and checks share one budget.
- A tool mistake, such as an `edit_file` snippet that does not match, is retryable. A denied shell approval, a dismissed or unavailable `ask`, or a provider error blocks the run.
- Report whether the check passed, the budget ran out, or something blocked the run. A blocked run names the missing permission or failed operation.

The local check guides the next attempt. The model can edit files that the check depends on, so [goal 7b](#7b-prove-the-delivered-commit) verifies the committed result independently.

**Done when** a task that needs several attempts finishes without user input and an impossible task stops within budget and reports failure.

### 3. Read background commands

Keep the 120-second foreground limit and return recent output on timeout. Use the existing `shell` tool for long builds, tests and servers. Read the status and recent output shown by `/jobs bg-1`, optionally waiting up to 120 seconds for completion. Reject conflicting operations before touching the job. Bound the result and retain the newest output. Clean up jobs started by `--until` when the run ends.

**Done when** the agent starts a server, reads its log without stopping it, finds an error and fixes it.

### 4. Keep notes

Keep test commands, decisions and mistakes to avoid in one user-editable file, `.foo-ai/notes.md`.

- **4a. Recall.** At startup and on `/reset`, include the first 4000 characters of [project notes](session.md#project-notes) in the system prompt. Reset keeps the file. Missing notes never block a request.
- **4b. Maintenance.** Use the [inline remember skill](skills.md#remember) to capture durable facts on request with existing file tools.
- **4c. Evaluation.** Defer automatic capture until real tasks show that explicit saves miss useful facts. Track stale advice and extra model calls as well as recall.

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

The overnight result is a branch the user can review in the morning. Use trusted tasks under observation until [host isolation](#7c-isolate-the-host) is in place.

[Supervisor](../services/supervisor/README.md) runs one trusted task at a time. Foo uses [`--until`](agent-loop.md#checked-one-shot-runs) to fix local failures. Supervisor then checks the committed files in a clean checkout using an acceptance script or DragonScale. The [review and replay guide](../services/supervisor/README.md#review-or-replay) explains how to reproduce the result without launching Foo again.

#### 7a. Separate the working directory

Start the worker and local checks on a new branch in a private Git repository at the recorded source commit. Keep the source checkout, index, refs and local edits separate. Commands retain the user's host permissions.

**Done when** a trusted task commits its delivery in the private repository and leaves the source branch, staged files, unstaged edits and untracked files intact.

#### 7b. Prove the delivered commit

- Commit the change, tests and documentation.
- Run an independent acceptance check from a clean checkout of that exact commit, with the acceptance tests kept outside the agent's writable workspace.
- [Run `foo-from-docs` from the delivered docs](../services/supervisor/README.md#rebuild-from-delivered-docs) as a separate check. Require both results to pass.
- Report the branch, commit, changes, checks and their results, elapsed time and remaining problems. Only mark the branch tested if that commit passed. Leave review and merging to the user.

**Done when** Foo adds a named feature to itself in a trusted trial and the reviewer can reproduce the passing result from a fresh checkout. As a control, repeat with a required file left uncommitted. Verification must fail.

#### 7c. Isolate the host

Set permissions before unattended runs. Enforce them for worker commands, local checks and independent verification. Stop and report requests for additional access.

**Done when** attempts to modify the source checkout, saved evidence or host files outside the allowed directories are blocked. Verify that cancellation also stops detached children.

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
5. Measure changes before and after. Use `evals/` for tool selection and DragonScale for task completion. Remove features that do not help.

## Not planned

- A multi-agent framework
- A vector database
- A plugin system beyond skills and MCP
- More features in the channel or the desktop page, unless a goal above needs them

## Progress

| Goal | Status |
| --- | --- |
| 1. Measure real tasks | Complete. All seven scenarios have [baseline reports](#baseline-runs). `dragonscale-from-docs-002` replaced the timed-out `-001` run. `foo-from-docs-004` passed 40 of 41 hidden checks. The [one-shot error behavior](agent-loop.md) was clarified after that run. |
| 2. Run until a check passes | Complete for the [POSIX CLI](agent-loop.md#checked-one-shot-runs). `live-goal2-two` passed on the second attempt. `live-goal2-impossible` stopped with `Budget exhausted (--max-steps)` and exit 1. |
| 3. Read background commands | Complete. In `live-goal3-bg-001`, the agent started TaskHub in the background, read its log file while the server was running and stopped the job. Both `live-goal3-001` and `live-goal3-bg-001` fixed all three defects and passed the hidden checks with no reported orphans. |
| 4. Keep notes | Complete for recall and requested saves. [Notes checks](../tests/test_notes.py) cover loading, limits and workspace boundaries. [Skill checks](../tests/test_foo_ai.py) cover `/remember`, reset and reuse. Automatic capture is deferred. |
| 5. Learn skills safely | Not started |
| 6. Let skills call skills | Not started |
| 7a. Separate the working directory | Complete for trusted tasks. [Supervisor tests](../tests/test_supervisor.py) verify the pinned base, private branch and preservation of source refs, index and local edits. |
| 7b. Prove the delivered commit | In progress. Verification and replay work, and the missing-file control fails as expected. The rebuild path has scripted coverage. A live self-change and rebuild remain open. |
| 7c. Isolate the host | Deferred. Worker commands and checks retain host access. Required before unattended runs. |
| 8. Recover automatically | In progress. The manual path shipped as `/resume`, which answers an unfinished turn ([Agent loop](agent-loop.md#unfinished-turns)). Retrying without a typed command is not started. |
