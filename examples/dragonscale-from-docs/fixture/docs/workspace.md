# Evidence

Use DRAGONSCALE_RUNS or ./runs. Each label gets its own directory with
sandbox/, report.json and report.md. Resolve paths against the working directory.
Refuse an existing label or any overlap between the prebuilt source and the
label directory, including equality, ancestors, descendants and symlink aliases.
Do not delete, modify or create anything on refusal. Copy prebuilt contents
into sandbox/ without dispatching or modifying the source. For a fresh run
copy the scenario fixture there and copy prompt.md as TASK.md.
