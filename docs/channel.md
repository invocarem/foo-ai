# Channel

The console program can take its next command from a small service on another
computer, and it posts each turn back, so the phone shows the exchange. The
phone opens that service in Safari. A line sent there waits until the console
program is at the `>` prompt, then runs as if it had been typed. A line typed
at that prompt, and the answer the model writes, are posted to the service and
appear on the page.

The service does not run the agent. It holds text. Three programs meet there.
The page is one client: Send posts a command to the service and does not run
the agent. The console program is the other client: it takes that command when
it is at the `>` prompt, runs it, and posts the turn back. The page reads the
service to show whether the console program is waiting, working, or not
connected. The interactive session is what executes a line, so that process
has to be left running. A one-shot `foo-ai "do the thing"` ignores the channel
and exits when the answer prints.

This is the same shape as a home sync service: one process, a URL, a port, and
a bearer token. A quick tunnel can publish the URL for the phone:

```sh
cloudflared tunnel --url http://127.0.0.1:8765
```

Cloudflare prints an `https://….trycloudflare.com` name. The phone opens that
name. The console program on the same computer uses `http://127.0.0.1:8765`.
A console program on another computer uses the tunnel name, or the Tailscale
address of the computer that runs the service. The quick-tunnel name changes
each time `cloudflared` starts. The token does not.

## The service

```sh
python -m foo_ai.channel
foo-ai-channel --host 127.0.0.1 --port 8765 --file PATH --token TOKEN
```

`foo-ai-channel` is the same command after install. The process listens until
Ctrl-C, which exits 0. It does not take the workspace lock, and it can run
beside a console session.

| Flag | Effect |
| --- | --- |
| `--host` | Bind address. Default `127.0.0.1`. |
| `--port` | Bind port. Default `8765`. `0` asks the operating system for a free port. |
| `--file PATH` | The queue file. Default: `channel.jsonl` in the user's configuration directory, beside the settings file. `FOO_AI_CONFIG_DIR` moves that directory, as it does for the settings file. |
| `--token TOKEN` | The bearer token. When the flag is absent, `FOO_AI_CHANNEL_TOKEN` is used. |

The token is required. A missing token prints `channel has no token` on
standard error and exits 1, before the process listens. A token shorter than
16 characters, or one that contains whitespace, prints
`channel token must be at least 16 characters with no spaces` and exits 1.
A port outside `0..65535` prints `port {port} is outside 0..65535` and exits 1.
A bind that fails prints `cannot listen on {host}:{port}: {error}` and exits 1.
A queue file whose directory cannot be created prints `cannot write {path}: {error}`
and exits 1.

When the listen succeeds, the process prints one line on standard output:

```text
foo-ai-channel: http://127.0.0.1:8765/
```

The host and port are the ones it bound. A host other than `127.0.0.1`,
`localhost`, or `::1` also prints, on standard error, before that line:

```text
warning: {host} serves the channel off the loopback interface, and the token is the only gate
```

The service does not log requests. The token is the gate. The `Host` header is
not checked, so a tunnel can present its own name.

## Running the service

The service runs in a container, the way `lectio-sync` does on this computer, so
Docker's `--restart unless-stopped` starts it again after a reboot and it needs
no unit of its own. `services/channel/Dockerfile` copies the package into a
`python:3.12-alpine` image, which listens on `0.0.0.0` inside the container:
Docker forwards a published port to the container's other interface, so a
process bound to container loopback never accepts the connection.
`scripts/channel-token.sh` prints the token from `[channel] token` in
`cli.local.toml`, so that file stays the one place the token is written.

```sh
docker build -t foo-ai-channel -f services/channel/Dockerfile .
docker rm -f foo-ai-channel
docker run -d --restart unless-stopped \
  --name foo-ai-channel \
  -p 0.0.0.0:8832:8832 \
  -v "$HOME/.config/foo-ai:/data" \
  -e FOO_AI_CONFIG_DIR=/data \
  -e FOO_AI_CHANNEL_TOKEN="$(scripts/channel-token.sh)" \
  --user "$(id -u):$(id -g)" \
  foo-ai-channel
docker logs foo-ai-channel
```

`0.0.0.0:8832` publishes the port on every interface, so another machine on the
LAN reaches `http://<this computer>:8832` too, where the token is the only gate;
the service prints that warning in `docker logs`. `--user` keeps
`channel.jsonl` and its transcript owned by you rather than root, in the mounted
`$HOME/.config/foo-ai`. The token is an environment variable, so
`docker inspect foo-ai-channel` shows it to anyone in the `docker` group, as
`LECTIO_SYNC_TOKEN` is shown for `lectio-sync`. `docker rm -f` removes a
previous container of the same name and leaves the queue file in place.

### Quick tunnel

`cloudflared` stays on the host, as `cloudflared-lectio.service` does. It reads
the published loopback port, not the container's name:

```ini
# /etc/systemd/system/cloudflared-foo.service
[Unit]
Description=Cloudflare tunnel for the Foo AI channel
After=network-online.target docker.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/cloudflared tunnel --url http://127.0.0.1:8832
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now cloudflared-foo
journalctl -u cloudflared-foo -n 50 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com'
```

