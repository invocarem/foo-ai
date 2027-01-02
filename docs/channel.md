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
it is at the `>` prompt, runs it, and posts the turn back. The desktop page can
be a client in the same way, taking the command while it is idle. A question
from the `ask` tool is held the same way, so the answer can come from the phone
instead of the terminal. The page reads
the service to show whether the console program is waiting, working, or not
connected. The interactive session is what executes a line, so that process
has to be left running. A one-shot `foo-ai "do the thing"` ignores the channel
and exits when the answer prints.

One service can hold several console programs, one per repository or one per
computer. Each takes a name from the service's pool when it starts, and the
page lists those names and sends a command to the one you pick. A client id,
kept in `.foo-ai/channel-id` under the workspace, owns the name: the same
workspace gets the same name back after a restart, and no other client can
answer to it. A name is not handed out again until the program that holds it
gives it back, or stops answering for 6 seconds. A service started with
`--slots 5` holds five.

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
python -m foo_ai.channel --host 127.0.0.1 --port 8765 --file PATH --token TOKEN
```

Run this from a source checkout or use the Docker image. The process listens until
Ctrl-C, which exits 0. It does not take the workspace lock, and it can run
beside a console session.

| Flag | Effect |
| --- | --- |
| `--host` | Bind address. Default `127.0.0.1`. |
| `--port` | Bind port. Default `8765`. `0` asks the operating system for a free port. |
| `--file PATH` | The queue file. Default: `channel.jsonl` in the user's configuration directory, beside the settings file. `FOO_AI_CONFIG_DIR` moves that directory, as it does for the settings file. |
| `--token TOKEN` | The bearer token. When the flag is absent, `FOO_AI_CHANNEL_TOKEN` is used. |
| `--slots COUNT` | How many console programs may hold a name at once. Default `1`. |

The token is required. A missing token prints `channel has no token` on
standard error and exits 1, before the process listens. A token shorter than
16 characters, or one that contains whitespace, prints
`channel token must be at least 16 characters with no spaces` and exits 1.
A port outside `0..65535` prints `port {port} is outside 0..65535` and exits 1.
A bind that fails prints `cannot listen on {host}:{port}: {error}` and exits 1.
A queue file whose directory cannot be created prints `cannot write {path}: {error}`
and exits 1. A slot count below 1 prints `slots must be a positive integer` and
exits 1.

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
`scripts/run-channel-container.sh` builds the image, replaces the container, and
prints its first log lines:

```sh
scripts/run-channel-container.sh
```

| Variable | Default | Role |
| --- | --- | --- |
| `CHANNEL_SLOTS` | `10` | how many names the service hands out |
| `CHANNEL_PORT` | `8832` | the port inside the container and on the host |
| `CHANNEL_PUBLISH` | `0.0.0.0` | the host address the port is published on |
| `CHANNEL_CONFIG_DIR` | `$HOME/.config/foo-ai` | mounted at `/data`, holding the queue and transcript |
| `CHANNEL_IMAGE` | `foo-ai-channel` | image tag |
| `CHANNEL_CONTAINER` | `foo-ai-channel` | container name |

`0.0.0.0:8832` publishes the port on every interface, so another machine on the
LAN reaches `http://<this computer>:8832` too, where the token is the only gate;
the service prints that warning in `docker logs`. `CHANNEL_PUBLISH=100.81.36.38`
publishes on the tailnet address alone, which keeps the LAN out, and the host
port is then not on loopback, so the tunnel's `ExecStart` has to name that same
address. The token is an environment variable, so `docker inspect foo-ai-channel`
shows it to anyone in the `docker` group, as `LECTIO_SYNC_TOKEN` is shown for
`lectio-sync`. Replacing the container leaves the queue file in place.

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
and the module's own default is 8765. Flags after the script reach
`foo_ai.channel`, so `scripts/serve-channel.sh --slots 5` holds five names.

```sh
scripts/serve-channel.sh
```

## The queue

