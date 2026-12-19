"""Unit tests for importance scoring and prioritisation."""

from datetime import datetime, timezone
import unittest

from crashcat.models import IssueView
from crashcat.ranker import compute_importance_score, rank_issues


def _make_issue(
    issue_id: str,
    status: str,
    curr_users: int,
    curr_reports: int,
    curr_crashes: int,
    curr_anon: int = 0,
    total_users: int = 10,
    total_reports: int = 10,
    total_crashes: int = 10,
) -> IssueView:
    score = compute_importance_score(
        status=status,
        current_week_users=curr_users,
        current_week_reports=curr_reports,
        current_week_crashes=curr_crashes,
        current_week_anon_reports=curr_anon,
        total_users=total_users,
        total_reports=total_reports,
        total_crashes=total_crashes,
        total_anon_reports=0,
    )
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    return IssueView(
        issue_id=issue_id,
        title=f"Issue {issue_id}",
        status=status,
        report_count=total_reports,
        user_count=total_users,
        crash_count=total_crashes,
        first_seen=now,
        last_seen=now,
        releases=["4.1.0"],
        example_stack_trace="trace",
        importance_score=score,
        current_week_reports=curr_reports,
        current_week_users=curr_users,
    )


class TestRanker(unittest.TestCase):
    def test_many_users_crash_outranks_single_noisy_user(self) -> None:
        noisy_widget = _make_issue(
            "ISS-0001",
            status="ongoing",
            curr_users=1,
            curr_reports=200,
            curr_crashes=200,
            total_users=1,
            total_reports=500,
            total_crashes=500,
        )
        widespread_crash = _make_issue(
            "ISS-0002",
            status="ongoing",
            curr_users=50,
            curr_reports=55,
            curr_crashes=55,
            total_users=50,
            total_reports=55,
            total_crashes=55,
        )
        ranked = rank_issues([noisy_widget, widespread_crash])
        self.assertEqual(ranked[0].issue_id, "ISS-0002")

    def test_fatal_crash_outranks_caught_error_for_same_users(self) -> None:
        caught = _make_issue(
            "ISS-0001",
            status="ongoing",
            curr_users=30,
            curr_reports=30,
            curr_crashes=0,
            total_users=30,
            total_reports=30,
            total_crashes=0,
        )
        fatal = _make_issue(
            "ISS-0002",
            status="ongoing",
            curr_users=30,
            curr_reports=30,
            curr_crashes=30,
            total_users=30,
            total_reports=30,
            total_crashes=30,
        )
        ranked = rank_issues([caught, fatal])
        self.assertEqual(ranked[0].issue_id, "ISS-0002")

    def test_active_issues_always_outrank_quiet_issues(self) -> None:
        huge_quiet = _make_issue(
            "ISS-0001",
            status="quiet",
            curr_users=0,
            curr_reports=0,
            curr_crashes=0,
            total_users=500,
            total_reports=1000,
            total_crashes=1000,
        )
        small_new = _make_issue(
            "ISS-0002",
            status="new",
            curr_users=2,
            curr_reports=2,
            curr_crashes=2,
            total_users=2,
            total_reports=2,
            total_crashes=2,
        )
        ranked = rank_issues([huge_quiet, small_new])
        self.assertEqual(ranked[0].issue_id, "ISS-0002")
        self.assertEqual(ranked[1].issue_id, "ISS-0001")


if __name__ == "__main__":
    unittest.main()