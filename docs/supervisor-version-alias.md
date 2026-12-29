# Goal 7b · Give Foo AI the version alias task

Run this trial from a **Linux terminal** in the Foo AI source checkout. The model's job is to add `-V` as an alias for `--version`, test it, document it and commit the work. You prepare the task and the checks. Leave the implementation to the model.

The supervisor runs one job in the foreground. It uses your usual `--launch ./foo-ai.toml` for model settings. Leave out `--config ./cli.local.toml` because those settings belong to the interactive CLI. You don't need to open a Foo AI session first.

**Use a trusted task and repository.** The supervisor creates a separate Git repository, but shell commands and checks run with your account's file and network access. Keep logs and bundles private. See [Supervisor permissions and limits](supervisor.md#permissions-and-limits).

## 1. Check the starting point

Use the same terminal for steps 1–3. These commands assume Python 3.11 or later and Git 2.29 or later.

```bash
cd ~/code/foo-ai
python3 -m foo_ai.supervisor --help
python3 -m foo_ai --version
git status --short
git log -1 --oneline
git show HEAD:foo_ai/cli.py | grep -F -- '--version'
```

Check that the committed parser still has only the long flag. If it already supports `-V`, choose a different feature. The supervisor runs from your current source files, but the **agent's target starts at the committed HEAD**. Local edits and untracked files stay out of the target. You can leave unrelated changes in place.

## 2. Prepare the task and independent checks

This creates a fresh directory under `~/FooTasks` each time. Copy the whole block, including the lines containing only `TASK` and `CHECK`.

```bash
mkdir -p "$HOME/FooTasks"
trial=$(mktemp -d "$HOME/FooTasks/version-alias.XXXXXX")
echo "$trial"

cat > "$trial/task.md" <<'TASK'
Add -V as an alias for --version to the Foo AI CLI.
Both flags must print the existing version line and exit successfully
without starting a chat. Preserve the rest of the CLI behavior.
Add regression tests for both flags in tests/test_version_alias.py.
Document both spellings in README.md and docs/agent-loop.md.
Run the full unittest suite. Commit the feature, tests and documentation
on the assigned branch. Leave the working tree clean.
TASK

cat > "$trial/check.sh" <<'CHECK'
#!/bin/sh
set -eu
python3 -B - <<'PY'
import subprocess
import sys
from pathlib import Path
from foo_ai import __version__

expected = f"Foo AI {__version__}\n".encode()
for flag in ("--version", "-V"):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "foo_ai", flag],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
    )
    if result.returncode != 0 or result.stdout != expected or result.stderr:
        raise SystemExit(f"Unexpected result for {flag}: {result!r}")
for name in ("README.md", "docs/agent-loop.md", "tests/test_version_alias.py"):
    text = Path(name).read_text(encoding="utf-8")
    for flag in ("--version", "-V"):
        if flag not in text:
            raise SystemExit(f"{name} is missing {flag}")
PY
python3 -B -m unittest discover -s tests
echo 'Version alias acceptance passed'
CHECK
```

The independent check invokes the delivered Python module. A globally installed `foo-ai` command could point to an older installation. The file checks confirm both spellings appear. Review the actual assertions and documentation before merging.

## 3. Start the live trial

This step contacts the configured provider and can use up to 200 model calls. The two-hour limit covers agent work and acceptance after preparation. Keep the terminal open.

```bash
python3 -m foo_ai.supervisor \
  --launch ./foo-ai.toml \
  --repo . \
  --name version-alias \
  --task "$trial/task.md" \
  --until 'python3 -B -m foo_ai -V && python3 -B -m unittest discover -s tests && test -z "$(git status --porcelain)"' \
  --acceptance "$trial/check.sh" \
  --max-steps 200 \
  --max-seconds 7200
```

The supervisor prints the run directory, base commit and branch. Save the path on the `Run:` line. The first run normally uses `~/FooRuns/run-version-alias-001`. Later runs increment the number.

| Check | Where it runs | What happens on failure |
| --- | --- | --- |
| `--until` | Agent's working tree | The agent receives feedback and can try again within budget. |
| `--acceptance` | Fresh checkout of the exact bundled commit | The run ends without marking the commit tested. Uncommitted files cannot help it pass. |

## 4. Watch the run and review the result

In a second terminal, replace `001` with the number printed for this run. Press Ctrl+C in **this second terminal** to stop following the log.

```bash
cd ~/code/foo-ai
run="$HOME/FooRuns/run-version-alias-001"
tail -f "$run/run.log"
```

After the supervisor exits, use that same second terminal.

```bash
cat "$run/report.txt"
cat "$run/verify.log"
```

Look for **Result: tested**, both checks passed and a commit ID. If there is no verification log, check `report.txt`, `run.log` and `prepare.log` for an earlier failure. A timeout leaves the run unverified.

Review the entire delivered change across all commits. The following commands read the recorded base and commit from the run.

```bash
base=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["base"])' "$run/run.json")
commit=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' "$run/run.json")
git -C "$run/workspace" diff --stat "$base" "$commit"
git -C "$run/workspace" diff "$base" "$commit"
```

## 5. Replay without a model

After reviewing the changes and the saved acceptance script, run the verifier from the source checkout.

```bash
python3 -m foo_ai.supervisor.verify "$run"
```

Expect `Acceptance passed:` followed by the same commit ID. Replay uses the saved bundle and checks, writes a separate log and leaves the original result unchanged. The branch stays in the private repository. Nothing is merged automatically.

## 6. Check the missing-file control

The [roadmap](roadmap.md#7b-prove-the-delivered-commit) also calls for a failure when a required file is left uncommitted. Run the existing scripted control separately. It uses a temporary repository, makes no model calls and leaves the live delivery alone.

```bash
python3 -B -m unittest discover -s tests -p 'test_supervisor.py' \
  -k test_missing_required_file_fails_despite_local_pass -v
```

Expect one test and `OK`. The test passes when the local check succeeds, independent verification rejects the incomplete commit and `tested` remains false. This is a separate fixture. If you need the same control on the live alias task, repeat the trial separately with the required test file deliberately left uncommitted and remove the clean-tree clause from that run's local check so acceptance can reach the missing file.

Keep the run path, base, delivered commit, elapsed time, acceptance result, replay log and control outcome together for the Goal 7b review.
