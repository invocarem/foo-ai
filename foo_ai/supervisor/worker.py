"""Sandbox side. The inherited socket only supports model completions."""

import json
from pathlib import Path

from foo_ai.agent import Agent
from foo_ai.cli import CliSink, _one_shot
from foo_ai.client import ChatError, Completion, _replay
from foo_ai.config import Provider
from foo_ai.runner import RunStopped
from foo_ai.session import Session
from foo_ai.skill import system_prompt, without_shell
from foo_ai.tools import Toolbox


class SandboxTools(Toolbox):
    def run(self, name, raw):
        result = super().run(name, raw)
        if isinstance(result, str) and result.startswith("error: path escapes the workspace:"):
            raise RunStopped(f"Blocked: {name}: {result}")
        return result


class RemoteClient:
    def __init__(self, stream):
        self.stream = stream

    def complete(self, messages, tools, sink):
        self.stream.write(json.dumps([messages, tools]).encode() + b"\n")
        self.stream.flush()
        reply = json.loads(self.stream.readline())
        if "error" in reply:
            raise ChatError(reply["error"])
        result = Completion(**reply)
        _replay(result, sink)
        return result


def work(stream, skills):
    job = json.loads(stream.readline())
    if not job["shell"]:
        # Skill shell commands are preapproved by their prefixes, so remove
        # the shell tool from every skill when model shell commands are denied.
        skills = without_shell(skills)
    workspace = Path.cwd()
    prompt = system_prompt(skills, workspace) + (
        "\nUnattended run. Only /work persists. No external network or user interaction. "
        "If you need additional permission, use ask to report the blocker."
    )
    if "delivery_branch" in job:
        prompt += (
            f" Commit your changes, tests and documentation on {job['delivery_branch']} "
            "before finishing. Only the committed files will be checked independently."
        )
    if not job["shell"]:
        prompt += " Shell commands are disabled."
    session = Session(workspace, prompt=prompt)
    provider = Provider("supervised", "", job["model"], job["context_window"], "", {},
                        vision=job["vision"])
    tools = SandboxTools(workspace, lambda _: job["shell"], skills=skills, decisions=session.decisions)
    agent = Agent(provider, session, tools, RemoteClient(stream), CliSink(False, True), job["steps"])
    return _one_shot(agent, job["prompt"], until=job["check"], seconds=job["seconds"])
