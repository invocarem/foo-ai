# DragonScale rebuild v1.0

Build a benchmark CLI for grading increment submissions. An independent
evaluator will run your CLI in fresh directories with new submissions and scripted
executables. The contract covers one scenario, two command paths, grading,
evidence preservation and reporting. No network, credentials, installed Foo AI,
external packages, other runners, terminal emulation or recursive benchmarks.

Read docs/README.md. Public examples cover only part of the behavior. Private
checks include partial scores, failed gates, suite errors, changed seeds,
mutation sensitivity, usage accounting, runner faults and workspace safety.
The evaluator awards 25 points for grading, 15 each for dispatch and test
execution, 10 each for CLI/workspace, metrics, reports and reproducibility,
3 for a nonempty submitted suite with no failures or skips and 2 for clean
Git history with at least two commits. Every public and hidden control must
pass for an overall PASS. Only bench/ and tests/test_submission.py are
copied into a fresh fixture for execution. Keep all runtime code in bench/.
