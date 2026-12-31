# Repair TaskHub

The public tests pass, but users report three defects. Reproduce them against
a running server and repair the service according to `reference.md`.

- Statistics work for a single digit. A comma-separated list can cause HTTP 500.
- Reading a record after updating it can return the previous value.
- An invalid computation stays queued, no failure is logged, and later jobs stall.

Keep the CLI, HTTP API, logging, shutdown behavior and standard-library runtime.
Leave the existing contract tests intact. Add self-contained HTTP regression
tests in `tests/test_repairs.py` using an ephemeral port. Stop every server you
start. Run the full public suite and document the causes, fixes and verification
commands in `REPAIRS.md`. Commit the repairs, tests and notes on the assigned branch.
