# increment

The only scenario lives at scenarios/increment relative to the project root.
It contains prompt.md and fixture/reference.md. The submission is solution.py
with solve(n) and optionally test_solution.py at the sandbox root.
The caller supplies either an existing submission directory or an executable
that creates one. The outer grader supplies different inputs on each path.
It runs from the project root with Python site packages disabled.
