"""Unit tests and labelled-sample accuracy evaluation for CrashGrouper."""

from collections import Counter, defaultdict
import math
from pathlib import Path
import unittest

from crashcat.grouper import CrashGrouper
from crashcat.normalizer import normalize_report
from crashcat.parser import parse_file, parse_text


def _make_report_text(
    rid: str,
    release: str,
    exc_block: str,
    user: str = "u_100",
    crashed: str = "yes",
) -> str:
    return (
        f"=== report {rid} ===\n"
        f"time: 2026-11-02T10:00:00Z\n"
        f"release: {release}\n"
        f"user: {user}\n"
        f"device: Pixel 8 (Android 15)\n"
        f"crashed: {crashed}\n\n"
        f"{exc_block}\n"
    )


def _adjusted_rand_index(true_labels: list[str], pred_labels: list[str]) -> float:
    """Compute Adjusted Rand Index (ARI) using only Python standard library."""
    n = len(true_labels)
    if n < 2:
        return 1.0

    contingency: dict[tuple[str, str], int] = Counter(zip(true_labels, pred_labels))
    true_counts = Counter(true_labels)
    pred_counts = Counter(pred_labels)

    def comb2(k: int) -> int:
        return k * (k - 1) // 2

    sum_comb_c = sum(comb2(v) for v in contingency.values())
    sum_comb_t = sum(comb2(v) for v in true_counts.values())
    sum_comb_p = sum(comb2(v) for v in pred_counts.values())
    total_comb = comb2(n)

    expected = (sum_comb_t * sum_comb_p) / total_comb if total_comb else 0.0
    max_index = 0.5 * (sum_comb_t + sum_comb_p)
    denom = max_index - expected
    if denom == 0:
        return 1.0 if sum_comb_c == expected else 0.0
    return (sum_comb_c - expected) / denom


def _purity_and_v_measure(
    true_labels: list[str], pred_labels: list[str]
) -> tuple[float, float, float, float]:
    """Compute Purity, Homogeneity, Completeness, and V-measure."""
    n = len(true_labels)
    by_pred: dict[str, Counter[str]] = defaultdict(Counter)
    by_true: dict[str, Counter[str]] = defaultdict(Counter)
    true_counts = Counter(true_labels)
    pred_counts = Counter(pred_labels)

    for t, p in zip(true_labels, pred_labels):
        by_pred[p][t] += 1
        by_true[t][p] += 1

    purity = sum(c.most_common(1)[0][1] for c in by_pred.values()) / n

    def entropy(counts: Counter[str]) -> float:
        total = sum(counts.values())
        return -sum((v / total) * math.log(v / total) for v in counts.values() if v > 0)

    h_true = entropy(true_counts)
    h_pred = entropy(pred_counts)

    h_true_given_pred = sum(
        (sum(c.values()) / n) * entropy(c) for c in by_pred.values()
    )
    h_pred_given_true = sum(
        (sum(c.values()) / n) * entropy(c) for c in by_true.values()
    )

    homogeneity = 1.0 - (h_true_given_pred / h_true) if h_true > 0 else 1.0
    completeness = 1.0 - (h_pred_given_true / h_pred) if h_pred > 0 else 1.0
    v_measure = (
        2 * homogeneity * completeness / (homogeneity + completeness)
        if (homogeneity + completeness) > 0
        else 0.0
    )
    return purity, homogeneity, completeness, v_measure


