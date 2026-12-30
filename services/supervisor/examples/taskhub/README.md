# Repair TaskHub with Supervisor

Use the standalone TaskHub repository on `baseline-v1`. Supervisor starts
from the current committed HEAD, so check the branch before starting.
DragonScale is unnecessary. Run trusted code under observation because the
worker can execute shell commands on the host.

From the Foo AI root, choose a Python 3.11+ environment with pytest for the
public suite. This example uses the local virtual environment and an installed
`foo-ai` on PATH.

```sh
git -C ~/code/TaskHub status -sb
example=services/supervisor/examples/taskhub
PATH="$PWD/.venv/bin:$PATH" python3 -m services.supervisor \
  --repo ~/code/TaskHub \
  --task "$example/task.md" \
  --until 'python3 -m pytest -q' \
  --acceptance "$example/acceptance" \
  --max-steps 100 --max-seconds 1800
```

The [task](task.md) asks Foo to reproduce the defects, repair the service,
add regression tests and commit the work. The six public tests already pass
on the defective baseline. Keep `--acceptance` for this repair so a public
pass alone cannot qualify the commit as tested.

The [acceptance suite](acceptance/test_acceptance.py) uses only the Python
standard library. Each test starts a fresh server on a loopback port and
checks shutdown. The baseline should fail statistics, record updates and
worker recovery while passing the preserved behavior check. The suite checks
observable behavior. Review the submitted tests and repair notes separately.

To run the same checks manually against the current TaskHub working tree,
without launching Foo, start from the Foo AI root:

```sh
checks="$PWD/services/supervisor/examples/taskhub/acceptance"
(cd ~/code/TaskHub && ACCEPTANCE="$checks" sh "$checks/check.sh")
```

Supervisor runs these checks on a clean checkout of the delivered commit.
See [review and replay](../../README.md#review-or-replay) for the saved result.
