"""Compress, summarize, or discard a transcript that no longer fits."""

from __future__ import annotations

from foo_ai.client import ChatError, TemporaryProviderError
from foo_ai.prompt import SUMMARY_PROMPT
from foo_ai.runner import active_run
from foo_ai.recovery import recover
from foo_ai.usage import parse_usage

_PRUNED = "[... tool result middle pruned ...]"
_DISCARD = "Earlier turns were removed to fit the context window."
_SUMMARY_LEAD = "Earlier conversation, summarized:\n"
_TRUNCATED = "\n…[summary truncated]"
TODO_NUDGE_PREFIX = "[todo] Your task list still has open items."


_CONTEXT_ERROR_HINTS = (
    "context_length_exceeded",
    "maximum context length",
    "context length exceeded",
    "exceeds the context length",
    "exceeds the context window",
    "context window exceeded",
    "prompt is too long",
    "too many tokens in the prompt",
)


def _context_length_error(exc: ChatError) -> bool:
    if isinstance(exc, TemporaryProviderError):
        return False
    text = str(exc).lower()
    if text.startswith("http 429") or "rate limit" in text:
        return False
    return any(hint in text for hint in _CONTEXT_ERROR_HINTS)


def transcript_chars(messages: list[dict]) -> int:
    total = 0
    for message in messages:
        # Approximate 1,024 tokens per image at the initial text ratio.
        total += 4096 * len(message.get("images", ()))
        for key in ("content", "reasoning_content", "name"):
            value = message.get(key)
            if isinstance(value, str):
                total += len(value)
        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            arguments = function.get("arguments")
            if isinstance(name, str):
                total += len(name)
            if isinstance(arguments, str):
                total += len(arguments)
        output = message.get("output")
        if isinstance(output, list):
            total += _encrypted_chars(output)
    return total


def _encrypted_chars(output: list) -> int:
    """The encrypted reasoning a Responses turn sends back.

    The text of those items repeats ``content`` and ``reasoning_content``, which
    are counted already, so only the encrypted blob is extra. It travels with
    the next request and is billed as input.
    """
    total = 0
    for item in output:
        if isinstance(item, dict):
            value = item.get("encrypted_content")
            if isinstance(value, str):
                total += len(value)
    return total


