"""Command-line interface for the Crash Report Categoriser."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sys
from typing import Optional

from crashcat.models import FileSummary, IssueView
from crashcat.storage import CrashStore, DEFAULT_DB_PATH


def _fmt_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _print_file_summary(summary: FileSummary) -> None:
    print(f"\n=== File Processing Summary (Week {summary.week_index}: {summary.filename}) ===")
    print(f"  Added to issues : {summary.added_count}")
    print(f"  Duplicates      : {summary.duplicate_count}")
    print(f"  Invalid reports : {summary.invalid_count}")


def _print_issue_list(
    issues: list[IssueView],
    *,
    top: Optional[int] = None,
    status_filter: Optional[str] = None,
    full_traces: bool = False,
) -> None:
    filtered = (
        [i for i in issues if i.status == status_filter]
        if status_filter
        else issues
    )
    if top is not None and top > 0:
        shown = filtered[:top]
    else:
        shown = filtered

    print(f"\n=== Issues ({len(shown)} shown / {len(filtered)} total) ===")
    if not shown:
        print("  No issues found.")
        return

    for idx, issue in enumerate(shown, start=1):
        releases_str = ", ".join(issue.releases)
        print(
            f"\n{idx}. [{issue.issue_id}] ({issue.status.upper()}) {issue.title}"
        )
        print(
            f"   Importance: {issue.importance_score:.2f} | "
            f"Reports: {issue.report_count} (this week: {issue.current_week_reports}) | "
            f"Users: {issue.user_count} (this week: {issue.current_week_users}) | "
            f"Crashes: {issue.crash_count}/{issue.report_count}"
        )
        print(
            f"   First seen: {_fmt_dt(issue.first_seen)} | "
            f"Last seen: {_fmt_dt(issue.last_seen)} | "
            f"Releases: {releases_str}"
        )
        trace_lines = issue.example_stack_trace.splitlines()
        if full_traces or len(trace_lines) <= 5:
            preview = trace_lines
            more_count = 0
        else:
            preview = trace_lines[:5]
            more_count = len(trace_lines) - 5
        print("   Example stack trace:")
        for line in preview:
            print(f"     {line}")
        if more_count > 0:
            print(f"     ... ({more_count} more lines; run 'python3 -m crashcat show {issue.issue_id}')")


def _print_issue_detail(
    store: CrashStore, issue_id: str, *, limit: Optional[int] = None, full_traces: bool = False
) -> int:
    issue = store.get_issue(issue_id)
    if issue is None:
        print(f"Error: Issue '{issue_id}' not found.", file=sys.stderr)
        return 1

    print(f"\n=== Issue Details: {issue.issue_id} ===")
    print(f"Title       : {issue.title}")
    print(f"Status      : {issue.status}")
    print(f"Importance  : {issue.importance_score:.2f}")
    print(f"Reports     : {issue.report_count} (this week: {issue.current_week_reports})")
    print(f"Users       : {issue.user_count} (this week: {issue.current_week_users})")
    print(f"Crashes     : {issue.crash_count} / {issue.report_count}")
    print(f"First seen  : {_fmt_dt(issue.first_seen)}")
    print(f"Last seen   : {_fmt_dt(issue.last_seen)}")
    print(f"Releases    : {', '.join(issue.releases)}")
    print("\n--- Example Stack Trace ---")
    print(issue.example_stack_trace)

    reports = store.get_issue_reports(issue_id, limit=limit)
    print(f"\n--- Associated Reports ({len(reports)} shown / {issue.report_count} total) ---")
    for r in reports:
        user_display = r.user_id if r.user_id else "<anonymous>"
        crash_str = "yes" if r.crashed else "no"
        print(
            f"  • {r.report_id} | week={r.week_index} | time={r.timestamp_raw} | "
            f"release={r.release} | user={user_display} | device={r.device} | crashed={crash_str}"
        )
        if full_traces:
            for line in r.raw_stack_trace.splitlines():
                print(f"      {line}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crashcat",
        description="Categorise, track, and prioritise mobile app crash reports across weekly files.",
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"Path to SQLite state database (default: {DEFAULT_DB_PATH})",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_ingest = subparsers.add_parser("ingest", help="Ingest a weekly report file")
    p_ingest.add_argument("file", help="Path to weekly report text file")
    p_ingest.add_argument("--top", type=int, default=None, help="Limit number of issues displayed")
    p_ingest.add_argument(
        "--full-traces",
        action="store_true",
        help="Print full example stack traces instead of 5-line previews",
    )

    p_list = subparsers.add_parser("list", help="Display current ranked issue list")
    p_list.add_argument("--top", type=int, default=None, help="Limit number of issues displayed")
    p_list.add_argument(
        "--status",
        choices=["new", "ongoing", "back", "quiet"],
        default=None,
        help="Filter issues by status",
    )
    p_list.add_argument(
        "--full-traces",
        action="store_true",
        help="Print full example stack traces instead of 5-line previews",
    )

    p_show = subparsers.add_parser("show", help="Inspect one issue and all its reports")
    p_show.add_argument("issue_id", help="Stable issue ID (e.g. ISS-0001)")
    p_show.add_argument("--limit", type=int, default=None, help="Limit number of reports shown")
    p_show.add_argument(
        "--full-traces",
        action="store_true",
        help="Include full stack trace for every associated report",
    )

    subparsers.add_parser("history", help="Show history of ingested weekly files")
    subparsers.add_parser("reset", help="Clear all state and start from scratch")

    p_serve = subparsers.add_parser("serve", help="Start the local web dashboard")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8000, help="Port number (default: 8000)")

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        from crashcat.web import run_server

        run_server(db_path=args.db, host=args.host, port=args.port)
        return 0

    store = CrashStore(args.db)
    try:
        if args.command == "ingest":
            summary = store.ingest_file(args.file)
            _print_file_summary(summary)
            _print_issue_list(
                store.list_issues(), top=args.top, full_traces=args.full_traces
            )
            return 0

        if args.command == "list":
            _print_issue_list(
                store.list_issues(),
                top=args.top,
                status_filter=args.status,
                full_traces=args.full_traces,
            )
            return 0

        if args.command == "show":
            return _print_issue_detail(
                store, args.issue_id, limit=args.limit, full_traces=args.full_traces
            )

        if args.command == "history":
            history = store.get_file_history()
            if not history:
                print("No files ingested yet.")
                return 0
            print("\n=== Ingested Files ===")
            for item in history:
                print(
                    f"  Week {item.week_index}: {item.filename} | "
                    f"added={item.added_count}, duplicates={item.duplicate_count}, invalid={item.invalid_count}"
                )
            return 0

        if args.command == "reset":
            store.reset()
            print("State cleared. Ready to process files from scratch.")
            return 0

        return 1
    finally:
        store.close()