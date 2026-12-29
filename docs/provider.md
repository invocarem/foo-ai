# Provider

Foo AI keeps a catalog of named OpenAI-compatible servers and uses one of them for a run. Two names are built in. Both use a context window of `1000000`.

| Name | Address | Model | Extra body |
| --- | --- | --- | --- |
| `home` | `http://127.0.0.1:8100/v1` | `DeepSeek-V4.1-Flash-1017` | `chat_template_kwargs.reasoning_effort = "max"`, `thinking = true` |
| `deepseek-flash_1` | `https://api.deepseek.com/v1` | `deepseek-flash` | `{}` |

`thinking` is a JSON boolean, not the string `"true"`. `home` is the default. Choose another name with `--provider` or `FOO_AI_PROVIDER`:

```sh
foo-ai --provider deepseek-flash_1
```

An unknown name stops the process before a request. Print this on standard error and exit 1. Names are sorted, separated by a comma and a space:

```text
unknown provider 'missing'; known providers: deepseek-flash_1, home
```

Each provider keeps its own API key and extra body. Selecting `deepseek-flash_1` does not send `home`'s key or `chat_template_kwargs`.

The request URL is `base_url` with one trailing slash removed, then `/chat/completions` if that suffix is not already the end of the URL. `https://api.deepseek.com/v1` becomes `https://api.deepseek.com/v1/chat/completions`. A base URL that already ends with `/chat/completions` is used as written.

## Where settings come from

1. The built-in catalog above.
2. `foo-ai.toml` in the launch directory, when that file exists. `--launch PATH` names the file, or a directory that contains `foo-ai.toml`. Without the flag, the CLI uses the `cli` subdirectory of the [user configuration directory](package.md), and a missing file changes nothing. A `--launch` path that cannot be read stops the process before a request: print `cannot read {path}: {reason}` on standard error and exit 1. A directory with no `foo-ai.toml` uses that file's path in the message. The launch directory can differ from `--workspace`. Parse the file with `tomllib` from the standard library. A parse error, a `providers`, `provider`, or `mcp` value that is not a table, a `[providers.{name}]` value that is not a table, and a `max_steps` value that is not a positive integer fail with the file's path, a colon, and the message. `<workspace>/.foo-ai.toml` can enable or disable MCP servers after this file is read. It does not change the provider. See [MCP](mcp.md).
3. The selected provider, chosen by the first non-blank value among `--provider`, `FOO_AI_PROVIDER`, and `default_provider`. If none of those is set, the name is `home`.
4. `FOO_AI_BASE_URL` and `FOO_AI_MODEL`, when non-blank, replace the selected provider's fields. If `FOO_AI_API_KEY` is set at all, including as an empty string, it replaces the key. An empty key clears it. These variables do not change `extra_body`.

Inside the file, apply tables in this order:

1. `default_provider`, when it is a non-blank string.
2. Each `[providers.{name}]` table. A name that is not built in starts as a copy of `home`: the same URL, model, context window, empty key, and home's extra body. The table then replaces a field only when that key is present. A non-blank `base_url` or `model` replaces that field. An `api_key` key that is not null replaces the key, and `""` clears it. `context_window` becomes an integer. A bool, a negative number, or any other value that is not an integer, a float, or a digit string becomes `0`. A float is truncated toward zero. Underscores in a digit string are removed, so `"1_000_000"` is `1000000`. When `extra_body` is a table, that object replaces the provider's extra body. It is not deep-merged. Omitting `extra_body` on a new name leaves home's thinking flags in place. `api` is `chat` or `responses`. Any other value fails. Omitting `api` leaves `chat`.
3. A legacy `[provider]` table, if present. Its `name` field selects which provider it updates. With no `name`, it updates the default chosen so far. The same field rules apply. If the file has no `default_provider` key, this name becomes the default. If `default_provider` is present, it stays the selection and the legacy table only updates that named provider.

