"""HTTP chat client: one streaming completion, no retries."""

from __future__ import annotations

import copy
import errno
import http.client
import json
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace

from foo_ai.config import Provider, completions_url, responses_url


class ChatError(Exception):
    """The provider rejected the call or the stream could not be read."""


class TemporaryProviderError(ChatError):
    """The same request may succeed once the provider is available."""

    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def _connection_error(url, reason):
    transient = isinstance(
        reason, (ConnectionError, TimeoutError, http.client.IncompleteRead, ssl.SSLEOFError)
    )
    if isinstance(reason, socket.gaierror):
        transient = reason.errno == socket.EAI_AGAIN
    elif isinstance(reason, OSError) and reason.errno in (
        errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH,
    ):
        transient = True
    error = TemporaryProviderError if transient else ChatError
    return error(f"cannot reach {url}: {reason}")


@dataclass
class Completion:
    content: str = ""
    reasoning_content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict | None = None
    output: list[dict] = field(default_factory=list)


class Client:
    def __init__(self, provider: Provider, timeout: float | None = None):
        self.provider = provider
        self.timeout = timeout

    def non_streaming(self):
        """Keep subclass budgets and timeouts, overriding only this request."""
        client = copy.copy(self)
        client.provider = replace(self.provider, extra_body={**self.provider.extra_body, "stream": False})
        return client

    def complete(self, messages: list[dict], tools: list[dict] | None, sink) -> Completion:
        responses = self.provider.api == "responses"
        if responses:
            url = responses_url(self.provider.base_url)
            payload = _responses_payload(self.provider, messages, tools)
        else:
            url = completions_url(self.provider.base_url)
            payload = _chat_payload(self.provider, messages, tools)
        response = self._open(url, payload)
        try:
            content_type = response.headers.get("Content-Type", "")
            lowered = content_type.lower()
            json_body = "application/json" in lowered and "text/event-stream" not in lowered
            if json_body:
                text = response.read().decode("utf-8", "replace")
                completion = (
                    _completion_from_responses_json(text) if responses else _completion_from_json(text)
                )
            elif responses:
                completion = _read_responses_sse(response, sink)
            else:
                completion = _read_sse(response, sink)
        except (OSError, http.client.HTTPException) as exc:
            raise _connection_error(url, exc) from None
        finally:
            response.close()
        if json_body:
            _replay(completion, sink)
        return completion

    def _open(self, url: str, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if payload["stream"] else "application/json",
        }
        if self.provider.api_key:
            headers["Authorization"] = f"Bearer {self.provider.api_key}"
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            return urllib.request.urlopen(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            try:
                text = exc.read(8000).decode("utf-8", "replace")[:2000]
            except (OSError, http.client.HTTPException):
                text = str(exc.reason)
            finally:
                exc.close()
            message = f"HTTP {exc.code} from {url}: {text}"
            if exc.code in (408, 429, 500, 502, 503, 504):
                wait = (exc.headers or {}).get("Retry-After", "").strip()
                if not wait:
                    raise TemporaryProviderError(message) from None
                # A whole number of seconds sets a minimum wait. An HTTP-date, a
                # fraction, or a number too large for any recovery window is
                # unsupported and leaves the error for manual handling.
                if wait.isascii() and wait.isdecimal() and len(wait) <= 9:
                    raise TemporaryProviderError(message, int(wait)) from None
            raise ChatError(message) from None
        except urllib.error.URLError as exc:
            raise _connection_error(url, exc.reason) from None
        except OSError as exc:
            raise _connection_error(url, exc) from None


def _completion_from_json(text: str) -> Completion:
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        raise ChatError(f"unexpected response: {text[:500]}") from None
    return _completion_from_body(body, text)


def _completion_from_body(body: object, text: str) -> Completion:
    if not isinstance(body, dict):
        raise ChatError(f"unexpected response: {text[:500]}")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else None
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise ChatError(f"unexpected response: {text[:500]}") from None
    if not isinstance(message, dict):
        raise ChatError(f"unexpected response: {text[:500]}")
    content = message.get("content")
    if not isinstance(content, str):
        content = ""
    if "reasoning_content" in message and message["reasoning_content"] is not None:
        reasoning = message["reasoning_content"]
    elif message.get("reasoning") is not None:
        reasoning = message["reasoning"]
    else:
        reasoning = ""
    if not isinstance(reasoning, str):
        reasoning = ""
    tool_calls = _normalize_calls(message.get("tool_calls") or [])
    return Completion(
        content=content,
        reasoning_content=reasoning,
        tool_calls=tool_calls,
        usage=usage,
    )


def _normalize_calls(calls: object) -> list[dict]:
    if not isinstance(calls, list):
        return []
    result: list[dict] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = function.get("name")
        if not isinstance(name, str):
            name = "" if name is None else str(name)
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            argument_text = arguments
        elif arguments is None:
            argument_text = ""
        else:
            argument_text = json.dumps(arguments)
        call_id = call.get("id")
        if not isinstance(call_id, str) or call_id == "":
            call_id = f"call_{len(result)}"
        result.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": argument_text},
            }
        )
    return result


