# Design Document — Crash Report Categoriser

## 1. Same Issue: How Two Reports Are Grouped

**What we chose:** A two-stage, app-agnostic pipeline (`crashcat/normalizer.py` and `crashcat/grouper.py`):

1. **Normalization:** Unwrap causal chains (`Caused by:`) to the root-cause exception (ignoring `Suppressed:` side effects), collapse recursive `StackOverflowError` cycles, strip volatile line numbers and Kotlin synthetic lambda suffixes (`$onTextChanged$2` → `$onTextChanged`), and replace dynamic message values (UUIDs, URL query strings, file paths, byte counts, hex hashes, locales) with placeholders while preserving high-signal tokens (HTTP status codes, SQLite error codes, qualified method signatures). Platform/library prefixes (`java.`, `kotlin.`, `android.`, `androidx.`, `okhttp3.`, `retrofit2.`, `com.squareup.`, etc.) are filtered out so everything else is treated as in-app code without hardcoding any app package name.
2. **Two-stage matching:** Reports first hit an $O(1)$ exact-signature index (`exception_family :: top_4_frames :: specific_message`). On a miss, inverted indexes (`_frame_index`, `_message_index`, `_family_index`) fetch candidate issues and score them using exception-family alignment, normalized message equality, and call-stack overlap/suffix similarity (threshold `0.70`). Three guardrails prevent false merges: matching exception family, no contradicting specific messages (e.g., `HTTP 500` vs `HTTP 401`), and a `Base*`/`.util.` divergence check so distinct callers sharing `BaseFragment.getBinding` (`ProfileFragment` vs `SearchFragment`) stay separate.

**What we rejected and why:**
* *Exact hashing of top frame + exception type:* Merges unrelated features that fail in shared helpers (`BaseFragment.getBinding`) and splits single bugs with multiple allocation/entry points (`ImageLoader` OOM across `readAll`, `scale`, and `BitmapFactory.nativeDecodeStream`).
* *TF-IDF / embedding clustering over full traces:* Slow, external-dependency heavy, and dominated by Android framework boilerplate (70–85% of every trace).

**Supporting evidence:** Evaluated on `labelled-sample.txt` (500 reports, 37 ground-truth issues) without reading `issue_id`: **ARI = 0.9966, Purity = 1.0000, Homogeneity = 1.0000, Completeness = 0.9931, V-Measure = 0.9965** (0 false merges; 2 minor splits). Across all four weekly files (24,410 valid unique reports), total issues stabilize at 42.

---

## 2. Importance: Measuring Who Is Hurt Most Right Now

**What we chose:** Active issues (`new`, `ongoing`, `back`) always rank above `quiet` issues. Each active issue is scored on **current-week user impact**:

$$\text{score} = \left(U_{\text{week}} + 0.5\sqrt{A_{\text{week}}}\right) \times \left(1 + \frac{C_{\text{week}}}{R_{\text{week}}}\right) \times \left(1 + 0.1\ln(1 + R_{\text{week}})\right)$$

where $U_{\text{week}}$ is distinct users in the latest file, $A_{\text{week}}$ is anonymous (`user`-less) reports in the latest file, $C_{\text{week}}$ is fatal crashes (`crashed: yes`), and $R_{\text{week}}$ is total reports in the latest file. `quiet` issues use the same formula on cumulative stats in a lower tier.

**What we rejected and why:**
* *Raw report count:* A single stuck device or widget loop can emit hundreds of reports while affecting only 1–2 users.
* *Cumulative user count:* Keeps old, fixed bugs pinned to the top instead of surfacing active regressions hurting users *right now*.
* *Ignoring anonymous reports or counting them 1:1 as users:* Ignoring them hides real impact; counting 1:1 lets one anonymous crash loop dominate. The $0.5\sqrt{A}$ term bounds their contribution sublinearly.

