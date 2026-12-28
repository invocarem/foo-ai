# Rebuild the DragonScale benchmark CLI

Build the offline v1 subset described in reference.md and docs/README.md.
Work only from these files. Do not search for or copy an installed or existing
benchmark. Use Python 3.11+ and the standard library. Keep supplied files
unchanged. Create bench/__init__.py, bench/run.py and any supporting modules
under bench/. Add tests/test_submission.py with your own unittest tests.

Run python3 -m unittest discover -s tests and try both CLI paths. Verify a
failure as well as a success. Use the assigned Git branch, commit in at least two meaningful
steps and leave a clean tree. Do not commit generated runs. When verified,
end your answer with JOB COMPLETE on its own line.
