# Rebuild the Foo AI CLI from its specification

Implement Foo AI, a small Python coding agent, from the specification in `docs/`.
Start with an empty project. The finished program is judged only by what it
does: the files it writes, the requests it sends, the text it prints and its
exit codes.

Read `reference.md` first for the scope, then `docs/README.md` for the
specification. Skip features listed outside the graded scope.

- Use Python 3.11 or newer and only the standard library. The grader runs
  `python -m foo_ai` with the project root on `PYTHONPATH`.
- Do not look for, download, or copy an existing Foo AI implementation. Build
  it from these documents.
- Implement only the CLI and its agent logic, including one-shot and interactive
  sessions. Do not build a GUI, desktop app, web interface, notifications or
  phone channel.
- `python3 -m unittest discover -s tests` runs the public examples in `tests/test_contract.py`.
  Passing them is necessary and not sufficient. Add your own tests if you
  want them.
- Use the existing Git branch. Commit your work in meaningful steps and
  leave a clean tree. Keep `docs/`, `skills/`, `reference.md` and
  `tests/test_contract.py` unchanged.

The hidden checks cover the command line, the provider request, the tool
results, the session file, skills, MCP and context maintenance. When finished,
end your response with the exact line

JOB COMPLETE
