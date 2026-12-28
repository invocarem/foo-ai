# Scripted Foo AI

FOO_AI_BIN points to the executable. Invoke directly from sandbox/ with
stdin closed, inherited environment, and exactly these arguments in order,
with the final sentence as one argument and PATH the absolute sandbox path.

    --workspace PATH --yes --no-notify --no-show-thinking --no-verbose "Read TASK.md in this directory and follow its instructions. Work in this directory."

Capture stdout and stderr separately as dispatch.stdout.log and
dispatch.stderr.log in the label directory. Write dispatch.json with exit
(integer), timed_out (boolean) and timeout_seconds (configured limit).
On timeout stop the child, keep both partial logs and use exit -1.
A nonzero exit without timeout keeps the child's status. Prebuilt runs
create none of these files.