The queue file is UTF-8 JSONL. Each line is one object,
`{"text": "<command>", "to": "<name>"}`. A missing file is an empty queue. The
service creates the file's directory on startup and writes the file, private to
the user where the platform has file modes, by replacing a temporary file in
that directory. A line that is not a JSON object with a string `text` is
ignored and left out of the next write. `to` names the console program the line
is for; a line with no `to`, or an empty one, is for whichever program asks
first.

Beside the queue, `channel-names.json` keeps the id-to-name map: one object,
`{"<client id>": "<name>"}`, written the same private, atomic way. It holds the
newest 200 ids, and a line that is not a string name from `1` to the slot count
is ignored. A service restart reads it, so each workspace gets its name back.

The page does not show this queue. It shows the transcript below. A line stays
until a `GET /next` for its name, or for no name, takes it.
The take removes the line before the response is finished. Two programs with
different names each take only their own lines and the lines for nobody; the
first take of one line wins, so two programs polling with the same name still
share it. A line taken and then lost, because the process died before the
console program ran it, is gone. A service restart keeps the lines still in the
file, including lines whose name is not held at the moment.

The text is stripped. It must be non-empty and at most 16384 characters. `to`
is at most 32 characters. The request body must be at most 65536 bytes.

## The transcript

The transcript file sits beside the queue file. A queue named `channel.jsonl`
keeps its transcript in `channel-log.jsonl` in the same directory. Each line
is one object:

```json
{"id": 1, "role": "user", "text": "hi", "name": "1"}
{"id": 2, "role": "assistant", "text": "Hello.", "name": "1"}
```

`role` is `user`, `assistant`, or `error`. `id` starts at 1 and increases by
one. A missing file is an empty transcript. The same private, atomic replace
used for the queue writes this file. A line that is not a JSON object with an
integer `id`, a known `role`, a string `text`, and a string `name` when it is
there is ignored and left out of the next write. The file keeps the newest 200
entries.

The console program posts a `user` line when a prompt is about to run, an
`assistant` line with the answer text once the turn finishes, and an `error`
line when the turn fails, each with the name it holds. A program without a name
posts no `name`, and the page shows those entries under `client (no name)`.
Tool traces and reasoning stay on the console. A local command posts its line
and reply too, as on the desktop page, so `/pwd`, `/status`, `/help`, `/reset`,
`/jobs`, and `/stop` answer on the phone. `/exit` is not posted: the session ends and
gives the name back. `/resume` runs a turn the way a skill does, so its line and
the answer are both posted. A post that fails prints the same `channel failed:`
line as a poll and does not fail the turn.

## The HTTP API

`GET /` is the phone page. It needs no token. The page is a chat: a transcript
region, `id="log"`, and one form at the bottom. The form has a password field
named `token`, a select named `to`, a command field named `text` whose
placeholder is `the next prompt`, and a button labelled `Send`. The form posts
to `/` as `application/x-www-form-urlencoded`. `GET /?sent=1` shows the sentence
`Sent.` above the form. No other query shows that sentence.

The token field stays visible until a transcript request succeeds. A `Token`
button shows it again. The page script keeps the token in `localStorage`
under `foo-ai-channel-token` and asks `GET /log?since=<id>` and `GET /presence`
every 2 seconds. Each new entry whose `name` is the selected one is added to the
transcript region. A user line is marked `You`, an assistant line is marked
`Foo`, and an error line is marked `Error`. Enter sends the command.
Shift+Enter inserts a newline. The token is not written into the page.

The select lists the names `GET /presence` reports, as `2 · repo-c@latitude`,
then an `any client` entry whose value is empty. A name in `waiting` is marked
`2 · repo-c@latitude · needs you`, so a blocked program is visible before you
open the menu. The selected name is kept in the page and sent as `to`; changing
it clears the transcript region and asks for the entries again. A name the
service stops reporting drops out, and the page falls back to the first name it
still has, or to `any client`.

The status line, `id="status"`, says what the selected name is doing:

