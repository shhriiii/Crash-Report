"""Core data models for crash reports, parsed stack traces, and issues."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class StackFrame:
    """A single frame inside a stack trace."""

    raw: str
    class_name: str
    method_name: str
    file_name: Optional[str] = None
    line_number: Optional[int] = None
    is_native: bool = False

    @property
    def qualified_method(self) -> str:
        if self.class_name:
            return f"{self.class_name}.{self.method_name}"
        return self.method_name


@dataclass(frozen=True)
class ExceptionBlock:
    """One exception entry in a stack trace (outermost, Caused by, or Suppressed)."""

    exception_type: str
    message: str
    frames: tuple[StackFrame, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Report:
    """A validated crash or caught-error report."""

    report_id: str
    timestamp: datetime
    timestamp_raw: str
    release: str
    device: str
    crashed: bool
    user_id: Optional[str]
    raw_stack_trace: str
    exceptions: tuple[ExceptionBlock, ...]
    suppressed: tuple[ExceptionBlock, ...] = field(default_factory=tuple)
    # Present only in labelled evaluation files; never used by grouping logic.
    ground_truth_issue_id: Optional[str] = None


@dataclass(frozen=True)
class ParseResult:
    """Outcome of parsing a weekly report file."""

    valid_reports: list[Report]
    invalid_count: int
    invalid_reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FileSummary:
    """Processing statistics for a single ingested file."""

    filename: str
    week_index: int
    added_count: int
    duplicate_count: int
    invalid_count: int


@dataclass
class IssueView:
    """Read model for displaying a categorised issue."""

    issue_id: str
    title: str
    status: str
    report_count: int
    user_count: int
    crash_count: int
    first_seen: datetime
    last_seen: datetime
    releases: list[str]
    example_stack_trace: str
    importance_score: float
    current_week_reports: int = 0
    current_week_users: int = 0