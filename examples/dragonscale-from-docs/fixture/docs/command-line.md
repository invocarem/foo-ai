# python3 -m bench.run

Require --scenario increment, --label NAME and exactly one of --prebuilt DIR
or --runner foo-ai. Accept --seed (integer, default 42) and --timeout (positive
whole seconds, default 3600). A label matches [A-Za-z0-9_-]+. Reject invalid
arguments, missing sources or missing/nonexecutable runners with status 2 and
a diagnostic on stderr. Refuse workspace collisions with status 1.
The CLI runs from the project root. A completed grading run exits 0 even on FAIL. Stdout is one JSON object with
score (number), timed_out (boolean) and defects (list of reason strings).
Keep runner output out of stdout. Extra JSON fields are allowed.