def _replay(completion: Completion, sink) -> None:
    """Print a finished body that was not streamed, as the streamed chunks would have been."""
    if sink is None:
        return
    if completion.reasoning_content:
        sink.reasoning(completion.reasoning_content)
    if completion.content:
        sink.content(completion.content)
    for call in completion.tool_calls:
        name = call["function"]["name"]
        if name:
            sink.tool_name(name)


def _read_sse(response, sink) -> Completion:
    content: list[str] = []
    reasoning: list[str] = []
    slots: dict[int, dict] = {}
    order: list[int] = []
    usage = None
    raw_lines: list[str] = []
    saw_data = False
    finished = False

    while True:
        raw = response.readline()
        if not raw:
            break
        line = raw.decode("utf-8", "replace").strip()
        raw_lines.append(line)
        if line == "" or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        saw_data = True
        payload = line[5:].strip()
        if payload == "[DONE]":
            finished = True
            break
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            raise ChatError(f"invalid stream event: {payload[:300]}") from None
        if not isinstance(event, dict):
            raise ChatError(f"invalid stream event: {payload[:300]}")
        if "error" in event:
            raise ChatError(_error_text(event["error"]))
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        if choices[0].get("finish_reason"):
            finished = True
        delta = choices[0].get("delta")
        if not isinstance(delta, dict):
            continue
        piece = _delta_text(delta, "reasoning_content", "reasoning")
        if piece:
            reasoning.append(piece)
            if sink is not None:
                sink.reasoning(piece)
        piece = delta.get("content")
        if isinstance(piece, str) and piece:
            content.append(piece)
            if sink is not None:
                sink.content(piece)
        fragments = delta.get("tool_calls")
        if isinstance(fragments, list):
            for fragment in fragments:
                if isinstance(fragment, dict):
                    _add_fragment(slots, order, fragment, sink)

    if not content and not reasoning and not slots and raw_lines and not saw_data:
        blob = "\n".join(raw_lines)
        try:
            body = json.loads(blob)
        except json.JSONDecodeError:
            raise ChatError("server closed the stream without a completed response") from None
        completion = _completion_from_body(body, blob)
        _replay(completion, sink)
        return completion

    if not finished:
        raise TemporaryProviderError("server closed the stream without a completed response")

    tool_calls = []
    for position, index in enumerate(order):
        slot = slots[index]
        call_id = slot["id"] or f"call_{position}"
        tool_calls.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": slot["name"], "arguments": slot["arguments"]},
            }
        )
    return Completion(
        content="".join(content),
        reasoning_content="".join(reasoning),
        tool_calls=tool_calls,
        usage=usage,
    )


def _delta_text(delta: dict, primary: str, fallback: str) -> str:
    if primary in delta and delta[primary] is not None:
        value = delta[primary]
    elif delta.get(fallback) is not None:
        value = delta[fallback]
    else:
        return ""
    return value if isinstance(value, str) else ""


def _add_fragment(slots: dict[int, dict], order: list[int], fragment: dict, sink) -> None:
    index = fragment.get("index", 0)
    if not isinstance(index, int) or isinstance(index, bool):
        index = 0
    slot = slots.get(index)
    if slot is None:
        slot = {"id": "", "name": "", "arguments": "", "announced": False}
        slots[index] = slot
        order.append(index)
    call_id = fragment.get("id")
    if isinstance(call_id, str) and call_id:
        slot["id"] = call_id
    function = fragment.get("function")
    if not isinstance(function, dict):
        return
    name = function.get("name")
    if isinstance(name, str) and name:
        slot["name"] += name
        if not slot["announced"] and slot["name"]:
            slot["announced"] = True
            if sink is not None:
                sink.tool_name(slot["name"])
    if "arguments" in function and function["arguments"] is not None:
        argument = function["arguments"]
        if isinstance(argument, str):
            slot["arguments"] += argument
        else:
            slot["arguments"] += json.dumps(argument)


