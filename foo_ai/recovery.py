"""Retry only the interrupted provider request, before any tools are dispatched."""

import json
from time import monotonic, sleep

from foo_ai.client import Client, TemporaryProviderError
from foo_ai.runner import active_run

_DELAYS = (1, 2, 4, 8, 15)
_CHECKED_DELAYS = _DELAYS + (30, 60, 120)


def wait(sink, delay):
    """Wait for one retry through the sink's cancellable waiter when it has one."""
    waiter = getattr(sink, "wait_retry", None)
    if waiter is not None:
        waiter(delay)
    else:
        sleep(delay)


def recover(request, sink):
    """Give live turns a bounded recovery window. Never restart an agent turn."""
    budget = active_run.get()
    delays = _CHECKED_DELAYS if budget is not None else _DELAYS
    deadline = None
    checkpoint = getattr(sink, "checkpoint", None)
    rewind = getattr(sink, "rewind", None)
    mark = checkpoint() if checkpoint is not None and rewind is not None else None
    for attempt in range(len(delays) + 1):
        try:
            result = request()
        except TemporaryProviderError as exc:
            if mark is not None:
                rewind(mark)
            if attempt == len(delays):
                raise
            if deadline is None:
                deadline = monotonic() + (300 if budget is not None else 60)
            delay = max(delays[attempt], exc.retry_after)
            if monotonic() + delay >= deadline:
                raise
            if budget is not None:
                budget.take_step()
            if attempt == 0 and sink is not None:
                reason = "Connection interrupted"
                if str(exc).startswith("HTTP "):
                    reason = str(exc).partition(" from ")[0]
                sink.status(f"\n{reason}. Retrying this request in {delay}s with backoff.\n")
            wait(sink, delay)
            if monotonic() >= deadline:
                raise
        else:
            if attempt and sink is not None:
                sink.status("\nProvider recovered.\n")
            return result


_DSML_OPEN = ("<｜DSML｜ calls>", "<｜DSML｜ tool_calls>")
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


def complete_round(agent, schemas, correcting):
    def request():
        sent = list(agent.session.messages)
        if correcting:
            sent.append({"role": "user", "content": _TOOL_CORRECTION})
        sink = agent.sink
        if sink is not None and agent.provider.api == "chat":
            sink = _ContentGuard(sink)
        client = agent.client
        if isinstance(client, Client) and agent.provider.api == "chat" and schemas:
            deepseek = agent.provider.model.lower().split("/")[-1].startswith("deepseek")
            if correcting or (deepseek and _after_job_operation(sent)):
                client = client.non_streaming()
        completion = client.complete(sent, schemas, sink)
        leaked = (
            agent.provider.api == "chat"
            and not completion.tool_calls
            and completion.content.lstrip().startswith(_DSML_OPEN)
            and "<｜DSML｜ invoke " in completion.content
        )
        if isinstance(sink, _ContentGuard) and not leaked:
            sink.finish(completion.content)
        return sent, completion, leaked

    return recover(request, agent.sink)
