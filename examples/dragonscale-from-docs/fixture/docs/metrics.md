# Usage

Only count complete stderr lines of the form "context X · usage total I O"
or "[skill] context X · usage total I O". X is a nonspace context display,
I and O are nonnegative integer input and output counts. An optional suffix
" · cache 80.00%" (any decimal percentage) carries no tokens. A complete line
ends with a newline. Ignore unrelated text and stdout. Count each matching line once, including identical lines.
Retain counts on timeout. With no matching line, tokens is JSON null.

Measure elapsed seconds with a monotonic clock. Report nonnegative
grading_seconds, dispatch_seconds (null for prebuilt) and total_seconds
covering both phases. Include a UTC ISO 8601 timestamp.
