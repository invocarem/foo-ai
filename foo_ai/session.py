"""Transcript file at .foo-ai/session.jsonl."""

from __future__ import annotations

import json
import time
from pathlib import Path

from foo_ai.prompt import SYSTEM_PROMPT
from foo_ai.tools import DecisionStore

_INTERRUPTED = "error: interrupted before the tool result was saved"


class SessionSaveError(OSError):
    """The new transcript was written but could not replace the previous one."""


def _replace_transcript(temporary: Path, destination: Path) -> None:
    # Windows readers can temporarily prevent renaming either file. Retry
    # only the rename, keeping the result of the already executed tool.
    delays = iter((0.025, 0.05, 0.1, 0.2, 0.4, 0.8))
    while True:
        try:
            temporary.replace(destination)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            delay = next(delays, None)
            if delay is None:
                raise SessionSaveError(
                    f"Cannot replace {destination}. Copy {temporary} before restarting "
                    f"to preserve the latest turn. {exc}"
                ) from exc
            time.sleep(delay)


def system_message(content: str | None = None) -> dict:
    return {"role": "system", "content": SYSTEM_PROMPT if content is None else content}


def repair_messages(messages: list[dict]) -> bool:
    """Insert results for tool calls that never received one. Returns True when the list changes."""
    result: list[dict] = []
    pending: list[str] = []
    changed = False

    def flush() -> None:
        nonlocal changed
        if not pending:
            return
        for call_id in pending:
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": "",
                    "content": _INTERRUPTED,
                }
            )
        pending.clear()
        changed = True

    for message in messages:
        role = message.get("role")
        if role == "tool":
            call_id = message.get("tool_call_id")
            if call_id in pending:
                pending.remove(call_id)
            elif pending:
                pending.pop(0)
            result.append(message)
            continue
        flush()
        result.append(message)
        if role == "assistant" and message.get("tool_calls"):
            pending = []
            for call in message["tool_calls"]:
                if isinstance(call, dict):
                    call_id = call.get("id")
                    pending.append(call_id if isinstance(call_id, str) else "")
                else:
                    pending.append("")
    flush()
    messages.clear()
    messages.extend(result)
    return changed


class Session:
    def __init__(self, workspace: Path, prompt: str | None = None):
        self.workspace = workspace
        self.prompt = SYSTEM_PROMPT if prompt is None else prompt
        self.directory = workspace / ".foo-ai"
        self.path = self.directory / "session.jsonl"
        self.messages: list[dict] = [self._system()]
        self.note: str | None = None
        self.decisions = DecisionStore(self.directory)

    def _system(self) -> dict:
        return system_message(self.prompt)

    def load(self) -> str | None:
        self.messages = [self._system()]
        self.note = None
        if not self.path.exists():
            self.decisions.clear()
            return None
        try:
            text = self.path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            self.note = self._mark_broken()
            return self.note
        if text.strip() == "":
            self.path.unlink()
            self.decisions.clear()
            return None
        parsed: list[dict] = []
        for line in text.splitlines():
            if line.strip() == "":
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                self.note = self._mark_broken()
                return self.note
            if not isinstance(value, dict) or not isinstance(value.get("role"), str):
                self.note = self._mark_broken()
                return self.note
            value.pop("images", None)
            parsed.append(value)
        if not parsed:
            self.path.unlink()
            return None
        if parsed[0].get("role") == "system":
            parsed[0] = self._system()
        else:
            parsed.insert(0, self._system())
        repair_messages(parsed)
        self.messages = parsed
        self.decisions.load()
        count = len(parsed) - 1
        self.note = f"Resumed .foo-ai/session.jsonl ({count} messages)."
        return self.note

    def _mark_broken(self) -> str:
        broken = self.directory / "session.jsonl.broken"
        if broken.exists():
            broken.unlink()
        self.path.replace(broken)
        self.messages = [self._system()]
        self.decisions.clear()
        return "Session file was unreadable and was renamed to .foo-ai/session.jsonl.broken."

    def save(self) -> None:
        if len(self.messages) <= 1:
            if self.path.exists():
                self.path.unlink()
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.directory / "session.jsonl.tmp"
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            for message in self.messages:
                if message.get("images"):
                    message = message.copy()
                    message.pop("images")
                    content = message.get("content")
                    content = content if isinstance(content, str) else ""
                    message["content"] = content + "\n[Image data omitted on resume.]"
                handle.write(json.dumps(message, ensure_ascii=False))
                handle.write("\n")
        _replace_transcript(temporary, self.path)

    def add_user(
        self, text: str, *, images: list[str] | None = None, subagent: dict[str, str] | None = None
    ) -> None:
        self.messages.append({"role": "user", "content": text})
        if subagent is not None:
            self.messages[-1]["subagent"] = subagent
        if images:
            self.messages[-1]["images"] = images

    def add_assistant(
        self,
        content: str,
        reasoning: str,
        tool_calls: list[dict],
        output: list | None = None,
    ) -> None:
        record: dict = {
            "role": "assistant",
            "content": content,
            "reasoning_content": reasoning,
        }
        if tool_calls:
            if content == "":
                record["content"] = None
            record["tool_calls"] = tool_calls
        if output:
            record["output"] = output
        self.messages.append(record)

    def add_tool(self, call_id: str, name: str, content: str, *, images: list[str] | None = None) -> None:
        self.messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "name": name,
                "content": content,
            }
        )
        if images:
            self.messages[-1]["images"] = images

    def repair(self) -> bool:
        return repair_messages(self.messages)

    def reset(self) -> str:
        self.messages = [self._system()]
        if not self.path.exists():
            self.decisions.clear()
            return "Conversation cleared."
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        destination = self.directory / f"session-{stamp}.jsonl"
        suffix = 2
        while destination.exists():
            destination = self.directory / f"session-{stamp}-{suffix}.jsonl"
            suffix += 1
        self.path.replace(destination)
        self.decisions.clear()
        relative = destination.relative_to(self.workspace).as_posix()
        return f"Conversation cleared. Archived {relative}."