| Service report for the name | Status line |
| --- | --- |
| Not listed | `Foo is not connected.` |
| `idle`, nothing queued | `Foo is waiting.` |
| `busy`, nothing queued | `Foo is working.` |
| `waiting`, nothing queued | `Foo needs you.` |
| Any state, one command queued | The same sentence, then `1 command is on the server.` |
| Any state, more than one queued | The same sentence, then `N commands are on the server.` |

The count is the commands the name would take: the lines addressed to it and
the lines addressed to nobody. With `any client` selected the line speaks for
the anonymous client, so it says `Foo is not connected.` unless a program
without a name is connected.

A question from the `ask` tool opens a card, `id="ask"`, above the form. It
holds one block per question: the header, the question, the options with their
descriptions, and a line for your own answer. `Send answer` posts the picks and
`Dismiss` posts none, which tells the model to decide nothing and wait. A
single-choice question takes one radio button and `pick any` takes checkboxes;
a line you type replaces the pick there and is added to the checks. A question
the phone has answered, and the session has not taken yet, reads `Answered.
Waiting for Foo to take it.`, and the card goes when the session takes it or
asks something else. The card is redrawn only when the questions change, and
not while one of its fields has focus, so a poll cannot wipe a half-typed
answer.

An assistant line is drawn as markdown: headings, bullet and numbered lists,
tables, fenced code, quotes, and a rule, with `**bold**`, `*italic*`, `~~struck~~`,
`` `code` ``, and `[text](url)` inside them. A table scrolls sideways when it is
wider than the phone. Only `http`, `https`, and `mailto` links are made, and the
text is added to the page as text rather than as HTML, so an answer that holds
`<script>` shows that word and runs nothing. A user line and an error line stay
plain.

A send from the page script shows `Sent.` above the form. That sentence means
the service stored the command. It does not mean the console program has
taken it.

`POST /` appends one command.

| Body | Token | Success |
| --- | --- | --- |
| `Content-Type: application/json`, `{"text": "summarize the parser", "to": "2"}` | `Authorization: Bearer <token>` | `200` and `{"ok": true}` |
| A form with `token`, `text`, and `to` | The `token` field | `303` to `/?sent=1` |

`to` is optional and names the console program the command is for; without it
the command is for whoever asks first. A command for a name nobody holds stays
in the queue.

The JSON success is `Content-Type: application/json`. The form success carries
`Location: /?sent=1`. A form that fails answers with the page again, the error
sentence in a paragraph, and the command field refilled. The token is not
written into the page.

`POST /connect` takes a name. The body is JSON,
`{"id": "<client id>", "label": "repo-a@latitude"}`, and the bearer token is
required. `id` is required, 1 to 64 characters with no whitespace, and it is
what owns the name; `label` is optional, is cut to 64 characters, and is only
what the page shows. Success is `200` and
`{"name": "1", "label": "repo-a@latitude"}`: the name this id had before when
that name is free, and otherwise the lowest free name from `1` to the slot
count, held for 30 seconds or until the program's first poll or presence post
takes over the 6-second lease. When every name is held the answer is `409` and
`{"error": "no free name"}`.

`POST /release` gives a name back. The body is JSON,
`{"name": "1", "id": "<client id>"}`, and the bearer token is required. Success
is `200` and `{"ok": true}`. A name that is not held answers `400` and
`{"error": "name is not connected"}`, and a name another client holds answers
`409` and `{"error": "name is held by another client"}`.

`POST /update` points a held name at another identity, which is what a desktop
page does when it switches workspace. The body is JSON,
`{"name": "1", "id": "<client id>", "new_id": "<client id>", "label":
"repo-b@latitude"}`, and the bearer token is required. `id` is the client that
holds the name now and is what authorises the change; `new_id` is the client
that holds it afterwards; `label` is optional and replaces the one the page
shows. The name is never freed, so the page keeps listing it and no other
program can take the slot in between. The new id remembers the name, so a later
launch of that workspace gets it back, and the old id keeps its own memory of
it. Success is `200` and `{"ok": true, "name": "1"}`. A name nobody holds
answers `400` and `{"error": "name is not connected"}`, and a name another
client holds answers `409` and `{"error": "name is held by another client"}`.

