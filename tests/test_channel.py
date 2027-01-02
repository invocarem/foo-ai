"""The command channel: the queue, the service, and the console program's reader."""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from foo_ai.channel import MAX_TEXT, Asks, ChannelServer, Clients, CommandQueue, main, open_server
from foo_ai.channel_client import ChannelClient, ChannelError, TranscriptSink, channel_id, make_channel
from foo_ai.cli import _interactive, build_parser, make_asker
from foo_ai.config import load_channel_settings, save_channel_settings

TOKEN = "a-token-of-sixteen"


def _request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, str | None]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, path, body=body, headers=headers or {})
    response = connection.getresponse()
    payload = response.read()
    status = response.status
    location = response.getheader("Location")
    connection.close()
    return status, payload, location


class Running:
    """One service on a free port, stopped when the test ends."""

    def __init__(self, path: Path, token: str = TOKEN, slots: int = 1):
        self.server = ChannelServer(("127.0.0.1", 0), token, CommandQueue(path), slots=slots)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method: str, path: str, body: bytes | None = None, headers=None):
        return _request(self.port, method, path, body, headers)

    def post_json(self, text: str, token: str = TOKEN):
        body = json.dumps({"text": text}).encode("utf-8")
        return self.request(
            "POST",
            "/",
            body,
            {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )


class ClientsTests(unittest.TestCase):
    def test_a_note_expires_and_a_later_note_replaces_it(self):
        now = [0.0]
        clients = Clients(now=lambda: now[0])
        self.assertEqual(clients.state("1"), "offline")
        clients.note("1", "a", "idle", 6)
        self.assertEqual(clients.state("1"), "idle")
        now[0] = 6
        self.assertEqual(clients.state("1"), "offline")
        clients.note("1", "a", "busy", 6)
        now[0] = 11.9
        self.assertEqual(clients.state("1"), "busy")
        clients.note("1", "a", "idle", 6)
        self.assertEqual(clients.state("1"), "idle")

    def test_a_name_is_handed_out_once_and_comes_back_on_release(self):
        clients = Clients(slots=2)
        self.assertEqual(clients.connect("a", "repo-a@latitude", 30), "1")
        self.assertEqual(clients.connect("b", "repo-c@latitude", 30), "2")
        self.assertIsNone(clients.connect("c", "repo-d@latitude", 30))
        self.assertEqual(
            clients.report(),
            [
                {"name": "1", "label": "repo-a@latitude", "state": "idle"},
                {"name": "2", "label": "repo-c@latitude", "state": "idle"},
            ],
        )
        self.assertTrue(clients.release("1", "a"))
        self.assertFalse(clients.release("1", "a"))
        self.assertEqual(clients.connect("c", "repo-d@latitude", 30), "1")

    def test_a_name_that_stops_answering_is_free_again(self):
        now = [0.0]
        clients = Clients(slots=1, now=lambda: now[0])
        self.assertEqual(clients.connect("a", "repo-a@latitude", 6), "1")
        self.assertIsNone(clients.connect("b", "repo-c@latitude", 6))
        now[0] = 6
        self.assertEqual(clients.report(), [])
        self.assertEqual(clients.connect("b", "repo-c@latitude", 6), "1")

    def test_the_anonymous_name_never_takes_a_slot(self):
        clients = Clients(slots=1)
        self.assertEqual(clients.connect("a", "repo-a@latitude", 30), "1")
        clients.note("", "", "busy", 6)
        self.assertEqual(clients.state(""), "busy")
        self.assertEqual([entry["name"] for entry in clients.report()], ["1", ""])

    def test_an_update_moves_the_owner_and_the_label_but_keeps_the_name(self):
        clients = Clients(slots=2)
        self.assertEqual(clients.connect("a", "repo-a@latitude", 30), "1")
        self.assertTrue(clients.update("1", "b", "repo-b@latitude"))
        self.assertEqual(clients.owner("1"), "b")
        self.assertEqual(
            clients.report(), [{"name": "1", "label": "repo-b@latitude", "state": "idle"}]
        )
        self.assertEqual(clients.connect("b", "repo-b@latitude", 30), "1")
        self.assertEqual(clients.connect("a", "repo-a@latitude", 30), "2")
        self.assertFalse(clients.update("9", "c", "repo-c@latitude"))

    def test_an_update_holds_the_name_until_the_grace_runs_out(self):
        now = [0.0]
        clients = Clients(slots=1, now=lambda: now[0])
        self.assertEqual(clients.connect("a", "repo-a@latitude", 1), "1")
        now[0] = 1
        self.assertEqual(clients.report(), [])
        self.assertFalse(clients.update("1", "b", "repo-b@latitude"))

    def test_ten_names_are_handed_out_in_order_and_the_eleventh_is_refused(self):
        clients = Clients(slots=10)
        names = [
            clients.connect(f"c{number}", f"repo-{number}@latitude", 30)
            for number in range(1, 11)
        ]
        self.assertEqual(names, [str(number) for number in range(1, 11)])
        self.assertIsNone(clients.connect("c11", "repo-11@latitude", 30))
        self.assertEqual(
            [entry["name"] for entry in clients.report()],
            [str(number) for number in range(1, 11)],
        )
        self.assertTrue(clients.release("10", "c10"))
        self.assertEqual(clients.connect("c11", "repo-11@latitude", 30), "10")
        self.assertIsNone(clients.connect("c10", "repo-10@latitude", 30))

    def test_a_waiting_name_is_reported_as_waiting(self):
        clients = Clients(slots=1)
        clients.note("1", "a", "waiting", 6)
        self.assertEqual(clients.state("1"), "waiting")
        self.assertEqual(clients.report()[0]["state"], "waiting")

    def test_another_client_cannot_use_a_held_name(self):
        clients = Clients(slots=2)
        self.assertEqual(clients.connect("a", "repo-a@latitude", 30), "1")
        self.assertEqual(clients.owner("1"), "a")
        self.assertFalse(clients.note("1", "b", "busy", 6))
        self.assertFalse(clients.release("1", "b"))
        self.assertEqual(clients.owner("1"), "a")
        self.assertTrue(clients.note("1", "a", "waiting", 6, "repo-a@latitude"))
        self.assertEqual(clients.state("1"), "waiting")

    def test_a_number_belongs_to_one_workspace_in_the_map(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "channel-names.json"
            clients = Clients(slots=1, names=path)
            self.assertEqual(clients.connect("a", "repo-a@latitude", 30), "1")
            self.assertTrue(clients.release("1", "a"))
            self.assertEqual(clients.connect("b", "repo-c@latitude", 30), "1")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"b": "1"})

    def test_the_remembered_name_comes_back_after_a_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "channel-names.json"
            first = Clients(slots=2, names=path)
            self.assertEqual(first.connect("a", "repo-a@latitude", 30), "1")
            self.assertEqual(first.connect("b", "repo-c@latitude", 30), "2")
            again = Clients(slots=2, names=path)
            self.assertEqual(again.connect("a", "repo-a@latitude", 30), "1")
            self.assertEqual(again.connect("b", "repo-c@latitude", 30), "2")
            self.assertEqual(again.connect("c", "repo-d@latitude", 30), None)
            self.assertTrue(path.is_file())
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class QueueTests(unittest.TestCase):
    def test_commands_survive_a_new_queue_and_a_bad_line_is_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "channel.jsonl"
            queue = CommandQueue(path)
            queue.append("  first  ")
            queue.append("second")
            path.write_text(
                'not json\n{"text": "first"}\n{"text": "second"}\n',
                encoding="utf-8",
            )
            again = CommandQueue(path)
            self.assertEqual(again.pop(0), "first")
            self.assertEqual(again.pop(0), "second")
            self.assertIsNone(again.pop(0))
            self.assertNotIn("not json", path.read_text(encoding="utf-8"))
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_line_waits_for_the_name_it_is_for(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "channel.jsonl"
            queue = CommandQueue(path)
            queue.append("for two", "2")
            queue.append("for anyone")
            queue.append("for one", "1")
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8").splitlines()[0]),
                {"text": "for two", "to": "2"},
            )
            self.assertEqual(queue.pending(), 3)
            self.assertEqual(queue.pending("1"), 2)
            self.assertEqual(queue.pop(0, "1"), "for anyone")
            self.assertEqual(queue.pop(0, "1"), "for one")
            self.assertIsNone(queue.pop(0, "1"))
            self.assertEqual(queue.pop(0, "2"), "for two")
            self.assertEqual(path.read_text(encoding="utf-8"), "")


