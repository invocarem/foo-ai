"""The step loop: fit the transcript, stream one completion, run tool calls in order."""

from __future__ import annotations

import json

from foo_ai.client import ChatError, Client
from foo_ai.context import Context, TODO_NUDGE_PREFIX
from foo_ai.runner import active_run, RunStopped
from foo_ai.skill import render_inline, run_subagent
from foo_ai.tools import ASK_DISMISSED, ASK_NO_USER, ASK_SKIPPED
from foo_ai.usage import format_usage_line, parse_usage
from foo_ai.vision import ToolResult

_STOP = "Stopped: tool-call limit reached before a final answer."
_NUDGE_LIMIT = 2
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


def _context_length_error(exc: ChatError) -> bool:
    text = str(exc).lower()
    if text.startswith("http 429") or "rate limit" in text:
        return False
    return any(hint in text for hint in _CONTEXT_ERROR_HINTS)


def todo_nudge(items: list[dict]) -> str:
    lines = "\n".join(f"- [{item['status']}] {item['content']}" for item in items)
    return (
        TODO_NUDGE_PREFIX + " Continue the work, update the list with todo_write, "
        "and do not give the final answer until every item is completed or you have removed it. "
        "If an open item is a decision only the user can make, call ask instead of assuming an answer.\n"
        + lines
    )


