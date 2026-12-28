# Rebuild the supervisor's offline delivery verifier

Implement the offline subset of `python3 -m foo_ai.supervisor.verify RUN`
from docs/README.md. Use Python 3.11+, the standard library and Git. The
task already runs inside an isolated sandbox. Use only the supplied
specification and examples. Do not look for an existing implementation.

Create foo_ai/__init__.py, foo_ai/supervisor/__init__.py and
foo_ai/supervisor/verify.py. Keep all runtime code inside foo_ai/.
Do not modify the supplied files. Add your own unittest cases to
tests/test_submission.py. Run python3 -m unittest discover -s tests.
Commit implementation and tests separately on the assigned branch.
Leave a clean tree and finish with JOB COMPLETE on its own line.
