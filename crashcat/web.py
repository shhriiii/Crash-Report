"""Lightweight, zero-dependency local Web UI for Crash Report Categoriser."""

from __future__ import annotations

from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any
from urllib.parse import unquote, urlparse

from crashcat.models import FileSummary, IssueView
from crashcat.storage import CrashStore, DEFAULT_DB_PATH, StoredReport

MAX_REQUEST_BYTES = 50 * 1024 * 1024  # 50 MB


def _fmt_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _serialize_summary(s: FileSummary) -> dict[str, Any]:
    return {
        "filename": s.filename,
        "week_index": s.week_index,
        "added_count": s.added_count,
        "duplicate_count": s.duplicate_count,
        "invalid_count": s.invalid_count,
    }


def _serialize_issue(i: IssueView) -> dict[str, Any]:
    return {
        "issue_id": i.issue_id,
        "title": i.title,
        "status": i.status,
        "report_count": i.report_count,
        "user_count": i.user_count,
        "crash_count": i.crash_count,
        "first_seen": _fmt_dt(i.first_seen),
        "last_seen": _fmt_dt(i.last_seen),
        "releases": i.releases,
        "example_stack_trace": i.example_stack_trace,
        "importance_score": i.importance_score,
        "current_week_reports": i.current_week_reports,
        "current_week_users": i.current_week_users,
    }