The desktop page reads one more file after the launch file: the settings file it
owns. `--config PATH` names it; otherwise it is
`%APPDATA%\foo-ai\foo-ai.toml` on Windows, and
`$XDG_CONFIG_HOME/foo-ai/foo-ai.toml` or `~/.config/foo-ai/foo-ai.toml`
elsewhere, with `FOO_AI_CONFIG_DIR` naming that directory instead. The provider
loader takes `default_provider` and `[providers.*]` from it, so a workspace
`.foo-ai.toml` still cannot change a provider; a `[page]` table there holds the
page's turn options and a `[cli]` table applies only if the console explicitly reads this file with `--config`, while MCP
servers and the step budget in it are ignored. Its
`workspace` key is the folder the page opened last, which a launch without
`--workspace` opens.
Because it is read last, it wins over the launch file for the keys it names: what
the page's Settings sheet shows is what a request sends. `Save provider` in that
sheet writes it, whole and atomically, private to the user where the platform has
file modes. The sheet's `reasoning effort` and `thinking` fields write
`extra_body.chat_template_kwargs` in that file, the same block a hand-written
table holds. See [Desktop page](gui.md).

`foo-ai.example.toml` shows the file shape. Copy it to `foo-ai.toml`. The local file can contain API keys and is gitignored.

```toml
default_provider = "home"

[providers.home]
base_url = "http://127.0.0.1:8100/v1"
model = "DeepSeek-V4.1-Flash-1017"
# context_window = 1000000
# api_key = ""

[providers.home.extra_body.chat_template_kwargs]
reasoning_effort = "max"
thinking = true

[providers.deepseek-flash_1]
base_url = "https://api.deepseek.com/v1"
model = "deepseek-flash"
# api_key = ""
```

`deepseek-flash_1` needs its own `api_key` in the file, or `FOO_AI_API_KEY` for that run. The same file can define MCP servers. See [MCP](mcp.md).

`context_window` is the token limit used in the context line and the limit that drives maintenance. The automatic trigger is 80% of it, `800000` tokens on the built-in window of `1000000`. See [Context](context.md). `0` turns maintenance off and leaves the limit off the line. The same sample round then prints `context 178.1K · usage total 178100 624 · cache 98.62%`.

## Vision

Set `vision = true` in the selected provider table in `foo-ai.toml`, before any nested `extra_body` table. Only enable it for an endpoint and model that accept images. The default is `false`.

```toml
[providers.home]
vision = true
```