`GET /next` is the console program. It requires the bearer token. `wait` is
the number of seconds to hold an empty queue. A missing `wait` is 25. `wait`
must be an integer from 0 to 25. `name` is the client name; without it the call
speaks for the anonymous client and takes only the lines addressed to nobody.
`id` is the client id, and a named call needs it. A name another client holds
answers `409` and `{"error": "name is held by another client"}`. `label` is
optional and replaces the label the service holds for that name. A name that is
neither empty nor a slot of this service answers `400` and
`{"error": "name must be a slot"}`.

| Queue | Answer |
| --- | --- |
| A line for the name, a line for nobody, or one that arrives while the handler waits | `200` and `{"text": "<command>"}`. The line is removed. |
| Nothing for the name when the wait ends | `204` and an empty body. |

A second `GET /next` blocked on an empty queue is woken by the append. It
takes the next line that matches its name, or waits out what remains of its own
wait.

`POST /log` appends one transcript entry. The body is JSON,
`{"role": "user", "text": "hi", "name": "1"}`, and the bearer token is
required. Success is `200` and `{"ok": true, "id": 1}`. `role` must be `user`,
`assistant`, or `error`. `name` is optional. The text follows the same empty,
length, and size rules as a command.

`GET /log` returns the entries whose `id` is greater than `since`. A missing
`since` is 0. The body is
`{"entries": [{"id": 1, "role": "user", "text": "hi", "name": "1"}]}`.
`since` must be an integer from 0 up.

`GET /presence` reports the names the service hears from. The bearer token is
required. The body is:

```json
{"clients": [{"name": "1", "label": "repo-a@latitude", "state": "idle", "queued": 0}], "queued": 0}
```

`clients` lists the names with a live lease, slots first and in numeric order,
then the anonymous name. `state` is `idle`, `busy`, or `waiting`; a name with no
live lease is not listed, and the page calls that `not connected`. `queued` on a
client is how many commands that name would take, and the top-level `queued` is
every command in the queue. A name drops out when the service has not heard from
it in the last 6 seconds. `GET /next` counts as `idle` for its `wait` plus those
6 seconds, because the program is at the prompt for the whole poll. A poll that
takes a command does not by itself mean the program is working.

`POST /presence` sets a state. The body is JSON,
`{"state": "busy", "name": "1", "id": "<client id>"}`, `{"state": "idle", ...}`,
or `{"state": "waiting", ...}`, and the bearer token is required. `name` is
optional, and a body without one speaks for the anonymous client; a named body
needs the `id` that owns the name, and a name another client holds answers `409`
and `{"error": "name is held by another client"}`. `label` is optional and
replaces the label `POST /connect` gave, so a program's heartbeat restores the
name the page shows after the service restarts. Success is `200` and
`{"ok": true}`. The state lasts 6 seconds from that post, or until a later poll
or post replaces it. A name that is neither empty nor a slot of this service
answers `400` and `{"error": "name must be a slot"}`.

`POST /ask` publishes the question a session is blocked on. The body is JSON,
`{"name": "1", "id": "<client id>", "questions": [...]}`, and the bearer token
is required. Each question is an object with `id`, `header`, `question`,
`options`, and `multiSelect`; `options` is one to four objects with a `label`
and an optional `description`, and there are at most three questions. `name` and
`id` follow the rules of `POST /presence`, and the post notes the name as
`waiting`, so the page says `Foo needs you.` while the turn waits. An empty
`questions` list says nothing is waiting any more and drops the question.
Success is `200` and `{"ok": true}`.

`GET /ask?name=1` is what the page draws. The bearer token is required. Before
the phone answers the body is `{"questions": [...], "answers": null}`; after, it
is the same questions with `{"id": "q1", "selected": ["httpx"]}` in `answers`. A
name with no question answers `204` and an empty body. The read does not take
the question, so a poll cannot steal it from the session.

