"""Acceptance checks for roadmap goal 4: project notes in .foo-ai/notes.md."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from foo_ai.session import Session
from foo_ai.skill import load_skills, system_prompt
from foo_ai.tools import Toolbox

NOTES_LIMIT = 4000
HEADER = "\n\nProject notes (.foo-ai/notes.md):\n"


class NotesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name).resolve()
        self.notes = self.workspace / ".foo-ai" / "notes.md"
        self.box = Toolbox(self.workspace, confirm=lambda command: True)

    def tearDown(self):
        self.box.close_jobs()
        self.tmp.cleanup()

    def _prompt(self) -> str:
        return system_prompt(load_skills(self.workspace), self.workspace)

    def _write_notes(self, text: str) -> None:
        self.notes.parent.mkdir(parents=True, exist_ok=True)
        self.notes.write_text(text, encoding="utf-8", newline="\n")

    def test_missing_notes_file_adds_nothing(self):
        prompt = self._prompt()
        self.assertNotIn("Project notes", prompt)
        self.assertFalse(prompt.endswith("\n"))

    def test_notes_must_resolve_inside_workspace(self):
        self.notes.parent.mkdir()
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "outside.md"
            outside.write_text("outside", encoding="utf-8")
            try:
                self.notes.symlink_to(outside)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            self.assertNotIn(HEADER, self._prompt())
            self.notes.unlink()
            self.notes.symlink_to(self.notes)
            self.assertNotIn(HEADER, self._prompt())
            self.notes.unlink()
            inside = self.workspace / "decisions.md"
            inside.write_text("inside", encoding="utf-8")
            self.notes.symlink_to(inside)
            self.assertIn(HEADER + "inside", self._prompt())

    def test_blank_notes_file_adds_nothing(self):
        self._write_notes(" \n\t\n")
        self.assertNotIn("Project notes", self._prompt())

    def test_notes_are_injected_before_the_skills_catalog(self):
        self._write_notes("Run tests with: python3 -m pytest -q\nAvoid: editing reference.md\n")
        prompt = self._prompt()
        self.assertIn(
            HEADER + "Run tests with: python3 -m pytest -q\nAvoid: editing reference.md",
            prompt,
        )
        self.assertFalse(prompt.endswith("\n"))
        self.assertLess(prompt.index("Project notes"), prompt.index("Skills:"))

    def test_long_notes_are_truncated_with_the_marker(self):
        self._write_notes("x" * (NOTES_LIMIT + 50))
        prompt = self._prompt()
        self.assertIn(HEADER + "x" * NOTES_LIMIT + "…", prompt)
        self.assertNotIn("x" * (NOTES_LIMIT + 1), prompt)

    def test_invalid_utf8_notes_do_not_fail_the_request(self):
        self.notes.parent.mkdir(parents=True, exist_ok=True)
        self.notes.write_bytes(b"ok \xff\xfe text\n")
        prompt = self._prompt()
        self.assertIn(HEADER + "ok ", prompt)

    def test_reset_keeps_the_notes_file_and_section(self):
        self._write_notes("keep me\n")
        session = Session(self.workspace, prompt=self._prompt())
        session.add_user("hello")
        session.save()
        session.reset()
        self.assertTrue(self.notes.is_file())
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "keep me\n")
        self.assertIn(HEADER + "keep me", session.messages[0]["content"])

    def test_new_session_uses_a_fact_written_in_an_earlier_one(self):
        result = self.box.run(
            "write_file",
            json.dumps({
                "path": ".foo-ai/notes.md",
                "content": "The test command is python3 -m pytest -q.\n",
            }),
        )
        self.assertTrue(result.startswith("wrote .foo-ai/notes.md"), result)
        prompt = self._prompt()
        self.assertIn(HEADER + "The test command is python3 -m pytest -q.", prompt)

    def test_edit_file_updates_the_notes_section(self):
        self._write_notes("The test command is python3 -m pytest -q.\n")
        result = self.box.run(
            "edit_file",
            json.dumps({
                "path": ".foo-ai/notes.md",
                "old_string": "pytest -q",
                "new_string": "pytest -q tests",
            }),
        )
        self.assertTrue(result.startswith("edited .foo-ai/notes.md"), result)
        self.assertIn(HEADER + "The test command is python3 -m pytest -q tests.", self._prompt())

    def test_read_file_reads_the_notes_file(self):
        self._write_notes("remember this\n")
        result = self.box.run("read_file", json.dumps({"path": ".foo-ai/notes.md"}))
        self.assertIn("remember this", result)

    def test_grep_skips_the_notes_file(self):
        self._write_notes("remember this\n")
        result = self.box.run("grep", json.dumps({"pattern": "remember"}))
        self.assertNotIn("notes.md", result)


if __name__ == "__main__":
    unittest.main()
