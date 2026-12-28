# Supervisor

From a trusted Foo AI source checkout on Linux, start one unattended task.
Use Git 2.29+, Bubblewrap with user namespaces and `--disable-userns`, and
Python 3.11+ at `/usr/bin/python3`. The supervisor is a source-only addition
like Channel. The CLI wheel and ordinary `foo-ai --until` are unchanged.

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

## How to verify a delivery

Give `--acceptance` a trusted shell script or a directory with `check.sh`
and any fixtures it needs. The supervisor copies the checks before the agent
starts and records their SHA-256 fingerprint. Keep the originals separate
from the repository if they should be hidden. Use regular files and directories
without symlinks. Include independent assertions for the feature and any
required tests or documentation. For example, a check for a new parser flag
could look like this.

```sh
python3 -m parser --strict /acceptance/example.txt > /tmp/actual
cmp /acceptance/expected.txt /tmp/actual
test -f tests/test_strict.py
grep -q -- '--strict' README.md
```

The agent can use `--until` failures to retry. After the local check passes,
the supervisor exports the assigned branch from the stopped worker's
read-only workspace into a Git bundle. It imports the branch into a fresh
repository with no worker configuration or hooks, checks the commit ID and
base ancestry, and requires a nonempty change. Switching branches, detaching
HEAD or leaving no new commit fails delivery.

The supervisor checks out that commit and runs `/bin/sh -e /acceptance/check.sh`
with the fresh checkout as the working directory. The approved checks are
mounted read-only. The original workspace, provider and bundle are absent
from this sandbox. Use absolute paths under `/acceptance` for fixtures.
The checkout is disposable and writable for builds. An acceptance failure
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
outside the source checkout.

Each run gets its own private directory.

- `workspace/` is a Git working tree with its own object database and refs.
  Only the recorded commit and its history are exported from the source in a
  read-only sandbox and imported from a bundle, so the source repository's own
  Git configuration never runs on the host. The new branch exists here. No
  remote, linked Git directory, dirty files or untracked files are copied from
  the original checkout.
- `run.json` records the base, branch, source, task, check, permissions, model,
  budgets and status. It stays outside the worker's mounts.
- `prepare.log` captures errors from the sandboxed source export.
- `run.log` captures worker output and errors. Inspect it for failed checks
  and blockers. Treat logs and the workspace, including Git configuration,
  as untrusted output. Keep these files private.
- `report.txt` summarizes the branch, commit, changes, elapsed time, results,
  problems and files left out of the delivery. Git status excludes ignored
  files and the worker's `.foo-ai` state.
- Verified runs also save `acceptance/`, `delivery.bundle` and `verify.log`
  as those steps complete. The bundle includes the branch history. A reviewer
  can fetch the printed branch from that bundle after review.

## Permissions and limits

Bubblewrap starts the agent, tools, background jobs and check together in
private namespaces. The only writable project mount is the new working tree
at `/work`. Temporary files in `/tmp` disappear on exit. The system program
and library directories are mounted read-only. The bootstrap loads the
worker and skills in a temporary directory, then removes those source files
before the first model request. Keep secrets out of the source history. The sandbox has its own loopback network, with no
external connectivity. Dependencies must already be available. Submodules
are not initialized. There are no disk, memory or CPU quotas.

The host uses the usual CLI provider selection, including `--launch`,
`--provider` and provider environment overrides. It serves model completions
over a private socket. The worker does not receive the host environment,
provider key or launch file. Model requests can include workspace contents.
MCP servers, workspace configuration overrides, per-skill provider settings,
Channel and notifications are disabled.

Model shell commands are preapproved inside the sandbox. Set `--no-shell`
to deny them, including inside skill subagents, which lose the `shell` tool.
The supplied check still runs and may execute repository code.
An unanswered `ask`, a denied shell request or a direct file tool requesting
a path outside the workspace stops the run. Shell errors are normal command
results. No command can request a remount or an unsandboxed retry.

The host caps provider calls at `--max-steps` (launch setting or 200 by
default), including summaries. The worker shares the existing
[checked run](agent-loop.md#checked-one-shot-runs) budget. The host also
enforces `--max-seconds` (default 1800) from sandbox startup, including time
waiting for the model and independent verification. Allow time for both.
Replay uses the recorded seconds limit for each sandbox step.
Failure to start the sandbox blocks the task.

With `--acceptance`, exit 0 means both the local check and independent
acceptance passed. Without it, exit 0 means only the local check passed and
`tested` remains false. Exit 1 indicates a blocked, failed or interrupted run.
Argument syntax errors exit 2. DragonScale is optional and runs separately.
