# Crash Report Categoriser

A zero-dependency Python 3 application (CLI + local Web Dashboard) that ingests weekly mobile crash report files, groups related reports into stable issues across releases, tracks weekly issue lifecycles (`new`, `ongoing`, `back`, `quiet`), and ranks issues by current user impact.

## Requirements & Installation

* **Runtime:** Python 3.10+ (developed and tested on **macOS Apple Silicon (arm64)** with **Python 3.12.6**).
* **External dependencies:** None. The entire application—parser, grouper, ranker, SQLite persistence, CLI, local web dashboard, and test suite—uses only the Python standard library.

```bash
git clone <YOUR_PUBLIC_REPO_URL>
cd crash-report-categoriser
python3 --version
```

No build step or virtual environment installation is required.

---

## Running the Program

### Option 1: Command-Line Interface (CLI)

Process weekly files in order from the repository root. State is automatically persisted in `.crashcat_state.db` across commands and restarts.

```bash
# 1. Start from a clean state
python3 -m crashcat reset

# 2. Ingest weekly files in chronological order
python3 -m crashcat ingest path/to/reports-week1.txt
python3 -m crashcat ingest path/to/reports-week2.txt
python3 -m crashcat ingest path/to/reports-week3.txt
python3 -m crashcat ingest path/to/reports-week4.txt

# 3. View the ranked issue list (optional filters: --top N, --status new|ongoing|back|quiet)
python3 -m crashcat list --top 10

# 4. Inspect one issue's full details, example stack trace, and all associated reports
python3 -m crashcat show ISS-0001
python3 -m crashcat show ISS-0001 --full-traces

# 5. View ingestion history across files
python3 -m crashcat history

# 6. Clear all state before running on a different app's dataset
python3 -m crashcat reset
```

### Option 2: Local Web Dashboard

```bash
python3 -m crashcat serve
```

Open `[http://127.0.0.1:8000](http://127.0.0.1:8000)` in your browser (use `--port 8080` if port 8000 is busy). Both the CLI and Web UI share the same SQLite database (`.crashcat_state.db`). From the dashboard you can:

* Click **Ingest Weekly File** to upload weekly `.txt` files one after another.
* View the latest file processing summary (added, duplicates, invalid) and ingestion history.
* Filter issues by status (`All Statuses`, `New`, `Ongoing`, `Back`, `Quiet`) or search term.
* Click any issue row to view its example stack trace and inspect every associated report.
* Click **Reset State** to clear all data and start fresh.

---

## Running the Tests

```bash
python3 -m unittest discover -s tests -v
```

If `labelled-sample.txt` and `reports-week1.txt`–`reports-week4.txt` are placed in `data/`, the test suite also runs the `labelled-sample.txt` grouping accuracy benchmark (ARI, Purity, Homogeneity, Completeness, V-Measure) and full-file parser checks.

---

## Project Structure

```text
crashcat/
├── __init__.py       # Package metadata
├── __main__.py       # `python3 -m crashcat` entry point
├── models.py         # Dataclasses for reports, frames, summaries, and issues
├── parser.py         # Fault-tolerant report parser and validator
├── normalizer.py     # App-agnostic frame classification and message templating
├── grouper.py        # Two-stage exact + similarity issue matcher and title generator
├── ranker.py         # User-impact prioritisation scoring and sorting
├── storage.py        # SQLite persistence, deduplication, lifecycle statuses, reset
├── cli.py            # Command-line interface
└── web.py            # Local HTTP server and single-page web dashboard
tests/
├── test_parser.py
├── test_grouper.py
├── test_lifecycle.py
├── test_ranker.py
└── test_cli_and_web.py
```

---

## Operating System & Environment

* **OS:** macOS (Apple Silicon, `arm64`)
* **Python:** `3.12.6`
* **Editor:** Visual Studio Code (`1.148.0`)

---

## How AI Tools Were Used

I used **Gemini Pro** (via the Gemini web application) as a collaborative pair programmer during development:

* Analysed the sample crash datasets to identify real-world grouping challenges (line-number shifts, `BaseFragment` caller splits, helper extraction, class/method renames, and noisy single-user widget loops).
* Iterated on the modular Python architecture, standard-library implementation, unit/integration test cases, and documentation drafts.
* All code was assembled, executed, inspected, and verified locally in VS Code against the 16-test suite and the 4-week dataset.

---

## Assumptions

* Weekly files are ingested in chronological order (Week 1, Week 2, ...), though individual reports inside a file may arrive out of order or slightly late; `first_seen` and `last_seen` are computed from each report's UTC timestamp rather than ingestion time.
* Report IDs are unique identifiers for deduplication across all ingested files; a valid report whose ID was already seen (in the same file or an earlier file) is counted as a duplicate and excluded from issues.
* Reports missing a `user:` field are valid and increment report counts, contribute sublinearly to importance scoring, and do not increment distinct user counts.
* Stack traces from unseen apps may originate from Android/JVM, Kotlin, Flutter/Dart, React Native/JS, iOS/Swift, or Python; the parser supports these frame formats and uses a framework-prefix list rather than hardcoding any app package name.