# Desktop page

The CLI stays the program described in [the specification](README.md). The
desktop page is an addition beside it: one HTML document served on the loopback
interface, with the same agent, the same transcript file, and the same tools
behind it. Nothing in the CLI changes, and the Python program still imports only
the standard library.

```sh
python -m foo_ai.gui
```

Run that from a source checkout, or from the desktop app in
[the desktop window](#the-desktop-window), which copies `foo_ai/` beside its
executable. The released `foo-ai` wheel carries only the CLI, so it installs no
`foo-ai-desktop` command and the page is not in it: `python -m foo_ai.gui` is
how the page starts.

That command reads the provider and the workspace the way `python -m foo_ai`
does, prints one line

```text
foo-ai-desktop: http://127.0.0.1:8765/
```

and opens that address in a browser. The `foo-ai-desktop:` prefix is the line
the program announces with, and not a command: the desktop shell reads that line
to find the address the page took. `--no-browser` skips the browser, which is
what the desktop shell uses.

A second launch does not start another server. The settings directory holds
one lock for the life of the process, and the operating system releases it
when that process exits. The second command prints

```text
Foo AI is already serving this machine at http://127.0.0.1:8765/
```

and opens that page. With `--no-browser` it prints the same line and exits 1,
so a caller waiting for its own `foo-ai-desktop:` line does not wait for a
server that will not start. `FOO_AI_CONFIG_DIR` names the directory the lock
lives in. A different directory is a different server.

The page's lock is its own, `gui.lock` in the settings directory, so one
settings directory serves one page. It also holds the workspace's
`.foo-ai/launch.lock`, the same file the console program takes, so one workspace
holds one session whichever program opened it.

## Flags

| Flag | Effect |
| --- | --- |
| `--workspace DIR` | Directory the tools may read and write. Without it the page opens the folder it opened last, and the current directory is the last resort. A flag is not written, so it names the folder for this run only. |
| `--provider NAME` | Named provider from `foo-ai.toml`. The page can switch it while idle. |
| `--config PATH` | The settings file the page reads last and writes. Defaults to the user's configuration directory: `%APPDATA%\foo-ai\foo-ai.toml` on Windows, `$XDG_CONFIG_HOME/foo-ai/foo-ai.toml` or `~/.config/foo-ai/foo-ai.toml` elsewhere. `FOO_AI_CONFIG_DIR` names that directory instead. |
| `--max-steps N` | Model rounds for one request. Overrides both config files, as in the CLI. |
| `--show-thinking` | Start with reasoning shown. The page can toggle it. |
| `--verbose` | Start with every tool result kept in full. The card stays folded. The page can toggle it. |
| `--yes` | Run shell commands without asking, including a background start. The page can toggle it. A stop does not ask. |
| `--host ADDR` | Address to serve on. Defaults to `127.0.0.1`. |
| `--port PORT` | Port to serve on. `0` asks the system for a free one, which is the default. |
| `--channel URL` | Join that channel service, so a phone can send commands to this session. Without the flag the saved `[channel] url` is joined. See [Channel](#channel). |
| `--channel-token TOKEN` | The channel bearer token. Without the flag it is `FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in the settings file, which the Channel block in settings writes. |
| `--read-timeout SECONDS` | Give up on a round that sends nothing for this long. Defaults to 300; `0` waits forever. |
| `--no-browser` | Do not open the page in a browser. |
| `--version` | Print `Foo AI 0.1.1` and exit 0. |

A configuration error prints its message on standard error and exits 1 before
anything is served, exactly as in the CLI.

## What the page shows

The page has a top bar, a left pane, the stage, and a right pane.

- **Top bar**: the two panel buttons, the brand and its prompt mark, the context
  meter for the latest context line, including one a skill printed with its
  `[name] ` prefix, and the status light: `ready`, `working`,
  `approval`, `question`, or `error`. Each panel button draws a panel with its
  outer edge marked: the left one hides the left pane, the right one hides the
  activity pane. The stage keeps its room either way.
- **Left pane**: the open workspace in the path field, with a folder picker under
  it, the provider name with its base URL and window, the task list, the loaded
  skills, the session file, its message count, the step budget, and the MCP
  lines from startup. A skill button fills the composer with its slash command.
- **Stage**: the transcript and the composer. The head shows the folder's name,
  the provider, and the model, plus `thinking`, `verbose`, and `auto-approve`.
  The full path stays in the workspace field. An answer streams into one card
  per block; each tool call is a card whose result stays folded. Reasoning sits in
  a folded `thinking` block, and is only sent while `thinking` is on. A shell
  command opens the amber approval bar with `Deny` and `Run`. A stop does not.
- **Right pane**: the activity log. Skill skips, the session note, the MCP
  lines, the context line of every round, tool names, answers, and errors.

`Browse…` under the workspace field opens a picker: the folders of one
directory, the path it is listing, a button up to the parent folder, and a
`Use this folder` button under the list, which fills the path field. `Open` then
loads that folder, so a mis-click in the list cannot move the session. The
picker starts at the path in the field, or at the open workspace when the field
is empty. A file path names its own folder, dot folders such as `.git` are not
listed, and the top of a drive on Windows offers the other drives, so the picker
can leave the one it started on. `Esc`, or a second click on `Browse…`, closes
it.

The task list is the one `todo_write` wrote: the pane shows `2/5 done` with a
progress bar, the item in progress in the warning colour, and finished items
struck through. It stays after the answer so the work can be read, and the next
request clears it. Opening the page again paints the last successful list from
the session file, including a list the previous process wrote.

The background list sits under the task list. Each row shows the id, the
command, `running` or `exited {code}`, and `Stop`. The captured output is folded
under the row. A stopped row disappears; an exited row stays with its exit code.
When the list is empty the section is hidden. Reloading the page shows the list
again. It comes from the running process, not from the session file. See
[Tools](tools.md).

`ask` opens a popup sheet, because the request waits for the answer: one card
per question, with its header, the question, its options, and a line for the
user's own answer. A single-choice question takes one radio button, `pick any`
takes checkboxes, and each option carries its description. Text in that line
replaces the radio selection, and on `pick any` it is added to the checks.
`Send answer` posts the picks; `Dismiss`, `Esc`, or the close button posts no
choice, which tells the model to decide nothing and wait. A question that is
still waiting reopens if the page is reloaded.

`Enter` sends and `Shift+Enter` adds a line. `Ctrl+,` opens settings, `[` and `]`
collapse the side panes, and `Esc` dismisses a question or closes a sheet.
`/pwd` prints the workspace path, `/status` prints the path, provider, model
and branch, `/help` lists the built-in commands and loaded skills, `/reset`
archives the conversation, `/resume` answers the unfinished turn in the
transcript, `/exit` closes the window, `/jobs` and `/stop` list and stop
background commands, and a loaded skill runs as `/name arguments`. Any other
line, including one that begins with `/`, is a user message, as in the CLI.
The page posts the local commands `/pwd`, `/status`, `/help`, `/jobs`, and
`/stop` to `/api/command`: it answers with the same text as the CLI, writes
that text into the activity log, and posts the command and its reply to a
joined channel. `/resume` posts `/api/resume`, which draws a `/resume` user
line and streams the answer the way any turn's does. Reloading the page draws
the stored transcript, which has the answer and no `/resume` line.

Settings has a provider selector. Choosing a name reads that provider's base
URL, model, context window, API-key state, and local reasoning fields into the
sheet without changing the provider the session is using. The fields show
configured values before `FOO_AI_BASE_URL`, `FOO_AI_MODEL`, and `FOO_AI_API_KEY`
override requests. Switching back restores edits while the sheet is open.
Closing discards drafts for all other providers. `Save provider`
writes the selected provider to the settings file named in the section,
switches to it, and closes the sheet; `Enter` in one of its fields does the same.
`Save & close`, the close button, the scrim, and `Esc` write a block that
changed and then close, so a field typed and closed is kept the same way the
notification block is; `Cancel` closes the sheet without writing. When that
provider's table has no `extra_body`, the save also writes the one the request
already sends, so `home` keeps this block in the file:

```toml
[providers.home.extra_body.chat_template_kwargs]
reasoning_effort = "max"
thinking = true
```

A provider whose body carries `chat_template_kwargs` also shows a **Local
reasoning** block in that section, with `reasoning effort` and `thinking`, and
the save writes those two keys into the block. Those are the keys the sheet
owns: a blank `reasoning effort` drops that key, so the block can send
`thinking` alone, and any other key of the block passes through as it is. The
fields are hidden for a provider whose body carries no such block, which is
`deepseek-flash_1` and every other cloud provider, and a save that posts them
for one is refused. `api` and an `extra_body.reasoning` table are not editable
sheet fields. A save records the provider's effective `api` mode, including one
set by the launch file, and leaves the reasoning table as the file has it. See
[Provider](provider.md).

The stage head's `thinking`, `verbose`, and `auto-approve` checkboxes are the
turn options. Each one is written to the settings file as it changes, so they
are still on after a restart; `--show-thinking`, `--verbose`, and `--yes` turn
one on for the run that names it. Those are the page's own switches, saved in
`[page]`; a console launch reads `[cli]` instead, so the two programs can keep
different defaults. The step budget is shown under Session in the
left pane.

The same sheet has a **Notification** block under the provider. It turns on a
phone message through ntfy.sh and holds the topic the phone subscribes to. A
blank topic makes a new three-word one that the field then shows, so the phone
can be subscribed to it. The topic is shared: `foo-ai` reads it from the same
settings file, with `--notify` or a stored `enabled = true` turning the messages
on, and `--config` names that file for either program.
When a message is sent, and the POST itself, are specified in
[Notification](notification.md).

A table that already has `extra_body` keeps it, apart from the block the sheet
edited: a reasoning save writes the whole body the request sends, so a body the
launch file set keeps its other keys. The key is
write-only: the page never reads it back, and the field only says whether one is
stored. Leaving the key blank keeps the stored one, and `clear the stored key`
removes it. The workspace is not in the sheet: the left pane opens a folder, and
that is the only place it changes.

## While a request runs

One request runs at a time. The status light reads `working` and carries the time
since the model last sent something, so a round that has gone quiet reads
`working · 4:12` instead of an unchanged word. `Stop` interrupts it, and `Send`
refuses a second prompt with a toast that says so; the typed text stays in the
composer, so nothing is lost.

`reasoning_content` is not streamed unless `thinking` is on, so a long thinking
phase looks like a silent round. Turn `thinking` on in the stage head to watch it
arrive.

A round that sends nothing for `--read-timeout` seconds fails with a `ChatError`
instead of waiting forever: the page writes that error into the transcript and
the activity pane, and the status returns to `ready`. A model server that is
down, or one that has dropped a connection without closing it, therefore shows
up as an error rather than a request that never ends.

## The HTTP API

The page is a document plus a small JSON API. Every write is a `POST` with
`Content-Type: application/json`.

| Route | Purpose |
| --- | --- |
| `GET /` | The document. |
| `GET /static/<file>` | `styles.css`, `app.js`, and `favicon.svg` from the package. |
| `GET /api/state` | Workspace, provider, providers, the settings file, step budget, skills, MCP lines, session facts, toggles, the notification, the channel, the background list, and the last context line. The provider carries `api_key_set`, never the key, and `chat_template_kwargs`, or `null` for a provider that sends no local reasoning block. `notify` carries `enabled` and `topic`. `channel` carries `url`, `name`, `connected`, and `token_set`, which says the settings file holds a token; never the token itself. `background` is an array of `{id, command, status, exit, output}` in start order. `status` is `running` or `exited`. `exit` is `null` while it runs, and the exit code after. `output` is the captured tail, at most 20,000 characters. A stopped entry is removed, so it is not in the array. |
| `GET /api/provider?name=NAME` | The editable fields for one known provider, for the Settings selector. It carries `api_key_set`, never the key, and does not switch the active provider. |
| `GET /api/history` | The resumed transcript, one object per stored message. |
| `GET /api/events?after=N` | The events after sequence `N`, the status, the pending command, the background list, and the last context line. The background list is the same `background` array `GET /api/state` returns. |
| `GET /api/browse?path=DIR` | The folders under one directory, for the workspace picker: `{"ok": true, "path": "...", "parent": "..." or null, "entries": [{"name": "...", "path": "..."}]}`. No `path` reads the open workspace, a file path names its own folder, and a path that is not there answers `{"ok": false, "error": "no such folder: ..."}`. |
| `POST /api/ask` | `{"text": "..."}` starts one request. A local built-in command runs as it does at the prompt instead. |
| `POST /api/command` | `{"command": "/status"}` runs a local built-in command (`/pwd`, `/status`, `/help`, `/reset`, `/resume`, `/jobs`, or `/stop`) and answers as the prompt does. A line that is not a built-in answers `{"ok": false, "error": "unknown command '...'"}`. |
| `POST /api/pwd`, `POST /api/status` | Run `/pwd` or `/status` alone. |
| `POST /api/slash` | `{"command": "/review focus"}` runs a loaded skill. |
| `POST /api/reset` | Archives the session file and starts a new conversation. |
| `POST /api/resume` | Answers the unfinished turn in the transcript without adding a user message. An empty or finished transcript answers `{"ok": false, "error": "nothing to resume"}`. |
| `POST /api/cancel` | Stops the running request. |
| `POST /api/approve` | `{"approve": true}` answers a waiting shell command. A stop does not ask. |
| `POST /api/shell/stop` | `{"id": "bg-1"}` stops that background command. `{}` stops every one. The answer is `{"ok": true, "stopped": ["bg-1"], "cleared": []}` in start order. An unknown id answers `{"ok": false, "error": "no background command bg-1"}`. |
| `POST /api/settings` | `{"thinking": ..., "verbose": ..., "yes": ...}` sets the toggles. |
| `POST /api/notify` | `{"enabled": true, "topic": "..."}` writes the phone notification. A blank topic while enabled makes a new three-word one. See [Notification](notification.md). |
| `POST /api/notify/test` | Sends the test message to the stored topic and waits for ntfy.sh. |
| `POST /api/channel` | `{"url": "http://..."}` joins that channel service and saves the url, and `{"url": ""}` leaves it and clears the url. A `token` field joins with that token and saves it when the join succeeds. The answer carries `ok`, and `name` with `url` when it joined. See [Channel](#channel). |
| `POST /api/channel/token` | `{"token": "..."}` writes `[channel] token` and keeps the url, and `{"token": ""}` clears the stored token and leaves the service. The answer is `{"ok": true, "token_set": true}`, where `token_set` says the file holds one. A token shorter than 16 characters, or one with a space inside it, is refused. |
| `POST /api/provider` | `{"name": "..."}` switches provider while idle. |
| `POST /api/provider/save` | `{"name": "...", "base_url": "...", "model": "...", "context_window": N, "api_key": "...", "chat_template_kwargs": {"reasoning_effort": "...", "thinking": true}}` writes that provider to the settings file and switches to it. An absent `api_key` keeps the stored key, and `""` clears it. An absent `chat_template_kwargs` keeps the body as it is, and a provider that sends none refuses one. The request has no editable `api` field; the save writes the provider's effective API mode. It does not write an `extra_body.reasoning` table, so that table stays as the file has it. |
| `POST /api/workspace` | `{"path": "..."}` loads another workspace while idle. A folder another session holds is refused, and the open folder stays. |
| `POST /api/answer` | `{"answers": [{"id": "...", "selected": ["..."]}]}` answers a waiting `ask` question. |

A refused request answers `{"ok": false, "error": "..."}`. The page polls
`/api/events` every 200 ms while a request runs and every 900 ms when idle.

## Events

| Kind | Meaning |
| --- | --- |
| `user` | The prompt that started the request. |
| `start`, `done` | The request began, and the worker finished. |
| `content` | A chunk of the answer. |
| `reasoning` | A chunk of `reasoning_content`, only while `thinking` is on. |
| `tool_name` | A tool call is about to start. Responses announces a finished, dispatchable call; Chat Completions announces a call when its name arrives. |
| `tool_result` | A tool result, with `name`, `chars`, and `full`. |
| `status` | A status line, including the context line of a round. A skill's line keeps its `[name] ` prefix. A context line carries `usage`, and that is what moves the meter. |
| `notice` | A startup line: skill skips, the session note, MCP lines, the banner. Also a notification that failed to send. |
| `confirm`, `confirm_done` | A shell command waits for an answer, and it was answered. A stop does not ask. |
| `background` | The background list changed: a command started, exited, or was stopped. A stopped entry is removed. An output chunk does not emit this event. The list on `GET /api/events` still carries the latest tail. |
| `ask`, `ask_done` | The `ask` tool waits for a choice, and it was answered. |
| `todos` | The task list `todo_write` wrote, as `content` and `status` pairs. |
| `error` | A `ChatError` or another failure. |
| `reset` | The conversation was archived. |

## The hub

One worker thread runs a request, so the server keeps answering while the model
streams. The sink turns each stream event into an entry in the log; it is also
where `Stop` takes effect, because the next chunk raises and the round ends the
way Ctrl-C ends one in the CLI. A stopped or failed request is not retried, and
the next request repairs the tool calls that never got a result, as in
[Session](session.md).

A shell command blocks the worker on a `threading.Event` until the page answers.
`Deny`, `Stop`, and a cancelled request all resolve it with `false`, and the
tool then returns `error: command not approved`. A stop does not wait.

A background start returns once the process has started, so the worker is not
held for the life of that process. The request `Stop` does not kill it. The
row's `Stop`, or `POST /api/shell/stop`, does. The list lives on the hub.
Switching workspace and a graceful server close stop every entry before the
next session is built; a crash or forced kill can leave them running. `/reset`
does not stop them. `GET /api/state` and `GET /api/events` both include the
list described above.

`ask` blocks the same way. While it waits, the status is `asking` and
`GET /api/events` repeats the questions as `question`; `POST /api/answer` posts
`{"answers": [{"id": "q1", "selected": ["Label"]}]}`. An empty list is a
dismissal: the tool returns the dismiss sentence and the turn ends without
another model round. `Stop` cancels instead, which ends the turn as interrupted.
Auto-approve does not answer a question, because the choice is the user's.

`todo_write` publishes the list the moment it runs, as a `todos` event and as
`todos` in `GET /api/state`. The next request starts by clearing it. A new
process reads the last successful `todo_write` result out of the session file
and returns that list from `GET /api/state` before the next request.

Switching provider rebuilds the client and keeps the transcript. Switching
workspace stops every background command, then rebuilds everything for that
folder: its `.foo-ai.toml`, its skills, and its session file, and it writes
that folder to the settings file, so the next launch opens it. A joined channel
keeps its name and takes that folder's id and label, so the phone follows the
folder that is open. Both are refused while a request runs. Saving a provider
writes the settings file and then switches to it, so it is refused in the same
way.

The settings file is a `foo-ai.toml` the page owns. It is read after the launch
file, so the values the sheet shows are the values a request sends, and it is
written whole and atomically, private to the user where the platform has file
modes. It carries `workspace` for the folder the page opened last,
`default_provider`, `[providers.*]`, `[page]` for the turn
options, `[notify]` for the phone notification, `[channel]` for the service url
and its token, and nothing else: MCP
servers and the step budget belong to the launch file and the workspace. A
hand-written `[cli]` table there is left as it is, because it belongs to a
console launch, not to the page. `cli.example.toml` beside the README is the
whole file with an empty value for each key. A packaged app needs it because the install directory has
no `foo-ai.toml` of its own, and a user cannot write to that directory anyway.

## Channel

The page can be a client of a channel service, so a phone can send a command to
this session and read the turn on its own page. It joins at launch with
`--channel URL`, or when the Channel block in settings is connected. The token
is `--channel-token`, then `FOO_AI_CHANNEL_TOKEN`, then `[channel] token` in the
settings file the page uses (`--config`, default the user's configuration
directory); the url is saved as `[channel] url`, so the next launch reads it
again. A packaged window passes no flags, so the saved url is how it joins, and
the token has to be in that settings file.

The block's **token** field is how the token gets there without editing the file
by hand: type it and press `Connect`, and the url and the token are both written,
so the next launch joins with them. The field is write-only, like the provider's
API key: the page never reads it back, and `GET /api/state` carries only
`token_set`, which says whether the settings file holds one. A blank field keeps
the stored token, and closing the sheet with a token typed or the clear box
ticked writes it the way the other blocks are written. `clear the stored token`
removes it and leaves the service, because that token is what joined it. A token
shorter than 16 characters, or one with a space inside it, is refused before
anything is joined or written; whitespace around a pasted token is trimmed.

A joined page takes a name from the service the way the console program does,
and the label is the workspace folder and this computer, so the phone's `To`
menu names it. The page polls only while it is idle: a command sent during a
request stays on the service until that request ends, and one taken in the
moment a request started is held and run at the next idle turn. A command runs
as if it had been typed, so the transcript shows it, the page shows the turn,
and the exchange is posted back for the phone. A local command posts its line
and its reply the same way, so `/pwd`, `/status`, `/help`, `/reset`, `/jobs`, and
`/stop` answer on the phone too.

A workspace switch moves the identity and keeps the name: the page sends the
new folder's label and `.foo-ai/channel-id` to `POST /update`, so the slot is
never free, the phone never loses the session, and that folder gets the name
back on its next launch. A service that has forgotten the name, as a restart
leaves it, is joined again with `POST /connect`; if that fails too, the channel
is left and `channel failed: …` is written in the activity log.

Presence follows the session: `busy` while a request runs, `waiting` while an
approval bar or an `ask` question holds it, so the phone says `Foo needs you.`
for that name, and `idle` when nothing runs. `/pwd`, `/status`, `/help`,
`/reset`, `/resume`, `/jobs`, `/stop`, a loaded skill, and `/exit` work as they
do at the prompt, and their command line and reply are posted for the phone; `/exit`
leaves the channel and leaves the desktop running, because the page has no
prompt to quit.

`POST /api/channel` is the control. Joining saves the url and answering
`{"url": ""}` leaves and clears it. A url the service would refuse, or a
missing token, answers `{"ok": false, "error": "..."}` and leaves the session as
it was. `POST /api/channel/token` writes the token alone and keeps the url,
which is what closing the sheet does when only that field changed; `{"token":
""}` clears it and leaves the service. See
[Channel](channel.md) for the service and its endpoints.

## Security

The page can run shell commands, including background ones, so the server is narrow on purpose.

- It binds `127.0.0.1` by default and warns when `--host` names anything else.
  There is no password, so an off-loopback address is the operator's choice.
- Every request must carry the `Host` the server was reached by. A page that
  rebinds DNS to the loopback address fails this check.
- Every `POST` must carry `Content-Type: application/json` and, when a browser
  sends one, an `Origin` equal to that host. A page of another origin cannot
  drive the agent.
- `GET /static/<file>` serves one file name from `foo_ai/gui/static` in the
  source tree. There is no path traversal.
- `GET /api/browse` lists the folders of one directory, because the workspace
  picker needs them. It is a read for the page, so the `Host` check guards it,
  and it changes nothing the agent may read or write: the tools stay inside the
  open workspace.
- A notification is a POST to `https://ntfy.sh/<topic>` only. The topic is
  checked before that request is built, so the page cannot aim it at another
  host. A redirect is not followed.

## The desktop window

`desktop/` is an Electron shell around the page.
It starts `python -m foo_ai.gui --no-browser --host 127.0.0.1 --port <free>`,
waits for the `foo-ai-desktop:` line, and shows that address in a window with a
hidden title bar in the page's own colour. Closing the window stops the server.

```sh
cd desktop
npm install

# Open the desktop window.
npm start

# Build for this machine: an NSIS installer on Windows, an AppImage on Linux.
npm run dist

# Build the Windows NSIS installer.
npm run dist:win

# Build the Linux AppImage.
npm run dist:linux
```

The build copies `foo_ai/` beside the executable, with `pyproject.toml`,
`foo-ai.example.toml`, and `LICENSE` beside it. `desktop/node_modules` and
`desktop/release` are not committed.

On Linux, Electron's user-namespace sandbox is often blocked by AppArmor
(`kernel.apparmor_restrict_unprivileged_userns = 1`). `npm start` then refuses
to open and exits with `SIGTRAP` until `chrome-sandbox` is owned by root and
mode `4755`. From `desktop/`:

```sh
sudo chown root:root node_modules/electron/dist/chrome-sandbox
sudo chmod 4755 node_modules/electron/dist/chrome-sandbox
npm start
```

`npm install` replaces that file, so the `chown` and `chmod` have to be run
again after each install.

`npm run dist` and `npm run dist:linux` write
`release/foo-ai-desktop-0.1.1.AppImage`. The image needs FUSE 2 (`libfuse.so.2`):
`libfuse2t64` on current Ubuntu, `libfuse2` on older releases. The
`chrome-sandbox` inside the image stays owned by the user, so start it with
`--no-sandbox`:

```sh
sudo apt install libfuse2t64
./foo-ai-desktop-0.1.1.AppImage --no-sandbox
```

When `libfuse.so.2` is absent, the same file extracts itself and runs:

```sh
./foo-ai-desktop-0.1.1.AppImage --appimage-extract-and-run --no-sandbox
```

The app icon is `desktop/build/icon.svg`: the page's prompt mark, the name's F
and the prompt's underscore in two cells, in the page's blue-to-violet gradient
on the window's dark plate. Two cells and not three, because at 16 pixels a
third cell leaves each stroke thinner than a pixel. The window hands the ICO to
Electron, and the installer build embeds it in `foo-ai-desktop.exe`, in the
installer, and in its shortcuts. `signExecutable: false`
skips the signature only; the icon and the version fields are still written.
`icon.png` (512×512) and a multi-size `icon.ico` are rendered from the SVG and
committed with it, so a build needs no image tool; changing the drawing means
re-rendering both with ImageMagick:

```sh
magick -background none desktop/build/icon.svg -resize 512x512 PNG32:desktop/build/icon.png
magick desktop/build/icon.png -define icon:auto-resize=256,128,64,48,32,24,16 desktop/build/icon.ico
```

| Variable | Effect |
| --- | --- |
| `FOO_AI_PYTHON` | Interpreter to start. Otherwise the repository's `.venv`, otherwise `python`. |
| `FOO_AI_ROOT` | Repository root, when `main.js` is not sitting in `desktop/`. |

The window's menu opens a workspace folder, starts a new conversation, opens
settings, and shows the version. Those three actions reach the page through the
preload bridge, which only adds the desktop class and those handlers; the page
keeps no Node access.

Electron is a development dependency of the shell, not a dependency of the
Python program. `python -m foo_ai.gui` needs no Node at all, and the browser is
then the window.

## Tests

```sh
python -m unittest tests.test_gui
```

The suite runs the real server on a free port with a scripted client, so it
needs no model server: it covers the context line, the provider list, the
static files, every API route, the approval and cancel paths, the guards, and
the command line.