The tunnel name changes each time `cloudflared` starts, so read it again after a
reboot. The token does not change. The phone opens that name, and the console
program on this computer takes it too, or `http://127.0.0.1:8832` instead:

```sh
python -m foo_ai --config cli.local.toml --channel https://….trycloudflare.com
```

### Without Docker

`scripts/serve-channel.sh` runs the same service from this directory on
`127.0.0.1:8832`, for a machine without Docker. `CHANNEL_PORT` moves the port,
and the module's own default is 8765.

```sh
scripts/serve-channel.sh
```

## The queue

The queue file is UTF-8 JSONL. Each line is one object, `{"text": "<command>"}`.
A missing file is an empty queue. The service creates the file's directory on
startup and writes the file, private to the user where the platform has file
modes, by replacing a temporary file in that directory. A line that is not a
JSON object with a string `text` is ignored and left out of the next write.

The page does not show this queue. It shows the transcript below. A line stays
until a `GET /next` takes it.
The take removes the line before the response is finished. Two console
programs polling the same service share one queue: the first take gets the
line. A line taken and then lost, because the process died before the console
program ran it, is gone. A service restart keeps the lines still in the file.

The text is stripped. It must be non-empty and at most 16384 characters. The
request body must be at most 65536 bytes.

## The transcript

The transcript file sits beside the queue file. A queue named `channel.jsonl`
keeps its transcript in `channel-log.jsonl` in the same directory. Each line
is one object:

```json
{"id": 1, "role": "user", "text": "hi"}
{"id": 2, "role": "assistant", "text": "Hello."}
```

`role` is `user`, `assistant`, or `error`. `id` starts at 1 and increases by
one. A missing file is an empty transcript. The same private, atomic replace
used for the queue writes this file. A line that is not a JSON object with an
integer `id`, a known `role`, and a string `text` is ignored and left out of
the next write. The file keeps the newest 200 entries.

The console program posts a `user` line when a prompt is about to run, an
`assistant` line with the answer text once the turn finishes, and an `error`
line when the turn fails. Tool traces and reasoning stay on the console. A
local command such as `/jobs`, `/reset`, or `/exit` is not posted. A post that
fails prints the same `channel failed:` line as a poll and does not fail the
turn.

## The HTTP API

`GET /` is the phone page. It needs no token. The page is a chat: a transcript
region, `id="log"`, and one form at the bottom. The form has a password field
named `token`, a command field named `text` whose placeholder is `the next
prompt`, and a button labelled `Send`. The form posts to `/` as
`application/x-www-form-urlencoded`. `GET /?sent=1` shows the sentence `Sent.`
above the form. No other query shows that sentence.

The token field stays visible until a transcript request succeeds. A `Token`
button shows it again. The page script keeps the token in `localStorage`
under `foo-ai-channel-token` and asks `GET /log?since=<id>` and `GET /presence`
every 2 seconds. Each new entry is added to the transcript region. A user
line is marked `You`, an assistant line is marked `Foo`, and an error line
is marked `Error`. Enter sends the command. Shift+Enter inserts a newline.
The token is not written into the page.

The status line, `id="status"`, says which console program the service has
heard from:

| Service report | Status line |
| --- | --- |
| `offline`, nothing queued | `Foo is not connected.` |
| `idle`, nothing queued | `Foo is waiting.` |
| `busy`, nothing queued | `Foo is working.` |
| Any state, one command queued | The same sentence, then `1 command is on the server.` |
| Any state, more than one queued | The same sentence, then `N commands are on the server.` |

A send from the page script shows `Sent.` above the form. That sentence means
the service stored the command. It does not mean the console program has
taken it.

`POST /` appends one command.

| Body | Token | Success |
| --- | --- | --- |
| `Content-Type: application/json`, `{"text": "summarize the parser"}` | `Authorization: Bearer <token>` | `200` and `{"ok": true}` |
| A form with `token` and `text` | The `token` field | `303` to `/?sent=1` |

The JSON success is `Content-Type: application/json`. The form success carries
`Location: /?sent=1`. A form that fails answers with the page again, the error
sentence in a paragraph, and the command field refilled. The token is not
written into the page.

`GET /next` is the console program. It requires the bearer token. `wait` is
the number of seconds to hold an empty queue. A missing `wait` is 25. `wait`
must be an integer from 0 to 25.

| Queue | Answer |
| --- | --- |
| A line is waiting, or one arrives while the handler waits | `200` and `{"text": "<command>"}`. The line is removed. |
| Still empty when the wait ends | `204` and an empty body. |

A second `GET /next` blocked on an empty queue is woken by the append. It
takes the next line, or waits out what remains of its own wait.

`POST /log` appends one transcript entry. The body is JSON,
`{"role": "user", "text": "hi"}`, and the bearer token is required. Success is
`200` and `{"ok": true, "id": 1}`. `role` must be `user`, `assistant`, or
`error`. The text follows the same empty, length, and size rules as a command.

