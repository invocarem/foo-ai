# Session

User and tool images stay in memory. Saved messages retain their text and an omission notice. After resuming, use `view_image` to inspect the current workspace file again.

The conversation is stored at `.foo-ai/session.jsonl` inside the workspace. `grep` and `glob` do not descend into `.foo-ai`. `list_dir` still shows that directory when it is asked to list the parent.

`.foo-ai/launch.lock` is the launch lock, not part of the transcript: one session per workspace, console program or page, released when the process exits and left in place, unlocked. See [Agent loop](agent-loop.md).

Each non-blank line is one JSON object. Write the file as UTF-8 with `\n` line endings, `json.dumps` of each message with non-ASCII kept as characters, and a newline after the last line. Write `.foo-ai/session.jsonl.tmp` first, then replace `session.jsonl` with it. A crash during the temp write leaves the previous transcript in place. The reader opens only `session.jsonl` and ignores a leftover temp file. Create `.foo-ai` on the first save.

The file is created on the first user message. A transcript that is only the system prompt is not written. If a save finds one message or zero, and the file exists, delete the file. After each user message, assistant message, tool result, compression, summary, and discard, the whole file is rewritten.

## Project notes

`.foo-ai/notes.md` is the project notes file: one user-editable UTF-8 Markdown file in the workspace for test commands, decisions and mistakes to avoid. The model reads and changes it with `read_file`, `write_file` and `edit_file` like any other workspace file. `grep` and `glob` skip `.foo-ai`, so the system prompt names the path.

When the file exists and holds non-whitespace text, the system prompt carries a notes section. Decode the file as UTF-8 with invalid bytes replaced, strip leading and trailing whitespace, and cut the text to its first 4000 characters followed by `…` when longer. Append a blank line and:

```text
Project notes (.foo-ai/notes.md):
{notes}
```

