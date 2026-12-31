# Build foo-from-docs with Supervisor

[Supervisor](README.md) runs DragonScale's `foo-from-docs` scenario end to
end. It launches Foo AI on a fresh fixture repository, requires a committed
delivery and grades that commit with a pinned DragonScale snapshot.
DragonScale owns the scenario, fixture, hidden checks and verdict. Supervisor
owns the launch, the boundary around the worker, the verification and the
saved evidence. Plans belong in the [roadmap](../../docs/roadmap.md); this
guide records the flow as it stands.

## Run

From the Foo AI repository root, with Python 3.11.4+ and Git 2.29+:

```sh
python3 -m services.supervisor --scenario foo-from-docs \
  --max-steps 300 --max-seconds 7200
```

Supervisor snapshots DragonScale from `~/code/DragonScale` at HEAD; use
`--dragonscale PATH` for another checkout. The run directory is
`~/FooRuns/run-foo-from-docs-001`, then `-002` and so on for the same
scenario in `--runs DIR` (default `~/FooRuns`; other scenarios count
separately). `--worker`, `--launch` and `--provider` select the Foo
executable and its settings.

The local check defaults to `python3 -m pytest -q`. During a fixture run
Supervisor puts DragonScale's interpreter directory first on the worker's
PATH and grades with DragonScale's `.venv/bin/python` when present, falling
back to the Python running Supervisor; override with `--grader-python PATH`.
Install pytest in the grader environment for the local check.

`--task FILE` replaces the scenario prompt and `--until COMMAND` replaces the
local check. An explicit `--repo PATH` starts from that repository's HEAD
instead of the fixture and preserves the worker's PATH; the delivered-docs
rebuild below always uses the fixture.

### Pinned or delivered specification

| Specification | Command |
| --- | --- |
| DragonScale fixture at HEAD | `--scenario foo-from-docs` |
| `docs/` of one tested delivery | add `--rebuild-from RUN` |