def _serialize_report(r: StoredReport) -> dict[str, Any]:
    return {
        "report_id": r.report_id,
        "issue_id": r.issue_id,
        "week_index": r.week_index,
        "timestamp": _fmt_dt(r.timestamp),
        "timestamp_raw": r.timestamp_raw,
        "release": r.release,
        "device": r.device,
        "crashed": r.crashed,
        "user_id": r.user_id,
        "raw_stack_trace": r.raw_stack_trace,
    }


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Crash Report Categoriser</title>
<style>
  :root {
    --bg: #f6f8fa;
    --surface: #ffffff;
    --surface-subtle: #f3f4f6;
    --border: #d0d7de;
    --border-light: #e5e7eb;
    --text: #1f2328;
    --muted: #57606a;
    --primary: #0969da;
    --primary-hover: #0757b5;
    --danger: #cf222e;
    --danger-bg: #ffebe9;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    background: var(--bg);
    color: var(--text);
    font-size: 14px;
    line-height: 1.5;
  }
  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 24px;
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  header h1 {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    color: var(--text);
  }
  header .sub {
    color: var(--muted);
    font-size: 12px;
    margin-top: 2px;
  }
  .controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  button, .file-label {
    background: var(--primary);
    color: #ffffff;
    border: 1px solid transparent;
    padding: 6px 12px;
    border-radius: 5px;
    font-weight: 500;
    font-size: 13px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  button:hover, .file-label:hover {
    background: var(--primary-hover);
  }
  button.danger {
    background: var(--surface);
    color: var(--danger);
    border-color: var(--border);
  }
  button.danger:hover {
    background: var(--danger-bg);
    border-color: var(--danger);
  }
  button.secondary {
    background: var(--surface);
    color: var(--text);
    border-color: var(--border);
  }
  button.secondary:hover {
    background: var(--surface-subtle);
  }
  input[type="file"] { display: none; }
  main {
    max-width: 1240px;
    margin: 0 auto;
    padding: 20px 24px 48px;
  }
  .summary-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 12px 14px;
  }
  .card .label {
    color: var(--muted);
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.4px;
  }
  .card .value {
    font-size: 20px;
    font-weight: 600;
    margin-top: 4px;
    color: var(--text);
    font-variant-numeric: tabular-nums;
  }
  .history-bar {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 10px 14px;
    margin-bottom: 16px;
    font-size: 13px;
    color: var(--muted);
  }
  .history-pill {
    display: inline-block;
    background: var(--surface-subtle);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 2px 8px;
    margin: 4px 6px 0 0;
    color: var(--text);
    font-size: 12px;
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-bottom: 12px;
  }
  .filters input, .filters select {
    background: var(--surface);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 5px;
    padding: 6px 10px;
    font-size: 13px;
  }
  .filters input:focus, .filters select:focus {
    outline: 2px solid var(--primary);
    outline-offset: -1px;
  }
  .filters input { flex: 1; min-width: 220px; }
  .table-wrap {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    overflow-x: auto;
  }
  table {
    width: 100%;
    border-collapse: collapse;
  }
  th, td {
    text-align: left;
    padding: 10px 12px;
    border-bottom: 1px solid var(--border-light);
    font-size: 13px;
    vertical-align: top;
  }
  th {
    background: var(--surface-subtle);
    color: var(--muted);
    font-weight: 600;
    font-size: 12px;
    border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }
  tbody tr:last-child td { border-bottom: none; }
  tr.issue-row { cursor: pointer; }
  tr.issue-row:hover { background: #f6f8fa; }
  .badge {
    display: inline-block;
    padding: 1px 7px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    border: 1px solid transparent;
  }
  .badge.new { background: #dafbe1; color: #116329; border-color: #82e096; }
  .badge.ongoing { background: #fff8c5; color: #7d4e00; border-color: #ecd27a; }
  .badge.back { background: #ffebe9; color: #a40e26; border-color: #f4b2b0; }
  .badge.quiet { background: #eaeef2; color: #57606a; border-color: #d0d7de; }
  .mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
  .num { font-variant-numeric: tabular-nums; }
  .muted { color: var(--muted); font-size: 12px; }
  pre {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 5px;
    padding: 12px;
    overflow-x: auto;
    font-size: 12px;
    line-height: 1.45;
    margin: 8px 0 0;
    white-space: pre-wrap;
    word-break: break-word;
    color: var(--text);
  }
  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(31, 35, 40, 0.45);
    display: none;
    justify-content: center;
    align-items: flex-start;
    padding: 32px 16px;
    overflow-y: auto;
    z-index: 50;
  }
  .modal-backdrop.open { display: flex; }
  .modal {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    width: 100%;
    max-width: 960px;
    padding: 20px 24px;
  }
  .modal-header {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    border-bottom: 1px solid var(--border-light);
    padding-bottom: 12px;
  }
  .meta-box {
    margin-top: 12px;
    padding: 10px 12px;
    background: var(--bg);
    border: 1px solid var(--border-light);
    border-radius: 5px;
    font-size: 13px;
  }
  .report-item {
    border: 1px solid var(--border);
    border-radius: 5px;
    margin-top: 8px;
    background: var(--surface);
  }
  .report-item summary {
    padding: 8px 12px;
    cursor: pointer;
    font-size: 12px;
    background: var(--surface-subtle);
  }
  .report-item pre {
    border: none;
    border-top: 1px solid var(--border-light);
    border-radius: 0;
    margin: 0;
    background: var(--surface);
  }
  #status-banner {
    display: none;
    padding: 9px 12px;
    border-radius: 5px;
    margin-bottom: 14px;
    background: #ddf4ff;
    border: 1px solid #54aeff;
    color: #0969da;
    font-size: 13px;
  }
</style>
</head>
<body>
<header>
  <div>
    <h1>Crash Report Categoriser</h1>
    <div class="sub">Weekly crash grouping, issue lifecycle tracking, and user-impact prioritisation</div>
  </div>
  <div class="controls">
    <label class="file-label" for="file-input">Ingest Weekly File</label>
    <input id="file-input" type="file" accept=".txt,.log" />
    <button class="danger" id="reset-btn">Reset State</button>
  </div>
</header>

<main>
  <div id="status-banner"></div>

  <div class="summary-grid" id="summary-grid">
    <div class="card"><div class="label">Latest File</div><div class="value" id="sum-file">—</div></div>
    <div class="card"><div class="label">Added to Issues</div><div class="value" id="sum-added">0</div></div>
    <div class="card"><div class="label">Duplicates</div><div class="value" id="sum-dups">0</div></div>
    <div class="card"><div class="label">Invalid Reports</div><div class="value" id="sum-invalid">0</div></div>
    <div class="card"><div class="label">Total Issues</div><div class="value" id="sum-issues">0</div></div>
  </div>

  <div class="history-bar" id="history-bar">No files ingested yet. Select <strong>Ingest Weekly File</strong> to begin.</div>

  <div class="filters">
    <input id="search-input" type="text" placeholder="Filter by issue ID, title, or release..." />
    <select id="status-filter">
      <option value="">All Statuses</option>
      <option value="new">New</option>
      <option value="ongoing">Ongoing</option>
      <option value="back">Back</option>
      <option value="quiet">Quiet</option>
    </select>
  </div>

  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>#</th>
          <th>Issue</th>
          <th>Status</th>
          <th>Score</th>
          <th>Users</th>
          <th>Reports</th>
          <th>Releases</th>
          <th>First / Last Seen (UTC)</th>
        </tr>
      </thead>
      <tbody id="issues-tbody">
        <tr><td colspan="8" class="muted">No issues yet.</td></tr>
      </tbody>
    </table>
  </div>
</main>

<div class="modal-backdrop" id="detail-modal">
  <div class="modal">
    <div class="modal-header">
      <div>
        <div class="mono muted" id="m-id"></div>
        <h2 style="margin:4px 0 0;font-size:16px;font-weight:600;" id="m-title"></h2>
      </div>
      <button class="secondary" id="close-modal">Close</button>
    </div>
    <div id="m-meta" class="meta-box"></div>
    <h3 style="margin:16px 0 4px;font-size:13px;font-weight:600;">Example Stack Trace</h3>
    <pre id="m-trace" class="mono"></pre>
    <h3 style="margin:18px 0 4px;font-size:13px;font-weight:600;" id="m-reports-title">All Associated Reports</h3>
    <div id="m-reports"></div>
  </div>
</div>

<script>
let allIssues = [];

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showBanner(msg) {
  const el = document.getElementById("status-banner");
  el.textContent = msg;
  el.style.display = "block";
}

function renderState(data) {
  allIssues = data.issues || [];
  const history = data.history || [];
  const latest = history.length ? history[history.length - 1] : null;

  document.getElementById("sum-file").textContent = latest ? `W${latest.week_index}: ${latest.filename}` : "—";
  document.getElementById("sum-added").textContent = latest ? latest.added_count : 0;
  document.getElementById("sum-dups").textContent = latest ? latest.duplicate_count : 0;
  document.getElementById("sum-invalid").textContent = latest ? latest.invalid_count : 0;
  document.getElementById("sum-issues").textContent = allIssues.length;

  const hBar = document.getElementById("history-bar");
  if (!history.length) {
    hBar.innerHTML = 'No files ingested yet. Select <strong>Ingest Weekly File</strong> to begin.';
  } else {
    hBar.innerHTML = "<strong>Ingested Files:</strong> " + history.map(h =>
      `<span class="history-pill mono">W${h.week_index} ${esc(h.filename)} (+${h.added_count} added, ${h.duplicate_count} dup, ${h.invalid_count} invalid)</span>`
    ).join("");
  }

  renderTable();
}

function renderTable() {
  const q = document.getElementById("search-input").value.trim().toLowerCase();
  const st = document.getElementById("status-filter").value;
  const tbody = document.getElementById("issues-tbody");

  const filtered = allIssues.filter(i => {
    if (st && i.status !== st) return false;
    if (q) {
      const hay = `${i.issue_id} ${i.title} ${i.releases.join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="muted">No matching issues.</td></tr>';
    return;
  }

  tbody.innerHTML = filtered.map((i, idx) => `
    <tr class="issue-row" onclick="openIssue('${esc(i.issue_id)}')">
      <td class="muted num">${idx + 1}</td>
      <td>
        <div class="mono muted">${esc(i.issue_id)}</div>
        <div style="font-weight:600;margin-top:2px;">${esc(i.title)}</div>
        <div class="muted" style="margin-top:2px;">Fatal crashes: ${i.crash_count} / ${i.report_count}</div>
      </td>
      <td><span class="badge ${esc(i.status)}">${esc(i.status)}</span></td>
      <td class="mono num">${Number(i.importance_score).toFixed(2)}</td>
      <td class="num">
        <strong>${i.user_count}</strong>
        <div class="muted">week: ${i.current_week_users}</div>
      </td>
      <td class="num">
        <strong>${i.report_count}</strong>
        <div class="muted">week: ${i.current_week_reports}</div>
      </td>
      <td class="mono">${esc(i.releases.join(", "))}</td>
      <td class="mono muted">${esc(i.first_seen)}<br/>${esc(i.last_seen)}</td>
    </tr>
  `).join("");
}

async function loadState() {
  const res = await fetch("/api/state");
  const data = await res.json();
  renderState(data);
}

async function openIssue(issueId) {
  const res = await fetch(`/api/issues/${encodeURIComponent(issueId)}`);
  const data = await res.json();
  const i = data.issue;
  const reports = data.reports || [];

  document.getElementById("m-id").textContent = `${i.issue_id} · ${i.status.toUpperCase()} · Importance ${Number(i.importance_score).toFixed(2)}`;
  document.getElementById("m-title").textContent = i.title;
  document.getElementById("m-meta").innerHTML = `
    <strong>Users:</strong> ${i.user_count} (this week: ${i.current_week_users}) &nbsp;|&nbsp;
    <strong>Reports:</strong> ${i.report_count} (this week: ${i.current_week_reports}) &nbsp;|&nbsp;
    <strong>Fatal crashes:</strong> ${i.crash_count} / ${i.report_count} &nbsp;|&nbsp;
    <strong>Releases:</strong> ${esc(i.releases.join(", "))}<br/>
    <strong>First seen:</strong> <span class="mono">${esc(i.first_seen)}</span> &nbsp;|&nbsp;
    <strong>Last seen:</strong> <span class="mono">${esc(i.last_seen)}</span>
  `;
  document.getElementById("m-trace").textContent = i.example_stack_trace;
  document.getElementById("m-reports-title").textContent = `All Associated Reports (${reports.length})`;
  document.getElementById("m-reports").innerHTML = reports.map(r => `
    <details class="report-item">
      <summary class="mono">
        <strong>${esc(r.report_id)}</strong> | W${r.week_index} | ${esc(r.timestamp_raw)} |
        rel ${esc(r.release)} | user ${esc(r.user_id || "<anonymous>")} |
        ${esc(r.device)} | crashed: ${r.crashed ? "yes" : "no"}
      </summary>
      <pre class="mono">${esc(r.raw_stack_trace)}</pre>
    </details>
  `).join("");

  document.getElementById("detail-modal").classList.add("open");
}

document.getElementById("close-modal").addEventListener("click", () => {
  document.getElementById("detail-modal").classList.remove("open");
});

document.getElementById("detail-modal").addEventListener("click", (e) => {
  if (e.target.id === "detail-modal") {
    document.getElementById("detail-modal").classList.remove("open");
  }
});

document.getElementById("search-input").addEventListener("input", renderTable);
document.getElementById("status-filter").addEventListener("change", renderTable);

document.getElementById("file-input").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  showBanner(`Processing ${file.name}...`);
  const content = await file.text();
  const res = await fetch("/api/ingest", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: file.name, content }),
  });
  const data = await res.json();
  e.target.value = "";
  if (!res.ok) {
    showBanner(`Error: ${data.error || "Failed to ingest file"}`);
    return;
  }
  const s = data.summary;
  showBanner(`Ingested Week ${s.week_index} (${s.filename}): ${s.added_count} added, ${s.duplicate_count} duplicates, ${s.invalid_count} invalid.`);
  await loadState();
});

document.getElementById("reset-btn").addEventListener("click", async () => {
  if (!confirm("Clear all ingested files and reset issue state?")) return;
  await fetch("/api/reset", { method: "POST" });
  showBanner("State reset. Ready to process files from scratch.");
  await loadState();
});

loadState();
</script>
</body>
</html>
"""


def create_server(
    db_path: str | Path = DEFAULT_DB_PATH,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> tuple[ThreadingHTTPServer, CrashStore]:
    """Create and configure the local HTTP server and its backing CrashStore."""
    store = CrashStore(db_path)
    lock = threading.Lock()

    class RequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout clean during demos and tests.
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                self._send_html(INDEX_HTML)
                return

            if path == "/api/state":
                with lock:
                    history = [_serialize_summary(s) for s in store.get_file_history()]
                    issues = [_serialize_issue(i) for i in store.list_issues()]
                self._send_json(HTTPStatus.OK, {"history": history, "issues": issues})
                return

            if path.startswith("/api/issues/"):
                issue_id = unquote(path[len("/api/issues/") :]).strip()
                with lock:
                    issue = store.get_issue(issue_id)
                    if issue is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Issue not found"})
                        return
                    reports = [
                        _serialize_report(r) for r in store.get_issue_reports(issue_id)
                    ]
                self._send_json(
                    HTTPStatus.OK,
                    {"issue": _serialize_issue(issue), "reports": reports},
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/reset":
                with lock:
                    store.reset()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/ingest":
                length_raw = self.headers.get("Content-Length", "0")
                try:
                    length = int(length_raw)
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                    return

                if length <= 0 or length > MAX_REQUEST_BYTES:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Request body empty or exceeds 50MB limit"},
                    )
                    return

                raw = self.rfile.read(length)
                try:
                    payload = json.loads(raw.decode("utf-8"))
                    filename = str(payload.get("filename") or "uploaded.txt")
                    content = str(payload.get("content") or "")
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON payload"})
                    return

                with lock:
                    summary = store.ingest_text(content, filename=filename)
                self._send_json(HTTPStatus.OK, {"summary": _serialize_summary(summary)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    class ReusableServer(ThreadingHTTPServer):
        allow_reuse_address = True

    server = ReusableServer((host, port), RequestHandler)
    return server, store


def run_server(
    db_path: str | Path = DEFAULT_DB_PATH,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Start the local dashboard server and block until Ctrl+C."""
    server, store = create_server(db_path=db_path, host=host, port=port)
    print(f"Crash Report Categoriser Web UI running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
        store.close()