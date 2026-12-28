# Independent score and verdict

Each of 0, 1, -1 and the seed is a separate probe, even for repeated inputs.
Award 20 points for an integer result equal to input + 1. A missing file,
import failure, exception, wrong type (including bool) or timeout earns zero
for that probe. Give each process at most 3 seconds.

Run test_solution.py with standard unittest discovery in the submission. Award
10 points only for at least one test and a clean pass of every test. Missing,
empty, skipped, broken and failing suites earn zero. In a fresh temporary
copy replace solution.py entirely with this mutant, ignoring cached bytecode.

    def solve(n):
        return None

Award 10 more only if the original suite earned 10, the mutant ran exactly
the same test IDs and at least one test failed by assertion. Other tests can
raise errors alongside the assertion. An error alone earns nothing. Never
leave the mutant in the sandbox. Bound each suite to 3 seconds.

Sum the components. Append these reasons in order when applicable.

1. "zero" if the probe at 0 failed.
2. "score" if total is below 80.
3. "timeout" on timeout, otherwise "runner" on nonzero dispatch exit.

PASS iff reasons is empty. A solution can score 100 and fail on dispatch.