class AsksTests(unittest.TestCase):
    def test_a_question_comes_back_with_the_answer_the_phone_posted(self):
        asks = Asks()
        questions = [{"id": "q1", "header": "Library"}]
        asks.put("1", questions)
        self.assertEqual(asks.read("1"), {"questions": questions, "answers": None})
        self.assertTrue(asks.answer("1", [{"id": "q1", "selected": ["a"]}]))
        self.assertEqual(asks.read("1")["answers"], [{"id": "q1", "selected": ["a"]}])
        self.assertEqual(asks.take("1", 0), [{"id": "q1", "selected": ["a"]}])
        self.assertIsNone(asks.read("1"))
        self.assertIsNone(asks.take("1", 0))

    def test_an_answer_that_comes_later_wakes_the_take(self):
        asks = Asks()
        asks.put("1", [{"id": "q1"}])
        found: dict[str, object] = {}

        def take() -> None:
            found["answers"] = asks.take("1", 5)

        thread = threading.Thread(target=take, daemon=True)
        thread.start()
        time.sleep(0.1)
        asks.answer("1", [])
        thread.join(timeout=3)
        self.assertEqual(found.get("answers"), [])

    def test_a_name_with_no_question_has_nothing_to_read_or_answer(self):
        asks = Asks()
        asks.put("1", [{"id": "q1"}])
        self.assertIsNone(asks.read("2"))
        self.assertFalse(asks.answer("2", []))
        self.assertIsNone(asks.take("2", 0))
        asks.drop("1")
        self.assertIsNone(asks.read("1"))

    def test_a_new_question_replaces_the_one_that_was_there(self):
        asks = Asks()
        asks.put("1", [{"id": "q1"}])
        asks.answer("1", [{"id": "q1", "selected": ["a"]}])
        asks.put("1", [{"id": "q2"}])
        self.assertEqual(asks.read("1"), {"questions": [{"id": "q2"}], "answers": None})


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "channel.jsonl"
        self.running = Running(self.path)
        self.addCleanup(self.running.close)
        self.addCleanup(self._tmp.cleanup)

    def test_the_page_is_a_form_and_a_sent_query_shows_the_sentence(self):
        status, body, _location = self.running.request("GET", "/")
        page = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn('placeholder="the next prompt"', page)
        self.assertIn('id="log"', page)
        self.assertIn("/log?since=", page)
        self.assertIn(">Send<", page)
        self.assertIn('name="token"', page)
        self.assertIn('name="text"', page)
        self.assertIn('name="to"', page)
        self.assertIn("renderTargets", page)
        self.assertIn("foo-ai-channel-token", page)
        self.assertIn("localStorage", page)
        self.assertIn("/presence", page)
        self.assertIn("Foo is waiting.", page)
        self.assertIn("Foo is working.", page)
        self.assertIn("Foo needs you.", page)
        self.assertIn("needs you", page)
        self.assertIn("Foo is not connected.", page)
        self.assertIn('id="ask"', page)
        self.assertIn("/ask?name=", page)
        self.assertIn("/answer", page)
        self.assertIn("renderAsk", page)
        self.assertIn("Send answer", page)
        self.assertIn("renderMarkdown", page)
        self.assertIn("appendInline", page)
        self.assertIn("separatorRow", page)
        self.assertNotIn('<p class="notice">Sent.</p>', page)
        status, body, _location = self.running.request("GET", "/?sent=1")
        self.assertIn('<p class="notice">Sent.</p>', body.decode("utf-8"))
        status, body, _location = self.running.request("GET", "/?sent=2")
        self.assertNotIn('<p class="notice">Sent.</p>', body.decode("utf-8"))

    def test_json_post_is_taken_once_in_order(self):
        status, body, _location = self.running.post_json("  café  ")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.running.post_json("second")
        client = ChannelClient(f"http://127.0.0.1:{self.running.port}", TOKEN)
        self.assertEqual(client.take(0), "café")
        self.assertEqual(client.take(0), "second")
        self.assertIsNone(client.take(0))

    def test_a_waiting_take_receives_a_later_post(self):
        client = ChannelClient(f"http://127.0.0.1:{self.running.port}", TOKEN)
        found: dict[str, str | None] = {}

        def fetch() -> None:
            found["text"] = client.take(2)

        thread = threading.Thread(target=fetch)
        thread.start()
        self.running.post_json("from the phone")
        thread.join(5)
        self.assertEqual(found.get("text"), "from the phone")

    def test_a_wrong_token_does_not_store_the_command(self):
        status, body, _location = self.running.post_json("secret", token="short-token-nope!!")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"], "unauthorized")
        self.assertFalse(self.path.exists())
        client = ChannelClient(f"http://127.0.0.1:{self.running.port}", "short-token-nope!!")
        with self.assertRaises(ChannelError) as raised:
            client.take(0)
        self.assertEqual(str(raised.exception), "HTTP 401")

    def test_json_errors(self):
        cases = [
            ({"text": "  "}, "the prompt is empty"),
            ({"text": "x" * (MAX_TEXT + 1)}, "the prompt is too long"),
            ({"text": 1}, "text must be a string"),
            ([1, 2], "expected a JSON object or a form"),
        ]
        for payload, error in cases:
            with self.subTest(error=error):
                status, body, _location = self.running.request(
                    "POST",
                    "/",
                    json.dumps(payload).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"], error)

    def test_a_body_over_the_limit_is_refused(self):
        # The service refuses on the declared length and never reads a body, so
        # the request carries none. A body it does not read stays in its socket,
        # and closing on that sends a reset that can beat the answer to Windows.
        status, body, _location = self.running.request(
            "POST",
            "/",
            None,
            {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
                "Content-Length": "70001",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "the body is too large")

    def test_wait_must_be_in_range(self):
        status, body, _location = self.running.request(
            "GET",
            "/next?wait=26",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "wait must be an integer from 0 to 25")

    def test_a_turn_posted_by_the_console_is_readable_by_the_page(self):
        client = ChannelClient(f"http://127.0.0.1:{self.running.port}", TOKEN)
        client.publish("user", "hi")
        client.publish("assistant", "Hello.")
        self.running.request(
            "POST",
            "/log",
            json.dumps({"role": "user", "text": "named", "name": "2"}).encode("utf-8"),
            {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
        )
        status, body, _location = self.running.request(
            "GET",
            "/log?since=0",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 200)
        entries = json.loads(body)["entries"]
        self.assertEqual(
            [(item["role"], item["text"], item["name"]) for item in entries],
            [("user", "hi", ""), ("assistant", "Hello.", ""), ("user", "named", "2")],
        )
        status, body, _location = self.running.request(
            "GET",
            "/log?since=1",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(json.loads(body)["entries"][0]["text"], "Hello.")
        log = self.path.with_name(self.path.stem + "-log.jsonl")
        self.assertTrue(log.is_file())

    def test_a_log_post_rejects_a_bad_role_and_a_bad_since(self):
        status, body, _location = self.running.request(
            "POST",
            "/log",
            json.dumps({"role": "tool", "text": "hi"}).encode("utf-8"),
            {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "role must be user, assistant, or error")
        status, body, _location = self.running.request(
            "GET",
            "/log?since=-1",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "since must be an integer from 0 up")

    def test_presence_lists_the_names_the_service_hears_from(self):
        status, body, _location = self._presence()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"clients": [], "queued": 0})
        self.running.post_json("later")
        status, body, _location = self._presence()
        self.assertEqual(json.loads(body), {"clients": [], "queued": 1})
        client = ChannelClient(f"http://127.0.0.1:{self.running.port}", TOKEN)
        self.assertEqual(client.take(0), "later")
        status, body, _location = self._presence()
        self.assertEqual(
            json.loads(body),
            {"clients": [{"name": "", "label": "", "state": "idle", "queued": 0}], "queued": 0},
        )
        client.mark_busy(True)
        status, body, _location = self._presence()
        self.assertEqual(json.loads(body)["clients"][0]["state"], "busy")
        client.mark_busy(False)
        self.assertIsNone(client.take(0))
        status, body, _location = self._presence()
        self.assertEqual(json.loads(body)["clients"][0]["state"], "idle")

    def test_presence_rejects_a_bad_state_a_bad_name_and_a_bad_token(self):
        cases = [
            ({"state": "gone"}, "state must be idle, busy, or waiting"),
            ({"state": "busy", "name": "9"}, "name must be a slot"),
            ({"state": "busy", "name": 3}, "name must be a string"),
            ({"state": "busy", "name": "1", "label": 3}, "label must be a string"),
        ]
        for payload, error in cases:
            with self.subTest(error=error):
                status, body, _location = self.running.request(
                    "POST",
                    "/presence",
                    json.dumps(payload).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"], error)
        status, body, _location = self.running.request("GET", "/presence")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"], "unauthorized")
        status, body, _location = self._presence()
        self.assertEqual(json.loads(body), {"clients": [], "queued": 0})

    def test_presence_reports_a_name_waiting_on_the_user(self):
        status, body, _location = self.running.request(
            "POST",
            "/presence",
            json.dumps({"state": "waiting", "name": "1"}).encode("utf-8"),
            {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
        status, body, _location = self._presence()
        self.assertEqual(
            json.loads(body),
            {"clients": [{"name": "1", "label": "", "state": "waiting", "queued": 0}], "queued": 0},
        )

    def test_a_heartbeat_restores_the_label_after_a_restart(self):
        status, body, _location = self.running.request(
            "POST",
            "/presence",
            json.dumps({"state": "busy", "name": "1", "label": "repo-a@latitude"}).encode("utf-8"),
            {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 200)
        status, body, _location = self._presence()
        self.assertEqual(json.loads(body)["clients"][0]["label"], "repo-a@latitude")
        status, body, _location = self.running.request(
            "GET",
            "/next?wait=0&name=1&label=repo-b%40latitude",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 204)
        status, body, _location = self._presence()
        self.assertEqual(json.loads(body)["clients"][0]["label"], "repo-b@latitude")

    def test_connect_hands_out_a_name_and_a_full_pool_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl", slots=2)
            self.addCleanup(running.close)

            def connect(client_id: str, label: str):
                status, body, _location = running.request(
                    "POST",
                    "/connect",
                    json.dumps({"id": client_id, "label": label}).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
                return status, json.loads(body)

            self.assertEqual(connect("a", "repo-a@latitude"), (200, {"name": "1", "label": "repo-a@latitude"}))
            self.assertEqual(connect("b", "repo-c@latitude"), (200, {"name": "2", "label": "repo-c@latitude"}))
            self.assertEqual(connect("c", "repo-d@latitude"), (409, {"error": "no free name"}))
            status, body, _location = running.request(
                "POST",
                "/release",
                json.dumps({"name": "1", "id": "a"}).encode("utf-8"),
                {
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            status, body, _location = running.request(
                "POST",
                "/release",
                json.dumps({"name": "1", "id": "a"}).encode("utf-8"),
                {
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual((status, json.loads(body)), (400, {"error": "name is not connected"}))
            self.assertEqual(connect("c", "repo-d@latitude"), (200, {"name": "1", "label": "repo-d@latitude"}))

    def test_a_name_belongs_to_the_client_that_took_it(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl", slots=2)
            self.addCleanup(running.close)
            for client_id, label in (("a", "repo-a@latitude"), ("b", "repo-c@latitude")):
                running.request(
                    "POST",
                    "/connect",
                    json.dumps({"id": client_id, "label": label}).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
            status, body, _location = running.request(
                "GET",
                "/next?wait=0&name=1&id=b",
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            self.assertEqual((status, json.loads(body)), (409, {"error": "name is held by another client"}))
            status, body, _location = running.request(
                "POST",
                "/presence",
                json.dumps({"state": "busy", "name": "1", "id": "b"}).encode("utf-8"),
                {
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual((status, json.loads(body)), (409, {"error": "name is held by another client"}))
            status, body, _location = running.request(
                "POST",
                "/release",
                json.dumps({"name": "1", "id": "b"}).encode("utf-8"),
                {
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual((status, json.loads(body)), (409, {"error": "name is held by another client"}))
            status, body, _location = running.request(
                "GET",
                "/next?wait=0&name=1&id=a",
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            self.assertEqual(status, 204)

    def test_a_command_goes_to_the_name_it_is_for(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl", slots=2)
            self.addCleanup(running.close)
            for client_id, label in (("a", "repo-a@latitude"), ("b", "repo-c@latitude")):
                running.request(
                    "POST",
                    "/connect",
                    json.dumps({"id": client_id, "label": label}).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
            for text, to in (("for c", "2"), ("for a", "1"), ("for anyone", "")):
                status, body, _location = running.request(
                    "POST",
                    "/",
                    json.dumps({"text": text, "to": to}).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
                self.assertEqual(status, 200)
            form = urllib.parse.urlencode(
                {"token": TOKEN, "text": "form for c", "to": "2"}
            ).encode("utf-8")
            status, _payload, location = running.request(
                "POST", "/", form, {"Content-Type": "application/x-www-form-urlencoded"}
            )
            self.assertEqual((status, location), (303, "/?sent=1"))
            one = ChannelClient(f"http://127.0.0.1:{running.port}", TOKEN, name="1", client_id="a")
            two = ChannelClient(f"http://127.0.0.1:{running.port}", TOKEN, name="2", client_id="b")
            self.assertEqual(one.take(0), "for a")
            self.assertEqual(one.take(0), "for anyone")
            self.assertIsNone(one.take(0))
            self.assertEqual(two.take(0), "for c")
            self.assertEqual(two.take(0), "form for c")
            self.assertIsNone(two.take(0))
            status, body, _location = running.request(
                "GET",
                "/presence",
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            self.assertEqual(
                [(item["name"], item["state"], item["queued"]) for item in json.loads(body)["clients"]],
                [("1", "idle", 0), ("2", "idle", 0)],
            )

    def _presence(self):
        return self.running.request(
            "GET",
            "/presence",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    def _post_ask(self, questions, name="1", client_id="c1", token=TOKEN):
        body = json.dumps({"name": name, "id": client_id, "questions": questions}).encode("utf-8")
        return self.running.request(
            "POST",
            "/ask",
            body,
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )

    def _post_answer(self, answers, name="1", token=TOKEN):
        body = json.dumps({"name": name, "answers": answers}).encode("utf-8")
        return self.running.request(
            "POST",
            "/answer",
            body,
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )

    def _auth(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def test_the_page_reads_a_question_and_the_session_takes_the_answer(self):
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [
                    {"label": "requests", "description": "small"},
                    {"label": "httpx", "description": ""},
                ],
                "multiSelect": False,
            }
        ]
        status, body, _location = self._post_ask(questions)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        status, body, _location = self.running.request("GET", "/ask?name=1", headers=self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"questions": questions, "answers": None})
        answers = [{"id": "q1", "selected": ["httpx"]}]
        status, body, _location = self._post_answer(answers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        status, body, _location = self.running.request(
            "GET", "/ask?name=1", headers=self._auth()
        )
        self.assertEqual(json.loads(body), {"questions": questions, "answers": answers})
        status, body, _location = self.running.request(
            "GET", "/answer?name=1&wait=0", headers=self._auth()
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"answers": answers})
        status, body, _location = self.running.request("GET", "/ask?name=1", headers=self._auth())
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        status, body, _location = self.running.request(
            "GET", "/answer?name=1&wait=0", headers=self._auth()
        )
        self.assertEqual(status, 204)

    def test_an_empty_question_list_clears_the_question(self):
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                "multiSelect": False,
            }
        ]
        self._post_ask(questions)
        status, body, _location = self._post_ask([])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        status, body, _location = self.running.request("GET", "/ask?name=1", headers=self._auth())
        self.assertEqual(status, 204)

    def test_an_answer_waits_for_the_take_that_comes_later(self):
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                "multiSelect": False,
            }
        ]
        self._post_ask(questions)
        found: dict[str, object] = {}

        def take() -> None:
            status, body, _location = self.running.request(
                "GET", "/answer?name=1&wait=5", headers=self._auth()
            )
            found["status"] = status
            found["body"] = json.loads(body)

        thread = threading.Thread(target=take)
        thread.start()
        time.sleep(0.1)
        self._post_answer([{"id": "q1", "selected": ["a"]}])
        thread.join(timeout=5)
        self.assertEqual(found.get("status"), 200)
        self.assertEqual(found.get("body"), {"answers": [{"id": "q1", "selected": ["a"]}]})

    def test_a_question_and_an_answer_are_refused_without_the_token_or_a_slot(self):
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                "multiSelect": False,
            }
        ]
        status, body, _location = self._post_ask(questions, token="a-wrong-token-here")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "unauthorized"})
        status, body, _location = self.running.request(
            "GET", "/ask?name=1", headers={"Authorization": "Bearer nope-nope-nope"}
        )
        self.assertEqual(status, 401)
        status, body, _location = self._post_ask(questions, name="9")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "name must be a slot"})
        status, body, _location = self._post_answer([], name="9")
        self.assertEqual(status, 400)
        status, body, _location = self.running.request(
            "GET", "/answer?name=1&wait=99", headers=self._auth()
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "wait must be an integer from 0 to 25"})

    def test_a_bad_question_body_is_refused(self):
        status, body, _location = self._post_ask("not a list")
        self.assertEqual(status, 400)
        self.assertEqual(
            json.loads(body), {"error": "questions must be a list of at most 3 objects"}
        )
        status, body, _location = self._post_ask([{"id": "q1"}])
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "each question needs a header and a question"})
        status, body, _location = self._post_ask(
            [
                {
                    "id": "q1",
                    "header": "Library",
                    "question": "Which one?",
                    "options": [],
                    "multiSelect": False,
                }
            ]
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "each question needs 1 to 4 options"})
        status, body, _location = self._post_answer("not a list")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "answers must be a list"})
        status, body, _location = self._post_answer([{"id": 1, "selected": []}])
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "each answer needs an id and a selected list"})

    def test_an_answer_with_no_question_is_refused(self):
        status, body, _location = self._post_answer([])
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "no question is waiting"})

    def test_a_name_that_is_taken_keeps_another_client_from_asking(self):
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                "multiSelect": False,
            }
        ]
        self._post_ask(questions, client_id="c1")
        status, body, _location = self._post_ask(questions, client_id="c2")
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "name is held by another client"})

    def test_releasing_a_name_drops_its_question(self):
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                "multiSelect": False,
            }
        ]
        self._post_ask(questions, client_id="c1")
        body = json.dumps({"name": "1", "id": "c1"}).encode("utf-8")
        status, _payload, _location = self.running.request(
            "POST",
            "/release",
            body,
            {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        status, body, _location = self.running.request("GET", "/ask?name=1", headers=self._auth())
        self.assertEqual(status, 204)

    def test_an_update_moves_the_name_to_another_workspace_identity(self):
        headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
        joined = json.dumps({"id": "c1", "label": "repo-a@latitude"}).encode("utf-8")
        status, body, _location = self.running.request("POST", "/connect", joined, headers)
        self.assertEqual(status, 200)
        name = json.loads(body)["name"]
        moved = json.dumps(
            {"name": name, "id": "c1", "new_id": "c2", "label": "repo-b@latitude"}
        ).encode("utf-8")
        status, body, _location = self.running.request("POST", "/update", moved, headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "name": name})
        status, body, _location = self.running.request("GET", "/presence", headers=self._auth())
        self.assertEqual(
            json.loads(body)["clients"],
            [{"name": name, "label": "repo-b@latitude", "state": "idle", "queued": 0}],
        )
        released = json.dumps({"name": name, "id": "c1"}).encode("utf-8")
        status, body, _location = self.running.request("POST", "/release", released, headers)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "name is held by another client"})
        released = json.dumps({"name": name, "id": "c2"}).encode("utf-8")
        status, body, _location = self.running.request("POST", "/release", released, headers)
        self.assertEqual(status, 200)

    def test_an_update_is_refused_for_an_unknown_name_a_wrong_owner_and_a_bad_body(self):
        headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
        moved = json.dumps(
            {"name": "1", "id": "c1", "new_id": "c2", "label": "repo-b@latitude"}
        ).encode("utf-8")
        status, body, _location = self.running.request("POST", "/update", moved, headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "name is not connected"})
        joined = json.dumps({"id": "c1", "label": "repo-a@latitude"}).encode("utf-8")
        self.running.request("POST", "/connect", joined, headers)
        wrong = json.dumps(
            {"name": "1", "id": "c9", "new_id": "c2", "label": "repo-b@latitude"}
        ).encode("utf-8")
        status, body, _location = self.running.request("POST", "/update", wrong, headers)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "name is held by another client"})
        blank = json.dumps(
            {"name": "1", "id": "c1", "new_id": "", "label": "repo-b@latitude"}
        ).encode("utf-8")
        status, body, _location = self.running.request("POST", "/update", blank, headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "new_id must be a client id"})
        status, body, _location = self.running.request(
            "POST", "/update", moved, {"Authorization": "Bearer a-wrong-token-here", "Content-Type": "application/json"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "unauthorized"})
        off_slot = json.dumps(
            {"name": "9", "id": "c1", "new_id": "c2", "label": "repo-b@latitude"}
        ).encode("utf-8")
        status, body, _location = self.running.request("POST", "/update", off_slot, headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "name must be a slot"})

    def test_an_unknown_path_is_not_found(self):
        status, body, _location = self.running.request("GET", "/queue")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not found")

    def test_the_form_redirects_and_a_bad_token_keeps_the_command_off_the_page(self):
        body = urllib.parse.urlencode({"token": TOKEN, "text": "from safari"}).encode("utf-8")
        status, _payload, location = self.running.request(
            "POST",
            "/",
            body,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, 303)
        self.assertEqual(location, "/?sent=1")
        client = ChannelClient(f"http://127.0.0.1:{self.running.port}", TOKEN)
        self.assertEqual(client.take(0), "from safari")
        refused = urllib.parse.urlencode(
            {"token": "not-the-token!!!!", "text": "keep me"}
        ).encode("utf-8")
        status, page, _location = self.running.request(
            "POST",
            "/",
            refused,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        text = page.decode("utf-8")
        self.assertEqual(status, 401)
        self.assertIn("unauthorized", text)
        self.assertIn("keep me", text)
        self.assertNotIn("not-the-token!!!!", text)
        self.assertIsNone(client.take(0))


class ClientTests(unittest.TestCase):
    def test_a_redirect_is_a_failure_and_the_token_stays_here(self):
        seen: dict[str, str] = {}

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                seen["authorization"] = self.headers.get("Authorization", "")
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/stolen")
                self.end_headers()

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        client = ChannelClient(f"http://127.0.0.1:{server.server_address[1]}", TOKEN)
        with self.assertRaises(ChannelError) as raised:
            client.take(0)
        self.assertEqual(str(raised.exception), "HTTP 302")
        self.assertEqual(seen["authorization"], f"Bearer {TOKEN}")

    def test_a_closed_port_is_one_sentence(self):
        client = ChannelClient("http://127.0.0.1:9", TOKEN)
        with self.assertRaises(ChannelError) as raised:
            client.take(0)
        self.assertEqual(str(raised.exception), "the channel server did not answer")

    def test_connect_takes_a_name_and_release_gives_it_back(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl", slots=1)
            self.addCleanup(running.close)
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                client = make_channel(
                    f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude"
                )
            self.assertIsNotNone(client)
            self.assertEqual(client.name, "1")
            self.assertEqual(stderr.getvalue(), "channel name: 1\n")
            status, body, _location = running.request(
                "GET", "/presence", headers={"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(
                json.loads(body)["clients"],
                [{"name": "1", "label": "repo-a@latitude", "state": "idle", "queued": 0}],
            )
            client.release()
            status, body, _location = running.request(
                "GET", "/presence", headers={"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(json.loads(body)["clients"], [])

    def test_a_workspace_keeps_its_client_id(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            first = channel_id(workspace)
            self.assertEqual(len(first), 32)
            self.assertEqual(channel_id(workspace), first)
            path = workspace / ".foo-ai" / "channel-id"
            self.assertTrue(path.is_file())
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotEqual(channel_id(None), channel_id(None))

    def test_a_taken_name_asks_for_a_name_again(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl", slots=2)
            self.addCleanup(running.close)
            holder = ChannelClient(
                f"http://127.0.0.1:{running.port}", TOKEN, label="repo-a@latitude", client_id="a"
            )
            self.assertEqual(holder.connect(), "1")
            other = ChannelClient(
                f"http://127.0.0.1:{running.port}", TOKEN, label="repo-c@latitude", client_id="b"
            )
            self.assertEqual(other.connect(), "2")
            client = ChannelClient(
                f"http://127.0.0.1:{running.port}", TOKEN, name="1", client_id="b"
            )
            client.connected = True
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                self.assertIsNone(client.take(0))
            self.assertEqual(client.name, "2")
            self.assertEqual(stderr.getvalue(), "channel name: 2\n")

    def test_a_full_pool_leaves_the_run_without_a_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl", slots=1)
            self.addCleanup(running.close)
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                first = make_channel(
                    f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude"
                )
                second = make_channel(
                    f"http://127.0.0.1:{running.port}", TOKEN, "repo-c@latitude"
                )
            self.assertIsNotNone(first)
            self.assertIsNone(second)
            self.assertEqual(
                stderr.getvalue(), "channel name: 1\nchannel failed: no free name\n"
            )

    def test_publish_ask_and_take_answers_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl")
            self.addCleanup(running.close)
            with mock.patch("sys.stderr", io.StringIO()):
                client = make_channel(f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude")
            questions = [
                {
                    "id": "q1",
                    "header": "Library",
                    "question": "Which one?",
                    "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                    "multiSelect": False,
                }
            ]
            self.assertTrue(client.publish_ask(questions))
            status, body, _location = running.request(
                "GET", "/ask?name=1", headers={"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"questions": questions, "answers": None})
            self.assertIsNone(client.take_answers(0))
            answers = [{"id": "q1", "selected": ["b"]}]
            body = json.dumps({"name": "1", "answers": answers}).encode("utf-8")
            running.request(
                "POST",
                "/answer",
                body,
                {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
            )
            self.assertEqual(client.take_answers(0), answers)
            self.assertIsNone(client.take_answers(0))
            self.assertTrue(client.publish_ask(questions))
            client.clear_ask()
            status, body, _location = running.request(
                "GET", "/ask?name=1", headers={"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(status, 204)

    def test_wait_for_answer_takes_the_phone_answer_before_a_typed_line(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl")
            self.addCleanup(running.close)
            with mock.patch("sys.stderr", io.StringIO()):
                client = make_channel(f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude")
            questions = [
                {
                    "id": "q1",
                    "header": "Library",
                    "question": "Which one?",
                    "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                    "multiSelect": False,
                }
            ]
            self.assertTrue(client.publish_ask(questions))
            answers = [{"id": "q1", "selected": ["a"]}]
            body = json.dumps({"name": "1", "answers": answers}).encode("utf-8")
            running.request(
                "POST",
                "/answer",
                body,
                {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
            )
            self.assertEqual(client.wait_for_answer(0, typed=False), ("phone", answers))
            self.assertIsNone(client.take_answers(0))

    def test_update_keeps_the_name_and_moves_the_owner_and_the_label(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl")
            self.addCleanup(running.close)
            with mock.patch("sys.stderr", io.StringIO()):
                client = make_channel(f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude")
            self.assertEqual(client.name, "1")
            self.assertEqual(client.update("repo-b@latitude", "the-new-client-id"), "1")
            self.assertEqual(client.name, "1")
            self.assertEqual(client.label, "repo-b@latitude")
            self.assertEqual(client.id, "the-new-client-id")
            status, body, _location = running.request(
                "GET", "/presence", headers={"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(
                json.loads(body)["clients"],
                [{"name": "1", "label": "repo-b@latitude", "state": "idle", "queued": 0}],
            )
            body = json.dumps({"name": "1", "id": "the-new-client-id"}).encode("utf-8")
            running.request(
                "POST",
                "/release",
                body,
                {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
            )
            with self.assertRaises(ChannelError) as raised:
                client.update("repo-c@latitude", "another-client-id")
            self.assertEqual(str(raised.exception), "HTTP 400")

    def test_a_typed_line_answers_before_the_phone(self):
        read_fd, write_fd = os.pipe()
        stdin = os.fdopen(read_fd, "r", encoding="utf-8")
        stdin.isatty = lambda: True
        self.addCleanup(stdin.close)
        self.addCleanup(lambda: os.close(write_fd))

        class Scripted(ChannelClient):
            def __init__(self):
                super().__init__("http://127.0.0.1:9", TOKEN)
                self.started = threading.Event()
                self.release = threading.Event()

            def take_answers(self, wait: int = 1):
                self.started.set()
                self.release.wait(2)
                return None

        client = Scripted()
        found: dict[str, object] = {}

        def wait() -> None:
            with mock.patch("sys.stdin", stdin):
                found["answer"] = client.wait_for_answer(0, typed=True)

        thread = threading.Thread(target=wait)
        thread.start()
        self.assertTrue(client.started.wait(2))
        os.write(write_fd, b"2\n")
        time.sleep(0.1)
        client.release.set()
        thread.join(3)
        self.assertEqual(found.get("answer"), ("typed", "2"))

    def test_the_end_of_a_terminal_ends_the_question(self):
        read_fd, write_fd = os.pipe()
        os.close(write_fd)
        stdin = os.fdopen(read_fd, "r", encoding="utf-8")
        stdin.isatty = lambda: True
        self.addCleanup(stdin.close)
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl")
            self.addCleanup(running.close)
            with mock.patch("sys.stderr", io.StringIO()):
                client = make_channel(f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude")
            with mock.patch("sys.stdin", stdin):
                found = ("none", None)
                for _attempt in range(50):
                    found = client.wait_for_answer(0, typed=True)
                    if found[0] == "eof":
                        break
                    time.sleep(0.02)
        self.assertEqual(found, ("eof", None))

    def test_typed_line_waits_for_the_keyboard_and_ends_with_it(self):
        read_fd, write_fd = os.pipe()
        stdin = os.fdopen(read_fd, "r", encoding="utf-8")
        stdin.isatty = lambda: True
        client = ChannelClient("http://127.0.0.1:9", TOKEN)
        state = {"write": write_fd}

        def finish():
            """End the keyboard first, so the reader lets go before the close."""
            if state["write"] >= 0:
                os.close(state["write"])
                state["write"] = -1
            for thread in threading.enumerate():
                if thread.name == "foo-ai-channel-stdin":
                    thread.join(3)
            stdin.close()

        self.addCleanup(finish)
        with mock.patch("sys.stdin", stdin):
            found: dict[str, object] = {}

            def read() -> None:
                found["line"] = client.typed_line()
                found["end"] = client.typed_line()

            thread = threading.Thread(target=read)
            thread.start()
            time.sleep(0.2)
            self.assertTrue(thread.is_alive())
            os.write(state["write"], b"hello\n")
            os.close(state["write"])
            state["write"] = -1
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(found.get("line"), "hello")
        self.assertIsNone(found.get("end"))

    def test_mark_waiting_says_so_until_the_turn_moves_on(self):
        client = ChannelClient("http://127.0.0.1:9", TOKEN, name="1")
        client.presence_interval = 0.01
        posted: list[str] = []
        client._post_presence = posted.append
        client.mark_waiting(True)
        self.assertEqual(posted, [])
        client.mark_busy(True)
        client.mark_waiting(True)
        self.assertEqual(posted, ["busy", "waiting"])
        time.sleep(0.05)
        self.assertEqual(posted[-1], "waiting")
        client.mark_waiting(False)
        self.assertEqual(posted[-1], "busy")
        client.mark_busy(False)
        count = len(posted)
        time.sleep(0.05)
        self.assertEqual(len(posted), count)

    def test_read_prints_a_service_line_and_reports_a_failure_once(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl")
            self.addCleanup(running.close)
            running.post_json("hello from the phone")
            client = ChannelClient(f"http://127.0.0.1:{running.port}", TOKEN)
            stdout = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", stdout):
                self.assertEqual(client.read("\n> "), "hello from the phone")
            self.assertIn("\n> hello from the phone\n", stdout.getvalue())

        client = ChannelClient("http://127.0.0.1:9", TOKEN)
        client.retry_wait = 0
        calls = {"n": 0}
        real = client.take

        def flaky(wait: int = 1):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ChannelError("the channel server did not answer")
            return "go"

        client.take = flaky
        stderr = io.StringIO()
        stdout = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", stdout), mock.patch(
            "sys.stderr", stderr
        ):
            self.assertEqual(client.read("> "), "go")
        self.assertEqual(stderr.getvalue(), "channel failed: the channel server did not answer\n")
        self.assertEqual(calls["n"], 3)

    def test_a_typed_line_wins_and_the_service_line_runs_next(self):
        read_fd, write_fd = os.pipe()
        stdin = os.fdopen(read_fd, "r", encoding="utf-8")
        stdin.isatty = lambda: True
        self.addCleanup(stdin.close)
        self.addCleanup(lambda: os.close(write_fd))

        class Scripted(ChannelClient):
            def __init__(self):
                super().__init__("http://127.0.0.1:9", TOKEN)
                self.started = threading.Event()
                self.release = threading.Event()

            def take(self, wait: int = 1):
                self.started.set()
                self.release.wait(2)
                return "from the phone"

        client = Scripted()
        stdout = io.StringIO()
        found: dict[str, str] = {}

        def fetch() -> None:
            with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout):
                found["first"] = client.read("\n> ")
                found["second"] = client.read("\n> ")

        thread = threading.Thread(target=fetch)
        thread.start()
        self.assertTrue(client.started.wait(2))
        os.write(write_fd, b"typed\n")
        time.sleep(0.1)
        client.release.set()
        thread.join(3)
        self.assertEqual(found.get("first"), "typed")
        self.assertEqual(found.get("second"), "from the phone")
        self.assertIn("from the phone\n", stdout.getvalue())

    def test_a_piped_line_runs_and_the_end_of_the_pipe_keeps_the_channel(self):
        class Piped(ChannelClient):
            def __init__(self):
                super().__init__("http://127.0.0.1:9", TOKEN)
                self.polls = 0

            def take(self, wait: int = 1):
                self.polls += 1
                return "from the phone" if self._stdin_done else None

        client = Piped()
        stdout = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("hi\n")), mock.patch("sys.stdout", stdout):
            self.assertEqual(client.read("\n> "), "hi")
            self.assertEqual(client.read("\n> "), "from the phone")
        self.assertTrue(client._stdin_done)
        self.assertFalse(client._stdin_terminal)

    def test_end_of_file_on_a_terminal_still_exits(self):
        class Terminal(io.StringIO):
            def isatty(self) -> bool:
                return True

        client = ChannelClient("http://127.0.0.1:9", TOKEN)
        client.take = lambda wait=1: None
        with mock.patch("sys.stdin", Terminal("")), mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(EOFError):
                client.read("\n> ")
        self.assertTrue(client._stdin_terminal)

    def test_the_end_of_a_pipe_keeps_the_prompt_through_a_failed_poll(self):
        client = ChannelClient("http://127.0.0.1:9", TOKEN)
        client.retry_wait = 0.2
        calls = {"n": 0}

        def flaky(wait: int = 1):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ChannelError("the channel server did not answer")
            return "go"

        client.take = flaky
        with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", io.StringIO()), mock.patch(
            "sys.stderr", io.StringIO()
        ):
            self.assertEqual(client.read("> "), "go")
        self.assertTrue(client._stdin_done)
        self.assertEqual(calls["n"], 3)


class CliTests(unittest.TestCase):
    def test_flags_and_a_refused_channel_leave_the_run_without_one(self):
        parser = build_parser()
        args = parser.parse_args(
            ["--channel", "https://name.trycloudflare.com", "--channel-token", TOKEN]
        )
        self.assertEqual(args.channel, "https://name.trycloudflare.com")
        self.assertEqual(args.channel_token, TOKEN)
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            self.assertIsNone(make_channel(None, ""))
            self.assertIsNone(make_channel("ftp://example", TOKEN))
            self.assertIsNone(make_channel("http://user:secret@example", TOKEN))
            self.assertIsNone(make_channel("http://127.0.0.1:8765", "too short"))
        self.assertEqual(
            stderr.getvalue(),
            "channel url must start with http:// or https://\n"
            "channel url must start with http:// or https://\n"
            "channel has no token\n",
        )
        self.assertEqual(
            ChannelClient("http://127.0.0.1:8765/", TOKEN).url, "http://127.0.0.1:8765"
        )

    def test_a_stored_url_is_the_default_and_the_flag_wins(self):
        from foo_ai.cli import _channel_url

        parser = build_parser()
        stored = {"url": "http://127.0.0.1:8832", "token": TOKEN}
        self.assertEqual(_channel_url(parser.parse_args([]), stored), "http://127.0.0.1:8832")
        self.assertIsNone(_channel_url(parser.parse_args([]), {"url": "", "token": TOKEN}))
        self.assertIsNone(_channel_url(parser.parse_args([]), {"url": "   ", "token": TOKEN}))
        self.assertIsNone(_channel_url(parser.parse_args([]), None))
        named = parser.parse_args(["--channel", "https://name.trycloudflare.com"])
        self.assertEqual(_channel_url(named, stored), "https://name.trycloudflare.com")

    def test_a_stored_url_joins_without_the_channel_flag(self):
        from foo_ai.cli import main as cli_main

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            workspace = Path(directory)
            settings = workspace / "cli.local.toml"
            settings.write_text(
                f'[channel]\nurl = "http://127.0.0.1:8832"\ntoken = "{TOKEN}"\n',
                encoding="utf-8",
                newline="\n",
            )
            calls: list[tuple] = []
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"FOO_AI_CONFIG_DIR": home}), mock.patch(
                "foo_ai.cli.make_channel",
                side_effect=lambda url, token, label, ws: calls.append((url, token)),
            ), mock.patch("sys.stdin", io.StringIO("/exit\n")), mock.patch(
                "sys.stdout", io.StringIO()
            ), mock.patch("sys.stderr", stderr):
                code = cli_main(["--config", str(settings), "--workspace", str(workspace)])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(calls, [("http://127.0.0.1:8832", TOKEN)])

    def test_the_settings_file_stores_a_long_token_and_ignores_a_short_one(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "foo-ai.toml"
            path.write_text('[channel]\ntoken = "short"\n', encoding="utf-8")
            self.assertEqual(load_channel_settings(path), {"url": "", "token": ""})
            path.write_text(
                f'[channel]\nurl = " http://127.0.0.1:8832 "\ntoken = "{TOKEN}"\nkeep = true\n',
                encoding="utf-8",
            )
            self.assertEqual(
                load_channel_settings(path),
                {"url": "http://127.0.0.1:8832", "token": TOKEN},
            )
            self.assertIn("keep = true", path.read_text(encoding="utf-8"))

    def test_saving_the_channel_url_keeps_the_token(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "foo-ai.toml"
            path.write_text(f'[channel]\ntoken = "{TOKEN}"\n', encoding="utf-8")
            save_channel_settings(path, url="http://127.0.0.1:8832")
            self.assertEqual(
                load_channel_settings(path),
                {"url": "http://127.0.0.1:8832", "token": TOKEN},
            )
            save_channel_settings(path, url="")
            self.assertEqual(load_channel_settings(path), {"url": "", "token": TOKEN})

    def test_saving_the_channel_token_keeps_the_url_and_clears_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "foo-ai.toml"
            path.write_text(
                '[channel]\nurl = "http://127.0.0.1:8832"\nkeep = true\n',
                encoding="utf-8",
            )
            save_channel_settings(path, token=TOKEN)
            self.assertEqual(
                load_channel_settings(path),
                {"url": "http://127.0.0.1:8832", "token": TOKEN},
            )
            self.assertIn("keep = true", path.read_text(encoding="utf-8"))
            save_channel_settings(path, token="")
            self.assertEqual(
                load_channel_settings(path),
                {"url": "http://127.0.0.1:8832", "token": ""},
            )

    def test_the_asker_takes_the_answer_the_phone_posts(self):
        with tempfile.TemporaryDirectory() as directory:
            running = Running(Path(directory) / "channel.jsonl")
            self.addCleanup(running.close)
            with mock.patch("sys.stderr", io.StringIO()):
                client = make_channel(f"http://127.0.0.1:{running.port}", TOKEN, "repo-a@latitude")
            questions = [
                {
                    "id": "q1",
                    "header": "Library",
                    "question": "Which one?",
                    "options": [{"label": "a", "description": ""}, {"label": "b", "description": ""}],
                    "multiSelect": False,
                }
            ]
            answers = [{"id": "q1", "selected": ["b"]}]

            def phone() -> None:
                time.sleep(0.2)
                running.request(
                    "POST",
                    "/answer",
                    json.dumps({"name": "1", "answers": answers}).encode("utf-8"),
                    {
                        "Authorization": f"Bearer {TOKEN}",
                        "Content-Type": "application/json",
                    },
                )

            thread = threading.Thread(target=phone, daemon=True)
            with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", io.StringIO()):
                thread.start()
                found = make_asker(None, client)(questions)
                thread.join(timeout=3)
            self.assertEqual(found, answers)
            status, _body, _location = running.request(
                "GET", "/ask?name=1", headers={"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(status, 204)

    def test_interactive_runs_a_channel_line_and_exit(self):
        class FakeAgent:
            def __init__(self):
                self.asked: list[str] = []
                self.toolbox = SimpleNamespace(close_jobs=lambda: None, skills={})

            def ask(self, text: str) -> None:
                self.asked.append(text)

        lines = iter(["  ", "summarize the parser", "/exit"])

        class FakeChannel:
            def read(self, prompt: str) -> str:
                sys.stdout.write(prompt)
                sys.stdout.flush()
                return next(lines)

        agent = FakeAgent()
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            code = _interactive(
                agent,
                SimpleNamespace(reset=lambda: None),
                None,
                FakeChannel(),
            )
        self.assertEqual(code, 0)
        self.assertEqual(agent.asked, ["summarize the parser"])

    def test_interactive_posts_the_prompt_and_the_answer(self):
        class FakeAgent:
            def __init__(self):
                self.sink = TranscriptSink(
                    SimpleNamespace(
                        content=lambda text: None,
                        reasoning=lambda text: None,
                        tool_name=lambda name: None,
                        tool_result=lambda name, result: None,
                        status=lambda text: None,
                        todos=lambda items: None,
                    )
                )
                self.toolbox = SimpleNamespace(close_jobs=lambda: None, skills={})

            def ask(self, text: str) -> None:
                self.sink.content("Hello.")

        lines = iter(["hi", "/exit"])
        published: list[tuple[str, str]] = []

        class FakeChannel:
            def read(self, prompt: str) -> str:
                return next(lines)

            def publish(self, role: str, text: str) -> None:
                published.append((role, text))

        with mock.patch("sys.stdout", io.StringIO()):
            code = _interactive(
                FakeAgent(),
                SimpleNamespace(reset=lambda: None),
                None,
                FakeChannel(),
            )
        self.assertEqual(code, 0)
        self.assertEqual(published, [("user", "hi"), ("assistant", "Hello.")])

    def test_local_commands_answer_on_the_channel(self):
        class FakeAgent:
            def __init__(self):
                self.provider = SimpleNamespace(name="local", model="m1")
                self.toolbox = SimpleNamespace(
                    close_jobs=lambda: None,
                    skills={},
                    jobs_state=lambda: [],
                    stop_background=lambda ident: f"stopped {ident}",
                    stop_all=lambda: [],
                )

            def reset(self) -> str:
                return "Conversation cleared."

        lines = iter(
            [
                "/status",
                "/pwd",
                "/help",
                "/reset",
                "/jobs",
                "/jobs bg-9",
                "/stop bg-1",
                "/stop",
                "/exit",
            ]
        )
        published: list[tuple[str, str]] = []

        class FakeChannel:
            def read(self, prompt: str) -> str:
                return next(lines)

            def publish(self, role: str, text: str) -> None:
                published.append((role, text))

        with tempfile.TemporaryDirectory() as directory, mock.patch(
            "sys.stdout", io.StringIO()
        ), mock.patch("foo_ai.terminal._branch", lambda workspace: "main"):
            workspace = Path(directory)
            code = _interactive(
                FakeAgent(),
                SimpleNamespace(reset=lambda: None),
                None,
                FakeChannel(),
                workspace,
            )
        self.assertEqual(code, 0)
        status = f"{workspace}\nlocal · m1\nBranch main"
        help_text = (
            "/exit, /quit  Leave the session.\n"
            "/reset        Archive the conversation and start a new one.\n"
            "/resume       Answer the unfinished turn.\n"
            "/jobs [id]    List background commands.\n"
            "/stop [id]    Stop or clear background commands.\n"
            "/pwd          Print the workspace path.\n"
            "/status       Show the workspace path, provider, model and branch.\n"
            "/help         List these commands."
        )
        self.assertEqual(
            published,
            [
                ("user", "/status"),
                ("assistant", status),
                ("user", "/pwd"),
                ("assistant", str(workspace)),
                ("user", "/help"),
                ("assistant", help_text),
                ("user", "/reset"),
                ("assistant", "Conversation cleared."),
                ("user", "/jobs"),
                ("assistant", "background: (none)"),
                ("user", "/jobs bg-9"),
                ("assistant", "error: no background command bg-9"),
                ("user", "/stop bg-1"),
                ("assistant", "stopped bg-1"),
                ("user", "/stop"),
                ("assistant", "background: (none)"),
            ],
        )

    def test_interactive_gives_the_name_back_when_the_session_ends(self):
        class FakeAgent:
            def __init__(self):
                self.toolbox = SimpleNamespace(close_jobs=lambda: None, skills={})

            def ask(self, text: str) -> None:
                return

        lines = iter(["/exit"])
        released: list[str] = []

        class FakeChannel:
            def read(self, prompt: str) -> str:
                return next(lines)

            def release(self) -> None:
                released.append("release")

        with mock.patch("sys.stdout", io.StringIO()):
            code = _interactive(
                FakeAgent(),
                SimpleNamespace(reset=lambda: None),
                None,
                FakeChannel(),
            )
        self.assertEqual(code, 0)
        self.assertEqual(released, ["release"])

    def test_the_service_refuses_a_bad_token_and_announces_the_port(self):
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr), mock.patch.dict(os.environ, {"FOO_AI_CHANNEL_TOKEN": ""}):
            self.assertEqual(main(["--token", "short"]), 1)
            self.assertEqual(main(["--port", "70000", "--token", TOKEN]), 1)
            self.assertEqual(main(["--slots", "0", "--token", TOKEN]), 1)
        self.assertIn("channel token must be at least 16 characters with no spaces\n", stderr.getvalue())
        self.assertIn("port 70000 is outside 0..65535\n", stderr.getvalue())
        self.assertIn("slots must be a positive integer\n", stderr.getvalue())

        with tempfile.TemporaryDirectory() as directory:
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                server = open_server("127.0.0.1", 0, TOKEN, Path(directory) / "channel.jsonl")
            self.addCleanup(server.server_close)
            self.assertTrue(
                stdout.getvalue().startswith("foo-ai-channel: http://127.0.0.1:"),
                stdout.getvalue(),
            )
            self.assertEqual(stderr.getvalue(), "")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                wide = open_server("0.0.0.0", 0, TOKEN, Path(directory) / "wide.jsonl")
            self.addCleanup(wide.server_close)
            self.assertIn("the token is the only gate", stderr.getvalue())