class Agent:
    def __init__(self, provider, session, toolbox, client, sink, max_steps: int, *, subagents=None):
        self.subagents = subagents or {}
        self.provider = provider
        self.session = session
        self.toolbox = toolbox
        self.client = client
        self.sink = sink
        self.max_steps = max_steps
        self.context = Context()
        self._todo_nudges = 0
        self._asked = False
        self.toolbox.skill_runner = self._execute_skill

    def reset(self) -> str:
        self.context.ratio = 0.25
        self._begin_request()
        note = self.session.reset()
        self.toolbox.decisions.clear()
        return note

    def run_slash(self, command: str, name: str, arguments: str) -> str | None:
        skill = self.toolbox.skills.get(name)
        if skill is None:
            return None
        if skill.run == "inline":
            return self.ask(render_inline(skill.body, arguments))
        arguments = self._child_arguments(skill, arguments)
        if arguments is None:
            return None
        self._begin_request()
        if self.session.repair():
            self.session.save()
        self.session.add_user(command, subagent={"name": name, "arguments": arguments})
        self.session.save()
        return self._child(skill, arguments)

    def _child_arguments(self, skill, arguments: str) -> str | None:
        if arguments == "":
            arguments = skill.task
        if arguments != "":
            return arguments
        if self.sink is not None:
            self.sink.status(f"error: arguments are required for subagent skill {skill.name!r}\n")
        return None

    def _child(self, skill, arguments: str) -> str:
        """Run one subagent skill and store its answer as this session's turn."""
        result = run_subagent(self, skill, arguments)
        self.session.add_assistant(result, "", [])
        self.session.save()
        if self.sink is not None:
            self.sink.content(result)
        return result

    def _execute_skill(self, skill, arguments: str) -> str:
        if skill.run == "inline":
            return render_inline(skill.body, arguments)
        try:
            return run_subagent(self, skill, arguments)
        except ChatError as exc:
            if active_run.get() is not None:
                raise RunStopped(f"Blocked: skill provider: {exc}") from exc
            return f"error: {exc}"

    def ask(self, text: str, *, images: list[str] | None = None) -> str:
        text = text.strip()
        if not text and not images:
            return ""
        if images and not self.provider.vision:
            raise ChatError("Image input requires a vision-enabled provider")
        self.toolbox.vision = self.provider.vision
        self._begin_request()
        if self.session.repair():
            self.session.save()
        self.session.add_user(text, images=images)
        self.session.save()
        return self._rounds()

    def pending(self) -> bool:
        """Whether the transcript ends on a turn the assistant never answered.

        A dismissed ``ask`` ends the turn without an assistant message, so a
        transcript that ends on that result is finished as well.
        """
        messages = self.session.messages
        if len(messages) <= 1:
            return False
        last = messages[-1]
        if last.get("role") == "assistant":
            return bool(last.get("tool_calls"))
        if last.get("role") != "tool":
            return True
        for message in reversed(messages):
            if message.get("role") != "tool":
                return True
            if message.get("content") == ASK_DISMISSED:
                return False
        return True

    def resume(self) -> str | None:
        """Answer the turn the transcript ends on, or ``None`` when it has an answer.

        The interrupted request keeps its task list: no user message is added and
        nothing is cleared. Unpaired tool calls are closed before the rounds. A
        subagent slash command runs its skill again, because the command line the
        failure left behind is that skill's user message.
        """
        if not self.pending():
            return None
        self.toolbox.vision = self.provider.vision
        if self.session.repair():
            self.session.save()
        last = self.session.messages[-1]
        if last.get("role") == "user" and "subagent" in last:
            request = last["subagent"]
            if not isinstance(request, dict) or not isinstance(request.get("arguments"), str):
                raise ChatError("Cannot resume an invalid subagent request.")
            name = request.get("name")
            catalog = self.toolbox.skills
            skill = catalog.get(name) if catalog is not None else None
            if skill is None or skill.run != "subagent":
                raise ChatError(f"Cannot resume: subagent skill {name!r} is unavailable.")
            return self._child(skill, request["arguments"])
        return self._rounds()

    def _rounds(self) -> str:
        schemas = self.toolbox.schemas()
        budget = active_run.get()
        correcting = False
        for step in range(self.max_steps):
            if budget is not None:
                budget.take_step()
            sent, completion, leaked = self._complete(schemas, correcting)
            self.context.observe(sent, completion.usage)
            self._report_usage(completion.usage)
            if leaked:
                if step + 1 == self.max_steps or (budget is not None and not budget.remaining):
                    raise ChatError("Provider returned DSML text instead of a tool call. No tool ran.")
                if self.sink is not None:
                    self.sink.status("\nReceived DSML text instead of a tool call. Retrying without streaming.\n")
                correcting = True
                continue
            correcting = False
            self.session.add_assistant(
                completion.content,
                completion.reasoning_content,
                completion.tool_calls,
                completion.output,
            )
            self.session.save()
            if not completion.tool_calls:
                if budget is not None and not budget.remaining:
                    return completion.content
                if self._continue_for_todos():
                    continue
                return completion.content
            dismissed = False
            for call in completion.tool_calls:
                name = call["function"]["name"]
                if dismissed:
                    self._record_tool(call["id"], name, ASK_SKIPPED)
                    continue
                result = self.toolbox.run(name, call["function"]["arguments"])
                self._record_tool(call["id"], name, result)
                text = result.content if isinstance(result, ToolResult) else result
                if budget is not None:
                    budget.check_tool(name, text)
                if name == "todo_write" and not text.startswith("error:"):
                    self._publish_todos()
                if name == "ask" and text not in {ASK_DISMISSED, ASK_NO_USER} and not text.startswith("error:"):
                    self._asked = True
                if text == ASK_DISMISSED:
                    dismissed = True
            if dismissed:
                return ASK_DISMISSED
            if budget is not None and not budget.remaining:
                return ""
        # A skill can reach its own cap before the shared --until budget.
        if self.max_steps > 0 and budget is None:
            return self._closing_answer()
        if self.sink is not None:
            self.sink.content(_STOP)
        return _STOP

    def _complete(self, schemas, correcting=False):
        def request():
            sent = list(self.session.messages)
            if correcting:
                sent.append({"role": "user", "content": _TOOL_CORRECTION})
            sink = self.sink
            if sink is not None and self.provider.api == "chat":
                sink = _ContentGuard(sink)
            client = self.client
            if isinstance(client, Client) and self.provider.api == "chat" and schemas:
                deepseek = self.provider.model.lower().split("/")[-1].startswith("deepseek")
                if correcting or (deepseek and _after_job_operation(sent)):
                    client = client.non_streaming()
            completion = client.complete(sent, schemas, sink)
            leaked = (
                self.provider.api == "chat"
                and not completion.tool_calls
                and completion.content.lstrip().startswith(_DSML_OPEN)
                and any(f"{prefix} invoke " in completion.content for prefix in _DSML_PREFIXES)
            )
            if isinstance(sink, _ContentGuard) and not leaked:
                sink.finish(completion.content)
            return sent, completion, leaked

        self.context.fit(
            self.session,
            self.provider.context_window,
            self.client,
            self.sink,
        )
        try:
            return request()
        except ChatError as exc:
            if not _context_length_error(exc):
                raise
            if not self.context.force_discard(self.session, self.provider.context_window, self.sink):
                raise
            return request()

    def _closing_answer(self) -> str:
        sent, completion, leaked = self._complete(None)
        self.context.observe(sent, completion.usage)
        self._report_usage(completion.usage)
        if leaked or (completion.tool_calls and not completion.content.strip()):
            if self.sink is not None:
                self.sink.content(_STOP)
            return _STOP
        # Tool calls in this round are not run, so the output items that carry
        # them go with them: a function_call replayed without its result is
        # rejected on the next request.
        output = [] if completion.tool_calls else completion.output
        self.session.add_assistant(
            completion.content,
            completion.reasoning_content,
            [],
            output,
        )
        self.session.save()
        return completion.content

    def _record_tool(self, call_id: str, name: str, result: str | ToolResult) -> None:
        images = None
        if isinstance(result, ToolResult):
            images = result.images
            result = result.content
        self.session.add_tool(call_id, name, result, images=images)
        self.session.save()
        if self.sink is not None:
            self.sink.tool_result(name, result)

    def _begin_request(self) -> None:
        self._todo_nudges = 0
        self._asked = False
        had = bool(self.toolbox.todos)
        self.toolbox.clear_todos()
        if had:
            self._publish_todos()

    def _publish_todos(self) -> None:
        if self.sink is None or not hasattr(self.sink, "todos"):
            return
        self.sink.todos([dict(item) for item in self.toolbox.todos])

    def _continue_for_todos(self) -> bool:
        if self._asked:
            return False
        open_items = [item for item in self.toolbox.todos if item["status"] != "completed"]
        if not open_items or self._todo_nudges >= _NUDGE_LIMIT:
            return False
        self._todo_nudges += 1
        self.session.add_user(todo_nudge(open_items))
        self.session.save()
        return True

    def _report_usage(self, raw: object) -> None:
        if not isinstance(raw, dict) or self.sink is None:
            return
        line = format_usage_line(parse_usage(raw), self.provider.context_window)
        if line:
            self.sink.status("\n" + line + "\n")
