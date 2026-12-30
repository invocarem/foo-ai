# Goal 7b · Repair TaskHub with a live model

After the [version alias trial](supervisor-version-alias.md), give Foo AI a service whose starter tests pass despite three reported bugs. The model must reproduce a statistics endpoint failure, stale record reads and a stalled job queue. It must commit the repairs, HTTP regression tests and repair notes. The [supervisor](supervisor.md) then grades a clean checkout of that commit.

**Pass this trial** when DragonScale reports PASS and 100/100, the commit includes meaningful `REPAIRS.md` notes, and offline replay passes on the same commit. DragonScale's normal PASS alone allows missing regressions. Full marks require the new tests to catch each defect in isolation.

This exercises delivery on another project. The [final overnight test](roadmap.md#vision) still requires Foo to change itself.

## 1. Prepare a fresh starter

Use Bash on Linux, with both repositories under `~/code`. Keep the same terminal for all steps. Only step 3 contacts a model. Use trusted code throughout. The private repository separates Git history, but commands and checks retain your account's access to host files and the network.

The supervisor uses a minimal PATH. Use DragonScale's Python explicitly so the model, local check and grader can all find pytest. Keep that virtual environment available at the same path for replay.

```bash
cd "$HOME/code/foo-ai"
ds="$HOME/code/DragonScale"
py="$ds/.venv/bin/python"
rev=7fa50ded7df4b1fcce0fff78ce55eb02ce3d4956
"$py" -m pytest --version
git -C "$ds" show -s --oneline "$rev"
git status --short
python3 -m foo_ai.supervisor --help
```

Resolve any errors before continuing. The following block saves a pinned copy of the grader and scenario outside the model's repository. Only the starter files go into Git.

```bash
mkdir -p "$HOME/FooTasks"
trial=$(mktemp -d "$HOME/FooTasks/taskhub.XXXXXX")
echo "$trial"
a="$trial/acceptance"
scenario="$a/scenarios/debug-running-server"
(
  set -euo pipefail
  mkdir "$a"
  git -C "$ds" archive "$rev" LICENSE scenarios/debug-running-server \
    bench/{__init__,grader,proc,running_server}.py | tar -x -C "$a"
  printf '%s\n' "$rev" > "$a/dragonscale-revision"
  git rev-parse HEAD > "$trial/foo-revision"
  cp -R "$scenario/fixture" "$trial/source"
  git -C "$trial/source" init -q
  git -C "$trial/source" add .
  git -C "$trial/source" -c user.name=Trial -c user.email=trial@localhost \
    commit -qm 'Initial TaskHub service'
  printf 'The starter is already committed. Use "%s" -m pytest for tests. Stay on the assigned branch.\n\n' \
    "$py" > "$trial/task.md"
  cat "$scenario/prompt.md" >> "$trial/task.md"
  cd "$trial/source"
  "$py" -B -m pytest -q
)
```

Expect the starter suite to pass. It checks existing behavior and leaves all three defects for the model.

## 2. Review the independent check

Copy the whole block, including both closing markers. The grader runs the starter contract, hidden HTTP tests, regression controls and lifecycle probe. It also checks Git history and cleanliness. The extra file check rejects missing or blank repair notes. Review their accuracy yourself in step 4.

```bash
printf '%s\n' "$py" > "$a/python-path"
cat > "$a/check.sh" <<'CHECK'
set -eu
exec "$(cat "$ACCEPTANCE/python-path")" -IB - <<'PY'
import json, os, sys
from pathlib import Path

root = Path(os.environ["ACCEPTANCE"])
sys.path.insert(0, str(root))
from bench.grader import grade

report = grade(Path.cwd(), root / "scenarios/debug-running-server", "supervisor")
print(json.dumps(report, indent=2), flush=True)
if report["verdict"]["result"] != "PASS" or report["score"]["total"] != 100:
    raise SystemExit("Requires DragonScale PASS and 100/100")
notes = Path("REPAIRS.md")
if not notes.is_file() or notes.is_symlink() or not notes.read_text().strip():
    raise SystemExit("Missing or empty REPAIRS.md")
PY
CHECK
cat "$trial/task.md" "$a/check.sh"
```

Review the task and checks before launching. Keep the hidden checks out of the local feedback loop. The supervisor snapshots the acceptance directory and runs it only after the local check passes. An acceptance failure ends the run.

## 3. Start the live trial

This uses the `home` provider from `foo-ai.toml`. The budget is 200 provider calls and one hour for agent work and verification after preparation. Each fresh trial has its own runs directory. Run this block once per trial.

```bash
run="$trial/runs/run-taskhub-001"
echo "$run"
python3 -m foo_ai.supervisor \
  --launch ./foo-ai.toml --provider home \
  --repo "$trial/source" --runs "$trial/runs" --name taskhub \
  --task "$trial/task.md" \
  --until "test -s REPAIRS.md && test -s tests/test_repairs.py && '$py' -B -m pytest -q && test -z \"\$(git status --porcelain)\"" \
  --acceptance "$a" --max-steps 200 --max-seconds 3600
```

To follow progress from a second terminal, use the printed run path with `tail -f /path/to/run/run.log`. Keep the logs private.

## 4. Review the delivery and replay

```bash
cat "$run/report.txt"
cat "$run/verify.log"
```

Look for `Result: tested`, all three repairs marked `fixed` and `caught`, 100 points and an empty `orphans` list. If verification never started, inspect `prepare.log` and `run.log`. Record a timeout or failure before starting a fresh trial.

For a tested delivery, inspect the full change from the recorded base. Confirm the notes explain each cause, fix and verification command. Check that the tests use public HTTP behavior and stop their servers. Review the saved checks before replaying them.

```bash
base=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["base"])' "$run/run.json")
commit=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' "$run/run.json")
git -C "$run/workspace" diff "$base" "$commit"
cat "$run/acceptance/check.sh"
python3 -m foo_ai.supervisor.verify "$run"
```

Expect `Acceptance passed:` followed by the same commit ID. Replay uses the saved bundle, writes a separate log and leaves the original result unchanged. Keep the trial directory and record the Foo and DragonScale revisions, model, elapsed seconds, commit, score and replay outcome in the [roadmap](roadmap.md#progress). Nothing is merged automatically.
