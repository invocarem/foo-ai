# DragonScale offline CLI · 1.0

Read [architecture](architecture.md) and [scenario](scenario.md), then
[commands](command-line.md), [workspace](workspace.md) and [dispatch](dispatch.md).
Implement [grading](grading.md), [metrics](metrics.md), [reports](reports.md)
and [reproducibility](reproducibility.md). All examples run from this root.

    python3 -m bench.run --scenario increment --label good --prebuilt examples/good

The four probes pass. The two submitted tests pass on the original. On the
mutant one assertion fails and one test raises TypeError. The suite detects
the mutation, so 80 + 10 + 10 gives 100 and PASS.

    FOO_AI_BIN="$PWD/examples/foo-ai" DEMO_STALL=1 python3 -m bench.run --scenario increment --label interrupted --runner foo-ai --timeout 1

The child writes a correct solution without tests and flushes two usage lines
before sleeping. Keep the logs. Grade the available work for 80 points and FAIL
because of the timeout. Without DEMO_STALL this same solution scores 80 and
passes. See examples/logs for sample files. Timings and timestamps will differ.
