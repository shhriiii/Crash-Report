"""App-agnostic stack trace and exception message normalization."""

from __future__ import annotations

from dataclasses import dataclass
import re

from crashcat.models import ExceptionBlock, Report, StackFrame

# Known platform, runtime, and common third-party library prefixes.
# Any frame outside these prefixes is treated as in-app code.
FRAMEWORK_PREFIXES: tuple[str, ...] = (
    "java.",
    "javax.",
    "kotlin.",
    "kotlinx.",
    "android.",
    "androidx.",
    "com.android.",
    "com.google.android.",
    "com.google.firebase.",
    "com.google.gms.",
    "com.google.gson.",
    "com.google.protobuf.",
    "dalvik.",
    "libcore.",
    "sun.",
    "jdk.",
    "org.apache.",
    "org.json.",
    "org.xml.",
    "org.w3c.",
    "org.chromium.",
    "org.conscrypt.",
    "org.jetbrains.",
    "org.koin.",
    "org.slf4j.",
    "ch.qos.logback.",
    "okhttp3.",
    "okio.",
    "retrofit2.",
    "com.squareup.",
    "com.fasterxml.",
    "com.bumptech.glide.",
    "com.airbnb.lottie.",
    "com.apollographql.",
    "com.stripe.",
    "com.facebook.",
    "com.reactnative.",
    "dagger.",
    "hilt_aggregated_deps.",
    "io.reactivex.",
    "io.coil.",
    "io.flutter.",
    "io.ktor.",
    "io.grpc.",
    "io.netty.",
    "io.sentry.",
    "dart:",
    "UIKit.",
    "Foundation.",
    "CoreFoundation.",
    "libsystem_",
    "libobjc",
    "dyld",
)

# Wrapper exceptions whose message/frames mainly wrap an inner Caused by exception.
WRAPPER_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "java.lang.RuntimeException",
        "java.util.concurrent.ExecutionException",
        "java.lang.reflect.InvocationTargetException",
        "android.util.AndroidRuntimeException",
    }
)

# Regex patterns for normalizing synthetic Kotlin/JVM names and dynamic message tokens.
SYNTHETIC_LAMBDA_RE = re.compile(r"\$lambda\$\d+")
NUMERIC_INNER_RE = re.compile(r"\$\d+")
UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
URL_RE = re.compile(r"https?://[^\s\"'<>]+")
PATH_WITH_EXT_RE = re.compile(
    r"(?<!\S)(?:/[\w.\-]+)+/[\w.\-]+\.[A-Za-z0-9]{1,6}\b"
)
ANDROID_ABS_PATH_RE = re.compile(
    r"(?<!\S)/(?:data|storage|sdcard|var|tmp|home|Users|mnt|proc|sys|cache|files)/[^\s:,\"'<>]+"
)
HEX_OBJ_RE = re.compile(r"@[0-9a-fA-F]{4,}\b")
VIEW_HASH_RE = re.compile(r"\{[0-9a-fA-F]{6,}\b")
HEX_ID_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
MIXED_HEX_RE = re.compile(
    r"\b(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}\b"
)
LOCALE_RE = re.compile(r"\b[a-z]{2}_[A-Z]{2}\b")
SLUG_TOKEN_RE = re.compile(r"\b[a-z]+-[a-z]+(?:-[a-z]+)*\b")
UPPER_ENUM_AFTER_COLON_RE = re.compile(r"(:\s*)[A-Z][A-Z0-9_]{2,}\b")
DOUBLE_QUOTED_RE = re.compile(r'"([^"]*)"')
SINGLE_QUOTED_RE = re.compile(r"'([^']*)'")
# Preserve HTTP status codes like "HTTP 500" or "HTTP 401" and SQLite codes like "code 5"
HTTP_CODE_RE = re.compile(r"\bHTTP\s+(\d{3})\b")
SQLITE_CODE_RE = re.compile(r"\bcode\s+(\d+)\b")
GENERIC_NUM_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
MULTISPACE_RE = re.compile(r"\s+")
ADAPTER_IN_MSG_RE = re.compile(r"adapter:([A-Za-z0-9_$.]+)@")


@dataclass(frozen=True)
class NormalizedFrame:
    """Normalized representation of a stack frame without volatile line numbers."""

    class_name: str
    method_name: str
    package_name: str
    simple_class: str
    is_app: bool
    is_generated: bool
    is_base_or_util: bool

    @property
    def signature(self) -> str:
        if self.class_name:
            return f"{self.class_name}.{self.method_name}"
        return self.method_name

    @property
    def short_signature(self) -> str:
        if self.simple_class:
            return f"{self.simple_class}.{self.method_name}"
        return self.method_name


@dataclass(frozen=True)
class NormalizedReport:
    """Extracted, normalized features used for grouping and titling."""

    report_id: str
    root_exception_full: str
    root_exception_simple: str
    exception_family: str
    raw_root_message: str
    normalized_message: str
    is_message_specific: bool
    app_frames: tuple[NormalizedFrame, ...]
    meaningful_app_frames: tuple[NormalizedFrame, ...]
    framework_frames: tuple[NormalizedFrame, ...]
    exact_key: str


