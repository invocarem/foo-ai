# Supervisor

Run trusted tasks from the Foo AI source checkout on Linux with Git 2.29+
and Python 3.11+. The supervisor uses a private Git working directory.
It requires neither Bubblewrap nor a DragonScale installation.

**Commands run with your account's permissions and network access.** Shell
commands, Git configuration, tests and replayed submissions can read or
modify files outside the working directory, including your source checkout
and saved checks. Use a disposable environment for untrusted work.

```sh
python3 -m foo_ai.supervisor --repo ~/code/my-project \
    --task ~/tasks/parser.md --until "python3 -m unittest discover -s tests" \
    --acceptance ~/tasks/parser-check.sh --max-steps 200 --max-seconds 28800
```

The task is a UTF-8 text file. The check is a shell command. Both are required
and must be nonblank. With `--acceptance`, Foo is instructed to commit
the change, tests and documentation on the assigned branch. The supervisor
never stages or commits leftover files. Review and merging stay with you.

Use the [local examples](../examples/README.md) to rebuild the Foo CLI, DragonScale or the supervisor’s offline verifier from documentation.
You can also regrade a saved submission or try a deliberately broken one
without contacting a model.

For a first live trial on Foo AI itself, follow [Goal 7b · Give Foo AI the version alias task](supervisor-version-alias.md).
For the next live trial, [repair TaskHub with DragonScale](supervisor-debug-running-server.md).

## Execution

The supervisor calls the existing Foo agent and [checked run](agent-loop.md#checked-one-shot-runs)
directly. Git and verification use a [process runner](../foo_ai/supervisor/proc.py)
adapted from DragonScale's `bench/proc.py` at revision `7fa50de`
([MIT license](../foo_ai/supervisor/DragonScale-LICENSE)). It stops each
process group on completion, interruption or timeout, and a child exits when
the supervisor process dies.

## How to verify a delivery

Give `--acceptance` a trusted shell script or a directory with `check.sh`
and any fixtures it needs. The supervisor copies the checks before the agent
starts and records their SHA-256 fingerprint. Keep the originals outside
the working directory for review. Use regular files and directories
without symlinks. Include independent assertions for the feature and any
required tests or documentation. For example, a check for a new parser flag
could look like this.

```sh
python3 -m parser --strict "$ACCEPTANCE/example.txt" > "$TMPDIR/actual"
cmp "$ACCEPTANCE/expected.txt" "$TMPDIR/actual"
test -f tests/test_strict.py
grep -q -- '--strict' README.md
```

The agent can use `--until` failures to retry. After the local check passes,
the supervisor exports the assigned branch from the private
workspace into a Git bundle. It imports the branch into a fresh
repository with no inherited configuration or hooks, checks the commit ID and
base ancestry, and requires a nonempty change. Switching branches, detaching
HEAD or leaving no new commit fails delivery.

The supervisor checks out that commit and runs `/bin/sh -e "$ACCEPTANCE/check.sh"`
with the fresh checkout as the working directory. Both the checkout and
the copy of the checks are disposable. Use `"$ACCEPTANCE/file"` for fixtures.
Checks that used the former fixed `/acceptance` mount need to be updated
and snapshotted in a new run. An acceptance failure
ends the run. Only a passing commit receives `tested: true`. Uncommitted
files are excluded, so a required file left behind cannot satisfy the check.

To repeat the check without a model, use the printed run directory.

```sh
python3 -m foo_ai.supervisor.verify ~/FooRuns/run-EXAMPLE
```

Replay verifies the snapshot fingerprint and bundled commit against
`run.json`, creates another clean checkout, and writes a separate replay log.
It leaves the original outcome unchanged. Keep the run directory under your
control. The fingerprint detects drift relative to the saved record. It
cannot authenticate a record someone else replaced. Review the acceptance
script and diff before trusting a pass. The quality of the result depends
on what the approved checks cover.

## Where the work goes

The supervisor prints a run directory, the source HEAD commit and a new
`foo/run-…` branch. The default source is the current repository. Set
`--runs PATH` to change the parent directory from `~/FooRuns`. It must be
outside the source checkout. Give `--name NAME` to name the directory
`run-NAME-001` and count up for each later launch of that name, such as
`run-dragonscale-from-docs-001`. Without it the suffix is random.

Each run gets its own private directory.

- `workspace/` is a Git working tree with its own object database and refs.
  A Git bundle transfers the recorded commit and its history. The new branch
  exists here. No remote, linked Git directory, dirty files or untracked files
  are copied from the original checkout. Its local exclude file hides
  `.foo-ai/`, where Foo saves its transcript.
- `run.json` records the base, branch, source, task, check, permissions, model,
  budgets, subagent settings and status. It stays outside the working tree.
- `prepare.log` captures errors from the source export.
- `run.log` captures agent output and errors. Inspect it for failed checks
  and blockers. Treat logs and the workspace, including Git configuration,
  as untrusted output. Keep these files private.
- `report.txt` summarizes the branch, commit, changes, elapsed time, results,
  problems and files left out of the delivery. Git status excludes ignored
  files and the `.foo-ai` state.
- Verified runs also save `acceptance/`, `delivery.bundle` and `verify.log`
  as those steps complete. The bundle includes the branch history. A reviewer
  can fetch the printed branch from that bundle after review.

## Permissions and limits

The supervisor uses the usual CLI provider selection, including `--launch`,
`--provider` and provider environment overrides. Model requests can include
workspace contents. Shell tools and local checks inherit a minimal environment
with temporary `HOME` and `TMPDIR`, system `PATH` and a Git identity. The
supervisor does not pass provider keys in that environment. Files on the
host remain accessible. Submodules are not initialized. MCP servers, workspace
configuration overrides, Channel and notifications are disabled. The launch
file's `[subagents.*]` settings apply to skill subagents and are recorded in
`run.json`.

Model shell commands are preapproved by default. Set `--no-shell`
to deny them, including inside skill subagents. The supplied checks still
execute repository code. An unanswered `ask`, a denied shell request or a
direct file tool requesting a path outside the workspace stops the run.

The supervisor caps provider calls at `--max-steps` (launch setting or 200 by
default), including summaries. Temporary provider failures use the [checked-run retry schedule](agent-loop.md#automatic-recovery). Each retry counts toward the provider-call limit. The agent and independent verification share
`--max-seconds` (default 1800) after preparation. Replay uses the recorded
seconds limit for each step.

With `--acceptance`, exit 0 means both the local check and independent
acceptance passed. Without it, exit 0 means only the local check passed and
`tested` remains false. Exit 1 indicates a blocked, failed or interrupted run.
Argument syntax errors exit 2. DragonScale is optional and runs separately.
