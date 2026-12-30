# Roadmap 2027

The [specification](README.md) defines current behavior. When a goal ships, update its specification and mark it done here.

## Vision

Foo AI should finish work on its own and stay small enough for one person to read.

> I give Foo AI a goal at night, and in the morning there is a tested branch.

For the final test, Foo adds a feature to itself, including tests and documentation, with no help between the goal and the morning review. A clean checkout of the [delivered commit](#7b-prove-the-delivered-commit) must pass an independent check including the required tests and documentation. Before this final overnight test, [isolate the host](#7c-isolate-the-host). Run `foo-from-docs` on the delivered commit to confirm that the updated documents still suffice to rebuild the console program.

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

Use this process for the remaining goals. The [supervisor](supervisor.md) saves the approved acceptance checks for replay.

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

All seven scenarios have baseline reports. Two original budgets remain unverified. Goals 2–3, 7a and 8 are complete for the cases in [Progress](#progress).

1. The [goal 7b](#7b-prove-the-delivered-commit) live trials passed acceptance and replay: the version alias task and the [TaskHub](supervisor-debug-running-server.md) task. Record the remaining unverified baselines and their budgets.
2. Measure [automatic recovery](#8-recover-automatically) on unattended runs. Keep [host isolation](#7c-isolate-the-host) separate from trusted-task trials.
3. Pursue goals [4](#4-keep-notes), [5](#5-learn-skills-safely) and [6](#6-let-skills-call-skills) only if overnight runs show they are needed.

### 1. Measure real tasks

[DragonScale](https://github.com/invocarem/DragonScale) is the agent benchmark. It runs Foo AI on whole tasks (build, repair, algorithm, vision, and CLI rebuilds from specifications) and grades the result with no LLM judge. The full benchmark stays in its own repository. The [three from-docs tasks](../examples/README.md) run directly from this checkout with the supervisor.

`bench/` here is only a quick check that the model picks the right tool from the current schemas. It does not grow into a second agent benchmark.

- Run every implemented DragonScale scenario on the current model. Record the model, Foo revision, scenario version and hashes, budget, tokens and outcome. Keep timeouts visible and report unavailable vision trials separately.
- When a goal below needs a task that DragonScale lacks, such as reading a server's log, add the scenario there.
- `foo-from-docs` asks an agent to rebuild this console program from `docs/`. A failed check can mean the rebuild is wrong, or that the document is unclear. Fix the document when it is the cause. It measures the current specification, not goals 2 through 8.
- `dragonscale-from-docs` measures the ability to implement an offline benchmark from its specification. Independent controls check the rebuilt CLI against known submissions and interrupted runs.
- `supervisor-from-docs` exercises the offline verifier on saved bundles, including a required file left uncommitted.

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
- A tool mistake, such as an `edit_file` snippet that does not match, is retryable. A denied shell approval, a dismissed or unavailable `ask`, or an unrecovered provider error blocks the run.
- Report whether the check passed, the budget ran out, or something blocked the run. A blocked run names the missing permission or failed operation.

The local check guides the next attempt. The model can edit files that the check depends on, so [goal 7b](#7b-prove-the-delivered-commit) verifies the committed result independently.

**Done when** a task that needs several attempts finishes without user input and an impossible task stops within budget and reports failure.

### 3. Read background commands

Keep the 120-second foreground limit and return recent output on timeout. Use the existing `shell` tool for long builds, tests and servers. Read the status and recent output shown by `/jobs bg-1`, optionally waiting up to 120 seconds for completion. Reject conflicting operations before touching the job. Bound the result and retain the newest output. Clean up jobs started by `--until` when the run ends.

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

#### 5a. Draft a skill from a completed turn

Try this only after [goal 5](#5-learn-skills-safely) works and an overnight run shows a repeated procedure worth saving. First try an ordinary request to write a project skill with `write_file`. Add no command or tool.

- For a pilot, use a distinct name so the project skill leaves the built-in `/review` available for comparison. The parent saves the slash request and answer. It cannot reconstruct the [child's tool calls](skills.md#subagent) from that pair. Start with the procedure the reviewer can describe. Require evidence that this falls short before adding recording.
- Treat observed calls as examples. Choose only the tools needed for the procedure. Never turn `git diff` into a `git` grant. Even `git diff` accepts additional arguments, so a prefix cannot guarantee read-only behavior. Omit shell access unless needed and obtain goal 5 approval for each proposed prefix before use.
- Compare both skills on the same planted-defect diff with the same model, effort and budget. Record defects found, false positives, elapsed seconds, provider rounds and tokens. Mark missing usage as unknown. Usage lines alone cannot count rounds when the provider omits usage or a request fails.

**Done when** the approved draft runs on the next request and the comparison is recorded. Keep it only if it finds more planted defects within budget or finds the same defects at lower cost, with no additional false positives. Agree on the cost measure before running the trial.

### 6. Let skills call skills

A subagent may call `run_skill`, with a depth limit and one step budget shared by the whole tree. It may call only a skill whose `shell` prefixes the user approved under [goal 5](#5-learn-skills-safely).

This is an experiment. Keep it only if the task results from goal 1 improve.

**Done when** the comparison is recorded and the feature is kept or removed based on the results.

### 7. Deliver a tested branch

The overnight result is a branch the user can review in the morning. Use trusted tasks until goal 7c supplies host protection.

#### 7a. Separate the working directory

- Start from a recorded base commit on a new branch in a private Git repository. Leave the user's checkout and uncommitted changes untouched.
- Set permissions before the run. If the task needs additional permission, stop and report the blocker.
- Start shell commands and local checks in the private working directory.
  They retain the user's host permissions.

**Done when** an unattended run commits a change in a separate repository
and leaves the original branch, tracked edits and untracked files intact.

#### 7b. Prove the delivered commit

- Commit the change, tests and documentation.
- Run an independent acceptance check from a clean checkout of that exact commit, with the acceptance tests kept outside the agent's writable workspace.
- Include documentation requirements in the approved checks. Use the local [foo-from-docs](../examples/README.md) task separately for major specification changes and the final overnight test.
- Report the branch, commit, changes, checks and their results, elapsed time and remaining problems. Only mark the branch tested if that commit passed. Leave review and merging to the user.

**Done when** Foo adds a named feature to itself in a trusted trial and the reviewer can reproduce the passing result from a fresh checkout. As a control, repeat with a required file left uncommitted. Verification must fail.

#### 7c. Isolate the host

Enforce a boundary for unattended shell commands, local checks and verification.
A request for additional access must stop the run or require approval.

**Done when** commands that try to modify the source checkout or a host file
outside the allowed directories are refused or blocked.

### 8. Recover automatically

During an active turn, Foo [retries temporary provider failures](agent-loop.md#automatic-recovery) with bounded backoff. It retains completed tool results, the task list and the original user message. Checked runs keep their step and time budgets. An explicit stop cancels recovery. After a process restart, the user chooses whether to continue with `/resume`.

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
| 1. Measure real tasks | All seven scenarios have [baseline reports](#baseline-runs). Confirm the budgets for `fix-flappsy-bugs` and `vision-diagram` or rerun them with recorded limits. `dragonscale-from-docs-002` replaced the timed-out `-001` run. `foo-from-docs-004` passed 40 of 41 hidden checks. The [one-shot error behavior](agent-loop.md) was clarified after that run. |
| 2. Run until a check passes | Complete for the [POSIX CLI](agent-loop.md#checked-one-shot-runs). `live-goal2-two` passed on the second attempt. `live-goal2-impossible` stopped with `Budget exhausted (--max-steps)` and exit 1. |
| 3. Read background commands | Complete. In `live-goal3-bg-001`, the agent started TaskHub in the background, read its log file while the server was running and stopped the job. Both `live-goal3-001` and `live-goal3-bg-001` fixed all three defects and passed the hidden checks with no reported orphans. |
| 4. Keep notes | Not started |
| 5. Learn skills safely | Not started |
| 5a. Draft a skill from a completed turn | Not started |
| 6. Let skills call skills | Not started |
| 7a. Separate the working directory | Complete for trusted tasks. The [supervisor](supervisor.md) tests cover retries, a private Git commit and preservation of the original checkout. |
| 7b. Prove the delivered commit | Implemented in the [supervisor](supervisor.md). A scripted provider added a CLI flag, tests and documentation in a temporary Foo AI repository. Clean verification and replay passed. The missing-file control failed as required. The live version alias trial delivered `65dc6a2` from `6435d83` and passed independent acceptance in `run-version-alias-001`; replay passed (`replay-_wvjm26_`). The [TaskHub trial](supervisor-debug-running-server.md) repaired DragonScale's `debug-running-server` fixture with `DeepSeek-V4.1-Flash-1214` (Foo `c6b0431`, DragonScale `7fa50de`): commit `4dd8587` from base `2db71b6` scored PASS 100/100 in 383 seconds of a 1800-second budget, with replay passing on the same commit (`replay-6ip6tnp9`). |
| 7c. Isolate the host | Deferred. The working directory does not restrict host file or network access. |
| 8. Recover automatically | Complete for active turns. The CLI integration test starts with a closed local model endpoint. After the listener starts, `--until` finishes with one saved user message and no manual command. The desktop Stop test cancels backoff. |
