"""SQLite-backed state store for multi-week ingestion, deduplication, and lifecycle tracking."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Optional

from crashcat.grouper import CrashGrouper, IssueProfile
from crashcat.models import FileSummary, IssueView, Report
from crashcat.parser import parse_file, parse_text
from crashcat.ranker import compute_importance_score, rank_issues

DEFAULT_DB_PATH = Path(".crashcat_state.db")


@dataclass(frozen=True)
class StoredReport:
    """A persisted report row associated with an issue."""

    report_id: str
    issue_id: str
    week_index: int
    timestamp: datetime
    timestamp_raw: str
    release: str
    device: str
    crashed: bool
    user_id: Optional[str]
    raw_stack_trace: str


class CrashStore:
    """Manages persistent crash categorisation state across weekly file imports."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._grouper = self._load_grouper()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    week_index INTEGER PRIMARY KEY,
                    filename TEXT NOT NULL,
                    ingested_at TEXT NOT NULL,
                    added_count INTEGER NOT NULL,
                    duplicate_count INTEGER NOT NULL,
                    invalid_count INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS issues (
                    issue_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    example_stack_trace TEXT NOT NULL,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    profile_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reports (
                    report_id TEXT PRIMARY KEY,
                    issue_id TEXT NOT NULL,
                    week_index INTEGER NOT NULL,
                    timestamp TEXT NOT NULL,
                    timestamp_raw TEXT NOT NULL,
                    release TEXT NOT NULL,
                    device TEXT NOT NULL,
                    crashed INTEGER NOT NULL,
                    user_id TEXT,
                    raw_stack_trace TEXT NOT NULL,
                    FOREIGN KEY(issue_id) REFERENCES issues(issue_id)
                );

                CREATE INDEX IF NOT EXISTS idx_reports_issue ON reports(issue_id);
                CREATE INDEX IF NOT EXISTS idx_reports_week ON reports(week_index);
                """
            )

    def _load_grouper(self) -> CrashGrouper:
        rows = self._conn.execute("SELECT profile_json FROM issues").fetchall()
        profiles = [_deserialize_profile(row["profile_json"]) for row in rows]
        return CrashGrouper(existing_profiles=profiles)

    def reset(self) -> None:
        """Clear all processed files, reports, and issues."""
        with self._conn:
            self._conn.executescript(
                """
                DELETE FROM reports;
                DELETE FROM issues;
                DELETE FROM files;
                """
            )
        self._grouper = CrashGrouper()

    def current_week_index(self) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(week_index), 0) AS max_week FROM files"
        ).fetchone()
        return int(row["max_week"]) if row else 0

    def ingest_file(self, file_path: str | Path) -> FileSummary:
        """Parse and ingest a weekly report file from disk."""
        path = Path(file_path)
        parsed = parse_file(path)
        return self._ingest_parsed(path.name, parsed.valid_reports, parsed.invalid_count)

    def ingest_text(self, text: str, filename: str = "input.txt") -> FileSummary:
        """Parse and ingest a weekly report payload from raw text."""
        parsed = parse_text(text)
        return self._ingest_parsed(filename, parsed.valid_reports, parsed.invalid_count)

    def _ingest_parsed(
        self, filename: str, valid_reports: list[Report], invalid_count: int
    ) -> FileSummary:
        next_week = self.current_week_index() + 1

        existing_ids: set[str] = {
            row["report_id"]
            for row in self._conn.execute("SELECT report_id FROM reports").fetchall()
        }

        existing_bounds: dict[str, tuple[datetime, datetime]] = {}
        for row in self._conn.execute(
            "SELECT issue_id, first_seen, last_seen FROM issues"
        ).fetchall():
            existing_bounds[row["issue_id"]] = (
                _parse_utc(row["first_seen"]),
                _parse_utc(row["last_seen"]),
            )

        added_count = 0
        duplicate_count = 0
        new_issue_rows: dict[str, tuple[str, str, str, str]] = {}
        touched_issue_ids: set[str] = set()
        report_rows: list[tuple] = []

        for report in valid_reports:
            if report.report_id in existing_ids:
                duplicate_count += 1
                continue

            existing_ids.add(report.report_id)
            issue_id, _, is_new = self._grouper.assign_issue(report)
            touched_issue_ids.add(issue_id)

            if is_new or issue_id not in existing_bounds:
                existing_bounds[issue_id] = (report.timestamp, report.timestamp)
                profile = self._grouper.profiles[issue_id]
                new_issue_rows[issue_id] = (
                    profile.title,
                    report.raw_stack_trace,
                    _format_utc(report.timestamp),
                    _format_utc(report.timestamp),
                )
            else:
                first_dt, last_dt = existing_bounds[issue_id]
                if report.timestamp < first_dt:
                    first_dt = report.timestamp
                if report.timestamp > last_dt:
                    last_dt = report.timestamp
                existing_bounds[issue_id] = (first_dt, last_dt)

            report_rows.append(
                (
                    report.report_id,
                    issue_id,
                    next_week,
                    _format_utc(report.timestamp),
                    report.timestamp_raw,
                    report.release,
                    report.device,
                    1 if report.crashed else 0,
                    report.user_id,
                    report.raw_stack_trace,
                )
            )
            added_count += 1

        ingested_at = _format_utc(datetime.now(timezone.utc))

        with self._conn:
            for issue_id, (title, example_trace, first_s, last_s) in new_issue_rows.items():
                first_dt, last_dt = existing_bounds[issue_id]
                profile_json = _serialize_profile(self._grouper.profiles[issue_id])
                self._conn.execute(
                    """
                    INSERT INTO issues (issue_id, title, example_stack_trace, first_seen, last_seen, profile_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        issue_id,
                        title,
                        example_trace,
                        _format_utc(first_dt),
                        _format_utc(last_dt),
                        profile_json,
                    ),
                )

            for issue_id in touched_issue_ids:
                if issue_id in new_issue_rows:
                    continue
                first_dt, last_dt = existing_bounds[issue_id]
                profile_json = _serialize_profile(self._grouper.profiles[issue_id])
                self._conn.execute(
                    """
                    UPDATE issues
                    SET first_seen = ?, last_seen = ?, profile_json = ?
                    WHERE issue_id = ?
                    """,
                    (
                        _format_utc(first_dt),
                        _format_utc(last_dt),
                        profile_json,
                        issue_id,
                    ),
                )

            if report_rows:
                self._conn.executemany(
                    """
                    INSERT INTO reports (
                        report_id, issue_id, week_index, timestamp, timestamp_raw,
                        release, device, crashed, user_id, raw_stack_trace
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    report_rows,
                )

            self._conn.execute(
                """
                INSERT INTO files (week_index, filename, ingested_at, added_count, duplicate_count, invalid_count)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    next_week,
                    filename,
                    ingested_at,
                    added_count,
                    duplicate_count,
                    invalid_count,
                ),
            )

        return FileSummary(
            filename=filename,
            week_index=next_week,
            added_count=added_count,
            duplicate_count=duplicate_count,
            invalid_count=invalid_count,
        )

    def get_file_history(self) -> list[FileSummary]:
        """Return all ingested files in chronological ingestion order."""
        rows = self._conn.execute(
            """
            SELECT week_index, filename, added_count, duplicate_count, invalid_count
            FROM files
            ORDER BY week_index ASC
            """
        ).fetchall()
        return [
            FileSummary(
                filename=row["filename"],
                week_index=int(row["week_index"]),
                added_count=int(row["added_count"]),
                duplicate_count=int(row["duplicate_count"]),
                invalid_count=int(row["invalid_count"]),
            )
            for row in rows
        ]

    def list_issues(self) -> list[IssueView]:
        """Return all tracked issues with cumulative stats, latest status, and importance ranking."""
        latest_week = self.current_week_index()
        if latest_week == 0:
            return []

        issue_rows = self._conn.execute(
            """
            SELECT issue_id, title, example_stack_trace, first_seen, last_seen
            FROM issues
            """
        ).fetchall()

        if not issue_rows:
            return []

        # Aggregate cumulative stats per issue.
        cum_stats: dict[str, sqlite3.Row] = {
            row["issue_id"]: row
            for row in self._conn.execute(
                """
                SELECT
                    issue_id,
                    COUNT(*) AS report_count,
                    COUNT(DISTINCT user_id) AS user_count,
                    SUM(crashed) AS crash_count,
                    SUM(CASE WHEN user_id IS NULL THEN 1 ELSE 0 END) AS anon_count
                FROM reports
                GROUP BY issue_id
                """
            ).fetchall()
        }

        # Aggregate current-week stats per issue.
        curr_stats: dict[str, sqlite3.Row] = {
            row["issue_id"]: row
            for row in self._conn.execute(
                """
                SELECT
                    issue_id,
                    COUNT(*) AS report_count,
                    COUNT(DISTINCT user_id) AS user_count,
                    SUM(crashed) AS crash_count,
                    SUM(CASE WHEN user_id IS NULL THEN 1 ELSE 0 END) AS anon_count
                FROM reports
                WHERE week_index = ?
                GROUP BY issue_id
                """,
                (latest_week,),
            ).fetchall()
        }

        # Collect distinct weeks seen per issue for lifecycle status.
        weeks_by_issue: dict[str, set[int]] = {}
        for row in self._conn.execute(
            "SELECT DISTINCT issue_id, week_index FROM reports"
        ).fetchall():
            weeks_by_issue.setdefault(row["issue_id"], set()).add(int(row["week_index"]))

        # Collect distinct releases per issue.
        releases_by_issue: dict[str, list[str]] = {}
        for row in self._conn.execute(
            "SELECT DISTINCT issue_id, release FROM reports ORDER BY release ASC"
        ).fetchall():
            releases_by_issue.setdefault(row["issue_id"], []).append(row["release"])

        views: list[IssueView] = []
        for row in issue_rows:
            iid = row["issue_id"]
            c_row = cum_stats.get(iid)
            if c_row is None:
                continue

            weeks = weeks_by_issue.get(iid, set())
            status = compute_issue_status(weeks, latest_week)

            w_row = curr_stats.get(iid)
            curr_reports = int(w_row["report_count"]) if w_row else 0
            curr_users = int(w_row["user_count"]) if w_row else 0
            curr_crashes = int(w_row["crash_count"]) if w_row else 0
            curr_anon = int(w_row["anon_count"]) if w_row else 0

            total_reports = int(c_row["report_count"])
            total_users = int(c_row["user_count"])
            total_crashes = int(c_row["crash_count"])
            total_anon = int(c_row["anon_count"])

            score = compute_importance_score(
                status=status,
                current_week_users=curr_users,
                current_week_reports=curr_reports,
                current_week_crashes=curr_crashes,
                current_week_anon_reports=curr_anon,
                total_users=total_users,
                total_reports=total_reports,
                total_crashes=total_crashes,
                total_anon_reports=total_anon,
            )

            views.append(
                IssueView(
                    issue_id=iid,
                    title=row["title"],
                    status=status,
                    report_count=total_reports,
                    user_count=total_users,
                    crash_count=total_crashes,
                    first_seen=_parse_utc(row["first_seen"]),
                    last_seen=_parse_utc(row["last_seen"]),
                    releases=_sort_releases(releases_by_issue.get(iid, [])),
                    example_stack_trace=row["example_stack_trace"],
                    importance_score=score,
                    current_week_reports=curr_reports,
                    current_week_users=curr_users,
                )
            )

        return rank_issues(views)

    def get_issue(self, issue_id: str) -> Optional[IssueView]:
        """Return a single IssueView by its stable issue_id."""
        for issue in self.list_issues():
            if issue.issue_id == issue_id:
                return issue
        return None

    def get_issue_reports(
        self, issue_id: str, limit: Optional[int] = None, offset: int = 0
    ) -> list[StoredReport]:
        """Return all reports belonging to a specific issue, newest first."""
        if limit is not None:
            rows = self._conn.execute(
                """
                SELECT report_id, issue_id, week_index, timestamp, timestamp_raw,
                       release, device, crashed, user_id, raw_stack_trace
                FROM reports
                WHERE issue_id = ?
                ORDER BY timestamp DESC, report_id ASC
                LIMIT ? OFFSET ?
                """,
                (issue_id, limit, offset),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT report_id, issue_id, week_index, timestamp, timestamp_raw,
                       release, device, crashed, user_id, raw_stack_trace
                FROM reports
                WHERE issue_id = ?
                ORDER BY timestamp DESC, report_id ASC
                """,
                (issue_id,),
            ).fetchall()

        return [
            StoredReport(
                report_id=row["report_id"],
                issue_id=row["issue_id"],
                week_index=int(row["week_index"]),
                timestamp=_parse_utc(row["timestamp"]),
                timestamp_raw=row["timestamp_raw"],
                release=row["release"],
                device=row["device"],
                crashed=bool(row["crashed"]),
                user_id=row["user_id"],
                raw_stack_trace=row["raw_stack_trace"],
            )
            for row in rows
        ]


def compute_issue_status(weeks_seen: set[int], latest_week: int) -> str:
    """Assign new / ongoing / back / quiet based on which files contain the issue."""
    in_current = latest_week in weeks_seen
    in_previous = (latest_week - 1) in weeks_seen
    in_earlier = any(w < latest_week for w in weeks_seen)

    if in_current and not in_earlier:
        return "new"
    if in_current and in_previous:
        return "ongoing"
    if in_current and in_earlier and not in_previous:
        return "back"
    return "quiet"


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(raw: str) -> datetime:
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    return datetime.fromisoformat(raw).astimezone(timezone.utc)


def _sort_releases(releases: list[str]) -> list[str]:
    def _key(ver: str) -> tuple:
        parts = []
        for token in ver.split("."):
            parts.append((0, int(token)) if token.isdigit() else (1, token))
        return tuple(parts)

    return sorted(releases, key=_key)


def _serialize_profile(profile: IssueProfile) -> str:
    payload = {
        "issue_id": profile.issue_id,
        "title": profile.title,
        "exception_family": profile.exception_family,
        "root_exception_simple": profile.root_exception_simple,
        "exact_keys": sorted(profile.exact_keys),
        "normalized_messages": sorted(profile.normalized_messages),
        "top_app_frames": sorted(profile.top_app_frames),
        "top_meaningful_frames": sorted(profile.top_meaningful_frames),
        "app_frame_sequences": [list(seq) for seq in profile.app_frame_sequences],
        "app_classes": sorted(profile.app_classes),
        "app_packages": sorted(profile.app_packages),
        "framework_sequences": [list(seq) for seq in profile.framework_sequences],
    }
    return json.dumps(payload)


def _deserialize_profile(raw_json: str) -> IssueProfile:
    data = json.loads(raw_json)
    return IssueProfile(
        issue_id=data["issue_id"],
        title=data["title"],
        exception_family=data["exception_family"],
        root_exception_simple=data["root_exception_simple"],
        exact_keys=set(data.get("exact_keys", [])),
        normalized_messages=set(data.get("normalized_messages", [])),
        top_app_frames=set(data.get("top_app_frames", [])),
        top_meaningful_frames=set(data.get("top_meaningful_frames", [])),
        app_frame_sequences=[tuple(s) for s in data.get("app_frame_sequences", [])],
        app_classes=set(data.get("app_classes", [])),
        app_packages=set(data.get("app_packages", [])),
        framework_sequences=[tuple(s) for s in data.get("framework_sequences", [])],
    )