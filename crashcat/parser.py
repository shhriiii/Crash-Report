"""Fault-tolerant parser and validator for weekly crash report files."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from crashcat.models import ExceptionBlock, ParseResult, Report, StackFrame

# Matches: === report r_166d8905 === (or malformed === report ===)
HEADER_RE = re.compile(r"^===\s*report(?:\s+(.*?))?\s*===\s*$")

# Metadata key: value line
META_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$")

# Lowercase snake_case keys allowed as optional extra metadata (e.g., locale, os_version)
EXTRA_META_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# JVM / Kotlin / Android stack frame:
#   at com.pkg.Class$Inner.method(File.kt:102)
#   at java.io.FileInputStream.<init>(FileInputStream.java:146)
#   at android.view.Choreographer.doFrame(Choreographer.java)
#   at android.graphics.BitmapFactory.nativeDecodeStream(Native Method)
JVM_FRAME_RE = re.compile(
    r"^\s*at\s+(?P<target>[^\s(]+)\((?P<location>[^)]*)\)\s*$"
)

# JS / React Native fallback: at funcName (file.js:12:34) or at file.js:12:34
JS_FRAME_RE = re.compile(
    r"^\s*at\s+(?:(?P<func>[^\s(]+)\s+\()?(?P<file>[^():]+):(?P<line>\d+)(?::\d+)?\)?\s*$"
)

# Dart / Flutter fallback: #0 Class.method (package:app/file.dart:42:10)
DART_FRAME_RE = re.compile(
    r"^\s*#\d+\s+(?P<target>[^\s(]+)\s+\((?P<file>[^():]+)(?::(?P<line>\d+))?(?::\d+)?\)\s*$"
)

# iOS / Swift / ObjC fallback: 0 MyApp 0x0000000104a1b2c0 MyClass.method + 44
IOS_FRAME_RE = re.compile(
    r"^\s*\d+\s+(?P<module>\S+)\s+0x[0-9a-fA-F]+\s+(?P<symbol>.+?)(?:\s*\+\s*\d+)?\s*$"
)

# Python fallback: File "/path/file.py", line 42, in func_name
PY_FRAME_RE = re.compile(
    r'^\s*File\s+"(?P<file>[^"]+)",\s+line\s+(?P<line>\d+),\s+in\s+(?P<func>\S+)\s*$'
)

# Elided frame line: ... 13 more
ELIDED_RE = re.compile(r"^\s*\.\.\.\s+\d+\s+more\s*$")

# Caused by / Suppressed prefixes
CAUSED_BY_RE = re.compile(r"^\s*Caused by:\s*(.+)$")
SUPPRESSED_RE = re.compile(r"^\s*Suppressed:\s*(.+)$")

# Exception header: com.pkg.SomeException$Inner: optional message
EXCEPTION_HEADER_RE = re.compile(
    r"^(?P<exc_type>[A-Za-z_][A-Za-z0-9_$.]*(?:Exception|Error|Throwable|Failure|Fault|Crash|Signal)?)(?::\s*(?P<msg>.*))?$"
)

REQUIRED_META_KEYS = ("time", "release", "device", "crashed")
KNOWN_META_KEYS = frozenset({"time", "release", "user", "device", "crashed", "issue_id"})


def parse_file(file_path: str | Path) -> ParseResult:
    """Read and parse a report file from disk without crashing on messy input."""
    path = Path(file_path)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return parse_text(text)


def parse_text(text: str) -> ParseResult:
    """Parse raw text containing zero or more report blocks."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    blocks: list[tuple[Optional[str], list[str]]] = []
    current_id: Optional[str] = None
    current_lines: list[str] = []
    in_block = False
    orphan_lines: list[str] = []

    for line in lines:
        header_match = HEADER_RE.match(line)
        if header_match:
            if in_block:
                blocks.append((current_id, current_lines))
            raw_id = (header_match.group(1) or "").strip()
            current_id = raw_id if raw_id else None
            current_lines = []
            in_block = True
        else:
            if in_block:
                current_lines.append(line)
            elif line.strip():
                orphan_lines.append(line)

    if in_block:
        blocks.append((current_id, current_lines))

    valid_reports: list[Report] = []
    invalid_reasons: list[str] = []

    if orphan_lines:
        invalid_reasons.append("Orphan content before first report header")

    for raw_report_id, block_lines in blocks:
        report, error = _parse_report_block(raw_report_id, block_lines)
        if report is not None:
            valid_reports.append(report)
        else:
            invalid_reasons.append(error or "Unknown validation error")

    return ParseResult(
        valid_reports=valid_reports,
        invalid_count=len(invalid_reasons),
        invalid_reasons=invalid_reasons,
    )


