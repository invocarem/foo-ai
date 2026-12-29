# Rebuild from docs

Run these tasks from the Foo AI source checkout. Their prompts, public
fixtures, grading checks and offline controls live here. They use the
[Linux supervisor](../docs/supervisor.md), Python 3.11+ and Git. No other
checkout, virtual environment or third-party Python package is required.

**Use trusted submissions only.** Commands and tests have your account’s
filesystem and network access, including during replay.

| Task | What the agent builds | Independent checks |
| --- | --- | ---: |
| [foo-from-docs](foo-from-docs/prompt.md) | The Foo CLI from this checkout's current CLI documents and built-in skills, within the [graded scope](foo-from-docs/fixture/reference.md) | 41 |
| [dragonscale-from-docs](dragonscale-from-docs/prompt.md) | The offline [increment benchmark](dragonscale-from-docs/fixture/docs/README.md), including dispatch, timeouts, grading and reports | 19 |
| [supervisor-from-docs](supervisor-from-docs/prompt.md) | The supervisor's [offline delivery verifier](supervisor-from-docs/fixture/docs/README.md), including Git bundle replay and acceptance checks | 8 |

## Start a rebuild

Pick one command. Each uses the configured model and creates a new directory
named `run-<task>-NNN` under `~/FooRuns`, counting up with each launch. The
supervisor task is the smallest.

```sh
python3 examples/run.py supervisor-from-docs
python3 examples/run.py foo-from-docs
python3 examples/run.py dragonscale-from-docs
```

Use `--launch PATH` and `--provider NAME` to select the provider. Use
`--runs PATH` to change the output location. Defaults are 400 steps and
7,200 seconds including verification. For a longer run, for example,

```sh
python3 examples/run.py foo-from-docs --provider home --max-steps 600 --max-seconds 28800
```

The launcher commits only the public fixture and `TASK.md` into a temporary
starter. For Foo it adds the CLI documents from [docs](../docs/README.md)
and the two built-in skills. The supervisor supplies a private branch.
The grader and control solutions stay outside the workspace. The working
directory does not prevent the agent from accessing them. The local check
requires passing tests, a clean working tree and the specified commits.

The supervisor exports the committed branch and checks it in a fresh checkout.
The grader restores the supplied fixture, copies in the candidate package,
runs the independent controls and reruns the public tests. The DragonScale
and supervisor tasks also require a nonempty passing submitted test suite.
The supervisor task covers offline verification only.

Read `report.txt` for the commit and outcome, `run.log` for the agent's
work and `verify.log` for individual grading results. A partial score
does not mark a delivery tested. Review the result before merging.

## Check the exercises without a model

These commands use scripted tool calls and temporary repositories. They
test the current Foo CLI or the supplied reference solutions through the
same supervisor. The last command introduces a stale prompt hash. Expect
a blocked delivery, 18/19 controls and exit 0 from the control script when
the grader catches the error.

```sh
python3 examples/control.py foo-from-docs
python3 examples/control.py dragonscale-from-docs
python3 examples/control.py supervisor-from-docs
python3 examples/control.py dragonscale-from-docs --defect
```

To regrade a historical submission against today's local checks, supply a
standalone Git working tree whose first commit imported the public fixture.
Uncommitted files are excluded. For example,

```sh
python3 examples/run.py dragonscale-from-docs --replay ~/DragoScaleRuns/dragonscale-from-docs-002/sandbox
```

To repeat a supervisor run using its exact saved checks and bundle, use
the directory printed by the launcher.

```sh
python3 -m foo_ai.supervisor.verify ~/FooRuns/run-EXAMPLE
```

## Origin

The Foo and DragonScale exercises adapt prompts, fixtures and tests from
DragonScale revision `7fa50de`, under its [MIT license](DragonScale-LICENSE).
The local runner uses standard-library tests. The broader benchmark remains
separate. The supervisor exercise is specific to this repository.
