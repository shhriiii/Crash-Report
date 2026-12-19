"""End-to-end tests for CLI commands and the local Web UI API."""

import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from crashcat.cli import main as cli_main
from crashcat.web import create_server

SAMPLE_W1 = """
=== report r_101 ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
user: u_01
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:102)
"""

SAMPLE_W2 = """
=== report r_102 ===
time: 2026-11-09T09:23:00Z
release: 4.2.0
user: u_02
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:115)
"""


class TestCliAndWeb(unittest.TestCase):
    def test_cli_ingest_list_show_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db = tmp / "cli.db"
            f1 = tmp / "w1.txt"
            f1.write_text(SAMPLE_W1, encoding="utf-8")

            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main(["--db", str(db), "ingest", str(f1)])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("Added to issues : 1", out)
            self.assertIn("ISS-0001", out)
            self.assertIn("(NEW)", out)

            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main(["--db", str(db), "show", "ISS-0001"])
            self.assertEqual(rc, 0)
            self.assertIn("r_101", buf.getvalue())

            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main(["--db", str(db), "reset"])
            self.assertEqual(rc, 0)

            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main(["--db", str(db), "list"])
            self.assertEqual(rc, 0)
            self.assertIn("No issues found.", buf.getvalue())

    def test_web_api_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Path(tmpdir) / "web.db"
            server, store = create_server(db_path=db, host="127.0.0.1", port=0)
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # 1. HTML index loads
                with urlopen(f"{base}/") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("Crash Report Categoriser", resp.read().decode("utf-8"))

                # 2. Ingest Week 1
                req1 = Request(
                    f"{base}/api/ingest",
                    data=json.dumps({"filename": "w1.txt", "content": SAMPLE_W1}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req1) as resp:
                    data1 = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(data1["summary"]["added_count"], 1)

                # 3. Ingest Week 2 -> status becomes ongoing
                req2 = Request(
                    f"{base}/api/ingest",
                    data=json.dumps({"filename": "w2.txt", "content": SAMPLE_W2}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req2) as resp:
                    data2 = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(data2["summary"]["week_index"], 2)

                # 4. State reflects ongoing issue with 2 reports and 2 users
                with urlopen(f"{base}/api/state") as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(state["issues"]), 1)
                    issue = state["issues"][0]
                    self.assertEqual(issue["status"], "ongoing")
                    self.assertEqual(issue["report_count"], 2)
                    self.assertEqual(issue["user_count"], 2)

                # 5. Issue detail returns both reports
                with urlopen(f"{base}/api/issues/{issue['issue_id']}") as resp:
                    detail = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(detail["reports"]), 2)

                # 6. Reset clears state
                req_reset = Request(f"{base}/api/reset", data=b"{}", method="POST")
                with urlopen(req_reset) as resp:
                    self.assertEqual(resp.status, 200)
                with urlopen(f"{base}/api/state") as resp:
                    state_after = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(state_after["issues"], [])
            finally:
                server.shutdown()
                server.server_close()
                store.close()


if __name__ == "__main__":
    unittest.main()