def _parse_report_block(
    report_id: Optional[str], block_lines: list[str]
) -> tuple[Optional[Report], Optional[str]]:
    if not report_id or any(ch.isspace() for ch in report_id):
        return None, f"Invalid or missing report ID: {report_id!r}"

    meta: dict[str, str] = {}
    idx = 0
    total = len(block_lines)

    # Skip any leading blank lines immediately under the header.
    while idx < total and not block_lines[idx].strip():
        idx += 1

    # Read metadata lines until blank line or first non-metadata line.
    while idx < total:
        line = block_lines[idx]
        if not line.strip():
            idx += 1
            break
        meta_match = META_RE.match(line)
        if meta_match:
            raw_key = meta_match.group(1).strip()
            key = raw_key.lower()
            value = meta_match.group(2).strip()
            if key in KNOWN_META_KEYS:
                meta[key] = value
                idx += 1
                continue
            # Ignore extra lowercase metadata headers (e.g., locale: en_IN, os_version: 14)
            # while avoiding swallowing exception lines like RuntimeError: ...
            if EXTRA_META_KEY_RE.match(raw_key) and raw_key not in ("error", "exception"):
                idx += 1
                continue
        # Hit something that does not look like metadata; treat the rest as stack trace body.
        break

    # Validate required metadata fields.
    for req_key in REQUIRED_META_KEYS:
        if not meta.get(req_key):
            return None, f"{report_id}: missing required field '{req_key}'"

    timestamp = _parse_iso_timestamp(meta["time"])
    if timestamp is None:
        return None, f"{report_id}: invalid timestamp {meta['time']!r}"

    crashed_val = meta["crashed"].lower()
    if crashed_val == "yes":
        crashed = True
    elif crashed_val == "no":
        crashed = False
    else:
        return None, f"{report_id}: invalid crashed value {meta['crashed']!r}"

    user_id = meta.get("user") or None
    ground_truth = meta.get("issue_id") or None

    # Extract stack trace lines.
    while idx < total and not block_lines[idx].strip():
        idx += 1
    body_lines = block_lines[idx:]
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()

    if not body_lines:
        return None, f"{report_id}: missing stack trace"

    raw_stack_trace = "\n".join(body_lines)
    exceptions, suppressed = parse_stack_trace(body_lines)

    if not exceptions:
        return None, f"{report_id}: body is not a valid stack trace"

    total_frames = sum(len(exc.frames) for exc in exceptions)
    if total_frames == 0:
        return None, f"{report_id}: stack trace contains no recognizable frames"

    report = Report(
        report_id=report_id,
        timestamp=timestamp,
        timestamp_raw=meta["time"],
        release=meta["release"],
        device=meta["device"],
        crashed=crashed,
        user_id=user_id,
        raw_stack_trace=raw_stack_trace,
        exceptions=tuple(exceptions),
        suppressed=tuple(suppressed),
        ground_truth_issue_id=ground_truth,
    )
    return report, None


def _parse_iso_timestamp(raw: str) -> Optional[datetime]:
    """Parse ISO-8601 timestamps into timezone-aware UTC datetimes."""
    try:
        cleaned = raw.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_stack_trace(
    lines: list[str],
) -> tuple[list[ExceptionBlock], list[ExceptionBlock]]:
    """Parse a stack trace into primary/Caused-by exception blocks and Suppressed blocks."""
    if not lines:
        return [], []

    first_non_empty = next((ln.strip() for ln in lines if ln.strip()), "")
    # Reject obvious non-stack-trace payloads like HTML error pages.
    if first_non_empty.startswith("<"):
        return [], []

    primary_blocks: list[dict] = []
    suppressed_blocks: list[dict] = []
    current_block: Optional[dict] = None
    in_suppressed = False

    def _start_block(header_text: str, is_suppressed: bool) -> dict:
        exc_type, msg = _split_exception_header(header_text)
        block = {
            "type": exc_type,
            "message_lines": [msg] if msg else [],
            "frames": [],
        }
        if is_suppressed:
            suppressed_blocks.append(block)
        else:
            primary_blocks.append(block)
        return block

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue

        caused_match = CAUSED_BY_RE.match(raw_line)
        if caused_match:
            # A Caused by block under a Suppressed block stays suppressed;
            # otherwise it extends the primary causal chain.
            current_block = _start_block(caused_match.group(1).strip(), in_suppressed)
            continue

        suppressed_match = SUPPRESSED_RE.match(raw_line)
        if suppressed_match:
            in_suppressed = True
            current_block = _start_block(suppressed_match.group(1).strip(), True)
            continue

        if ELIDED_RE.match(raw_line):
            continue

        frame = _parse_frame(raw_line)
        if frame is not None:
            if current_block is None:
                # Stack trace started directly with frames without an exception header.
                current_block = _start_block("UnknownError", False)
            current_block["frames"].append(frame)
            continue

        if current_block is None:
            current_block = _start_block(stripped, False)
        elif not current_block["frames"]:
            # Continuation line of a multi-line exception message (e.g., JSON body).
            current_block["message_lines"].append(stripped)
        else:
            # Occasional non-frame line after frames; ignore safely.
            continue

    def _finalize(raw_blocks: list[dict]) -> list[ExceptionBlock]:
        return [
            ExceptionBlock(
                exception_type=b["type"],
                message="\n".join(b["message_lines"]).strip(),
                frames=tuple(b["frames"]),
            )
            for b in raw_blocks
        ]

    return _finalize(primary_blocks), _finalize(suppressed_blocks)


