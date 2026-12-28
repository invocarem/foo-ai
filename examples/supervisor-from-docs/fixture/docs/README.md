# Offline verification, version 1

A supervisor saved an agent's branch after a local check passed. The branch
might omit a required file. Prove that the recorded commit passes the
approved check in a fresh checkout. The grader uses synthetic, trusted
Git repositories and shell scripts inside an existing Linux sandbox.
This exercise excludes launching the agent, network access, sandbox setup,
signing, merging, and grading arbitrary untrusted runs.

## Interface

Run `python3 -m foo_ai.supervisor.verify RUN` from the project root. RUN
is a directory and may contain spaces. Use one positional argument.
Argument errors exit 2. Success exits 0 and prints exactly
`Acceptance passed: COMMIT` with a trailing newline. On any input, Git,
timeout or check failure exit 1, print nothing on stdout and print a
diagnostic starting with `Verification failed:` on stderr. No tracebacks.
Capture subprocess output. Preserve the entire run directory on all paths.

## Inputs

- `run.json` contains a short Git branch name such as `foo/task-1`, under
  the key `branch`. Keys `base` and `commit` contain full lowercase 40-digit
  SHA-1 object IDs. `seconds` is a positive integer check timeout.
  `acceptance_sha256` is the fingerprint described below. Ignore extra keys.
- `delivery.bundle` is a self-contained Git bundle including the exact
  ref `refs/heads/BRANCH`. Fetch just that ref. Its commit must equal
  `commit`, strictly descend from `base`, and have a different tree.
- `acceptance/check.sh` is a nonblank shell file. Other acceptance files
  are fixtures. Reject symlinks and special files anywhere under acceptance.
- Never consult a leftover `workspace/`, a prior verdict, or a prior log.

## Fingerprint

Sort all descendants of acceptance using Python's `sorted(root.rglob("*"))`.
For every entry append a list of three items to a list, in order.
Use its path relative to acceptance as a string, its integer `stat().st_mode`
including the file type, and the lowercase SHA-256 hex digest of its bytes
(or null for a directory). Take the SHA-256 hex digest of default
`json.dumps(entries).encode()`. The tests include an example.
Reject a different fingerprint before running the check.

## Execution

Use a new temporary repository with no hooks or remote configured.
Verify the branch, ancestry, tree and fingerprint before executing the
script. Check out only the recorded commit. Run `/bin/sh -e` with the
absolute path to check.sh, working directory the clean checkout.
The script can read fixtures relative to its own path and can write build
files under the checkout. Check success requires exit 0 within `seconds`.
Clean up the temporary directory in all cases. Repeat calls must start clean.
