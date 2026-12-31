# Supervisor

**Status** — The single-job CLI runs from this checkout on Linux. The private repository covers [goal 7a](../../docs/roadmap.md#7a-separate-the-working-directory). [Host isolation](../../docs/roadmap.md#7c-isolate-the-host) and the persistent service remain planned.

**Use only trusted tasks, repositories and checks under observation.** The worker runs with `--yes` and inherits your environment, including provider credentials. Commands can access your host and network. A separate Git repository protects against accidental mixing of changes, but a command can still modify the original checkout or the saved evidence. Process group cleanup cannot guarantee removal of detached sessions.

## Run one job

From the Foo AI repository root, use Python 3.11+ and Git 2.29+. Install and configure the `foo-ai` CLI first, or select an executable with `--worker`. The target repository must have a commit. The worker starts from HEAD, excluding local edits.

```sh
python3 -m services.supervisor \
  --repo ~/code/my-project --task ~/tasks/parser.md \
  --until 'python3 -m unittest discover -s tests' \
  --acceptance ~/tasks/check-parser.sh \
  --max-steps 100 --max-seconds 1800
```

Omit `--acceptance` for a local check only. A successful worker exit returns zero and records `status: "check passed"`, `tested: false` and `acceptance: "not requested"` in `run.json`. No commit is required. Review `head` and `uncommitted` in the report and the files in the run's `workspace/`. This mode creates no delivery bundle or replayable check.

Supply `--acceptance` to require a new commit and independent verification. See the [standalone TaskHub repair](examples/taskhub/README.md) for a complete example without DragonScale.

Use `--launch` and `--provider` to select worker settings. For independently checked runs, the total deadline includes verification. Supervisor reserves 20% of the budget, up to 60 seconds, for delivery and verification. The worker version probe counts against the worker deadline. Ctrl-C cancels the job. The acceptance script runs with `/bin/sh -e` in a clean checkout with a minimal environment. For multiple files, supply a directory containing `check.sh` and use `$ACCEPTANCE` inside the script to locate its siblings.

## Run a DragonScale scenario

From the Foo AI repository root, run the TaskHub benchmark directly from DragonScale. No TaskHub checkout is needed.

```sh
python3 -m services.supervisor \
  --scenario debug-running-server \
  --max-steps 100 --max-seconds 1800
```

The scenario run directory is named `run-<scenario>-001`, then `-002` and so on in the runs directory. See [Build foo-from-docs with Supervisor](foo-from-docs.md) for one scenario's full flow, artifacts and delivered-docs rebuild. Supervisor snapshots the committed scenario and grader from `~/code/DragonScale` at HEAD. Use `--dragonscale PATH` for another checkout. It reads `prompt.md`, creates a fresh Git repository with the scenario fixture as its first commit, and keeps the grader and hidden tests outside the worker checkout. The vision scenario also gets the default generated diagram.

The local check defaults to `python3 -m pytest -q`, except for `dragonscale-from-docs`, which uses `python3 -m unittest discover -s tests`. Override the prompt with `--task FILE` or the check with `--until COMMAND`. Supplying `--repo PATH` explicitly starts from that repository's HEAD instead of the fixture and preserves the worker's normal PATH.

The grader uses DragonScale's `.venv/bin/python` when present, falling back to the Python running Supervisor. Override it with `--grader-python PATH`. For fixture runs, Supervisor prepends that interpreter's directory to the worker's PATH so local tests can find the same dependencies. Install pytest in that environment for the TaskHub scenario.

Supervisor runs `bench.run --prebuilt` on a clean checkout of the delivery and requires a `PASS` verdict. The score is informational. Replay uses the saved grader snapshot and requires the recorded Python environment with the grader dependencies. Use a Python release with tar extraction filters for DragonScale (3.11.4+).

## Rebuild from delivered docs

[Build foo-from-docs with Supervisor](foo-from-docs.md) explains both specification modes and the saved evidence. For [goal 7b](../../docs/roadmap.md#7b-prove-the-delivered-commit), first run the Foo feature task with independent acceptance. Set `run` to its tested run directory. Start a second worker with its own budget.

```sh
python3 -m services.supervisor --scenario foo-from-docs --rebuild-from "$run" \
  --max-steps 300 --max-seconds 7200
```

Supervisor restores the recorded commit from the delivery bundle and copies only its `docs/` into a fresh DragonScale fixture. The pinned scenario supplies the prompt, scope, public tests and grader. Omit `--repo` and `--task`. Missing specification files, symlinks in the docs or a rebuild commit that changes the specification fail the run. Without `--rebuild-from`, the scenario uses DragonScale's original docs.

Keep both run directories. The rebuild's `run.json` records the feature commit as `rebuild.commit`, the fixture's Git tree ID for the delivered docs as `rebuild.docs_tree` and the rebuilt implementation as `commit`. Require both runs to pass for goal 7b. Each report describes its own check. Replay grades the saved implementation without launching another worker.

## Review or replay

The printed run directory defaults to `~/FooRuns/run-*`: scenario jobs count up from `run-<scenario>-001` and other jobs get a random suffix. Read `run.json` for the result, `stdout.log` and `stderr.log` for worker output, and `verify.log` for acceptance output. DragonScale jobs also save `verify.dragonscale.json` when grading completes. Treat logs and the task text as private.

For runs with a delivery bundle, set `run` to the printed directory. Replay uses the saved Git bundle and acceptance snapshot. It leaves the original report unchanged.

```sh
python3 -m services.supervisor.verify "$run"
git bundle list-heads "$run/delivery.bundle"
```

For an optional model review of the committed diff, run `python3 -m services.reviewer "$run"`. [Reviewer](../reviewer/README.md) sends the task and code to the configured provider and writes advisory findings to `review.json`. You decide whether to merge.

To review the tested branch in your source repository, set `branch` to the branch printed by Supervisor, then run `git fetch "$run/delivery.bundle" "$branch"` there. Compare `FETCH_HEAD` with the recorded commit before merging.

Run the offline tests from the Foo AI root with `python3 -B -m unittest discover -s tests -p 'test_supervisor*.py'`.

## Design goal

Give Supervisor a repository, a task and an acceptance check. In the morning, the reviewer should be able to identify the exact commit that passed, reproduce the result and decide whether to merge it. If the run stopped, the report should explain why and point to the saved work.

## Decision

Build Supervisor as a separate program in this repository. Launch the installed `foo-ai` executable once per attempt. Keep the dependency one-way so Foo can run without Supervisor and Supervisor can be tested with a scripted executable.

The earlier `supervisor` branch at `783b50b` constructs an agent, session, tools and client inside the supervisor. This gives it fine control over provider calls and tool permissions, but creates a second launch path to maintain as the CLI changes. Running the CLI exercises the same configuration and agent loop a user runs. It also lets a stable installation of Foo edit a different checkout of its own source.

Follow [Channel](../../docs/channel.md) for process separation and DragonScale for job execution. Channel relays messages to an existing interactive session. Supervisor starts a fresh worker and owns its lifetime. A job should work with Channel offline.

| Component | Responsibility |
| --- | --- |
| Supervisor | Prepare the workspace, set permissions, launch and stop the worker, verify delivery and save evidence |
| Foo AI | Use its normal provider, skills and tools, fix local check failures with `--until`, and commit the work |
| DragonScale | Maintain benchmark scenarios, hidden checks, scoring and benchmark reports |
| Reviewer program | Inspect the delivered diff with Foo's built-in review skill and report findings |
| User | Approve the task and checks, inspect the delivery and decide whether to merge |

## One independently checked run

1. **Freeze the inputs.** Record the source commit, task, local check, budgets, worker version and acceptance check digest. Save the approved acceptance files outside the worker's reach. Exclude credentials from reports.
2. **Prepare a private repository.** Start a new branch at the recorded commit in an independent Git repository. This adapts the roadmap's worktree design to avoid sharing writable Git metadata with the source. Leave dirty files in the original checkout alone. Record how to fetch the resulting branch for review.
3. **Launch Foo.** Pass the workspace, task, provider settings, local check and limits as CLI arguments. Close stdin and capture stdout and stderr separately. The prompt should require a commit and explain that verification will exclude uncommitted files.
4. **Supervise the process.** Foo owns the local repair loop. Supervisor enforces an overall deadline across preparation, execution and verification. Reserve time for verification. On cancellation or timeout, stop the worker and its descendants, preserve the workspace and record the cause. Start with one attempt per job.
5. **Verify the delivery.** After a successful worker exit, resolve the assigned branch to a commit and confirm it descends from the recorded base. Record leftover changes. Check out the exact commit in a fresh directory and run the approved checks there. Never stage leftover files on the worker's behalf.
6. **Report and retain.** Save the base, branch, commit, diff summary, local result, acceptance result, elapsed time and logs. Mark a commit **tested** only after all required independent checks pass. Keep a local pass distinct from acceptance. Preserve the commit and checks for replay without another coding attempt.

For example, a worker might fix a parser and pass the local suite while leaving a required module untracked. A clean checkout of the commit will lack that module. Supervisor should report the acceptance failure and list the untracked file so the reviewer can see what happened.

## What to reuse from DragonScale

Use DragonScale's `bench/dispatcher.py` and `bench/proc.py` as starting points for launching a configured executable, capturing output, enforcing timeouts and cleaning up child processes. Reuse the relevant code with its license and source revision recorded. Keep the first dispatcher specific to Foo. Add a shared library only if both projects need to maintain the same behavior.

For benchmark jobs, invoke DragonScale's existing `--prebuilt` grading path on the clean checkout. Pin the grader revision and scenario, save its report and apply the task's declared pass criteria. This avoids launching a second coding agent during grading. Ordinary repository jobs can use an approved check script without installing DragonScale.

For Foo's own overnight trial, run the independent feature checks on the delivered commit and include the roadmap's separate `foo-from-docs` rebuild. Record the rebuild inputs and result separately because a fresh rebuild can require a model call.

## Limits of the CLI boundary

- **Isolation.** A private Git repository separates history. Shell commands still have the worker account's host access. Before unattended use, isolate the worker and verification processes so they cannot modify the source checkout, supervisor records or original acceptance files. Test this with a denied write. Restrict early unsandboxed trials to trusted work under observation.
- **Permissions.** Set the allowed operations before launch. `--yes` approves shell commands and provides no confinement. If a required policy cannot be enforced, block the job before dispatch. An unattended request for additional permission should end the attempt with a recorded blocker.
- **Budgets.** Use the CLI's existing `--max-steps` semantics. The earlier branch also counts provider calls such as summaries. If strict accounting is required, expose that capability through a documented worker interface. Keep provider recovery inside Foo so an interrupted turn can resume without duplicating the user's request.

## Delivery plan

Start from `main` on `supervisor-service`. Keep `supervisor` as a reference for private Git setup, commit verification, replay, reporting and tests. Review provider retries and tool markup recovery separately under [goal 8](../../docs/roadmap.md#8-recover-automatically).

1. **Prove one local job.** Use a scripted worker to test successful delivery, a missing committed file, a nonzero exit, timeout, cancellation and offline replay. Confirm that the source checkout and its uncommitted edits remain unchanged.
2. **Prove unattended execution.** Test host isolation, descendant cleanup and permission failures. Run a real Foo task and reproduce acceptance from the recorded commit. Compare a DragonScale result with direct grading of the same submission.
3. **Add the persistent service.** Reuse the single-job runner behind submit, status, cancel and report operations. Start with one active job and a durable queue. On restart, reconcile interrupted jobs before launching more work. Add remote access or concurrent workers only when needed.
