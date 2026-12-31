"""Detect leaked chat tool markup and request a correction without streaming."""

import json

from foo_ai.client import ChatError, Client

_DSML_PREFIXES = ("<｜DSML｜", "<|DSML|")
_DSML_OPEN = tuple(f"{prefix} {tag}>" for prefix in _DSML_PREFIXES for tag in ("calls", "tool_calls"))
_TOOL_CORRECTION = (
    "The previous response printed tool markup. No tool ran. Continue using the "
    "provided tool calling interface, or give a final answer in plain text. "
    "For background job status use the shell tool with the read argument, "
    "not a separate read tool."
)


def _after_job_operation(messages):
    """Look only at the batch that produced the current tool results."""
    if not messages or messages[-1].get("role") != "tool":
        return False
    for message in reversed(messages):
        if message.get("role") == "tool":
            continue
        for call in message.get("tool_calls") or []:
            function = call.get("function", {})
            if function.get("name") != "shell":
                continue
            try:
                args = json.loads(function.get("arguments", ""))
            except (TypeError, ValueError):
                continue
            if isinstance(args, dict) and (args.get("background") is True or "read" in args or "id" in args):
                return True
        break
    return False


class _ContentGuard:
    """Hold only a possible leading DSML block, even across stream chunks."""

    def __init__(self, sink):
        self.reasoning = sink.reasoning
        self.tool_name = sink.tool_name
        self._send = sink.content
        self.prefix = ""
        self.streaming = False
        self.holding = False

    def content(self, piece):
        if self.streaming:
            self._send(piece)
            return
        if self.holding:
            return
        self.prefix += piece
        start = self.prefix.lstrip()
        if start.startswith(_DSML_OPEN):
            self.holding = True
        elif not any(tag.startswith(start) for tag in _DSML_OPEN):
            self.streaming = True
            self._send(self.prefix)

    def finish(self, content):
        if not self.streaming and content:
            self._send(content)


def complete(provider, client, messages, schemas, sink, correcting):
    sent = list(messages)
    if correcting:
        sent.append({"role": "user", "content": _TOOL_CORRECTION})
    if sink is not None and provider.api == "chat":
        sink = _ContentGuard(sink)
    if isinstance(client, Client) and provider.api == "chat" and schemas:
        deepseek = provider.model.lower().split("/")[-1].startswith("deepseek")
        if correcting or (deepseek and _after_job_operation(sent)):
            client = client.non_streaming()
    completion = client.complete(sent, schemas, sink)
    leaked = (
        provider.api == "chat"
        and not completion.tool_calls
        and completion.content.lstrip().startswith(_DSML_OPEN)
        and any(f"{prefix} invoke " in completion.content for prefix in _DSML_PREFIXES)
    )
    if isinstance(sink, _ContentGuard) and not leaked:
        sink.finish(completion.content)
    return sent, completion, leaked


def retry(sink, last_step, budget):
    if last_step or (budget is not None and not budget.remaining):
        raise ChatError("Provider returned DSML text instead of a tool call. No tool ran.")
    if sink is not None:
        sink.status("\nReceived DSML text instead of a tool call. Retrying without streaming.\n")