def _split_exception_header(line: str) -> tuple[str, str]:
    """Split 'java.lang.NPE: message' into ('java.lang.NPE', 'message')."""
    if ":" in line:
        left, right = line.split(":", 1)
        left_clean = left.strip()
        if left_clean and not any(ch.isspace() for ch in left_clean):
            return left_clean, right.strip()
    match = EXCEPTION_HEADER_RE.match(line.strip())
    if match:
        return match.group("exc_type"), (match.group("msg") or "").strip()
    return line.strip(), ""


def _parse_frame(line: str) -> Optional[StackFrame]:
    """Parse one stack frame line across JVM/Android and common mobile runtimes."""
    jvm_match = JVM_FRAME_RE.match(line)
    if jvm_match:
        target = jvm_match.group("target")
        location = jvm_match.group("location").strip()
        if "." in target:
            class_name, method_name = target.rsplit(".", 1)
        else:
            class_name, method_name = "", target

        is_native = location.lower() == "native method"
        file_name: Optional[str] = None
        line_number: Optional[int] = None

        if is_native:
            file_name = "Native Method"
        elif ":" in location:
            fname, lnum = location.rsplit(":", 1)
            file_name = fname.strip() or None
            if lnum.strip().isdigit():
                line_number = int(lnum.strip())
        elif location:
            file_name = location

        return StackFrame(
            raw=line.strip(),
            class_name=class_name,
            method_name=method_name,
            file_name=file_name,
            line_number=line_number,
            is_native=is_native,
        )

    js_match = JS_FRAME_RE.match(line)
    if js_match:
        func = js_match.group("func") or "<anonymous>"
        if "." in func:
            class_name, method_name = func.rsplit(".", 1)
        else:
            class_name, method_name = "", func
        return StackFrame(
            raw=line.strip(),
            class_name=class_name,
            method_name=method_name,
            file_name=js_match.group("file").strip(),
            line_number=int(js_match.group("line")),
        )

    dart_match = DART_FRAME_RE.match(line)
    if dart_match:
        target = dart_match.group("target")
        if "." in target:
            class_name, method_name = target.rsplit(".", 1)
        else:
            class_name, method_name = "", target
        lnum = dart_match.group("line")
        return StackFrame(
            raw=line.strip(),
            class_name=class_name,
            method_name=method_name,
            file_name=dart_match.group("file").strip(),
            line_number=int(lnum) if lnum and lnum.isdigit() else None,
        )

    py_match = PY_FRAME_RE.match(line)
    if py_match:
        return StackFrame(
            raw=line.strip(),
            class_name="",
            method_name=py_match.group("func").strip(),
            file_name=py_match.group("file").strip(),
            line_number=int(py_match.group("line")),
        )

    ios_match = IOS_FRAME_RE.match(line)
    if ios_match:
        symbol = ios_match.group("symbol").strip()
        module = ios_match.group("module").strip()
        if "." in symbol:
            class_name, method_name = symbol.rsplit(".", 1)
        else:
            class_name, method_name = module, symbol
        return StackFrame(
            raw=line.strip(),
            class_name=class_name,
            method_name=method_name,
            file_name=module,
            line_number=None,
        )

    return None