This enables [view_image](tools.md#view_image) and sends supported MCP images to the selected provider. Image bytes can be sent again on later requests while the image remains in the active conversation. Text-only providers receive just the text.

Chat Completions uses `text` and `image_url` parts with a nested URL. Responses uses `input_text` and `input_image` parts with a string `image_url`. For tool images, both adapters append a user message after all results for the same assistant turn, preserving image order. This extra message exists only in the request.

## Request

Each completion uses a `POST` and normally streams. The socket read is bounded by the caller's stall bound: `--read-timeout` on the console program and on the page, 300 seconds unless the flag says otherwise, and `0` waits forever. A round that sends nothing for that long raises `ChatError` with `cannot reach {url}: {reason}`. The client follows HTTP redirects. Headers are `Content-Type: application/json`, `Accept: text/event-stream`, and, when the API key is non-empty, `Authorization: Bearer {key}`.

Build the JSON object in this order. A later step overwrites an earlier key of the same name. `extra_body` is a shallow update: a nested table replaces that key, it does not merge into it.

1. `model`, `messages`, and `stream: true`. An assistant message's `output` key is omitted. That key is only for the Responses API.
2. `tools`, only when the caller passed a list. The summary call passes no list, and the key is omitted. An empty list would send `"tools": []`. Normal rounds send the enabled built-in tools, then `run_skill` when a skill is loaded, then MCP tools.
3. Shallow-merge `extra_body`.
4. For streaming requests, default `stream_options` to `{"include_usage": true}`. For non-streaming requests omit `stream_options` and send `Accept: application/json`.

For DeepSeek Chat Completions, the agent sets `stream: false` for the tool-enabled round immediately following a background shell start, read, stop or clear. A running job alone does not disable streaming. If a reply contains a raw DSML invocation instead of a structured call, the [agent loop](agent-loop.md) also requests the correction without streaming. These overrides last one request. Tool choice stays automatic by default so the model can finish with text. With non-streaming requests the read timeout must accommodate generation of the whole answer.

Do not add `temperature` or `max_tokens` unless they arrive inside `extra_body`. A home request therefore has this shape:

```json
{
  "model": "DeepSeek-V4.1-Flash-1017",
  "messages": [],
  "stream": true,
  "tools": [],
  "chat_template_kwargs": {"reasoning_effort": "max", "thinking": true},
  "stream_options": {"include_usage": true}
}
```

HTTP errors raise `ChatError` with `HTTP {status} from {url}: {body}`. Decode the body as UTF-8 with invalid bytes replaced, and keep the first 2,000 characters. A connection failure raises `ChatError` with `cannot reach {url}: {reason}`. The agent uses [automatic recovery](agent-loop.md#automatic-recovery) for refused, lost or timed-out connections, temporary DNS failures, incomplete reads, premature stream closure and HTTP 408, 429, 500, 502, 503 or 504. An unsupported `Retry-After` value leaves the error for manual handling. Authentication, certificate, malformed request and parsing errors do not trigger automatic recovery.

The rules above are `api = "chat"`, the default. `home` and `deepseek-flash_1` stay on it. `chat_template_kwargs.reasoning_effort` is a local-server flag and is not the OpenAI parameter.

## Responses API

Use `api = "responses"` for `gpt-6.2-sol` or `gpt-6.2-astra`. Both require Responses for function calling and accept `low`, `medium`, `high`, `xhigh`, and `max`. Start with `medium`. Set `effort` under `[providers.openai.extra_body.reasoning]` in `foo-ai.toml`, as shown in [the example settings](../foo-ai.example.toml). The flat `reasoning_effort` setting under `[providers.openai.extra_body]` also works and takes precedence if both are set. The CLI's `--show-thinking` and the desktop's Thinking toggle control the display of reasoning summaries. The desktop page has no editable API-mode or reasoning-table field. Saving records the provider's effective `api` mode, including one inherited from the launch file, and keeps a `reasoning` table already in the settings file. [OpenAI's GPT-6.2 guide](https://developers.openai.com/api/docs/guides/latest-model?model=gpt-6.2-astra)

The URL is `base_url` with one trailing slash removed. A `/chat/completions` suffix is removed. `/responses` is then appended unless the URL already ends with it.

Build the JSON object in this order. A later step overwrites an earlier key of the same name.

1. `model`, `input`, `stream: true`, and `store: false`.
2. `tools`, only when the caller passed a list. A chat tool `{type: "function", function: {name, description, parameters}}` becomes `{type: "function", name, description, parameters}`. A tool that is not that shape is sent as given. The summary call passes no list, and the key is omitted.
3. `reasoning`. Copy `extra_body.reasoning` when it is a table. A string `extra_body.reasoning_effort` sets `reasoning.effort` and is not sent as its own key. When `reasoning` is sent and `summary` is absent, set `summary` to `auto`.
4. Shallow-merge the remaining `extra_body` after dropping `stream_options` and `chat_template_kwargs`. When `store` is `false`, add `reasoning.encrypted_content` to `include` so the transcript can carry reasoning state across requests. An `include` that is not an array is replaced by a one-element array.

`input` is the transcript, in order:

| Message | Item |
| --- | --- |
| `system`, `user`, or `developer` | `{role, content}`. Content that is not a string becomes `""`. |
| assistant with a non-empty `output` list | Those items, in order, except explicitly unfinished `function_call` items. When `store` is `false`, also omit any reasoning item without encrypted content. |
| assistant without `output` | `{role: "assistant", content}` when content is a non-empty string, then one `function_call` per tool call: `call_id`, `name`, and string `arguments`. |
| `tool` | `{type: "function_call_output", call_id, output}`. Output that is not a string becomes `""`. A result is omitted when its call was dropped from the same assistant turn. |

The same SSE line rules apply. Branch on `type` inside the `data:` payload. Ignore any other type.

| Type | Handling |
| --- | --- |
| `error`, `response.failed` | `ChatError` with the error message. A top-level `error` that is present does the same. |
| `response.output_text.delta`, `response.refusal.delta` | Append `delta` when it is a non-empty string, and stream it as answer content. |
| `response.reasoning_summary_text.delta` | Append `delta` when it is a non-empty string, and stream it as reasoning. |
| `response.reasoning_text.delta` | Append `delta` only when no summary delta has been seen. |
| `response.output_item.added` | Do not announce it yet. A function call can still finish with an unfinished status. |
| `response.output_item.done` | Keep the item by `output_index`. Finished function calls are announced after a terminal response event. |
| `response.function_call_arguments.done` | Keep the event's string by `output_index`. It fills in a finished item whose `arguments` is not a non-empty string; a non-empty string on the item wins. |
| `response.completed`, `response.incomplete` | Keep `response.output` and `response.usage`. An object `response.error` is a `ChatError`. `response.output` replaces the items kept from `output_item.done`. |

A one-shot JSON body with an `output` array uses the same item rules and skips the delta rules. Text is the `text` or `refusal` string of each `message` content part. Reasoning is the summary text, or the `reasoning_text` parts when there is no summary. A `function_call` is dispatchable when its status is absent or `completed`; another explicit status keeps it out of the execution queue. A body whose `error` is present raises `ChatError` with that message. A body with no `output` array raises `ChatError` with `unexpected response: ` plus the first 500 characters.

When the stream produced no content, no reasoning, and no output items, but it did produce raw lines and none of those lines started with `data:`, join the raw lines and parse them as one Responses JSON body. If that parse fails, raise `ChatError` with `server closed the stream without a completed response`. An SSE stream must otherwise contain a valid `response.completed` or `response.incomplete` event. EOF or `[DONE]` without one raises the same error.

Finished tool calls use `call_id`, or `call_{position}` when `call_id` is missing or empty, and that id is written onto the item as well, so the replayed `function_call` and its result name the same call. `arguments` is a string. The session stores the output array on the assistant message as `output` when it is non-empty. The next request sends those items back, including the encrypted reasoning item that `store: false` requires, but drops explicitly unfinished function calls so none is replayed without a result, and drops a tool result whose call was dropped from that turn. `content` and `reasoning_content` are still stored, as on a chat turn. The closing round after the step budget stores no tool calls, so it stores no `output` either: a `function_call` item without its result is rejected on the next request.

## Response

Prefer a server-sent event stream. If the content type contains `application/json` and does not contain `text/event-stream`, read one JSON body instead and skip the SSE rules.

SSE lines are UTF-8, with invalid bytes replaced. Strip each line. Ignore an empty line and a line that starts with `:`. A line that starts with `data:` continues after that prefix, stripped once. `data: [DONE]` stops the reader but is not a terminal response event by itself. Any other `data:` payload that is not JSON raises `ChatError` with `invalid stream event: {the first 300 characters of the payload}`.

An event whose `error` is an object raises `ChatError` with that object's `message`, or with the object's text when `message` is absent. An `error` that is not an object raises `ChatError` with its text.

From each event, parse `usage` when present. A later event can carry usage with an empty `choices` array; keep that usage. When `choices` is non-empty, read `choices[0].delta`:

| Delta field | Handling |
| --- | --- |
| `reasoning_content`, else `reasoning` | Append it and stream it to the CLI. |
| `content` | Append it and stream it to the CLI. Null or missing content adds nothing. |
| `tool_calls[]` | Join fragments that share `index`. A missing index is 0. |

A chat SSE stream needs `[DONE]` or a nonempty `choices[0].finish_reason` before EOF. Otherwise discard the partial response and treat the interruption as a temporary failure. This rule does not apply to a one-shot JSON reply.

Tool-call assembly: the latest non-empty `id` replaces the id; `function.name` is concatenated; `function.arguments` is concatenated when it is a string, and a non-string fragment is appended as `json.dumps` of that value. The first time the name becomes non-empty, tell the CLI to print `→` with the name so far. Order the finished calls by the first time each index was seen.

If the stream produced no content, no reasoning, and no tool calls, but it did produce raw lines and none of those lines started with `data:`, join the raw lines with newlines and parse them as one JSON chat body. If that parse fails, raise `ChatError` with `server closed the stream without a completed response`.

A one-shot JSON body uses `choices[0].message`, not `delta`. `content` defaults to `""`. Reasoning is `reasoning_content`, else `reasoning`, else `""`. `tool_calls` defaults to an empty list. A body without `choices[0].message` raises `ChatError` with `unexpected response: ` plus the first 500 characters of the JSON text. Parse `usage` from the top-level object.

The finished assistant message has `content` and `reasoning_content` as strings. Add `tool_calls` only when the list is non-empty. Normalize each call to `type: "function"`, an id or `call_{position}`, and string arguments. The session layer then stores that message, setting `content` to null for a tool turn whose content is empty. A Responses turn also stores `output` when that array is non-empty. See [Session](session.md).

## Usage line

Parse a usage object into prompt tokens, completion tokens, cache hit tokens, and cache miss tokens. A bool counts as 0, not 1. Null counts as 0. An int below 0 counts as 0. A float is truncated toward zero and then clamped at 0. A string of digits, after strip, is an int. Anything else is 0.

- Prompt is `prompt_tokens`. When that count is 0, use `input_tokens + cache_creation_input_tokens + cache_read_input_tokens`.
- Completion is `completion_tokens`. When that count is 0, use `output_tokens`.
- Hit is `prompt_cache_hit_tokens`. When that is 0, use `prompt_tokens_details.cached_tokens` if that details value is an object. When that is also 0, use `input_tokens_details.cached_tokens` if that details value is an object. When that is also 0, use `cache_read_input_tokens`.
- Miss is `prompt_cache_miss_tokens`. When miss is 0, hit is greater than 0, and prompt is greater than hit, set miss to `prompt - hit`.
- `completion_tokens_details.reasoning_tokens` may be present. It is not printed.

When prompt, completion, hit, and miss are all 0, print no line. Otherwise:

- Compact a token count for the context field only. `0` or below prints `0`. A count of at least `1000000` is divided by `1000000`, printed with one decimal place, with a trailing `.0` removed, then `M`. A count of at least `1000` uses `1000` and `K`. A smaller count is the decimal integer. So `999` is `999`, `142000` is `142K`, `178100` is `178.1K`, `1000000` is `1M`, and `1500000` is `1.5M`.
- When `context_window` is greater than 0, the line starts `context {compact prompt}/{compact window}`. Otherwise it starts `context {compact prompt}`.
- Append ` · usage total {prompt} {completion}` using the raw integers, not the compact form.
- When hit plus miss is greater than 0, append ` · cache {percent}%`. The percent is `hit / (hit + miss) * 100`, formatted with two digits after the decimal.

`prompt_tokens` 178100, `completion_tokens` 624, `prompt_cache_hit_tokens` 175641, and `prompt_cache_miss_tokens` 2459 against a window of 1000000 produce:

```text
context 178.1K/1M · usage total 178100 624 · cache 98.62%
```

The same prompt and completion with `prompt_tokens_details.cached_tokens` of 600 and no explicit miss, against a window of 0, produce `context 1K · usage total 1000 10 · cache 60.00%` when completion is 10 and prompt is 1000. Miss was filled in as `1000 - 600`.