`--rebuild-from` implements [goal 7b](../../docs/roadmap.md#7b-prove-the-delivered-commit)
for a Foo self-change. `RUN` is a tested Supervisor run whose delivery
bundle holds a commit with `docs/`; Supervisor restores that commit from the
bundle, never the worker's live files, and copies only its `docs/` into a
fresh fixture. A missing specification file, a symlink in `docs/`, or a
rebuilt commit whose `docs/` tree moved fail the run. Require both runs to
pass. The rebuild's `run.json` records `rebuild.commit` and
`rebuild.docs_tree`. `--rebuild-from` requires `--scenario foo-from-docs`
without `--repo` or `--task`.

## Inputs and boundaries

| Input | Source |
| --- | --- |
| Task | `scenarios/foo-from-docs/prompt.md` |
| Fixture | `scenarios/foo-from-docs/fixture/`: `docs/`, `skills/`, `reference.md`, `tests/test_contract.py` |
| Hidden checks and scoring | `scenarios/foo-from-docs/hidden/test_hidden.py`, `bench/foo_docs.py`, `bench/run.py` |
| Grader snapshot | `git archive` of DragonScale HEAD `LICENSE`, `bench/`, `scenarios/foo-from-docs` |

Supervisor extracts the fixture into a fresh private Git repository on branch
`foo/<run name>` (for example `foo/run-foo-from-docs-001`) and commits it as
the base. The worker starts from that commit. The source checkout's branches,
index and local edits are untouched, and `bench/`, `hidden/` and `prompt.md`
never enter the workspace.

The instruction requires the commit because only committed files are
independently checked. The prompt asks for Python 3.11+, the standard
library only, `python -m foo_ai` with the project root on `PYTHONPATH`, and
leaves `docs/`, `skills/`, `reference.md` and `tests/test_contract.py`
unchanged. Use trusted input only: the worker runs with `--yes`, your account
permissions, network access and your provider credentials.

## Flow

1. **Snapshot DragonScale.** `dragonscale.snapshot` resolves HEAD
   (`dragonscale.revision`) and the grader interpreter, then archives
   `LICENSE`, `bench/` and the scenario into `run/acceptance/grader.tar`.
   `acceptance_sha256` seals the snapshot before launch.
2. **Prepare the fixture.** `dragonscale.prepare` extracts the archive outside
   the workspace, reads the prompt, moves the fixture to `run/workspace` and
   commits it on the delivery branch. `run.json` records `source`, `branch`
   and `base`.
3. **Launch Foo AI.** Supervisor probes `foo-ai --version` against the worker
   deadline and spawns the CLI with `--workspace run/workspace --yes
   --no-notify --no-show-thinking --no-verbose --until "python3 -m pytest -q"`
   and the budgets. Stdout and stderr go to `stdout.log` and `stderr.log`.
   The overall deadline includes preparation, the worker and verification;
   Supervisor ends the worker early by the reserve, 20% of the budget up to
   60 seconds, so delivery and grading still fit. Ctrl-C cancels.
4. **Export the delivery.** A zero exit and a passing local check are recorded
   as `local: "passed"`. Supervisor requires HEAD on the delivery branch and a
   new commit descending from the base, then writes only that branch ref to
   `delivery.bundle`. It records `commit`, `changes` and `uncommitted`
   (excluding `.foo-ai/`).
5. **Grade the commit.** Supervisor restores the recorded commit from the
   bundle into a clean temporary checkout, copies the sealed acceptance
   snapshot beside it, and runs `python -m bench.run --scenario foo-from-docs
   --label delivery --prebuilt <checkout>` from the snapshot. DragonScale
   grades that checkout and writes `report.json`; Supervisor saves it as
   `verify.dragonscale.json` and requires a `PASS` verdict.
6. **Record.** `run.json` ends with `status: "tested"`, `tested: true`,
   `acceptance: "passed"`, the verdict and score, and `elapsed_seconds`.
   Success prints `Tested commit: <commit>`.

Any error leaves `status` as `failed`, `timed out` or `cancelled` with a
`problem`; `tested` stays false unless every required check passed.

## Grading inside DragonScale

`bench/run.py --prebuilt` does not launch another agent. For `foo-from-docs`,
`bench/foo_docs.py` runs pytest with the checkout on `PYTHONPATH`:

- Public `tests/test_contract.py`: 3 cases, 10 points.
- Hidden `hidden/test_hidden.py`: 41 cases, 90 points across the command
  line, provider request, tool results, session file, skills, MCP and context
  maintenance.
- The score is informational. `verdict.result` is `PASS` only when all 41
  hidden checks and all 3 public examples pass, with no extra or missing
  cases; otherwise `verdict.reasons` names the failures.
- `foo_live` reports `NOT RUN` (`Live verification disabled`) for prebuilt
  grading.

## Reading a run

| Path | Contents |
| --- | --- |
| `run.json` | Task, budgets, `status`, `tested`, `local`, `acceptance`, `dragonscale` (revision, scenario, python, verdict, score), `base`, `branch`, `commit`, `changes`, `uncommitted`, `acceptance_sha256`, `worker`, `version`, `exit`, `problem`, `elapsed_seconds` |
| `workspace/` | The worker's private repository and its committed delivery branch |
| `stdout.log`, `stderr.log` | Worker output and usage lines |
| `prepare.log` | Snapshot and fixture preparation output |
| `verify.log` | Acceptance output, including the DragonScale report path and failure reasons |
| `verify.dragonscale.json` | Saved DragonScale `report.json` with score, verdict, cases and versions |
| `delivery.bundle` | The delivered branch ref and commit, for fetch and replay |
| `acceptance/grader.tar` | Pinned DragonScale files covered by `acceptance_sha256` |

Replay `python3 -m services.supervisor.verify "$run"` restores and grades the
saved bundle against the saved grader snapshot without launching Foo again.
It needs the recorded Python environment with the grader dependencies. The
optional [Reviewer](../reviewer/README.md) reads the committed diff.

## Extending this guide

When a feature changes this flow, update this guide in the same change; keep
planning in the [roadmap](../../docs/roadmap.md):

- A new option or default: `main()` in `__main__.py`, then [Run](#run).
- A new recorded fact or artifact: `supervise()`, `dragonscale.prepare` and
  `dragonscale.grade`, then [Reading a run](#reading-a-run).
- New fixture files, hidden checks or scoring: DragonScale's scenario, then
  [Grading inside DragonScale](#grading-inside-dragonscale).
- A new verification or replay step: `verify.py`, then [Flow](#flow).
- A different scenario or acceptance script: [README](README.md); the launch
  and evidence rules here still apply.

Run `python3 -B -m unittest discover -s tests -p 'test_supervisor*.py'` for
the offline flow with a scripted worker and grader.
