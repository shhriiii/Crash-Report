"""Importance scoring and prioritisation for categorised crash issues."""

from __future__ import annotations

import math

from crashcat.models import IssueView

ACTIVE_STATUSES: frozenset[str] = frozenset({"new", "ongoing", "back"})


def compute_importance_score(
    *,
    status: str,
    current_week_users: int,
    current_week_reports: int,
    current_week_crashes: int,
    current_week_anon_reports: int,
    total_users: int,
    total_reports: int,
    total_crashes: int,
    total_anon_reports: int,
) -> float:
    """Compute a numeric importance score representing how many people an issue hurts right now.

    Active issues (new, ongoing, back) are scored using current-week user impact,
    crash severity, and a mild logarithmic report-volume factor.
    Quiet issues receive a historical reference score and are always sorted below active issues.
    """
    if status in ACTIVE_STATUSES:
        effective_users = current_week_users + 0.5 * math.sqrt(
            max(0, current_week_anon_reports)
        )
        crash_ratio = (
            current_week_crashes / current_week_reports
            if current_week_reports > 0
            else 0.0
        )
        severity_weight = 1.0 + crash_ratio  # 1.0 for caught errors, 2.0 for fatal crashes
        volume_factor = 1.0 + 0.1 * math.log1p(max(0, current_week_reports))
        return round(effective_users * severity_weight * volume_factor, 2)

    # Quiet issues: compute historical impact score (sorted in a separate tier below active).
    effective_users = total_users + 0.5 * math.sqrt(max(0, total_anon_reports))
    crash_ratio = total_crashes / total_reports if total_reports > 0 else 0.0
    severity_weight = 1.0 + crash_ratio
    volume_factor = 1.0 + 0.1 * math.log1p(max(0, total_reports))
    return round(effective_users * severity_weight * volume_factor, 2)


def rank_issues(issues: list[IssueView]) -> list[IssueView]:
    """Sort issues with the most impactful active issues first, followed by quiet issues."""
    return sorted(
        issues,
        key=lambda item: (
            1 if item.status in ACTIVE_STATUSES else 0,
            item.importance_score,
            item.current_week_users,
            item.user_count,
            item.report_count,
            item.last_seen.timestamp(),
        ),
        reverse=True,
    )