import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from foo_ai.client import Completion
from foo_ai.supervisor import __main__ as supervisor


def shell(command):
    return Completion(tool_calls=[{
        "id": "one", "type": "function", "function": {
            "name": "shell", "arguments": json.dumps({"command": command}),
        },
    }])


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

    def bwrap(self):
        binary = shutil.which("bwrap", path=os.defpath)
        if not binary:
            self.skipTest("requires Bubblewrap")
        probe = subprocess.run([binary, "--unshare-all", "--unshare-user", "--disable-userns",
                                "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib",
                                "--ro-bind", "/lib64", "/lib64", "/usr/bin/true"], capture_output=True)
        if probe.returncode:
            self.skipTest(probe.stderr.decode())
        return binary

    def test_private_git_and_pinned_base(self):
        binary = self.bwrap()
        run, record = supervisor.prepare(self.repo, self.runs, binary)
        workspace = run / "workspace"
        self.assertEqual(self.base, record["base"])
        self.assertEqual(supervisor.git(workspace, "branch", "--show-current"), record["branch"])
        self.assertEqual(supervisor.git(workspace, "show", "HEAD:file"), "committed")
        self.assertFalse((workspace / "private").exists())
        self.assertEqual(supervisor.git(workspace, "remote"), "")
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")
        with self.assertRaisesRegex(ValueError, "outside"):
            supervisor.prepare(self.repo, self.repo / "runs", binary)

    def test_source_config_cannot_execute_on_host(self):
        binary = self.bwrap()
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
            run, metadata = supervisor.prepare(self.repo, self.runs, binary)
        self.assertFalse(sentinel.exists())
        self.assertEqual(metadata["base"], self.base)
        self.assertNotIn(metadata["source"],
                         [arg for _, args in calls if "fetch" in args for arg in args])
        self.assertEqual(supervisor.git(run / "workspace", "show", "HEAD:file"), "committed")

    def test_no_unsandboxed_fallback(self):
        with patch("shutil.which", return_value=None), patch.object(supervisor, "supervise") as start:
            self.assertEqual(supervisor.main(self.args + ["--until", "true"]), 1)
            start.assert_not_called()
        self.assertFalse(self.runs.exists())

    def isolated(self, check, replies, expected=0):
        self.bwrap()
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

    def test_isolated_shell_and_check(self):
        sentinel = self.root / "sentinel"
        sentinel.write_text("safe")
        command = f"""
            test "$(cat file)" = committed || exit 1
            test ! -e private && test -z "$FOO_AI_API_KEY" || exit 1
            if echo damaged > {self.repo}/file; then exit 1; fi
            test ! -w /usr || exit 1
            test ! -e /app/foo_ai && test -z "$(find /tmp -name worker.py)" || exit 1
            test "$(readlink /proc/self/ns/net)" != "{os.readlink('/proc/self/ns/net')}" || exit 1
            echo fixed > file && git commit -am fix
        """
        check = f"if echo damaged > {sentinel}; then exit 1; fi; test $(git show HEAD:file) = fixed"
        run, log, count = self.isolated(check, [Completion(content="try"), shell(command),
                                                 Completion(content="done")])
        self.assertEqual(count, 3)
        self.assertIn("Check failed", log)
        self.assertEqual(sentinel.read_text(), "safe")
        self.assertEqual((run / "workspace/file").read_text(), "fixed\n")
        self.assertEqual(json.loads((run / "run.json").read_text())["status"], "check passed")

    def test_budget_stops_retries(self):
        self.args.extend(["--max-steps", "1"])
        _, log, count = self.isolated("false", [Completion(content="done")], expected=1)
        self.assertEqual(count, 1)
        self.assertIn("Budget exhausted", log)

    def test_no_shell_stops_before_check(self):
        self.args.append("--no-shell")
        run, log, count = self.isolated("touch checked", [shell("touch executed")], expected=1)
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
        run, log, count = self.isolated("true", replies)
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
        run, log, count = self.isolated("true", replies)
        self.assertEqual(count, 4)
        self.assertIn("[touchy] error: unknown tool 'shell'", log)
        self.assertFalse((run / "workspace" / "skill-marker").exists())

    def test_ask_stops_without_input(self):
        call = {"name": "ask", "arguments": json.dumps({"questions": [{
            "header": "Access", "question": "Allow extra access?",
            "options": [{"label": "Yes"}, {"label": "No"}],
        }]})}
        _, log, count = self.isolated("true", [Completion(tool_calls=[
            {"id": "ask", "type": "function", "function": call},
        ])], expected=1)
        self.assertEqual(count, 1)
        self.assertIn("Blocked: ask: no user available", log)

    def test_wall_clock_deadline(self):
        self.args.extend(["--max-seconds", "1"])
        run, _, _ = self.isolated("sleep 20", [Completion(content="done")], expected=1)
        self.assertEqual(json.loads((run / "run.json").read_text())["status"], "timed out")

    def test_external_file_request_blocks(self):
        call = {"name": "write_file", "arguments": json.dumps({
            "path": "../outside", "content": "should not be written",
        })}
        run, log, count = self.isolated("true", [Completion(tool_calls=[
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
            test ! -e /app/foo_ai
            test ! -e .foo-ai
            test ! -e scratch
            test ! -w /acceptance/check.sh
            test -z "$FOO_AI_API_KEY"
            cmp file /acceptance/expected
            test -f tests.py
            test -f README.md
            git rev-parse HEAD
            echo changed > file
        """)
        command = """
            test ! -e /acceptance || exit 1
            echo fixed > file
            touch tests.py README.md
            git add file tests.py README.md && git commit -m fix
            touch scratch
        """
        run, _, _ = self.isolated("test -e scratch", [shell(command), Completion(content="done")])
        record = json.loads((run / "run.json").read_text())
        self.assertTrue(record["tested"])
        self.assertEqual(record["status"], "tested")
        self.assertIn("README.md", record["changes"])
        self.assertIn("scratch", record["uncommitted"])
        self.assertIn(record["commit"], (run / "verify.log").read_text())
        self.assertIn(record["commit"], (run / "report.txt").read_text())
        self.assertEqual((run / "workspace/file").read_text(), "fixed\n")
        (checks / "check.sh").write_text("exit 1")
        (run / "workspace").rename(run / "unavailable")
        self.assertEqual(verify.main([str(run)]), 0)
        (run / "acceptance/check.sh").write_text("true")
        self.assertEqual(verify.main([str(run)]), 1)

    def test_missing_required_file_fails_despite_local_pass(self):
        self.acceptance("test -f required && cmp file /acceptance/expected\n")
        command = "echo fixed > file && git commit -am fix && touch required"
        run, _, _ = self.isolated("test -f required", [shell(command), Completion(content="done")], 1)
        record = json.loads((run / "run.json").read_text())
        self.assertEqual(record["local"], "passed")
        self.assertEqual(record["acceptance"], "failed")
        self.assertFalse(record["tested"])
        self.assertIn("required", record["uncommitted"])
        self.assertIn("required", (run / "report.txt").read_text())

    def test_no_delivery_commit(self):
        self.acceptance("true")
        run, _, _ = self.isolated("true", [Completion(content="done")], 1)
        record = json.loads((run / "run.json").read_text())
        self.assertFalse(record["tested"])
        self.assertIn("no new commit", record["problem"])

    def test_wrong_branch_is_rejected(self):
        self.acceptance("true")
        run, _, _ = self.isolated("true", [shell("git switch -c other"), Completion(content="done")], 1)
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
        run, _, _ = self.isolated("python3 -B -m unittest test_version",
                                  [shell(command), Completion(content="done")])
        self.assertEqual(verify.main([str(run)]), 0)
        record = json.loads((run / "run.json").read_text())
        self.assertTrue(record["tested"])
        record["commit"] = "0" * 40
        (run / "run.json").write_text(json.dumps(record))
        self.assertEqual(verify.main([str(run)]), 1)

    def test_invalid_acceptance_snapshot_stops_before_dispatch(self):
        self.bwrap()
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
        run, _, _ = self.isolated("true", [
            shell("git commit --allow-empty -m empty"), Completion(content="done"),
        ], 1)
        self.assertIn("no changes from the base", (run / "report.txt").read_text())