**Supporting evidence:** In the supplied dataset, `MoodWidgetRenderer` (`width and height must be > 0`) produces heavy report volume from just 1–2 users (`u_82271`, `u_75074`). Our ranking places widespread fatal crashes at the top instead—e.g., Week 4 #1 is `FeedAdapter` NPE (930 users in Week 4, 100% fatal, score `3159.01`), #2 is `ImageLoader` OOM (608 users, 100% fatal, score `2010.00`), while caught network timeouts (`SocketTimeoutException`, 0% fatal) rank below fatal crashes affecting comparable user counts. Verified in `tests/test_ranker.py`.

---

## 3. Identity: Surviving Code Moves, Renames, and Refactors

**What we chose:** Each issue gets an immutable ID (`ISS-0001`, ...) and maintains a persisted **IssueProfile** (serialized JSON in SQLite) storing all observed `exact_keys`, `normalized_messages`, `top_meaningful_frames`, up to 12 `app_frame_sequences`, and `app_packages`. When a new release shifts or refactors code, Stage 2 reconnects it to the same issue ID via three mechanisms:
1. **Helper extraction (`_is_helper_extraction`):** Matches when 1–2 new helper frames are inserted on top of an existing call chain (e.g., `FeedAdapter.bindAuthor` extracted above `FeedAdapter.bindEntry` in `4.3.0` → stays `ISS-0005` across `4.1.0`–`4.4.0`).
2. **Class/method rename:** Matches when the normalized message is specific and identical, and the trace shares the package and caller frame (e.g., `DraftStore.autosave` → `DraftRepository.persistDraft` with `Draft <UUID> already committed` and `EditorViewModel$onTextChanged`).
3. **Exception-type migration (`_compute_exception_family`):** Maps `NullPointerException` and Kotlin's `IllegalArgumentException: Required value was null.` to `NULL_CHECK_FAMILY` so `SyncWorker.mergeRemote` keeps its identity across `4.1.0`–`4.4.0`.

**What we rejected and why:**
* *Re-clustering all historical reports from scratch on every import:* Unstable issue IDs across weeks and $O(N^2)$ cost.
* *Static rule/mapping tables:* Would require manual maintenance per app and fail on unseen internal datasets.

**Supporting evidence:** Unit tests in `tests/test_grouper.py` verify all three refactor patterns, and the 4-week run tracks `ISS-0005` (`FeedAdapter`, 3,983 reports across `4.1.0`–`4.4.0`) and `ISS-0004` (`ImageLoader`, 2,559 reports across `4.1.0`–`4.4.0`) under single stable IDs.

---

## 4. Scale: What Breaks First at 1,000× Volume

At 1,000× scale (~6 million reports per week, ~25 million reports per month, ~6–10 GB/week raw text), three bottlenecks break in this order:

1. **In-memory file parsing & deduplication set (breaks first):** `parse_file()` currently reads the full file via `Path.read_text()`, and `_ingest_parsed()` loads all historical `report_id`s into a Python `set` (~25M strings ≈ 2.5–3.5 GB RAM). **Fix:** Stream files line-by-line as a generator and replace the in-memory ID set with batched `INSERT OR IGNORE` / a Bloom filter + indexed DB lookup.
2. **Single-node SQLite write throughput & `COUNT(DISTINCT user_id)` scans (breaks second):** Single-writer SQLite transactions and full-table `GROUP BY` aggregations over 25M rows will push `list_issues()` latency from milliseconds to tens of seconds, and storing raw stack traces inline bloats the DB to tens of GB. **Fix:** Move to PostgreSQL/ClickHouse partitioned by week, maintain incremental per-week summary tables (with HyperLogLog sketches for approximate distinct user counts at query time), and store raw stack traces in object storage (S3/GCS) referenced by key.
3. **Web UI payload size on `/api/issues/<id>` (breaks third):** Returning all raw reports for a single issue in one JSON response will time out when one issue has millions of reports. **Fix:** Paginate `GET /api/issues/<id>/reports?limit=50&cursor=...` (the `CrashStore.get_issue_reports` method already supports `limit` and `offset`).