class Context:
    def __init__(self) -> None:
        self.ratio = 0.25

    def tokens(self, messages: list[dict]) -> int:
        return int(transcript_chars(messages) * self.ratio)

    def observe(self, messages: list[dict], raw_usage: object) -> None:
        if not isinstance(raw_usage, dict):
            return
        usage = parse_usage(raw_usage)
        chars = transcript_chars(messages)
        if chars <= 0 or usage.prompt <= 0:
            return
        ratio = usage.prompt / chars
        if 0.05 < ratio < 2:
            self.ratio = ratio

    def fit(self, session, window: int, client, sink) -> None:
        if window <= 0:
            return
        trigger = window * 80 // 100 or 1
        hard = max(1, window - 256)
        tail_budget = max(1, window * 16 // 100)
        if self.tokens(session.messages) < trigger:
            return
        if _compress(session.messages):
            session.save()
            _status(sink, "Compressed old tool results.")
        if self.tokens(session.messages) < trigger:
            return
        if self._live_turn_tokens(session.messages) >= window:
            _status(sink, "The latest turn alone exceeds the context window.")
            return
        self._summarize(session, tail_budget, window, client, sink)
        self._discard(session, trigger, hard, window, sink)

    def _live_turn_tokens(self, messages: list[dict]) -> int:
        last_user = _last_user(messages)
        if last_user is None:
            return 0
        return self.tokens([messages[0], *messages[last_user:]])

    def _summary_limit(self, window: int) -> int:
        # Keep the summary request well under the window so the reply fits too.
        budget = int((window * 7 // 10) / self.ratio) - len(SUMMARY_PROMPT)
        return min(40_000, max(200, budget))

    def _summarize(self, session, tail_budget: int, window: int, client, sink) -> None:
        prefix, tail = self._prefix_and_tail(session.messages, tail_budget)
        if not prefix or self.tokens(prefix) < 400:
            return
        room = transcript_chars(prefix) // 2 - len(_SUMMARY_LEAD) - len(_TRUNCATED)
        if room <= 0:
            return
        _status(sink, "Summarizing earlier turns.")
        summary_messages = [
            {"role": "system", "content": SUMMARY_PROMPT},
            {"role": "user", "content": _summary_source(prefix, self._summary_limit(window))},
        ]
        try:
            reply = recover(lambda: client.complete(summary_messages, None, None), sink)
        except ChatError as exc:
            if active_run.get() is not None:
                raise
            _status(sink, f"Summary skipped: {exc}")
            return
        body = (reply.content or "").strip()
        if not body:
            body = _DISCARD
        limit = min(8000, room)
        if len(body) > limit:
            body = body[:limit] + _TRUNCATED
        summary = {"role": "user", "content": _SUMMARY_LEAD + body}
        session.messages = [session.messages[0], summary, *tail]
        session.save()

    def _prefix_and_tail(self, messages: list[dict], tail_budget: int) -> tuple[list[dict], list[dict]]:
        last_user = _last_user(messages)
        if last_user is None:
            return [], []
        start = last_user
        while start > 0 and self.tokens(messages[start - 1 :]) <= tail_budget:
            start -= 1
        while start > 1 and messages[start].get("role") == "tool":
            start -= 1
        if start <= 0:
            return [], []
        return messages[1:start], messages[start:]

    def _discard(self, session, trigger: int, hard: int, window: int, sink) -> None:
        if self.tokens(session.messages) < hard:
            return
        messages = session.messages
        last_user = _last_user(messages)
        if last_user is None:
            return
        system = messages[0]
        suffix = messages[last_user:]
        suffix_tokens = self.tokens([system, *suffix])
        if suffix_tokens >= window:
            return
        target = trigger if suffix_tokens < trigger else hard
        groups = _groups(messages[1:last_user])
        dropped = False
        while groups and self.tokens(_assemble(system, groups, suffix, dropped)) >= target:
            groups.pop(0)
            dropped = True
        if not dropped:
            return
        session.messages = _assemble(system, groups, suffix, True)
        session.save()
        _status(sink, "Discarded earlier turns.")

    def force_discard(self, session, window: int, sink) -> bool:
        """Drop the oldest turns after the provider rejects the request as too long."""
        if window <= 0:
            return False
        messages = session.messages
        chars = transcript_chars(messages)
        last_user = _last_user(messages)
        if last_user is None:
            return False
        system = messages[0]
        suffix = messages[last_user:]
        if self.tokens([system, *suffix]) >= window:
            return False
        groups = _groups(messages[1:last_user])
        if not groups:
            return False
        target = max(1, window // 2)
        # Even below the target, the retry must shrink after adding the marker.
        remaining = chars + len(_DISCARD)
        for count, group in enumerate(groups, 1):
            remaining -= transcript_chars(group)
            if remaining < chars and int(remaining * self.ratio) < target:
                break
        if remaining >= chars:
            return False
        session.messages = _assemble(system, groups[count:], suffix, True)
        if chars > 0:
            # The provider rejected the old transcript, so the estimate was low.
            self.ratio = min(2.0, max(self.ratio, window / chars * 1.1))
        session.save()
        _status(sink, "Discarded earlier turns.")
        return True


def _compress(messages: list[dict]) -> bool:
    changed = False
    for message in messages:
        if message.get("role") != "tool":
            continue
        content = message.get("content")
        if not isinstance(content, str) or len(content) <= 8192:
            continue
        message["content"] = content[:4096] + _PRUNED + content[-1024:]
        changed = True
    return changed


def _groups(messages: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            group = [message]
            index += 1
            while index < len(messages) and messages[index].get("role") == "tool":
                group.append(messages[index])
                index += 1
            groups.append(group)
        else:
            groups.append([message])
            index += 1
    return groups


def _assemble(system: dict, groups: list[list[dict]], suffix: list[dict], dropped: bool) -> list[dict]:
    messages = [system]
    if dropped:
        messages.append({"role": "user", "content": _DISCARD})
    for group in groups:
        messages.extend(group)
    messages.extend(suffix)
    return messages


def _is_nudge(message: dict) -> bool:
    if message.get("role") != "user":
        return False
    content = message.get("content")
    return isinstance(content, str) and content.startswith(TODO_NUDGE_PREFIX)


def _last_user(messages: list[dict]) -> int | None:
    """The latest user message, skipping internal todo nudges."""
    last = None
    fallback = None
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        fallback = index
        if not _is_nudge(message):
            last = index
    return last if last is not None else fallback


def _summary_source(prefix: list[dict], limit: int = 40_000) -> str:
    text = "\n".join(_render(message) for message in prefix)
    if len(text) > limit:
        return text[:limit] + "\n…[truncated]"
    return text


def _render(message: dict) -> str:
    role = message.get("role")
    content = message.get("content")
    if not isinstance(content, str):
        content = ""
    if role == "tool":
        if len(content) > 300:
            total = len(content)
            content = content[:300] + f"\n…[snipped, {total} chars total]"
        name = message.get("name")
        if not isinstance(name, str):
            name = ""
        return f"[tool {name}] {content}"
    if role == "assistant":
        names: list[str] = []
        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if isinstance(name, str) and name:
                names.append(name)
        called = ", ".join(names)
        if content and called:
            return f"[assistant] {content}\n[called {called}]"
        if called:
            return f"[assistant] [called {called}]"
        return f"[assistant] {content}"
    role_name = role if isinstance(role, str) else ""
    return f"[{role_name}] {content}"


def _status(sink, text: str) -> None:
    if sink is not None:
        sink.status("\n" + text + "\n")
