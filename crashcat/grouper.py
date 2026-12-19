"""Two-stage crash report grouping engine with cross-release identity tracking."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from crashcat.models import Report
from crashcat.normalizer import NormalizedReport, normalize_report

# Fault families where the bug typically lives inside the failing component itself,
# even when reached from multiple caller entry points (e.g., OOM, DB lock, CME).
INTERNAL_FAULT_FAMILIES: frozenset[str] = frozenset(
    {
        "OutOfMemoryError",
        "SQLiteDatabaseLockedException",
        "ConcurrentModificationException",
        "StackOverflowError",
        "NETWORK_SOCKET_FAMILY",
    }
)


def _short_sig(full_sig: str) -> str:
    """Convert 'com.pkg.Class.method' into package-agnostic 'Class.method'."""
    parts = full_sig.split(".")
    if len(parts) >= 2:
        return f"{parts[-2]}.{parts[-1]}"
    return full_sig


@dataclass
class IssueProfile:
    """Compact signature profile maintained for each discovered issue."""

    issue_id: str
    title: str
    exception_family: str
    root_exception_simple: str
    exact_keys: set[str] = field(default_factory=set)
    normalized_messages: set[str] = field(default_factory=set)
    top_app_frames: set[str] = field(default_factory=set)
    top_meaningful_frames: set[str] = field(default_factory=set)
    app_frame_sequences: list[tuple[str, ...]] = field(default_factory=list)
    app_classes: set[str] = field(default_factory=set)
    app_packages: set[str] = field(default_factory=set)
    framework_sequences: list[tuple[str, ...]] = field(default_factory=list)


class CrashGrouper:
    """Groups normalized crash reports into stable issues across releases."""

    def __init__(self, existing_profiles: Optional[list[IssueProfile]] = None) -> None:
        self.profiles: dict[str, IssueProfile] = {}
        self._exact_index: dict[str, str] = {}
        self._frame_index: dict[str, set[str]] = defaultdict(set)
        self._short_frame_index: dict[str, set[str]] = defaultdict(set)
        self._message_index: dict[str, set[str]] = defaultdict(set)
        self._family_index: dict[str, set[str]] = defaultdict(set)
        self._next_issue_num: int = 1

        if existing_profiles:
            for profile in existing_profiles:
                self._register_profile(profile)
                num = self._extract_issue_num(profile.issue_id)
                if num is not None and num >= self._next_issue_num:
                    self._next_issue_num = num + 1

    @staticmethod
    def _extract_issue_num(issue_id: str) -> Optional[int]:
        if issue_id.startswith("ISS-") and issue_id[4:].isdigit():
            return int(issue_id[4:])
        return None

    def _register_profile(self, profile: IssueProfile) -> None:
        self.profiles[profile.issue_id] = profile
        for ek in profile.exact_keys:
            self._exact_index[ek] = profile.issue_id
        for frame_sig in profile.top_app_frames | profile.top_meaningful_frames:
            self._frame_index[frame_sig].add(profile.issue_id)
            self._short_frame_index[_short_sig(frame_sig)].add(profile.issue_id)
        for seq in profile.app_frame_sequences:
            for frame_sig in seq[:6]:
                self._frame_index[frame_sig].add(profile.issue_id)
                self._short_frame_index[_short_sig(frame_sig)].add(profile.issue_id)
        for msg in profile.normalized_messages:
            if msg:
                self._message_index[msg].add(profile.issue_id)
        self._family_index[profile.exception_family].add(profile.issue_id)

    def assign_issue(self, report: Report) -> tuple[str, NormalizedReport, bool]:
        """Assign a Report to an existing or newly created issue.

        Returns:
            (issue_id, normalized_report, is_new_issue)
        """
        norm = normalize_report(report)

        # Stage 1: O(1) exact signature fast path.
        if norm.exact_key in self._exact_index:
            issue_id = self._exact_index[norm.exact_key]
            self._update_profile(self.profiles[issue_id], norm)
            return issue_id, norm, False

        # Stage 2: Candidate generation + similarity scoring.
        best_issue_id = self._find_best_matching_issue(norm)
        if best_issue_id is not None:
            self._update_profile(self.profiles[best_issue_id], norm)
            return best_issue_id, norm, False

        # No match found -> create a new stable issue ID.
        issue_id = f"ISS-{self._next_issue_num:04d}"
        self._next_issue_num += 1
        title = generate_issue_title(norm)
        profile = IssueProfile(
            issue_id=issue_id,
            title=title,
            exception_family=norm.exception_family,
            root_exception_simple=norm.root_exception_simple,
        )
        self._update_profile(profile, norm)
        self.profiles[issue_id] = profile
        return issue_id, norm, True

    def _gather_candidates(self, norm: NormalizedReport) -> set[str]:
        candidates: set[str] = set()
        for nf in norm.app_frames[:6]:
            candidates |= self._frame_index.get(nf.signature, set())
            if not nf.is_base_or_util:
                candidates |= self._short_frame_index.get(nf.short_signature, set())
        if norm.is_message_specific and norm.normalized_message:
            candidates |= self._message_index.get(norm.normalized_message, set())
        if not norm.app_frames:
            candidates |= self._family_index.get(norm.exception_family, set())
        return candidates

    def _find_best_matching_issue(self, norm: NormalizedReport) -> Optional[str]:
        candidates = self._gather_candidates(norm)
        if not candidates:
            return None

        best_id: Optional[str] = None
        best_score = 0.0

        for cid in candidates:
            profile = self.profiles[cid]
            score = self._similarity_score(norm, profile)
            if score > best_score:
                best_score = score
                best_id = cid

        if best_id is not None and best_score >= 0.70:
            return best_id
        return None

    def _similarity_score(self, norm: NormalizedReport, profile: IssueProfile) -> float:
        # Guardrail 1: Must share the same exception family.
        if norm.exception_family != profile.exception_family:
            return 0.0

        norm_app_sigs = tuple(nf.signature for nf in norm.app_frames[:6])
        norm_meaningful_sigs = tuple(
            nf.signature for nf in norm.meaningful_app_frames[:4]
        )

        # Case A: Pure framework stack trace (no in-app frames).
        if not norm_app_sigs:
            if profile.app_frame_sequences:
                return 0.0
            return self._score_framework_only(norm, profile)

        # If candidate has no app frames, don't merge an app-frame report into it.
        if not profile.app_frame_sequences:
            return 0.0

        # Guardrail 2: Specific messages that clearly contradict each other
        # (e.g., HTTP 500 on /entries vs HTTP 401 on /me, or index 0 vs index 19).
        if (
            norm.is_message_specific
            and profile.normalized_messages
            and norm.normalized_message not in profile.normalized_messages
        ):
            if norm.exception_family not in INTERNAL_FAULT_FAMILIES:
                return 0.0

        # Guardrail 3: Base/Util shared frame divergence check.
        # If the top app frame is a Base* or .util. helper (like BaseFragment.getBinding
        # or Dates.parseInstant), require that the first meaningful frame matches (by full
        # or package-agnostic Class.method name so cross-package moves still match).
        if norm.app_frames[0].is_base_or_util:
            if norm_meaningful_sigs:
                top_meaningful = norm_meaningful_sigs[0]
                top_meaningful_short = _short_sig(top_meaningful)
                profile_short_meaningful = {
                    _short_sig(s) for s in profile.top_meaningful_frames
                }
                if (
                    top_meaningful not in profile.top_meaningful_frames
                    and top_meaningful_short not in profile_short_meaningful
                ):
                    return 0.0

        # Signal 1: Exact top meaningful frame match.
        if norm_meaningful_sigs and norm_meaningful_sigs[0] in profile.top_meaningful_frames:
            if norm.exception_family in INTERNAL_FAULT_FAMILIES:
                return 0.92

            if (
                norm.is_message_specific
                and norm.normalized_message in profile.normalized_messages
            ):
                return 0.90

            best_seq_sim = max(
                _sequence_similarity(norm_app_sigs, seq)
                for seq in profile.app_frame_sequences
            )
            if best_seq_sim >= 0.50:
                return 0.85

        # Signal 2: Call-stack suffix / helper-extraction match.
        best_suffix_score = 0.0
        for seq in profile.app_frame_sequences:
            sim = _sequence_similarity(norm_app_sigs, seq)
            if sim > best_suffix_score:
                best_suffix_score = sim
            if _is_helper_extraction(norm_app_sigs, seq):
                best_suffix_score = max(best_suffix_score, 0.88)

        if best_suffix_score >= 0.70:
            return best_suffix_score

        # Signal 3: Cross-release rename match
        # (e.g., DraftStore.autosave -> DraftRepository.persistDraft).
        if (
            norm.is_message_specific
            and norm.normalized_message in profile.normalized_messages
        ):
            norm_pkgs = {nf.package_name for nf in norm.app_frames if nf.package_name}
            shared_pkg = bool(norm_pkgs & profile.app_packages)
            shared_caller = any(
                any(frame in seq for seq in profile.app_frame_sequences)
                for frame in norm_app_sigs[1:]
            )
            if shared_pkg and shared_caller:
                return 0.86
            if shared_caller:
                return 0.78

        # Signal 4: Cross-release package move match
        # (e.g., com.acme.oldpkg.Checkout.pay -> com.acme.newpkg.Checkout.pay).
        norm_short_seq = tuple(_short_sig(s) for s in norm_app_sigs)
        norm_root_pkgs = {
            ".".join(nf.package_name.split(".")[:2])
            for nf in norm.app_frames
            if nf.package_name and "." in nf.package_name
        }
        profile_root_pkgs = {
            ".".join(p.split(".")[:2]) for p in profile.app_packages if "." in p
        }
        same_app_root = bool(norm_root_pkgs & profile_root_pkgs)

        for seq in profile.app_frame_sequences:
            cand_short_seq = tuple(_short_sig(s) for s in seq)
            if len(norm_short_seq) >= 2 and len(cand_short_seq) >= 2:
                if norm_short_seq == cand_short_seq or _is_helper_extraction(
                    norm_short_seq, cand_short_seq
                ):
                    return 0.84
            elif (
                len(norm_short_seq) == 1
                and len(cand_short_seq) == 1
                and norm_short_seq[0] == cand_short_seq[0]
                and not norm.app_frames[0].is_base_or_util
                and (
                    same_app_root
                    or (
                        norm.is_message_specific
                        and norm.normalized_message in profile.normalized_messages
                    )
                )
            ):
                return 0.82

        return best_suffix_score

    def _score_framework_only(
        self, norm: NormalizedReport, profile: IssueProfile
    ) -> float:
        fw_sigs = tuple(nf.signature for nf in norm.framework_frames)
        msg_match = (
            bool(norm.normalized_message)
            and norm.normalized_message in profile.normalized_messages
        )
        best_fw_sim = 0.0
        for seq in profile.framework_sequences:
            sim = _sequence_similarity(fw_sigs, seq)
            if sim > best_fw_sim:
                best_fw_sim = sim

        if msg_match and best_fw_sim >= 0.5:
            return 0.92
        if best_fw_sim >= 0.75 and (not norm.is_message_specific or msg_match):
            return 0.80
        return 0.0

    def _update_profile(self, profile: IssueProfile, norm: NormalizedReport) -> None:
        profile.exact_keys.add(norm.exact_key)
        self._exact_index[norm.exact_key] = profile.issue_id

        if norm.normalized_message:
            profile.normalized_messages.add(norm.normalized_message)
            self._message_index[norm.normalized_message].add(profile.issue_id)

        self._family_index[profile.exception_family].add(profile.issue_id)

        if norm.app_frames:
            top_app = norm.app_frames[0].signature
            profile.top_app_frames.add(top_app)
            self._frame_index[top_app].add(profile.issue_id)
            self._short_frame_index[_short_sig(top_app)].add(profile.issue_id)

            if norm.meaningful_app_frames:
                top_m = norm.meaningful_app_frames[0].signature
                profile.top_meaningful_frames.add(top_m)
                self._frame_index[top_m].add(profile.issue_id)
                self._short_frame_index[_short_sig(top_m)].add(profile.issue_id)

            seq = tuple(nf.signature for nf in norm.app_frames[:6])
            if (
                seq not in profile.app_frame_sequences
                and len(profile.app_frame_sequences) < 12
            ):
                profile.app_frame_sequences.append(seq)
            for frame_sig in seq:
                self._frame_index[frame_sig].add(profile.issue_id)
                self._short_frame_index[_short_sig(frame_sig)].add(profile.issue_id)

            for nf in norm.app_frames[:6]:
                if nf.class_name:
                    profile.app_classes.add(nf.class_name)
                if nf.package_name:
                    profile.app_packages.add(nf.package_name)
        else:
            fw_seq = tuple(nf.signature for nf in norm.framework_frames)
            if (
                fw_seq
                and fw_seq not in profile.framework_sequences
                and len(profile.framework_sequences) < 8
            ):
                profile.framework_sequences.append(fw_seq)


def _sequence_similarity(seq_a: tuple[str, ...], seq_b: tuple[str, ...]) -> float:
    """Compute weighted overlap + suffix similarity between two frame sequences."""
    if not seq_a or not seq_b:
        return 0.0
    if seq_a == seq_b:
        return 1.0

    set_a = set(seq_a)
    set_b = set(seq_b)
    jaccard = len(set_a & set_b) / len(set_a | set_b)

    common_suffix = 0
    for a, b in zip(reversed(seq_a), reversed(seq_b)):
        if a == b:
            common_suffix += 1
        else:
            break
    suffix_ratio = common_suffix / max(len(seq_a), len(seq_b))

    return max(jaccard, 0.5 * jaccard + 0.5 * suffix_ratio)


def _is_helper_extraction(seq_a: tuple[str, ...], seq_b: tuple[str, ...]) -> bool:
    """Return True if one sequence is the other with 1-2 helper frames inserted on top."""
    shorter, longer = (seq_a, seq_b) if len(seq_a) <= len(seq_b) else (seq_b, seq_a)
    if len(shorter) < 2:
        return False
    diff = len(longer) - len(shorter)
    if diff in (1, 2) and longer[diff:] == shorter:
        return True
    if len(shorter) >= 3 and longer[1:] == shorter[1:]:
        return True
    return False


def generate_issue_title(norm: NormalizedReport) -> str:
    """Generate a concise, developer-friendly title for an issue."""
    exc = norm.root_exception_simple
    if norm.meaningful_app_frames:
        loc = norm.meaningful_app_frames[0].short_signature
    elif norm.app_frames:
        loc = norm.app_frames[0].short_signature
    elif norm.framework_frames:
        loc = norm.framework_frames[0].short_signature
    else:
        loc = "unknown location"

    if norm.normalized_message:
        snippet = norm.normalized_message
        if len(snippet) > 65:
            snippet = snippet[:62].rstrip() + "..."
        return f"{exc} in {loc}: {snippet}"
    return f"{exc} in {loc}"