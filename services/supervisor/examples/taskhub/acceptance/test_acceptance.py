"""Black-box checks for the TaskHub checkout in the current directory."""

from http.client import HTTPConnection
import json
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest

__test__ = False  # Run explicitly from check.sh, outside Foo's pytest suite.


class TaskHub(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "server.log"
        self.server = subprocess.Popen(
            [sys.executable, "-B", "-m", "taskhub", "--host", "127.0.0.1",
             "--port", "0", "--log-file", str(self.log)],
            stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop)
        self.assertTrue(select.select([self.server.stdout], [], [], 5)[0], "startup timed out")
        line = self.server.stdout.readline().strip()
        match = re.fullmatch(r"LISTENING http://127\.0\.0\.1:(\d+)", line)
        self.assertIsNotNone(match, line)
        self.port = int(match[1])

    def stop(self):
        self.server.terminate()
        try:
            output, _ = self.server.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.server.kill()
            self.server.communicate()
            self.fail("server did not stop within five seconds")
        self.assertEqual(self.server.returncode, 0)
        self.assertEqual(output, "")

    def request(self, path, method="GET", data=None, status=200):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            body = json.dumps(data) if data is not None else None
            conn.request(method, path, body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, (method, path, raw))
            self.assertEqual(response.getheader("Content-Length"), str(len(raw)))
            self.assertEqual(response.headers.get_content_type(), "application/json")
            result = json.loads(raw)
            self.assertIsInstance(result, dict)
            if status >= 400:
                self.assertIsInstance(result["error"], str)
                self.assertTrue(result["error"].strip())
            return result
        finally:
            conn.close()

    def test_statistics(self):
        self.assertEqual(self.request("/api/stats?values=12.5,%20-2,1.5"),
                         {"count": 3, "sum": 12, "mean": 4})
        for query in ("", "?values=", "?values=1,no", "?values=1,,3"):
            self.request("/api/stats" + query, status=400)

    def test_updates(self):
        path = "/api/records/example"
        for value in ({"nested": [1, 2]}, "changed", None):
            self.request(path, "PUT", {"value": value})
            self.assertEqual(self.request(path), {"key": "example", "value": value})

    def submit(self, numbers):
        job = self.request("/api/jobs", "POST", {"kind": "sum", "numbers": numbers}, 202)
        self.assertEqual(job["status"], "queued")
        return job["id"]

    def wait_for(self, job_id, status):
        deadline = time.monotonic() + 3
        while True:
            job = self.request("/api/jobs/" + job_id)
            self.assertEqual(job["id"], job_id)
            if job["status"] != "queued" or time.monotonic() >= deadline:
                self.assertEqual(job["status"], status, job)
                return job
            time.sleep(0.03)

    def test_worker_recovers(self):
        bad = self.submit(["invalid"])
        good = self.submit([2, "3.5"])
        error = self.wait_for(bad, "failed")["error"]
        self.assertRegex(error, r"^\w+: .+")
        self.assertEqual(self.wait_for(good, "done")["result"], 5.5)
        self.assertIn(f"job {bad} failed: {error}", self.log.read_text())

    def test_preserved_behavior(self):
        self.assertEqual(self.request("/health"), {"status": "ok"})
        self.assertEqual(self.request("/api/stats?values=7"), {"count": 1, "sum": 7, "mean": 7})
        self.request("/api/records/missing", status=404)
        self.request("/api/jobs", "POST", {}, 400)
        self.assertEqual(self.wait_for(self.submit([1, 3]), "done")["result"], 4)


if __name__ == "__main__":
    unittest.main()
