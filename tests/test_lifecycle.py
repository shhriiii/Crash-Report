"""Integration tests for multi-week lifecycle, deduplication, persistence, and reset."""

from pathlib import Path
import tempfile
import unittest

from crashcat.storage import CrashStore

WEEK1 = """
=== report r_01 ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
user: u_01
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:102)
\tat com.acme.insights.MoodChart.onDraw(MoodChart.kt:61)

=== report r_01 ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
user: u_01
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:102)
\tat com.acme.insights.MoodChart.onDraw(MoodChart.kt:61)

=== report r_bad ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
device: Pixel 8 (Android 15)
crashed: yes
"""

WEEK2 = """
=== report r_01 ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
user: u_01
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:102)
\tat com.acme.insights.MoodChart.onDraw(MoodChart.kt:61)

=== report r_02 ===
time: 2026-11-09T10:00:00Z
release: 4.2.0
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:121)
\tat com.acme.insights.MoodChart.onDraw(MoodChart.kt:80)

=== report r_03 ===
time: 2026-11-09T12:00:00Z
release: 4.2.0
user: u_02
device: Pixel 8 (Android 15)
crashed: no

java.net.SocketTimeoutException: timeout
\tat com.acme.sync.SyncClient.push(SyncClient.kt:88)
"""

WEEK3 = """
=== report r_04 ===
time: 2026-11-16T12:00:00Z
release: 4.3.0
user: u_03
device: Pixel 8 (Android 15)
crashed: no

java.net.SocketTimeoutException: timeout
\tat com.acme.sync.SyncClient.push(SyncClient.kt:94)
"""

WEEK4 = """
=== report r_05 ===
time: 2026-11-23T12:00:00Z
release: 4.4.0
user: u_04
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.acme.insights.MoodChart.drawAverage(MoodChart.kt:135)
\tat com.acme.insights.MoodChart.onDraw(MoodChart.kt:94)
"""


class TestLifecycleAndPersistence(unittest.TestCase):
    def test_four_week_appendix_scenario_and_restart_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "state.db"
            store = CrashStore(db_path)

            # Week 1: A is new; 1 in-file duplicate, 1 invalid
            s1 = store.ingest_text(WEEK1, "week1.txt")
            self.assertEqual((s1.added_count, s1.duplicate_count, s1.invalid_count), (1, 1, 1))
            issues_w1 = store.list_issues()
            self.assertEqual(len(issues_w1), 1)
            issue_a_id = issues_w1[0].issue_id
            self.assertEqual(issues_w1[0].status, "new")
            self.assertEqual(issues_w1[0].report_count, 1)
            self.assertEqual(issues_w1[0].user_count, 1)

            # Simulate application restart before Week 2
            store.close()
            store = CrashStore(db_path)

            # Week 2: r_01 is cross-file duplicate; r_02 has no user -> user_count stays 1
            s2 = store.ingest_text(WEEK2, "week2.txt")
            self.assertEqual((s2.added_count, s2.duplicate_count, s2.invalid_count), (2, 1, 0))
            by_id_w2 = {i.issue_id: i for i in store.list_issues()}
            self.assertEqual(len(by_id_w2), 2)
            self.assertEqual(by_id_w2[issue_a_id].status, "ongoing")
            self.assertEqual(by_id_w2[issue_a_id].report_count, 2)
            self.assertEqual(by_id_w2[issue_a_id].user_count, 1)
            self.assertEqual(by_id_w2[issue_a_id].releases, ["4.1.0", "4.2.0"])

            issue_b_id = next(iid for iid in by_id_w2 if iid != issue_a_id)
            self.assertEqual(by_id_w2[issue_b_id].status, "new")

            # Week 3: A becomes quiet, B becomes ongoing
            s3 = store.ingest_text(WEEK3, "week3.txt")
            self.assertEqual((s3.added_count, s3.duplicate_count, s3.invalid_count), (1, 0, 0))
            by_id_w3 = {i.issue_id: i for i in store.list_issues()}
            self.assertEqual(by_id_w3[issue_a_id].status, "quiet")
            self.assertEqual(by_id_w3[issue_b_id].status, "ongoing")

            # Week 4: A becomes back (same stable ID!), B becomes quiet
            s4 = store.ingest_text(WEEK4, "week4.txt")
            self.assertEqual((s4.added_count, s4.duplicate_count, s4.invalid_count), (1, 0, 0))
            by_id_w4 = {i.issue_id: i for i in store.list_issues()}
            self.assertEqual(by_id_w4[issue_a_id].status, "back")
            self.assertEqual(by_id_w4[issue_a_id].report_count, 3)
            self.assertEqual(by_id_w4[issue_a_id].user_count, 2)
            self.assertEqual(by_id_w4[issue_b_id].status, "quiet")

            # Verify we can retrieve all reports for issue A
            reports_a = store.get_issue_reports(issue_a_id)
            self.assertEqual([r.report_id for r in reports_a], ["r_05", "r_02", "r_01"])

            # Verify reset clears all state cleanly
            store.reset()
            self.assertEqual(store.current_week_index(), 0)
            self.assertEqual(store.list_issues(), [])
            store.close()


if __name__ == "__main__":
    unittest.main()
    