`POST /answer` is the phone's answer. The body is JSON,
`{"name": "1", "answers": [{"id": "q1", "selected": ["httpx"]}]}`, and the bearer
token is required. An empty `answers` list is a dismissal. A name with no
question answers `409` and `{"error": "no question is waiting"}`. Success is
`200` and `{"ok": true}`. A second answer replaces the first, because the
session has not taken it yet.

`GET /answer?name=1&wait=N` is the session taking the answer. The bearer token
is required, and `wait` follows the same rule as `GET /next`: a missing value is
25, and the value must be an integer from 0 to 25. The answer is
`{"answers": [...]}`, and taking it removes the question, so the page's card
goes. A wait that ends with nothing answers `204` and an empty body. The
question is held in memory, so a service restart drops it, and `POST /release`
drops it with the name.

Any other path answers `404` and `{"error": "not found"}`.

| Failure | Status | Body |
| --- | --- | --- |
| Missing or wrong token | 401 | `{"error": "unauthorized"}` |
| Empty command | 400 | `{"error": "the prompt is empty"}` |
| Command longer than 16384 characters | 400 | `{"error": "the prompt is too long"}` |
| `text` that is not a string | 400 | `{"error": "text must be a string"}` |
| `to` that is not a string | 400 | `{"error": "to must be a string"}` |
| `to` longer than 32 characters | 400 | `{"error": "to must be a slot"}` |
| `role` that is not `user`, `assistant`, or `error` | 400 | `{"error": "role must be user, assistant, or error"}` |
| `state` that is not `idle`, `busy`, or `waiting` | 400 | `{"error": "state must be idle, busy, or waiting"}` |
| A body that is not a JSON object or a form | 400 | `{"error": "expected a JSON object or a form"}` |
| `since` that is not an integer from 0 up | 400 | `{"error": "since must be an integer from 0 up"}` |
| A body larger than 65536 bytes | 400 | `{"error": "the body is too large"}` |
| `wait` that is not an integer from 0 to 25 | 400 | `{"error": "wait must be an integer from 0 to 25"}` |
| `name` that is neither empty nor a slot | 400 | `{"error": "name must be a slot"}` |
| `name` that is not a string | 400 | `{"error": "name must be a string"}` |
| `id` that is not a string | 400 | `{"error": "id must be a string"}` |
| `id` that is empty, longer than 64 characters, or holds whitespace | 400 | `{"error": "id must be 1 to 64 characters with no spaces"}` |
| A name another client holds | 409 | `{"error": "name is held by another client"}` |
| `label` that is not a string | 400 | `{"error": "label must be a string"}` |
| `POST /connect` with every name held | 409 | `{"error": "no free name"}` |
| `POST /release` of a name that is not held | 400 | `{"error": "name is not connected"}` |
| `POST /update` of a name that is not held | 400 | `{"error": "name is not connected"}` |
| `new_id` that is missing, empty, or not a client id | 400 | `{"error": "new_id must be a client id"}` |
| `questions` that is not a list, or more than three | 400 | `{"error": "questions must be a list of at most 3 objects"}` |
| A question that is not an object, or has no `id` | 400 | `{"error": "each question needs an id"}` |
| A question with no `header` or no `question` | 400 | `{"error": "each question needs a header and a question"}` |
| A question with no option, or more than four | 400 | `{"error": "each question needs 1 to 4 options"}` |
| An option with no `label` | 400 | `{"error": "each option needs a label"}` |
| `answers` that is not a list | 400 | `{"error": "answers must be a list"}` |
| An answer that is not an id and a `selected` list | 400 | `{"error": "each answer needs an id and a selected list"}` |
| `POST /answer` for a name with no question | 409 | `{"error": "no question is waiting"}` |

A form failure uses the same sentence in the page, with the status from the
table. A JSON failure is `Content-Type: application/json`. The token is
compared in constant time for equal lengths. A redirect is not followed by
the console program: the token would be sent to the new address, and the
failure names the status code.

## The console program