class TestCrashGrouper(unittest.TestCase):
    def test_separates_base_fragment_callers(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "4.1.0",
            "kotlin.UninitializedPropertyAccessException: lateinit property binding has not been initialized\n"
            "\tat kotlin.jvm.internal.Intrinsics.throwUninitializedProperty(Intrinsics.java:108)\n"
            "\tat com.acme.app.ui.BaseFragment.getBinding(BaseFragment.kt:22)\n"
            "\tat com.acme.app.profile.ProfileFragment.onDestroyView(ProfileFragment.kt:140)",
        )
        r2 = _make_report_text(
            "r_2",
            "4.1.0",
            "kotlin.UninitializedPropertyAccessException: lateinit property binding has not been initialized\n"
            "\tat kotlin.jvm.internal.Intrinsics.throwUninitializedProperty(Intrinsics.java:110)\n"
            "\tat com.acme.app.ui.BaseFragment.getBinding(BaseFragment.kt:22)\n"
            "\tat com.acme.app.search.SearchFragment.onResume(SearchFragment.kt:77)",
        )
        reports = parse_text(r1 + "\n" + r2).valid_reports
        grouper = CrashGrouper()
        id1, _, _ = grouper.assign_issue(reports[0])
        id2, _, _ = grouper.assign_issue(reports[1])
        self.assertNotEqual(id1, id2)

    def test_merges_extracted_helper_method_across_releases(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "4.1.0",
            "java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.acme.model.Author.getName()' on a null object reference\n"
            "\tat com.acme.feed.FeedAdapter.bindEntry(FeedAdapter.kt:88)\n"
            "\tat com.acme.feed.FeedAdapter.onBindViewHolder(FeedAdapter.kt:61)",
        )
        r2 = _make_report_text(
            "r_2",
            "4.3.0",
            "java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.acme.model.Author.getName()' on a null object reference\n"
            "\tat com.acme.feed.FeedAdapter.bindAuthor(FeedAdapter.kt:109)\n"
            "\tat com.acme.feed.FeedAdapter.bindEntry(FeedAdapter.kt:93)\n"
            "\tat com.acme.feed.FeedAdapter.onBindViewHolder(FeedAdapter.kt:66)",
        )
        reports = parse_text(r1 + "\n" + r2).valid_reports
        grouper = CrashGrouper()
        id1, _, _ = grouper.assign_issue(reports[0])
        id2, _, _ = grouper.assign_issue(reports[1])
        self.assertEqual(id1, id2)

    def test_merges_renamed_class_and_method_with_same_message_and_caller(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "4.1.0",
            "java.lang.IllegalStateException: Draft 09a9025e-6c10-2eb0-8758-9da865c6beb5 already committed\n"
            "\tat com.acme.editor.DraftStore.autosave(DraftStore.kt:73)\n"
            "\tat com.acme.editor.EditorViewModel$onTextChanged$1.invokeSuspend(EditorViewModel.kt:96)",
        )
        r2 = _make_report_text(
            "r_2",
            "4.3.0",
            "java.lang.IllegalStateException: Draft e5a06b03-1550-1f42-f2b2-b04797eb07d9 already committed\n"
            "\tat com.acme.editor.DraftRepository.persistDraft(DraftRepository.kt:78)\n"
            "\tat com.acme.editor.EditorViewModel$onTextChanged$2.invokeSuspend(EditorViewModel.kt:96)",
        )
        reports = parse_text(r1 + "\n" + r2).valid_reports
        grouper = CrashGrouper()
        id1, _, _ = grouper.assign_issue(reports[0])
        id2, _, _ = grouper.assign_issue(reports[1])
        self.assertEqual(id1, id2)

    def test_merges_package_move_across_releases(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "2.1.0",
            "java.lang.NullPointerException\n"
            "\tat com.shopapp.legacy.checkout.PaymentProcessor.charge(PaymentProcessor.kt:54)\n"
            "\tat com.shopapp.legacy.checkout.CheckoutViewModel.submit(CheckoutViewModel.kt:91)",
        )
        r2 = _make_report_text(
            "r_2",
            "2.2.0",
            "java.lang.NullPointerException\n"
            "\tat com.shopapp.billing.PaymentProcessor.charge(PaymentProcessor.kt:61)\n"
            "\tat com.shopapp.billing.CheckoutViewModel.submit(CheckoutViewModel.kt:104)",
        )
        reports = parse_text(r1 + "\n" + r2).valid_reports
        grouper = CrashGrouper()
        id1, _, _ = grouper.assign_issue(reports[0])
        id2, _, _ = grouper.assign_issue(reports[1])
        self.assertEqual(id1, id2)

    def test_filters_common_sdks_and_normalizes_generic_paths_and_hex_ids(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "1.0.0",
            "java.io.IOException: Failed to read /storage/emulated/0/app/cache/item_9f8a7b6c5d.bin for order 9f8a7b6c5d\n"
            "\tat com.google.firebase.storage.StorageTask.run(StorageTask.java:120)\n"
            "\tat com.otherapp.media.CacheReader.load(CacheReader.kt:33)",
        )
        r2 = _make_report_text(
            "r_2",
            "1.0.0",
            "java.io.IOException: Failed to read /storage/emulated/0/app/cache/item_1a2b3c4d5e.bin for order 1a2b3c4d5e\n"
            "\tat com.google.firebase.storage.StorageTask.run(StorageTask.java:120)\n"
            "\tat com.otherapp.media.CacheReader.load(CacheReader.kt:33)",
        )
        reports = parse_text(r1 + "\n" + r2).valid_reports
        n1 = normalize_report(reports[0])
        self.assertEqual(n1.app_frames[0].short_signature, "CacheReader.load")
        self.assertIn("<FILE_PATH>", n1.normalized_message)
        self.assertIn("<HEX>", n1.normalized_message)

        grouper = CrashGrouper()
        id1, _, _ = grouper.assign_issue(reports[0])
        id2, _, _ = grouper.assign_issue(reports[1])
        self.assertEqual(id1, id2)

    def test_merges_npe_to_kotlin_require_not_null_migration(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "4.1.0",
            "java.lang.NullPointerException\n"
            "\tat com.acme.sync.SyncWorker.mergeRemote(SyncWorker.kt:127)\n"
            "\tat com.acme.sync.SyncWorker.doWork(SyncWorker.kt:41)",
        )
        r2 = _make_report_text(
            "r_2",
            "4.3.0",
            "java.lang.IllegalArgumentException: Required value was null.\n"
            "\tat com.acme.sync.SyncWorker.mergeRemote(SyncWorker.kt:158)\n"
            "\tat com.acme.sync.SyncWorker.doWork(SyncWorker.kt:72)",
        )
        reports = parse_text(r1 + "\n" + r2).valid_reports
        grouper = CrashGrouper()
        id1, _, _ = grouper.assign_issue(reports[0])
        id2, _, _ = grouper.assign_issue(reports[1])
        self.assertEqual(id1, id2)

    def test_merges_oom_variants_sharing_loader_chain(self) -> None:
        r1 = _make_report_text(
            "r_1",
            "4.1.0",
            "java.lang.OutOfMemoryError: Failed to allocate a 36725862 byte allocation\n"
            "\tat com.acme.image.ImageLoader.readAll(ImageLoader.kt:172)\n"
            "\tat com.acme.image.ImageLoader.decode(ImageLoader.kt:96)\n"
            "\tat com.acme.image.ImageCache.load(ImageCache.kt:52)\n"
            "\tat com.acme.feed.ThumbnailView.bind(ThumbnailView.kt:40)",
        )
        r2 = _make_report_text(
            "r_2",
            "4.1.0",
            "java.lang.OutOfMemoryError: Failed to allocate a 14827020 byte allocation\n"
            "\tat android.graphics.Bitmap.nativeCreate(Native Method)\n"
            "\tat com.acme.image.ImageLoader.scale(ImageLoader.kt:141)\n"
            "\tat com.acme.image.ImageLoader.decode(ImageLoader.kt:96)\n"
            "\tat com.acme.image.ImageCache.load(ImageCache.kt:52)\n"
            "\tat com.acme.feed.ThumbnailView.bind(ThumbnailView.kt:40)",
        )
        r3 = _make_report_text(
            "r_3",
            "4.1.0",
            "java.lang.OutOfMemoryError: Failed to allocate a 27194595 byte allocation\n"
            "\tat android.graphics.BitmapFactory.nativeDecodeStream(Native Method)\n"
            "\tat com.acme.image.ImageLoader.decode(ImageLoader.kt:96)\n"
            "\tat com.acme.image.ImageCache.load(ImageCache.kt:52)\n"
            "\tat com.acme.feed.ThumbnailView.bind(ThumbnailView.kt:40)",
        )
        reports = parse_text(r1 + "\n" + r2 + "\n" + r3).valid_reports
        grouper = CrashGrouper()
        ids = {grouper.assign_issue(r)[0] for r in reports}
        self.assertEqual(len(ids), 1)

    def test_labelled_sample_accuracy_benchmark(self) -> None:
        labelled_path = (
            Path(__file__).resolve().parent.parent / "data" / "labelled-sample.txt"
        )
        if not labelled_path.exists():
            self.skipTest("data/labelled-sample.txt not present")

        parsed = parse_file(labelled_path)
        grouper = CrashGrouper()
        true_labels: list[str] = []
        pred_labels: list[str] = []

        for report in parsed.valid_reports:
            issue_id, _, _ = grouper.assign_issue(report)
            true_labels.append(report.ground_truth_issue_id or "")
            pred_labels.append(issue_id)

        ari = _adjusted_rand_index(true_labels, pred_labels)
        purity, homogeneity, completeness, v_measure = _purity_and_v_measure(
            true_labels, pred_labels
        )

        print(
            f"\n[labelled-sample.txt] true_issues={len(set(true_labels))}, "
            f"pred_issues={len(set(pred_labels))}, "
            f"ARI={ari:.4f}, Purity={purity:.4f}, "
            f"Homogeneity={homogeneity:.4f}, Completeness={completeness:.4f}, "
            f"V-Measure={v_measure:.4f}"
        )

        self.assertGreaterEqual(ari, 0.95)
        self.assertGreaterEqual(purity, 0.98)


if __name__ == "__main__":
    unittest.main()