def _error_text(error: object) -> str:
    if isinstance(error, dict):
        message = error.get("message")
        if message is not None:
            return str(message)
        return json.dumps(error, ensure_ascii=False)
    if isinstance(error, str):
        return error
    return json.dumps(error, ensure_ascii=False)


def _chat_payload(provider: Provider, messages: list[dict], tools: list[dict] | None) -> dict:
    payload: dict = {
        "model": provider.model,
        "messages": _chat_messages(messages, vision=provider.vision),
        "stream": True,
    }
    if tools is not None:
        payload["tools"] = tools
    for key, value in provider.extra_body.items():
        payload[key] = value
    if not payload["stream"]:
        payload.pop("stream_options", None)
    elif "stream_options" not in payload:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _image_content(text: str, images: list[str], *, responses: bool) -> list[dict]:
    parts = [{"type": "input_text" if responses else "text", "text": text}] if text else []
    for url in images:
        if responses:
            parts.append({"type": "input_image", "image_url": url})
        else:
            parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _flush_images(items: list[dict], pending: list[str], *, responses: bool) -> None:
    # Keep all results contiguous with the assistant's parallel calls.
    if pending:
        content = _image_content("Images from the preceding tool results:", pending, responses=responses)
        items.append({"role": "user", "content": content})
        pending.clear()


def _chat_messages(messages: list[dict], *, vision: bool = False) -> list[dict]:
    """Chat Completions messages. Drop ``output``, which only the Responses API sends back.

    Images ride in ``images`` on user and tool messages. A vision provider reads
    them as parts; a run of tool results is followed by one user message holding
    the images, because tool messages themselves carry text only.
    """
    cleaned: list[dict] = []
    pending: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            cleaned.append(message)
            continue
        item = message.copy()
        item.pop("output", None)
        item.pop("subagent", None)
        images = item.pop("images", [])
        if item.get("role") == "tool":
            if vision:
                pending.extend(images)
        else:
            _flush_images(cleaned, pending, responses=False)
            if vision and images and item.get("role") == "user":
                item["content"] = _image_content(item.get("content", ""), images, responses=False)
        cleaned.append(item)
    _flush_images(cleaned, pending, responses=False)
    return cleaned


def _responses_payload(provider: Provider, messages: list[dict], tools: list[dict] | None) -> dict:
    extra = dict(provider.extra_body)
    effort = extra.pop("reasoning_effort", None)
    extra.pop("stream_options", None)
    extra.pop("chat_template_kwargs", None)
    reasoning = extra.pop("reasoning", None)
    if not isinstance(reasoning, dict):
        reasoning = {}
    else:
        reasoning = dict(reasoning)
    if isinstance(effort, str) and effort.strip():
        reasoning["effort"] = effort.strip()
    payload: dict = {
        "model": provider.model,
        "input": _responses_input(messages, store=extra.get("store", False), vision=provider.vision),
        "stream": True,
        "store": False,
    }
    if tools is not None:
        payload["tools"] = _responses_tools(tools)
    if reasoning:
        if "summary" not in reasoning:
            reasoning["summary"] = "auto"
        payload["reasoning"] = reasoning
    for key, value in extra.items():
        payload[key] = value
    if payload["store"] is False:
        include = payload.get("include")
        include = list(include) if isinstance(include, list) else []
        if "reasoning.encrypted_content" not in include:
            payload["include"] = [*include, "reasoning.encrypted_content"]
    return payload


