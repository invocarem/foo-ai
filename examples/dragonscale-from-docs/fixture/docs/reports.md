# Run record

report.json contains these fields. Extra fields are permitted.

- label, scenario, seed, timestamp and versions (see reproducibility.md)
- score.total and score.components with numeric probes, tests and mutation
- verdict.result ("PASS" or "FAIL") and verdict.reasons (ordered strings)
- dispatch (same object as dispatch.json, or null for prebuilt)
- tokens (null or an object with integer "in", "out" and "steps")
- timing with the three fields from metrics.md

Write UTF-8 report.md with a Markdown heading, the label, numeric total,
verdict, every reason, and the word TIMEOUT on an interrupted run. Show
token counts or "unavailable". Match report.json and the stdout summary.