def is_framework_class(class_name: str) -> bool:
    """Return True if the class belongs to OS, language runtime, or common libraries."""
    if not class_name:
        return True
    return class_name.startswith(FRAMEWORK_PREFIXES)


def normalize_frame(frame: StackFrame) -> NormalizedFrame:
    """Strip synthetic lambda indices and classify whether a frame is app code."""
    clean_class = NUMERIC_INNER_RE.sub("", frame.class_name)
    clean_method = SYNTHETIC_LAMBDA_RE.sub("", frame.method_name)
    clean_method = NUMERIC_INNER_RE.sub("", clean_method)

    # Collapse Kotlin Companion object suffixes for cleaner matching.
    if clean_class.endswith("$Companion"):
        clean_class = clean_class[: -len("$Companion")]

    is_app = not is_framework_class(clean_class)

    if "." in clean_class:
        package_name, simple_class = clean_class.rsplit(".", 1)
    else:
        package_name, simple_class = "", clean_class

    # Generated code (Room DAOs, Moshi adapters, Hilt/Dagger, Compose wrappers).
    is_generated = (
        simple_class.endswith("_Impl")
        or "$$" in simple_class
        or simple_class.startswith("Dagger")
        or clean_method in ("<init>", "<clinit>")
    )

    # Base classes or generic utility packages that many unrelated features call.
    pkg_parts = set(package_name.lower().split(".")) if package_name else set()
    is_base_or_util = (
        simple_class.startswith("Base")
        or bool(pkg_parts & {"util", "utils", "common", "core", "json"})
        or (simple_class.endswith("Adapter") and "json" in pkg_parts)
    )

    return NormalizedFrame(
        class_name=clean_class,
        method_name=clean_method,
        package_name=package_name,
        simple_class=simple_class,
        is_app=is_app,
        is_generated=is_generated,
        is_base_or_util=is_base_or_util,
    )


def collapse_recursion(frames: list[NormalizedFrame]) -> list[NormalizedFrame]:
    """Collapse repeating frame cycles (e.g., StackOverflowError recursion)."""
    if len(frames) <= 2:
        return frames

    result: list[NormalizedFrame] = []
    i = 0
    n = len(frames)
    while i < n:
        collapsed = False
        for cycle_len in range(1, 5):
            if i + 2 * cycle_len <= n:
                chunk = frames[i : i + cycle_len]
                next_chunk = frames[i + cycle_len : i + 2 * cycle_len]
                if chunk == next_chunk:
                    result.extend(chunk)
                    i += cycle_len
                    while i + cycle_len <= n and frames[i : i + cycle_len] == chunk:
                        i += cycle_len
                    collapsed = True
                    break
        if not collapsed:
            result.append(frames[i])
            i += 1
    return result


def normalize_message(message: str) -> str:
    """Replace volatile values in an exception message with stable placeholders."""
    if not message:
        return ""

    # Use only the first line if the second line is a JSON payload (e.g., request_id).
    first_line = message.splitlines()[0].strip()
    text = first_line

    # Temporarily protect HTTP status codes and SQLite codes from generic number stripping.
    text = HTTP_CODE_RE.sub(r"HTTP_STATUS_\1", text)
    text = SQLITE_CODE_RE.sub(r"SQLITE_CODE_\1", text)

    # Strip query strings from URLs while keeping the endpoint path intact.
    def _clean_url(match: re.Match[str]) -> str:
        url = match.group(0).rstrip(".")
        return url.split("?", 1)[0]

    text = URL_RE.sub(_clean_url, text)
    text = UUID_RE.sub("<UUID>", text)
    text = PATH_WITH_EXT_RE.sub("<FILE_PATH>", text)
    text = ANDROID_ABS_PATH_RE.sub("<FILE_PATH>", text)
    text = HEX_OBJ_RE.sub("@<HEX>", text)
    text = VIEW_HASH_RE.sub("{<HEX>", text)
    text = HEX_ID_RE.sub("<HEX>", text)
    text = MIXED_HEX_RE.sub("<HEX>", text)
    text = LOCALE_RE.sub("<LOCALE>", text)

    # Normalize double-quoted values unless they look like qualified package/class names.
    def _clean_dquote(match: re.Match[str]) -> str:
        inner = match.group(1)
        if "." in inner and " " not in inner and len(inner) > 6:
            return f'"{inner}"'
        return '"<STR>"'

    text = DOUBLE_QUOTED_RE.sub(_clean_dquote, text)

    # Normalize single-quoted values unless they look like Java/Kotlin method/permission signatures.
    def _clean_squote(match: re.Match[str]) -> str:
        inner = match.group(1)
        if "." in inner and ("(" in inner or inner.startswith("android.permission.")):
            return f"'{inner}'"
        return "'<STR>'"

    text = SINGLE_QUOTED_RE.sub(_clean_squote, text)
    text = UPPER_ENUM_AFTER_COLON_RE.sub(r"\1<ENUM>", text)
    text = SLUG_TOKEN_RE.sub("<SLUG>", text)
    text = GENERIC_NUM_RE.sub("<NUM>", text)

    # Restore protected codes.
    text = re.sub(r"HTTP_STATUS_(\d{3})", r"HTTP \1", text)
    text = re.sub(r"SQLITE_CODE_(\d+)", r"code \1", text)

    # Strip RecyclerView coordinate/layout noise while keeping adapter class if present.
    adapter_match = ADAPTER_IN_MSG_RE.search(first_line)
    if "Inconsistency detected." in text and adapter_match:
        return f"Inconsistency detected in {adapter_match.group(1)}"

    text = MULTISPACE_RE.sub(" ", text).strip()
    return text