def _responses_input(messages: list[dict], *, store: bool, vision: bool = False) -> list[dict]:
    items: list[dict] = []
    pending: list[str] = []
    call_ids: set[str] = set()
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role != "tool":
            _flush_images(items, pending, responses=True)
            # Tool results belong to the assistant turn that produced their
            # calls. Do not let an earlier turn's call ID admit a later orphan.
            call_ids.clear()
        if role in {"system", "user", "developer"}:
            content = message.get("content")
            content = content if isinstance(content, str) else ""
            if vision and role == "user" and message.get("images"):
                content = _image_content(content, message["images"], responses=True)
            items.append({"role": role, "content": content})
            continue
        if role == "assistant":
            output = message.get("output")
            if isinstance(output, list) and output:
                for item in output:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "function_call" and not _finished_function_call(item):
                        continue
                    if (
                        store is False
                        and item.get("type") == "reasoning"
                        and not item.get("encrypted_content")
                    ):
                        continue
                    items.append(item)
                    if item.get("type") == "function_call":
                        call_id = item.get("call_id")
                        call_ids.add(call_id if isinstance(call_id, str) else "")
                continue
            content = message.get("content")
            if isinstance(content, str) and content:
                items.append({"role": "assistant", "content": content})
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                name = function.get("name")
                arguments = function.get("arguments")
                call_id = call.get("id")
                call_id = call_id if isinstance(call_id, str) else ""
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": name if isinstance(name, str) else "",
                        "arguments": arguments if isinstance(arguments, str) else "",
                    }
                )
                call_ids.add(call_id)
            continue
        if role == "tool":
            call_id = message.get("tool_call_id")
            call_id = call_id if isinstance(call_id, str) else ""
            if call_id not in call_ids:
                # The matching call was filtered out, so replaying its result
                # would send an orphaned function_call_output.
                continue
            content = message.get("content")
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": content if isinstance(content, str) else "",
                }
            )
            if vision:
                pending.extend(message.get("images", []))
    _flush_images(items, pending, responses=True)
    return items


def _responses_tools(tools: list[dict]) -> list[dict]:
    converted: list[dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if tool.get("type") == "function" and isinstance(function, dict):
            item: dict = {"type": "function", "name": function.get("name", "")}
            if "description" in function:
                item["description"] = function["description"]
            if "parameters" in function:
                item["parameters"] = function["parameters"]
            converted.append(item)
        else:
            converted.append(tool)
    return converted


def _completion_from_responses_json(text: str) -> Completion:
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        raise ChatError(f"unexpected response: {text[:500]}") from None
    if not isinstance(body, dict):
        raise ChatError(f"unexpected response: {text[:500]}")
    if body.get("error"):
        raise ChatError(_error_text(body["error"]))
    output = body.get("output")
    if not isinstance(output, list):
        raise ChatError(f"unexpected response: {text[:500]}")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else None
    return _completion_from_output(output, usage, "", "")


def _completion_from_output(
    output: list,
    usage: dict | None,
    streamed_content: str,
    streamed_reasoning: str,
) -> Completion:
    items = [item for item in output if isinstance(item, dict)]
    content = streamed_content if streamed_content else _message_text(items)
    reasoning = streamed_reasoning if streamed_reasoning else _reasoning_text(items)
    return Completion(
        content=content,
        reasoning_content=reasoning,
        tool_calls=_calls_from_output(items),
        usage=usage,
        output=items,
    )


def _message_text(output: list) -> str:
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part.get("refusal"), str):
                parts.append(part["refusal"])
    return "".join(parts)


def _reasoning_text(output: list) -> str:
    summaries: list[str] = []
    raw: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "reasoning":
            continue
        summary = item.get("summary")
        if isinstance(summary, list):
            for part in summary:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    summaries.append(part["text"])
        content = item.get("content")
        if isinstance(content, list):
            for part in content:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "reasoning_text"
                    and isinstance(part.get("text"), str)
                ):
                    raw.append(part["text"])
    return "".join(summaries or raw)


def _finished_function_call(item: object) -> bool:
    if not isinstance(item, dict) or item.get("type") != "function_call":
        return False
    status = item.get("status")
    return status is None or status == "completed"


def _calls_from_output(output: list) -> list[dict]:
    calls: list[dict] = []
    for item in output:
        if not _finished_function_call(item):
            continue
        name = item.get("name")
        arguments = item.get("arguments")
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or call_id == "":
            call_id = f"call_{len(calls)}"
            # The item is stored on the assistant message and replayed on the
            # next request, so it has to name the same call as its result.
            item["call_id"] = call_id
        calls.append(
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name if isinstance(name, str) else "",
                    "arguments": arguments if isinstance(arguments, str) else "",
                },
            }
        )
    return calls