`GET /log` returns the entries whose `id` is greater than `since`. A missing
`since` is 0. The body is `{"entries": [{"id": 1, "role": "user", "text": "hi"}]}`.
`since` must be an integer from 0 up.

`GET /presence` reports the console program. The bearer token is required.
The body is `{"state": "offline", "queued": 0}`. `state` is `offline`,
`idle`, or `busy`. `queued` is how many commands are still in the queue.
`offline` is the state when the service has not heard from a console program
in the last 6 seconds. `GET /next` counts as `idle` for its `wait` plus those
6 seconds, because the program is at the prompt for the whole poll. A poll
that takes a command does not by itself mean the program is working.

`POST /presence` sets that state. The body is JSON, `{"state": "busy"}` or
`{"state": "idle"}`, and the bearer token is required. Success is `200` and
`{"ok": true}`. The state lasts 6 seconds from that post, or until a later
poll or post replaces it.

Any other path answers `404` and `{"error": "not found"}`.

| Failure | Status | Body |
| --- | --- | --- |
| Missing or wrong token | 401 | `{"error": "unauthorized"}` |
| Empty command | 400 | `{"error": "the prompt is empty"}` |
| Command longer than 16384 characters | 400 | `{"error": "the prompt is too long"}` |
| `text` that is not a string | 400 | `{"error": "text must be a string"}` |
| `role` that is not `user`, `assistant`, or `error` | 400 | `{"error": "role must be user, assistant, or error"}` |
| `state` that is not `idle` or `busy` | 400 | `{"error": "state must be idle or busy"}` |
| A body that is not a JSON object or a form | 400 | `{"error": "expected a JSON object or a form"}` |
| `since` that is not an integer from 0 up | 400 | `{"error": "since must be an integer from 0 up"}` |
| A body larger than 65536 bytes | 400 | `{"error": "the body is too large"}` |
| `wait` that is not an integer from 0 to 25 | 400 | `{"error": "wait must be an integer from 0 to 25"}` |

A form failure uses the same sentence in the page, with the status from the
table. A JSON failure is `Content-Type: application/json`. The token is
compared in constant time for equal lengths. A redirect is not followed by
the console program: the token would be sent to the new address, and the
failure names the status code.

## The console program

`--channel URL` turns the channel on for an interactive run. The URL must use
`http` or `https` and must name a host. It must not carry a user or a password.
The token is resolved in this order: `--channel-token`, then
`FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in the settings file `--config`
names. Without `--config`, that file is the one in the user's configuration
directory, the same file as `[cli]` and `[notify]`.

```toml
[channel]
token = "a-token-of-sixteen"
```

Only a string of at least 16 characters with no whitespace counts. Any other
value counts as empty, so a hand-edited file never stops a launch. The program
reads `token` and does not write the table. The URL is the flag, because a
quick-tunnel name changes and the token does not. The desktop page does not
read or write `[channel]`.

A URL that fails the check prints `channel url must start with http:// or https://`
on standard error, and the run continues with the channel off. A run with no
token from any of the three places prints `channel has no token` and continues
with the channel off. Both lines are printed before the MCP servers start. A
settings file that cannot be parsed still prints its own error once; the flag
and the environment variable can still supply the token. A one-shot run does
not read the channel, does not check the URL or the token, and prints neither
line.

At the `>` prompt the program waits for a typed line and for the service.
A typed line that is already waiting runs first. Otherwise it calls
`GET /next?wait=1`. A line the service returns is written after the prompt,
including a final newline, and then run. A typed line that arrives while that
call is in flight runs instead, and the service line is held for the next
prompt, where it runs before a newer typed line. The service is not asked
during a request, an approval, or a question, so a command posted then stays
in the queue until the prompt returns. For that whole turn the program posts
`{"state": "busy"}` at once and again every 2 seconds. A post that fails
prints the same `channel failed:` line as a poll and does not fail the turn.
When the prompt returns, the next `GET /next` replaces `busy` with `idle`.

A line from the service is one command. Slash commands work as they do when
typed, including `/exit`. An empty line is ignored. A command may contain
newlines; `ask` receives the whole text.

When standard input is not a terminal, the prompt does not read it, and end of
file on standard input does not exit. The service is the only source of
commands, and `/exit` on the channel is what ends the session. Ctrl-C at the
prompt still exits 0.

A poll that fails prints one line on standard error and keeps the prompt:

| Failure | Line |
| --- | --- |
| HTTP status, including a redirect | `channel failed: HTTP <code>` |
| The connection, the timeout, or any other socket error | `channel failed: the channel server did not answer` |
| A `200` body that is not a JSON object with a string `text` | `channel failed` |
| Any other error from the poll | `channel failed` |

The line is printed once, and again only after a later poll has succeeded and
a new failure happens. After a failure the prompt waits up to 3 seconds before
the next poll, and a typed line during that wait still runs. A `204` is an
empty queue, not a failure. The error line does not contain the token or the
URL. A failure does not end the session and does not change the exit code.