`--channel URL` turns the channel on for an interactive run, and `[channel] url`
in the settings file stands in when the flag is left off, so
`foo-ai --config cli.local.toml` joins the service that table names. A named
flag wins for that run. The URL must use `http` or `https` and must name a host.
It must not carry a user or a password. The token is resolved in this order:
`--channel-token`, then `FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in the
settings file `--config` names. Without `--config`, the CLI reads `cli/cli.local.toml` under the
user's configuration directory, the same file as `[cli]` and `[notify]`.

```toml
[channel]
url = "http://127.0.0.1:8832"
token = "a-token-of-sixteen"
```

Only a string of at least 16 characters with no whitespace counts as a token.
Any other value counts as empty, so a hand-edited file never stops a launch. An
empty `url`, or one of spaces, counts as absent and leaves the channel off
without a line. The program reads `url` and `token` and does not write the
table. The desktop page reads the same table, saves `url` there when it joins a
service, and is described under [The desktop page](#the-desktop-page). Because
the page saves what it joins, a console launch without `--channel` follows that
saved url too.

The name always comes from the service: a slot from `1` to the slot count,
handed out by `POST /connect`. The program sends the id it keeps in
`.foo-ai/channel-id`, made on the first run, and the workspace folder and this
computer as its label, then prints `channel name: 1` on standard error; that
name is then on every poll, presence post, and transcript entry. A name another
client holds answers `409`, and the program asks for a name again, prints the
new one, and retries. A service with every slot held prints
`channel failed: no free name` and the run continues with the channel off.

A URL that fails the check prints `channel url must start with http:// or https://`
on standard error, and the run continues with the channel off. A run with no
url from the flag or the table prints nothing and stays off. A run with no
token from any of the three places prints `channel has no token` and continues
with the channel off. Those lines are printed before the MCP servers start. A
settings file that cannot be parsed still prints its own error once; the flag
can still supply the url, and the flag and the environment variable can still
supply the token. A one-shot run does not read the channel, does not check the
URL or the token, and prints none of those lines.

At the `>` prompt the program waits for a typed line and for the service.
A typed line that is already waiting runs first. Otherwise it calls
`GET /next?wait=1&name=1`. A line the service returns is written after the
prompt, including a final newline, and then run. A typed line that arrives while
that call is in flight runs instead, and the service line is held for the next
prompt, where it runs before a newer typed line. The service is not asked
during a request, an approval, or a question, so a command posted then stays
in the queue until the prompt returns. For that whole turn the program posts
`{"state": "busy", "name": "1"}` at once and again every 2 seconds. A post that
fails prints the same `channel failed:` line as a poll and does not fail the
turn. When the prompt returns, the next `GET /next` replaces `busy` with
`idle`.

When the program is about to show an approval bar or an `ask` question, it posts
`{"state": "waiting", "name": "1"}` instead, and its 2-second beat keeps posting
`waiting`, so the page says `Foo needs you.` for that name while the turn is
blocked. The answer returns the state to `busy`. A turn that waits for a typed
line is not `waiting`; that is `idle`.

An `ask` question goes to the service as well as to the terminal. The program
publishes it with `POST /ask`, prints the same numbered choices, and adds
`Answer on the phone, or ` before the prompt. The first answer wins: a phone
answer covers every question at once and prints `answered on the phone`, and a
typed line answers the question the prompt is showing, as it always has. The
program then clears the question with `POST /ask` and an empty list, so the
page's card goes, and no card is left behind when the terminal answered.
A publish the service refuses leaves the prompt as it was, so a service that is
down does not take the question away from the terminal. A session fed by a pipe
has no terminal to type at, so there the phone is the only answer, and the tool
does not fall back to the assumption sentence. See [Tools](tools.md).

When the session ends — `/exit`, end of file on a terminal, or Ctrl-C at the
prompt — the program calls `POST /release` once, so the name is free at once. A
release that fails prints the same `channel failed:` line and does not change
the exit code. A program that dies without releasing frees its name when the
6-second lease runs out.

A line from the service is one command. Slash commands work as they do when
typed, including `/exit`. An empty line is ignored. A command may contain
newlines; `ask` receives the whole text.