def _fill_arguments(items: list, indices: list[int], arguments: dict[int, str]) -> None:
    """Keep streamed function-call arguments that the finished item does not carry.

    The arguments event and the item event arrive in either order, and a server
    may finish the item with an empty ``arguments``. The item is stored on the
    assistant message, so the text the arguments event carried is put back.
    """
    for index, item in zip(indices, items):
        if not isinstance(item, dict) or item.get("type") != "function_call":
            continue
        current = item.get("arguments")
        if isinstance(current, str) and current:
            continue
        value = arguments.get(index)
        if isinstance(value, str):
            item["arguments"] = value


def _read_responses_sse(response, sink) -> Completion:
    content: list[str] = []
    reasoning: list[str] = []
    saw_summary = False
    done_items: dict[int, dict] = {}
    call_arguments: dict[int, str] = {}
    final_output: list | None = None
    usage = None
    raw_lines: list[str] = []
    saw_data = False
    saw_terminal = False

    while True:
        raw = response.readline()
        if not raw:
            break
        line = raw.decode("utf-8", "replace").strip()
        raw_lines.append(line)
        if line == "" or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        saw_data = True
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            raise ChatError(f"invalid stream event: {payload[:300]}") from None
        if not isinstance(event, dict):
            raise ChatError(f"invalid stream event: {payload[:300]}")
        if event.get("error"):
            raise ChatError(_error_text(event["error"]))
        kind = event.get("type")
        if kind in {"error", "response.failed"}:
            failed = event.get("response") if kind == "response.failed" else None
            error = failed.get("error") if isinstance(failed, dict) else None
            if error is None:
                error = event.get("message", event)
            raise ChatError(_error_text(error))
        if kind in {"response.output_text.delta", "response.refusal.delta"}:
            piece = event.get("delta")
            if isinstance(piece, str) and piece:
                content.append(piece)
                if sink is not None:
                    sink.content(piece)
            continue
        if kind == "response.reasoning_summary_text.delta":
            piece = event.get("delta")
            if isinstance(piece, str) and piece:
                saw_summary = True
                reasoning.append(piece)
                if sink is not None:
                    sink.reasoning(piece)
            continue
        if kind == "response.reasoning_text.delta" and not saw_summary:
            piece = event.get("delta")
            if isinstance(piece, str) and piece:
                reasoning.append(piece)
                if sink is not None:
                    sink.reasoning(piece)
            continue
        if kind == "response.output_item.added":
            # Wait for the finished item before presenting a tool call. An
            # added call can still finish as incomplete and must not look as
            # though it was dispatched.
            continue
        if kind == "response.output_item.done":
            item = event.get("item")
            index = event.get("output_index", 0)
            if isinstance(item, dict) and isinstance(index, int) and not isinstance(index, bool):
                done_items[index] = item
            continue
        if kind == "response.function_call_arguments.done":
            index = event.get("output_index", 0)
            arguments = event.get("arguments")
            if isinstance(index, int) and not isinstance(index, bool) and isinstance(arguments, str):
                call_arguments[index] = arguments
            continue
        if kind in {"response.completed", "response.incomplete"}:
            body = event.get("response")
            if not isinstance(body, dict):
                continue
            saw_terminal = True
            if body.get("error"):
                raise ChatError(_error_text(body["error"]))
            if isinstance(body.get("usage"), dict):
                usage = body["usage"]
            output = body.get("output")
            if isinstance(output, list):
                final_output = output

    if not content and not reasoning and final_output is None and not done_items and raw_lines and not saw_data:
        blob = "\n".join(raw_lines)
        try:
            json.loads(blob)
        except json.JSONDecodeError:
            raise ChatError("server closed the stream without a completed response") from None
        completion = _completion_from_responses_json(blob)
        _replay(completion, sink)
        return completion

    if not saw_terminal:
        raise TemporaryProviderError("server closed the stream without a completed response")

    if isinstance(final_output, list):
        items = final_output
        indices = list(range(len(items)))
    else:
        indices = sorted(done_items)
        items = [done_items[index] for index in indices]
    _fill_arguments(items, indices, call_arguments)
    streamed_content = "".join(content)
    streamed_reasoning = "".join(reasoning)
    completion = _completion_from_output(items, usage, streamed_content, streamed_reasoning)
    if sink is not None:
        if not streamed_content and completion.content:
            sink.content(completion.content)
        if not streamed_reasoning and completion.reasoning_content:
            sink.reasoning(completion.reasoning_content)
        for item in items:
            if not _finished_function_call(item):
                continue
            name = item.get("name")
            if isinstance(name, str) and name:
                sink.tool_name(name)
    return completion
