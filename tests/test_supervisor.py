import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from foo_ai.client import Completion, TemporaryProviderError
from foo_ai.supervisor import __main__ as supervisor


def shell(command):
    return Completion(tool_calls=[{
        "id": "one", "type": "function", "function": {
            "name": "shell", "arguments": json.dumps({"command": command}),
        },
    }])


@unittest.skipUnless(sys.platform == "linux", "Linux supervisor")
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "original"
        self.repo.mkdir()
        self.runs = self.root / "runs"
        self.task = self.root / "goal"
        self.task.write_text("Fix the example")
        self.args = ["--repo", str(self.repo), "--runs", str(self.runs),
                     "--task", str(self.task), "--max-steps", "4", "--max-seconds", "20"]
        self.git("init", "-q", "-b", "main")
        (self.repo / "file").write_text("committed")
        self.git("add", "file")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "file").write_text("dirty")
        (self.repo / "private").write_text("secret")

    def git(self, *args):
        return supervisor.git(self.repo, *args)

    def test_private_git_and_pinned_base(self):
        run, record = supervisor.prepare(self.repo, self.runs)
        workspace = run / "workspace"
        self.assertEqual(self.base, record["base"])
        self.assertEqual(supervisor.git(workspace, "branch", "--show-current"), record["branch"])
        self.assertEqual(supervisor.git(workspace, "show", "HEAD:file"), "committed")
        self.assertFalse((workspace / "private").exists())
        self.assertEqual(supervisor.git(workspace, "remote"), "")
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")
        with self.assertRaisesRegex(ValueError, "outside"):
            supervisor.prepare(self.repo, self.repo / "runs")

    def test_session_state_is_ignored_without_gitignore(self):
        self.assertFalse((self.repo / ".gitignore").exists())
        command = """
            set -e
            test -z "$(git status --porcelain)"
            echo fixed > file
            git commit -am fix
        """
        run, _, _ = self.run_task('test -z "$(git status --porcelain)"', [
            shell(command), Completion(content="done"),
        ])
        workspace = run / "workspace"
        self.assertTrue((workspace / ".foo-ai").is_dir())
        self.assertEqual(supervisor.git(workspace, "status", "--porcelain"), "")
        self.assertEqual(supervisor.git(workspace, "ls-files", ".foo-ai"), "")

    def test_prepare_does_not_fetch_from_source(self):
        sentinel = self.root / "host-sentinel"
        hook = self.root / "pack-hook"
        hook.write_text(f"#!/bin/sh\necho pwned > {sentinel}\n")
        hook.chmod(0o755)
        # A host fetch would start upload-pack with this source config.
        self.git("config", "uploadpack.packObjectsHook", str(hook))
        calls = []
        host_git = supervisor.git

        def record(directory, *args):
            calls.append((Path(directory), args))
            return host_git(directory, *args)

        with patch.object(supervisor, "git", side_effect=record):
            run, metadata = supervisor.prepare(self.repo, self.runs)
        self.assertFalse(sentinel.exists())
        self.assertEqual(metadata["base"], self.base)
        self.assertNotIn(metadata["source"],
                         [arg for _, args in calls if "fetch" in args for arg in args])
        self.assertEqual(supervisor.git(run / "workspace", "show", "HEAD:file"), "committed")

    def run_task(self, check, replies, expected=0):
        with patch.dict(os.environ, FOO_AI_API_KEY="super-secret"), patch.object(
            supervisor.Client, "complete", side_effect=replies
        ) as complete:
            result = supervisor.main(self.args + ["--until", check])
        run, = self.runs.iterdir()
        log = (run / "run.log").read_text()
        if (run / "verify.log").exists():
            log += (run / "verify.log").read_text()
        self.assertEqual(result, expected, log)
        self.assertNotIn("super-secret", (run / "run.json").read_text() + log)
        self.assertEqual((self.repo / "file").read_text(), "dirty")
        self.assertEqual((self.repo / "private").read_text(), "secret")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")
        return run, log, complete.call_count

    def test_provider_recovery_consumes_the_shared_call_budget(self):
        with patch("foo_ai.recovery.sleep") as wait:
            run, log, count = self.run_task("true", [TemporaryProviderError("offline")] * 4, 1)
        self.assertEqual(count, 4)
        self.assertEqual(wait.call_count, 3)
        self.assertIn("Budget exhausted (--max-steps)", log)
        self.assertFalse(json.loads((run / "run.json").read_text())["tested"])

    def test_private_workspace_shell_and_check(self):
        command = """
            set -e
            test "$(cat file)" = committed
            test ! -e private
            test -z "$FOO_AI_API_KEY"
            test -z "$ACCEPTANCE"
            test "$(git rev-parse --show-toplevel)" = "$PWD"
            echo fixed > file
            git commit -am fix
        """
        check = 'test -z "$FOO_AI_API_KEY" && test "$(git show HEAD:file)" = fixed'
        run, log, count = self.run_task(check, [Completion(content="try"), shell(command),
                                                Completion(content="done")])
        self.assertEqual(count, 3)
        self.assertIn("Check failed", log)
        self.assertEqual((run / "workspace/file").read_text(), "fixed\n")
        self.assertEqual(json.loads((run / "run.json").read_text())["status"], "check passed")

    def test_budget_stops_retries(self):
        self.args.extend(["--max-steps", "1"])
        _, log, count = self.run_task("false", [Completion(content="done")], expected=1)
        self.assertEqual(count, 1)
        self.assertIn("Budget exhausted", log)

    def test_no_shell_stops_before_check(self):
        self.args.append("--no-shell")
        run, log, count = self.run_task("touch checked", [shell("touch executed")], expected=1)
        self.assertEqual(count, 1)
        self.assertIn("Blocked: shell command not approved", log)
        for name in ("checked", "executed"):
            self.assertFalse((run / "workspace" / name).exists())

    def test_no_shell_removes_builtin_skill_shell(self):
        self.args.append("--no-shell")
        call = {"name": "run_skill", "arguments": json.dumps({"name": "review", "arguments": "focus"})}
        replies = [
            Completion(tool_calls=[{"id": "skill", "type": "function", "function": call}]),
            shell("git diff --output=review-ran"),
            Completion(content="verdict"),
            Completion(content="done"),
        ]
        run, log, count = self.run_task("true", replies)
        self.assertEqual(count, 4)
        self.assertIn("[review] error: unknown tool 'shell'", log)
        self.assertFalse((run / "workspace" / "review-ran").exists())

    def test_no_shell_removes_workspace_skill_shell(self):
        skill = self.repo / ".foo-ai" / "skills" / "touchy" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(
            "---\nname: touchy\ndescription: Create a marker.\nrun: subagent\n"
            "tools: shell\nshell:\n  - touch\n---\n\nCreate the marker.\n"
        )
        self.git("add", ".foo-ai/skills/touchy/SKILL.md")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                 "commit", "-qm", "skill")
        self.base = self.git("rev-parse", "HEAD")
        self.args.append("--no-shell")
        call = {"name": "run_skill", "arguments": json.dumps({"name": "touchy", "arguments": "now"})}
        replies = [
            Completion(tool_calls=[{"id": "skill", "type": "function", "function": call}]),
            shell("touch skill-marker"),
            Completion(content="created"),
            Completion(content="done"),
        ]
        run, log, count = self.run_task("true", replies)
        self.assertEqual(count, 4)
        self.assertIn("[touchy] error: unknown tool 'shell'", log)
        self.assertFalse((run / "workspace" / "skill-marker").exists())

    def test_ask_stops_without_input(self):
        call = {"name": "ask", "arguments": json.dumps({"questions": [{
            "header": "Access", "question": "Allow extra access?",
            "options": [{"label": "Yes"}, {"label": "No"}],
        }]})}
        _, log, count = self.run_task("true", [Completion(tool_calls=[
            {"id": "ask", "type": "function", "function": call},
        ])], expected=1)
        self.assertEqual(count, 1)
        self.assertIn("Blocked: ask: no user available", log)

    def test_wall_clock_deadline(self):
        self.args.extend(["--max-seconds", "1"])
        run, _, _ = self.run_task("sleep 20", [Completion(content="done")], expected=1)
        self.assertEqual(json.loads((run / "run.json").read_text())["status"], "timed out")

    def test_deadline_covers_acceptance(self):
        self.args.extend(["--max-seconds", "2"])
        self.acceptance("sleep 15")
        run, _, _ = self.run_task("true", [
            shell("echo fixed > file && git commit -am fix"), Completion(content="done"),
        ], expected=1)
        record = json.loads((run / "run.json").read_text())
        self.assertEqual(record["local"], "passed")
        self.assertEqual(record["status"], "timed out")
        self.assertEqual(record["acceptance"], "failed")
        self.assertFalse(record["tested"])

    def test_external_file_request_blocks(self):
        call = {"name": "write_file", "arguments": json.dumps({
            "path": "../outside", "content": "should not be written",
        })}
        run, log, count = self.run_task("true", [Completion(tool_calls=[
            {"id": "write", "type": "function", "function": call},
        ])], expected=1)
        self.assertEqual(count, 1)
        self.assertIn("Blocked: write_file", log)
        self.assertFalse((run / "outside").exists())

    def acceptance(self, script):
        checks = self.root / "approved"
        checks.mkdir()
        (checks / "check.sh").write_text(script)
        (checks / "expected").write_text("fixed\n")
        self.args.extend(["--acceptance", str(checks)])
        return checks

    def test_independent_delivery_and_replay(self):
        from foo_ai.supervisor import verify

        checks = self.acceptance("""
            test -z "$(git status --porcelain)"
            test ! -e .foo-ai
            test ! -e scratch
            test -f "$ACCEPTANCE/check.sh"
            echo disposable > "$ACCEPTANCE/scratch"
            test -z "$FOO_AI_API_KEY"
            cmp file "$ACCEPTANCE/expected"
            test -f tests.py
            test -f README.md
            git rev-parse HEAD
            echo changed > file
        """)
        command = """
            test -z "$ACCEPTANCE" || exit 1
            echo fixed > file
            touch tests.py README.md
            git add file tests.py README.md && git commit -m fix
            touch scratch
        """
        run, _, _ = self.run_task("test -e scratch", [shell(command), Completion(content="done")])
        record = json.loads((run / "run.json").read_text())
        self.assertTrue(record["tested"])
        self.assertEqual(record["status"], "tested")
        self.assertIn("README.md", record["changes"])
        self.assertIn("scratch", record["uncommitted"])
        self.assertIn(record["commit"], (run / "verify.log").read_text())
        self.assertIn(record["commit"], (run / "report.txt").read_text())
        self.assertEqual((run / "workspace/file").read_text(), "fixed\n")
        self.assertFalse((run / "acceptance/scratch").exists())
        (checks / "check.sh").write_text("exit 1")
        (run / "workspace").rename(run / "unavailable")
        self.assertEqual(verify.main([str(run)]), 0)
        (run / "acceptance/check.sh").write_text("true")
        self.assertEqual(verify.main([str(run)]), 1)

    def test_missing_required_file_fails_despite_local_pass(self):
        self.acceptance('test -f required && cmp file "$ACCEPTANCE/expected"\n')
        command = "echo fixed > file && git commit -am fix && touch required"
        run, _, _ = self.run_task("test -f required", [shell(command), Completion(content="done")], 1)
        record = json.loads((run / "run.json").read_text())
        self.assertEqual(record["local"], "passed")
        self.assertEqual(record["acceptance"], "failed")
        self.assertFalse(record["tested"])
        self.assertIn("required", record["uncommitted"])
        self.assertIn("required", (run / "report.txt").read_text())

    def test_no_delivery_commit(self):
        self.acceptance("true")
        run, _, _ = self.run_task("true", [Completion(content="done")], 1)
        record = json.loads((run / "run.json").read_text())
        self.assertFalse(record["tested"])
        self.assertIn("no new commit", record["problem"])

    def test_wrong_branch_is_rejected(self):
        self.acceptance("true")
        run, _, _ = self.run_task("true", [shell("git switch -c other"), Completion(content="done")], 1)
        self.assertIn("left the delivery branch", (run / "report.txt").read_text())

    def test_foo_cli_feature_on_fresh_checkout(self):
        from foo_ai.supervisor import verify

        package = self.repo / "foo_ai"
        package.mkdir()
        for source in Path(supervisor.__file__).parents[1].glob("*.py"):
            shutil.copyfile(source, package / source.name)
        self.git("add", "foo_ai")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                 "commit", "-qm", "Foo CLI fixture")
        self.base = self.git("rev-parse", "HEAD")
        self.task.write_text("Add -V as an alias for --version. Test and document it.")
        script = self.root / "accept.sh"
        script.write_text("""
            expected=$(python3 -B -c 'import foo_ai; print("Foo AI", foo_ai.__version__)')
            actual=$(python3 -B -m foo_ai -V)
            test "$actual" = "$expected"
            grep -q -- '-V' README.md
            python3 -B -m unittest test_version
        """)
        self.args.extend(["--acceptance", str(script)])
        command = """
            set -e
            sed -i 's/add_argument("--version",/add_argument("-V", "--version",/' foo_ai/cli.py
            echo 'Use -V for the version.' > README.md
            cat > test_version.py <<'END'
import unittest
from foo_ai.cli import build_parser
class TestVersion(unittest.TestCase):
    def test_short_version(self):
        self.assertTrue(build_parser().parse_args(["-V"]).version)
END
            git add foo_ai/cli.py README.md test_version.py
            git commit -m 'Add -V alias'
        """
        run, _, _ = self.run_task("python3 -B -m unittest test_version",
                                  [shell(command), Completion(content="done")])
        self.assertEqual(verify.main([str(run)]), 0)
        record = json.loads((run / "run.json").read_text())
        self.assertTrue(record["tested"])
        record["commit"] = "0" * 40
        (run / "run.json").write_text(json.dumps(record))
        self.assertEqual(verify.main([str(run)]), 1)

    def test_invalid_acceptance_snapshot_stops_before_dispatch(self):
        checks = self.acceptance("true")
        (checks / "linked").symlink_to(self.task)
        with patch.object(supervisor, "supervise") as start:
            self.assertEqual(supervisor.main(self.args + ["--until", "true"]), 1)
            start.assert_not_called()
        run, = self.runs.iterdir()
        record = json.loads((run / "run.json").read_text())
        self.assertFalse(record["tested"])
        self.assertIn("regular files", record["problem"])

    def test_empty_commit_does_not_count_as_delivery(self):
        self.acceptance("true")
        run, _, _ = self.run_task("true", [
            shell("git commit --allow-empty -m empty"), Completion(content="done"),
        ], 1)
        self.assertIn("no changes from the base", (run / "report.txt").read_text())

    def test_launch_subagent_settings_apply_to_skill_subagents(self):
        launch = self.root / "launch.toml"
        launch.write_text('[subagents.review]\nreasoning_effort = "high"\nmax_steps = 2\n')
        self.args.extend(["--launch", str(launch)])
        call = {"name": "run_skill", "arguments": json.dumps({"name": "review", "arguments": "focus"})}
        replies = [
            Completion(tool_calls=[{"id": "skill", "type": "function", "function": call}]),
            Completion(content="reviewed"),
            Completion(content="done"),
        ]
        providers = []

        def answer(client, messages, tools, sink):
            providers.append(client.provider)
            return replies.pop(0)

        with patch.object(supervisor.Client, "complete", autospec=True, side_effect=answer):
            result = supervisor.main(self.args + ["--until", "true"])
        self.assertEqual(result, 0)
        run, = self.runs.iterdir()
        record = json.loads((run / "run.json").read_text())
        self.assertEqual(record["subagents"], {"review": {"reasoning_effort": "high", "max_steps": 2}})
        self.assertEqual(
            [provider.extra_body["chat_template_kwargs"]["reasoning_effort"] for provider in providers],
            ["max", "high", "max"],
        )

    def test_run_json_omits_subagents_when_the_launch_file_sets_none(self):
        launch = self.root / "launch.toml"
        launch.write_text("[providers.home]\nmodel = 'bench-model'\n")
        self.args.extend(["--launch", str(launch)])
        run, _, _ = self.run_task("true", [Completion(content="done")])
        record = json.loads((run / "run.json").read_text())
        self.assertNotIn("subagents", record)

    def test_copied_subagent_client_shares_the_step_limit(self):
        provider = supervisor.load_config("home", directory=self.root).provider
        client = supervisor.LimitedClient(provider, 2)
        clone = copy.copy(client)
        with patch.object(supervisor.Client, "complete",
                          return_value=Completion(content="ok")) as complete:
            client.complete([], None, None)
            clone.complete([], None, None)
            with self.assertRaises(supervisor.RunStopped):
                client.complete([], None, None)
        self.assertEqual(complete.call_count, 2)

    def test_task_name_numbers_the_run_directory(self):
        self.args.extend(["--name", "demo-task"])
        with patch.object(supervisor.Client, "complete", side_effect=[Completion(content="done")]):
            self.assertEqual(supervisor.main(self.args + ["--until", "true"]), 0)
        first = self.runs / "run-demo-task-001"
        self.assertEqual([path.name for path in self.runs.iterdir()], [first.name])
        self.assertEqual(supervisor.git(first / "workspace", "branch", "--show-current"),
                         "foo/run-demo-task-001")
        (self.runs / "run-demo-task-007").mkdir()
        with patch.object(supervisor.Client, "complete", side_effect=[Completion(content="done")]):
            self.assertEqual(supervisor.main(self.args + ["--until", "true"]), 0)
        self.assertIn("run-demo-task-008", [path.name for path in self.runs.iterdir()])

    def test_task_name_must_be_a_slug(self):
        for name in ("../escape", "two words", "", "a/b"):
            with self.subTest(name=name), patch.object(supervisor.Client, "complete") as complete:
                self.assertEqual(
                    supervisor.main(self.args + ["--name", name, "--until", "true"]), 1)
                complete.assert_not_called()
        self.assertFalse(self.runs.exists() and any(self.runs.iterdir()))

    def test_unnamed_run_keeps_a_random_suffix(self):
        run, _ = supervisor.prepare(self.repo, self.runs)
        self.assertTrue(run.name.startswith("run-"))
        self.assertRegex(run.name, r"^run-[A-Za-z0-9_]+$")

    def test_regrade_prefix_counts_up(self):
        first = supervisor.new_run(self.runs, "foo-from-docs", prefix="regrade-")
        second = supervisor.new_run(self.runs, "foo-from-docs", prefix="regrade-")
        self.assertEqual((first.name, second.name),
                         ("regrade-foo-from-docs-001", "regrade-foo-from-docs-002"))