The section comes after the workspace lines and before the skills catalog. A missing, unreadable or blank file adds nothing and never fails a request. Only regular files resolving inside the workspace are read. At startup and on `/reset`, rebuild the notes section from disk using the loaded skills catalog. Reset leaves the file untouched. Deleting or clearing it removes the section on the next reset or launch. Use [`/remember`](skills.md#remember) to save selected facts. See [Agent loop](agent-loop.md#system-prompt).

## Message shapes

Key order does not matter on load. These are the objects the agent writes.

System, always message 0 while the process is running. The content is the current system prompt, including the workspace lines and the skill catalog when skills are loaded:

```json
{"role": "system", "content": "You are Foo AI, a coding agent.\n..."}
```

A subagent skill keeps its transcript in memory. Those messages are not appended here and are not written to another file. The parent stores the `run_skill` tool result. A slash invocation of a subagent stores the slash line as a user message and the child's answer as an assistant message. See [Skills](skills.md).

Only a subagent slash invocation adds a local `subagent` field. Save the skill name and the arguments actually passed to the child, including any default task. Omit this field from both provider APIs.

```json
{"role": "user", "content": "/review focus", "subagent": {"name": "review", "arguments": "focus"}}
```

User:

```json
{"role": "user", "content": "the stripped user text"}
```

Assistant, final answer. `content` is a string, `""` when the server sent none. `reasoning_content` is always present, `""` when the server sent none. There is no `tool_calls` key. A Responses turn adds `output` when that array is non-empty.

```json
{"role": "assistant", "content": "Done.", "reasoning_content": ""}
```

Assistant, tool turn. `content` is JSON `null` when the server's content was empty or null. `tool_calls` is present only when there is at least one call. Each call's `arguments` stays the argument characters the server sent, as a string, and is not parsed and written again. A missing id becomes `call_0`, `call_1`, ... from the call's position in this message. `type` is `function`. A Responses turn adds `output` when that array is non-empty.

```json
{
  "role": "assistant",
  "content": null,
  "reasoning_content": "We need to read the file.",
  "tool_calls": [
    {
      "id": "call_0",
      "type": "function",
      "function": {"name": "read_file", "arguments": "{\"path\": \"a.py\"}"}
    }
  ]
}
```

While streaming, a non-string arguments fragment is appended with `json.dumps` of that fragment and the default separators. Fragments that share an index form one call. The id is replaced by the latest non-empty id fragment, not concatenated. The name and the arguments string are concatenated. See [Provider](provider.md).

`output` is the Responses API item array the server finished with, stored as it arrived and sent back on the next request. A chat request drops the key, so one conversation can move between the two APIs. The closing round after the step budget stores no tool calls, so it stores no `output` either. See [Provider](provider.md).

```json
{
  "role": "assistant",
  "content": "Done.",
  "reasoning_content": "",
  "output": [
    {"type": "reasoning", "id": "rs_1", "encrypted_content": "gAAAA…", "summary": []},
    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]}
  ]
}
```

Tool result. `name` is the function name. The synthetic repair result uses `""`.

```json
{"role": "tool", "tool_call_id": "call_0", "name": "read_file", "content": "1|hello\n[1 lines shown, 1 total]"}
```

Summary, stored as a user message. See [Context](context.md). Compression rewrites a long tool result's `content` in place. A discard inserts one user message, `Earlier turns were removed to fit the context window.`, where the dropped turns were.

```json
{"role": "user", "content": "Earlier conversation, summarized:\nRenamed the function."}
```

## Resume

The next launch reads the file. Skip blank lines. If any other line is not a JSON object, or its `role` is not a string, the file is unreadable. Delete an existing `.foo-ai/session.jsonl.broken` first, then rename the bad file to that name. The launch starts a new conversation and the note is:

```text
Session file was unreadable and was renamed to .foo-ai/session.jsonl.broken.
```

An empty file is deleted and produces no note. A missing file produces no note and starts at the system prompt.

Replace a leading system message with the current system prompt, dropping any extra keys on that stored message, so a prompt edit applies without dropping the conversation. If the first message is not a system message, insert the current system prompt at the front.

Then close unpaired tool calls in memory. The startup line counts every message except the system message, including those repair results:

```text
Resumed .foo-ai/session.jsonl (12 messages).
```

The repair is written to disk when the next request is saved. Quitting without sending a message leaves the previous file unchanged.

## Unfinished turns

A provider error, a stalled round, an interrupt, or the page's Stop leaves the file ending on the user message, the last tool result, or an assistant message whose tool calls have no result yet: the assistant never answered that turn. `/resume` sends the file as it stands, so the file gains the answer and no second user message. Unpaired tool calls are repaired first and saved with that answer. A turn the user ended by dismissing an `ask` question also ends on a tool result, but it is finished and `/resume` refuses it. See [Agent loop](agent-loop.md#unfinished-turns).

## Reset

`/reset` moves the active file to `.foo-ai/session-YYYYMMDD-HHMMSS.jsonl`, using local time. If that name exists, use `-2`, then `-3`, and so on: `session-20261123-140000-2.jsonl`. The in-memory conversation becomes a new system prompt only. No new session file is created until the next user message. A background command is not part of the session file, and `/reset` does not stop it. See [Tools](tools.md).

With an archived file, print `Conversation cleared. Archived .foo-ai/session-YYYYMMDD-HHMMSS.jsonl.` Use forward slashes in that relative path. With no session file, print `Conversation cleared.`

## Interrupted tool calls

A tool call has to be followed by a tool result with the same `tool_call_id` before the next non-tool message. Ctrl-C during a shell confirmation or an `ask` prompt, or a crash after the assistant turn was saved, can leave the call unpaired.

Walk the messages. An assistant message sets the pending ids to its tool-call ids, as strings, using `""` when an id is missing. A following tool message consumes the matching id. If its `tool_call_id` is not pending, it consumes the oldest pending id instead. When a non-tool message arrives while ids are still pending, insert one repair result per pending id before that message. Do the same for ids still pending at the end.

Each repair result is:

```json
{"role": "tool", "tool_call_id": "call_0", "name": "", "content": "error: interrupted before the tool result was saved"}
```

`ask` runs this repair before it appends the new user message. If the in-memory list changes, it saves that list before appending the user text. Load also runs the repair in memory, so a launch that then sends a message writes the repair and the new user message together.

## Accepted decisions

Accepted `ask` answers are stored at `.foo-ai/decisions.json`, not in the transcript, so a summary or a discard cannot drop them. The file is one JSON object:

```json
{
  "decisions": [
    {
      "id": "dec-0123abcd4567ef89",
      "key": "dec-0123abcd4567ef89",
      "answer": "The user answered:\n- Library: httpx"
    }
  ]
}
```

`id` is the id returned to the model. `key` is the id of the question text, and it matches `id` unless the model cited its own `decision_id`. `answer` is the summary without the `decision_id` line. Write the file as UTF-8 with `\n` line endings, indented by two spaces, through `.foo-ai/decisions.json.tmp`, then replace `decisions.json`. A missing file, or a file that is not this object, loads as an empty list.

The user has already answered by the time the file is written, so a failed write does not fail the call. The answer stays in memory for this session, the temporary file is removed, and the tool result is returned as usual; only the copy a restart reads is missing.

Load reads it after a transcript loads successfully. No session file, an empty session file, an unreadable session file, and `/reset` all delete `decisions.json`. A dismiss and the headless fallback are not stored.