Standard input is read whether or not it is a terminal, so a run fed by a pipe
or a file runs those lines too. End of file on a terminal — Ctrl-D — exits as it
always has. End of file on a pipe or a file only stops the keyboard: the run
keeps serving the channel until `/exit` arrives on it or Ctrl-C is pressed, so
`printf 'run the tests\n' | foo-ai --channel …` runs that line and then stays
connected.

One thread reads standard input for the whole run, and every prompt that needs a
line asks that thread instead of the stream: the approval bar `[y/N/a] ` and a
typed answer to an `ask` question whose publish the service refused included. A
second reader would wait on the lock the first one holds for as long as its read
blocks, and Ctrl-C cannot break that wait, so the session would hang with no way
back to the prompt.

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

## Two agents on one repository

A workspace holds one session, console program or page, so two agents on one
repository are two folders:

```sh
git worktree add ../repo-review -b review
# The provider file stays in the original checkout.
cd ../repo-review && foo-ai --launch ../repo/foo-ai.toml --config ../repo/cli.local.toml
```

Each worktree has its own transcript, lock, client id, and channel name, so the
phone lists both and a command sent to one runs there only. Git will not check
out one branch in two worktrees, so each agent works on its own branch.

### The desktop page

`python -m foo_ai.gui --channel URL` joins the service as a client too, and the
Channel block in the page's settings does the same while it runs. The token is
`--channel-token`, then `FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in the
settings file, and the page saves the url as `[channel] url`, so a launch with
no flag joins the service it used last. A packaged window passes no flags, so
the saved url is how it joins.

The block's **token** field writes `[channel] token`, so a window that passes no
flags can still be given the token: type it, press `Connect`, and the url and the
token are both in the file, so the next launch joins with them. The field is
write-only — the page never reads the value back, and `GET /api/state` says only
whether the settings file holds one, as `token_set`. A blank field keeps the
stored token. `clear the stored token` removes it and leaves the service, because
that token is what joined it. A token shorter than 16 characters, or one with a
space inside it, is refused before anything is joined or written; whitespace
around a pasted token is trimmed.

A joined page takes a name from the pool and posts its label, exactly as the
console program does, so the phone's `To` menu lists it beside the terminal
sessions. It polls only while the session is idle: a command that arrives
during a request waits on the service, and one taken as a request starts is
held and run at the next idle turn. The command runs as if it had been typed on
the page, so the transcript shows it and the turn is posted back. A local
command posts its line and reply too, so `/pwd`, `/status`, `/help`, `/reset`,
`/jobs`, and `/stop` answer on the phone.

A workspace switch moves the identity, not the name: the page keeps the name
the phone already lists and gives it this folder's label and
`.foo-ai/channel-id` with `POST /update`, so no slot is ever freed and the
phone never loses the session. A service that has forgotten the name, as a
restart leaves it, is joined again the way a fresh launch joins. A page that
can do neither leaves the channel, and the phone says
`Foo is not connected.`

Presence follows the session: `busy` while a request runs, `waiting` while an
approval bar or an `ask` question holds it, and `idle` when nothing runs, so the
phone says `Foo needs you.` for that name while the page waits for an answer.
The page's own `ask` sheet is where its question is answered: a desktop session
does not publish its questions to the service, so the phone's card is the
console program's. A command sent from the phone to a desktop session that is
blocked on a question waits on the service until the sheet is answered.
`/pwd`, `/status`, `/help`, `/reset`, `/resume`, `/jobs`, `/stop`, a loaded
skill, and `/exit` work as they do at the prompt; `/exit` leaves the channel and leaves
the desktop running, because the page has no prompt to quit.

`POST /api/channel` is the control: `{"url": "http://…"}` joins and saves the
url, and `{"url": ""}` leaves and clears it. A `token` in the body is the token
field: it replaces the stored one when the join succeeds, and the clear box
posts `""`. A refused url or a missing token answers `{"ok": false, "error":
"…"}` and leaves the session as it was. `POST /api/channel/token` writes the
token alone, keeping the url, which is what closing the sheet does when only
that field changed. `{"token": ""}` clears it and leaves the service, because
that token is what joined it. See [Desktop page](gui.md#channel).