def _is_message_specific(norm_msg: str) -> bool:
    """Return True if a normalized message carries enough specific signal for matching."""
    if not norm_msg or len(norm_msg) < 12:
        return False
    generic_messages = {
        "required value was null.",
        "timeout",
        "socket closed",
        "start failed.",
        "stack size <num>kb",
        "width and height must be > <num>",
    }
    return norm_msg.lower() not in generic_messages


def _select_root_exception(exceptions: tuple[ExceptionBlock, ...]) -> ExceptionBlock:
    """Select the primary root-cause exception block from a causal chain."""
    if len(exceptions) == 1:
        return exceptions[0]

    innermost = exceptions[-1]
    if (
        len(exceptions) >= 2
        and innermost.exception_type.endswith("SocketException")
        and "closed" in innermost.message.lower()
        and exceptions[-2].exception_type.endswith("SocketTimeoutException")
    ):
        return exceptions[-2]
    return innermost


def _compute_exception_family(exc_full: str, norm_msg: str) -> str:
    """Group semantically equivalent exception types (e.g. NPE and Kotlin requireNotNull)."""
    simple = exc_full.rsplit(".", 1)[-1]
    if simple in ("NullPointerException", "KotlinNullPointerException"):
        return "NULL_CHECK_FAMILY"
    if (
        simple == "IllegalArgumentException"
        and norm_msg.lower() == "required value was null."
    ):
        return "NULL_CHECK_FAMILY"
    if simple in ("SocketTimeoutException", "SocketException", "ConnectException"):
        return "NETWORK_SOCKET_FAMILY"
    return simple


def normalize_report(report: Report) -> NormalizedReport:
    """Extract normalized exception, message, and frame features from a Report."""
    root_exc = _select_root_exception(report.exceptions)
    exc_full = root_exc.exception_type
    exc_simple = exc_full.rsplit(".", 1)[-1]
    norm_msg = normalize_message(root_exc.message)
    exc_family = _compute_exception_family(exc_full, norm_msg)

    # Collect in-app frames across the entire causal chain (innermost to outermost)
    # so wrapped exceptions retain their app-level entry points.
    all_app_frames: list[NormalizedFrame] = []
    for exc_block in reversed(report.exceptions):
        for raw_frame in exc_block.frames:
            nf = normalize_frame(raw_frame)
            if nf.is_app:
                all_app_frames.append(nf)

    collapsed_app = collapse_recursion(all_app_frames)
    dedup_app: list[NormalizedFrame] = []
    for nf in collapsed_app:
        if not dedup_app or dedup_app[-1].signature != nf.signature:
            dedup_app.append(nf)

    meaningful_app = [
        nf for nf in dedup_app if not nf.is_generated and not nf.is_base_or_util
    ]
    if not meaningful_app:
        meaningful_app = [nf for nf in dedup_app if not nf.is_generated] or dedup_app

    # Collect top framework frames from the root exception as fallback when no app frames exist.
    fw_frames: list[NormalizedFrame] = []
    for raw_frame in root_exc.frames:
        nf = normalize_frame(raw_frame)
        if not nf.is_app:
            fw_frames.append(nf)
        if len(fw_frames) >= 4:
            break
    fw_frames = collapse_recursion(fw_frames)[:4]

    if dedup_app:
        frame_key = "|".join(nf.signature for nf in dedup_app[:4])
    else:
        frame_key = "FW:" + "|".join(nf.signature for nf in fw_frames[:4])

    msg_key = norm_msg if _is_message_specific(norm_msg) else ""
    exact_key = f"{exc_family}::{frame_key}::{msg_key}"

    return NormalizedReport(
        report_id=report.report_id,
        root_exception_full=exc_full,
        root_exception_simple=exc_simple,
        exception_family=exc_family,
        raw_root_message=root_exc.message,
        normalized_message=norm_msg,
        is_message_specific=_is_message_specific(norm_msg),
        app_frames=tuple(dedup_app),
        meaningful_app_frames=tuple(meaningful_app),
        framework_frames=tuple(fw_frames),
        exact_key=exact_key,
    )