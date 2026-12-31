# Reviewer

Reviewer gives a human a second opinion on one committed [Supervisor delivery](../supervisor/README.md). Run it from the Foo AI checkout on Linux with Python 3.11+ and Git 2.29+. Set `run` to the directory printed by Supervisor.

```sh
python3 -m services.reviewer "$run"
python3 -m json.tool "$run/review.json"
```

Use `--launch PATH` and `--provider NAME` to select a trusted Foo configuration and a model independently of the worker. Defaults follow the Foo CLI launch directory and provider environment. The launch file's step limit and review subagent settings apply. Each provider request has a 120-second socket timeout.

**Use trusted runs and a provider authorized to read the code.** The provider receives the task, check command, recorded outcomes, leftover file names, Git diff and any file content it requests. Large diffs may exceed the model's context. Keep the report private.

## What gets reviewed

Reviewer reads `run.json` and restores `delivery.bundle` into a temporary checkout using Supervisor's Git checks. The branch must match the recorded commit, descend from the base and contain changes. A failed acceptance run with a valid delivery can be reviewed. Local-only runs lack a bundle.

The program computes the committed diff and runs Foo's built-in `review` skill in memory with only `read_file`, `list_dir` and `grep`. It ignores project skill overrides and workspace settings. It needs neither the original worker workspace nor its transcript. The model has no shell or editing tools. The temporary checkout provides no host sandbox.

## Reading the result

Exit zero means the review was written. Read the `review` text for the verdict, findings and required changes. The other fields identify the base, branch, commit, provider, model and Supervisor's recorded results. A successful rerun replaces `review.json` atomically. A failed review leaves any previous report in place.

Reviewer never runs acceptance scripts, changes `run.json`, marks a delivery tested or merges it. To reproduce acceptance separately, run `python3 -m services.supervisor.verify "$run"`. The user approves the task and checks and decides whether to merge.

Run the offline integration tests with `python3 -B -m unittest discover -s tests -p 'test_supervisor*.py'`.
