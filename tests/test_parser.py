"""Unit tests for the crash report parser."""

from pathlib import Path
import unittest

from crashcat.parser import parse_file, parse_text


SAMPLE_VALID = """
=== report r_166d8905 ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
user: u_93961
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
    at kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
    at com.driftwood.journal.insights.MoodChart.drawAverage(MoodChart.kt:102)
    at com.driftwood.journal.insights.MoodChart.onDraw(MoodChart.kt:61)
"""

SAMPLE_CHAINED_AND_MULTILINE = """
=== report r_04d6cb77 ===
time: 2026-11-02T09:36:59Z
release: 4.1.0
device: Samsung Galaxy S10 (Android 11)
crashed: no

com.driftwood.journal.net.ApiException: HTTP 500 for GET https://api.driftwood.app/v2/entries?since=123
{"error":"internal","request_id":"00965271-d26a-ce0a-77d3-5440fcbfb8ce"}
\tat com.driftwood.journal.net.ApiException$Companion.from(ApiException.kt:19)
\tat com.driftwood.journal.net.ApiClient.check(ApiClient.kt:71)

=== report r_6152d6c6 ===
time: 2026-11-02T14:58:03Z
release: 4.1.0
user: u_88079
device: Nokia G21 (Android 12)
crashed: no

java.lang.RuntimeException: Sync failed for 30 entries
\tat com.driftwood.journal.sync.SyncWorker.doWork(SyncWorker.kt:44)
Caused by: java.net.SocketTimeoutException: timeout
\tat okio.SocketAsyncTimeout.newTimeoutException(JvmOkio.kt:132)
\t... 12 more
"""

SAMPLE_MESSY = """
=== report r_trunc ===
time: 2026-11-06T17:48:15Z
release: 4.1.0
user: u_95713
de

=== report r_empty_body ===
time: 2026-11-15T23:00:00Z
release: 4.2.0
device: Pixel 7 (Android 14)
crashed: yes

=== report r_html ===
time: 2026-11-15T23:00:00Z
release: 4.2.0
device: Pixel 7 (Android 14)
crashed: yes

<html><body><h1>502 Bad Gateway</h1></body></html>

=== report r_suppressed ===
time: 2026-11-09T00:38:54Z
release: 4.2.0
user: u_63587
device: Samsung Galaxy A12 (Android 12)
crashed: no

java.util.zip.ZipException: invalid entry compressed size
\tat java.util.zip.ZipInputStream.readEnd(ZipInputStream.java:404)
\tat com.driftwood.journal.backup.BackupImporter.readEntry(BackupImporter.kt:81)
\tSuppressed: java.io.IOException: write failed: ENOSPC
\t\tat libcore.io.IoBridge.write(IoBridge.java)
\t\t... 10 more
"""

SAMPLE_BOM_AND_EXTRA_META = (
    "\ufeff=== report r_extra_01 ===\n"
    "time: 2026-11-02T09:23:00Z\n"
    "release: 2.0.0\n"
    "locale: en_IN\n"
    "os_version: 14\n"
    "user: u_555\n"
    "device: Pixel 8 (Android 14)\n"
    "crashed: yes\n\n"
    "java.lang.NullPointerException\n"
    "\tat com.otherapp.checkout.CartManager.applyCoupon(CartManager.kt:42)\n"
)


class TestParser(unittest.TestCase):
    def test_parses_single_valid_report(self) -> None:
        result = parse_text(SAMPLE_VALID)
        self.assertEqual(result.invalid_count, 0)
        self.assertEqual(len(result.valid_reports), 1)
        r = result.valid_reports[0]
        self.assertEqual(r.report_id, "r_166d8905")
        self.assertEqual(r.user_id, "u_93961")
        self.assertTrue(r.crashed)
        self.assertEqual(len(r.exceptions), 1)
        self.assertEqual(
            r.exceptions[0].exception_type, "java.lang.IllegalArgumentException"
        )
        self.assertEqual(r.exceptions[0].message, "Cannot round NaN value.")
        self.assertEqual(len(r.exceptions[0].frames), 3)
        self.assertEqual(r.exceptions[0].frames[1].method_name, "drawAverage")
        self.assertEqual(r.exceptions[0].frames[1].line_number, 102)

    def test_parses_missing_user_multiline_message_and_caused_by(self) -> None:
        result = parse_text(SAMPLE_CHAINED_AND_MULTILINE)
        self.assertEqual(result.invalid_count, 0)
        self.assertEqual(len(result.valid_reports), 2)

        r1, r2 = result.valid_reports
        self.assertIsNone(r1.user_id)
        self.assertFalse(r1.crashed)
        self.assertIn("request_id", r1.exceptions[0].message)

        self.assertEqual(len(r2.exceptions), 2)
        self.assertEqual(r2.exceptions[0].exception_type, "java.lang.RuntimeException")
        self.assertEqual(
            r2.exceptions[1].exception_type, "java.net.SocketTimeoutException"
        )

    def test_rejects_messy_reports_and_handles_suppressed(self) -> None:
        result = parse_text(SAMPLE_MESSY)
        self.assertEqual(result.invalid_count, 3)
        self.assertEqual(len(result.valid_reports), 1)

        r = result.valid_reports[0]
        self.assertEqual(r.report_id, "r_suppressed")
        self.assertEqual(len(r.exceptions), 1)
        self.assertEqual(len(r.suppressed), 1)
        self.assertEqual(r.suppressed[0].exception_type, "java.io.IOException")
        self.assertIsNone(r.suppressed[0].frames[0].line_number)

    def test_handles_utf8_bom_and_extra_metadata_fields(self) -> None:
        result = parse_text(SAMPLE_BOM_AND_EXTRA_META)
        self.assertEqual(result.invalid_count, 0)
        self.assertEqual(len(result.valid_reports), 1)
        r = result.valid_reports[0]
        self.assertEqual(r.report_id, "r_extra_01")
        self.assertEqual(r.release, "2.0.0")
        self.assertEqual(r.user_id, "u_555")
        self.assertTrue(r.crashed)

    def test_parses_real_dataset_if_present(self) -> None:
        data_dir = Path(__file__).resolve().parent.parent / "data"
        labelled = data_dir / "labelled-sample.txt"
        if not labelled.exists():
            self.skipTest("data/labelled-sample.txt not present")

        res = parse_file(labelled)
        self.assertEqual(res.invalid_count, 0)
        self.assertEqual(len(res.valid_reports), 500)
        self.assertTrue(all(r.ground_truth_issue_id for r in res.valid_reports))

        for wk in range(1, 5):
            wk_path = data_dir / f"reports-week{wk}.txt"
            if wk_path.exists():
                wk_res = parse_file(wk_path)
                self.assertGreater(len(wk_res.valid_reports), 0)


if __name__ == "__main__":
    unittest.main()