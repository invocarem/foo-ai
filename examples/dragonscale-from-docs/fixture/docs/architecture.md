# Run lifecycle

Validate inputs before writing. Prepare an isolated sandbox, dispatch only
for fresh runs, grade files on disk even after runner failure, then publish
reports. Never import submission code into the CLI process. Use fresh Python
processes for probes and suites, so module caches cannot leak across them.
Treat their output as data. No check should require reading a live provider.
