"""Single-page console UI: no CDN, no build step, no framework.

Everything is rendered from the gateway's JSON API with ``textContent`` writes,
so a hostile tool name or dataset path cannot inject markup into the dashboard.
"""

from __future__ import annotations

CONSOLE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Veristack Governance Console</title>
<style>
  :root {
    --bg: #0c1116;
    --panel: #121a22;
    --panel-2: #0f161d;
    --line: #22303c;
    --text: #e6eef5;
    --muted: #8fa3b5;
    --accent: #5ad1c4;
    --block: #ff6b6b;
    --approve: #f5b942;
    --allow: #57d68d;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  header {
    display: flex; align-items: center; gap: 16px;
    padding: 14px 22px; border-bottom: 1px solid var(--line);
    background: linear-gradient(180deg, #101922, #0c1116);
    position: sticky; top: 0; z-index: 10;
  }
  header h1 { font-size: 15px; margin: 0; letter-spacing: .04em; font-weight: 600; }
  header .sub { color: var(--muted); font-size: 12px; font-family: var(--mono); }
  header .demo {
    font-size: 12px; padding: 5px 12px; border-radius: 6px; cursor: pointer;
    border: 1px solid var(--accent); color: var(--accent); background: transparent;
  }
  header .demo:hover { background: rgba(90, 209, 196, .1); }
  header .demo:disabled { opacity: .5; cursor: progress; }
  .pill {
    margin-left: auto; display: inline-flex; align-items: center; gap: 6px;
    font-family: var(--mono); font-size: 11px; padding: 4px 9px;
    border: 1px solid var(--line); border-radius: 999px; color: var(--muted);
  }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--muted); }
  .dot.ok { background: var(--allow); box-shadow: 0 0 8px var(--allow); }
  .dot.bad { background: var(--block); }
  main { padding: 18px 22px 60px; max-width: 1440px; margin: 0 auto; }
  .stats { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin-bottom: 16px; }
  .stat { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
  .stat .k { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .08em; }
  .stat .v { font-family: var(--mono); font-size: 22px; margin-top: 4px; }
  .grid { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 14px; }
  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
  .panel h2 {
    margin: 0; padding: 11px 14px; font-size: 12px; letter-spacing: .08em;
    text-transform: uppercase; color: var(--muted); border-bottom: 1px solid var(--line);
    display: flex; align-items: center; gap: 8px;
  }
  .panel h2 .count { margin-left: auto; font-family: var(--mono); color: var(--text); }
  .stream { max-height: 560px; overflow: auto; }
  .row {
    display: grid; grid-template-columns: 92px 1fr auto; gap: 10px;
    padding: 10px 14px; border-bottom: 1px solid #182430; cursor: pointer;
  }
  .row:hover { background: var(--panel-2); }
  .row .when { color: var(--muted); font-family: var(--mono); font-size: 11px; padding-top: 2px; }
  .row .tool { font-family: var(--mono); font-size: 12.5px; }
  .row .reason { color: var(--muted); font-size: 11.5px; }
  .badge {
    font-family: var(--mono); font-size: 10px; padding: 2px 7px; border-radius: 4px;
    border: 1px solid currentColor; align-self: start; white-space: nowrap;
  }
  .badge.ALLOW_READ { color: var(--allow); }
  .badge.REQUIRE_APPROVAL { color: var(--approve); }
  .badge.HARD_BLOCK { color: var(--block); }
  .approvals { max-height: 340px; overflow: auto; }
  .apr { padding: 12px 14px; border-bottom: 1px solid #182430; }
  .apr .top { display: flex; gap: 8px; align-items: baseline; }
  .apr .id { font-family: var(--mono); font-size: 11.5px; color: var(--accent); }
  .apr .meta { color: var(--muted); font-size: 11.5px; margin: 3px 0 8px; }
  .apr .btns { display: flex; gap: 8px; }
  button {
    font: inherit; font-size: 12px; padding: 5px 12px; border-radius: 6px; cursor: pointer;
    background: transparent; color: var(--text); border: 1px solid var(--line);
  }
  button.ok { border-color: var(--allow); color: var(--allow); }
  button.no { border-color: var(--block); color: var(--block); }
  button:hover:not(:disabled) { background: #182430; }
  button:disabled { opacity: .45; cursor: progress; }
  .empty { padding: 22px 14px; color: var(--muted); font-size: 12.5px; }
  .policy { padding: 10px 14px; font-family: var(--mono); font-size: 11.5px; color: var(--muted); }
  .policy div { padding: 2px 0; }
  .policy b { color: var(--text); font-weight: 500; }
  dialog {
    width: min(860px, 92vw); background: var(--panel); color: var(--text);
    border: 1px solid var(--line); border-radius: 12px; padding: 0;
  }
  dialog::backdrop { background: rgba(3, 7, 11, .72); }
  dialog .head { display: flex; padding: 14px 16px; border-bottom: 1px solid var(--line); align-items: center; }
  dialog .head h3 { margin: 0; font-size: 14px; font-family: var(--mono); }
  dialog .head button { margin-left: auto; }
  dialog .body { padding: 14px 16px; max-height: 70vh; overflow: auto; }
  .gate { display: grid; grid-template-columns: 120px 70px 1fr; gap: 10px; padding: 6px 0; border-bottom: 1px solid #182430; }
  .gate .g-name { font-family: var(--mono); font-size: 12px; }
  .gate .g-pass { font-family: var(--mono); font-size: 11px; }
  .gate .g-pass.pass { color: var(--allow); }
  .gate .g-pass.fail { color: var(--block); }
  .gate .g-detail { color: var(--muted); font-size: 12px; }
  pre { background: var(--panel-2); border: 1px solid var(--line); border-radius: 8px; padding: 10px; overflow: auto; font-size: 11.5px; }
  .kv { display: grid; grid-template-columns: 190px 1fr; gap: 6px 12px; font-size: 12.5px; margin: 10px 0; }
  .kv .k { color: var(--muted); font-family: var(--mono); font-size: 11.5px; }
  .footer { margin-top: 14px; color: var(--muted); font-size: 11.5px; }
  .footer code { font-family: var(--mono); color: var(--text); }
  @media (max-width: 980px) {
    .grid { grid-template-columns: 1fr; }
    .stats { grid-template-columns: repeat(2, 1fr); }
  }
</style>
</head>
<body>
<header>
  <h1>VERISTACK · GOVERNANCE</h1>
  <span class="sub" id="gw-url"></span>
  <button class="demo" id="demo-run">▶ Run demo scenario</button>
  <span class="pill" id="ledger-pill"><span class="dot" id="ledger-dot"></span><span id="ledger-text">checking ledger…</span></span>
</header>
<main>
  <section class="stats" id="stats"></section>
  <section class="grid">
    <div class="panel">
      <h2>Live interception stream <span class="count" id="events-count"></span></h2>
      <div class="stream" id="stream"><div class="empty">Waiting for traffic…</div></div>
    </div>
    <div style="display:grid; gap:14px; align-content:start;">
      <div class="panel">
        <h2>Approval queue <span class="count" id="pending-count"></span></h2>
        <div class="approvals" id="approvals"><div class="empty">No pending approvals.</div></div>
      </div>
      <div class="panel">
        <h2>Policy in force</h2>
        <div class="policy" id="policy"></div>
      </div>
    </div>
  </section>
  <div class="footer">
    Approve/reject writes a reviewer stamp into the hash-chained ledger.
    Reviewer identity is kept in this browser only: <code id="reviewer-label"></code>
  </div>
</main>

<dialog id="modal">
  <div class="head"><h3 id="modal-title">Evidence</h3><button id="modal-close">Close</button></div>
  <div class="body" id="modal-body"></div>
</dialog>

<script>
const REVIEWER_KEY = "veristack.reviewer";
const reviewer = localStorage.getItem(REVIEWER_KEY) || "console-operator";
document.getElementById("reviewer-label").textContent = reviewer;
const gwUrl = document.getElementById("gw-url");
const fmt = (v) => (v === null || v === undefined ? "—" : String(v));
const pct = (v) => (typeof v === "number" ? (v * 100).toFixed(3) + "%" : "—");

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body) { opts.headers["content-type"] = "application/json"; opts.body = JSON.stringify(body); }
  const response = await fetch(path, opts);
  const text = await response.text();
  let payload = {};
  try { payload = text ? JSON.parse(text) : {}; } catch (e) { payload = { detail: text }; }
  if (!response.ok) throw new Error(payload.detail || ("HTTP " + response.status));
  return payload;
}

function timeOf(iso) {
  try { return new Date(iso).toLocaleTimeString(); } catch (e) { return iso; }
}

function renderStats(state) {
  const stats = state.stats || {};
  const cells = [
    ["Events", fmt(stats.events)],
    ["Hard blocks", fmt(stats.blocked)],
    ["Pending", fmt(stats.pending)],
    ["Executed", fmt(stats.executed)],
    ["Evidence records", fmt(stats.evidence)],
  ];
  const host = document.getElementById("stats");
  host.replaceChildren(...cells.map(([k, v]) => {
    const box = el("div", "stat");
    box.append(el("div", "k", k), el("div", "v", v));
    return box;
  }));
  const dot = document.getElementById("ledger-dot");
  const text = document.getElementById("ledger-text");
  dot.className = "dot " + (stats.verified ? "ok" : "bad");
  text.textContent = stats.verified ? "ledger verified" : "ledger broken";
}

function renderPolicy(policy) {
  const host = document.getElementById("policy");
  host.replaceChildren();
  if (!policy) return;
  const gates = policy.gates || {};
  const line = el("div");
  line.append(el("b", null, "gates "), document.createTextNode(
    "min_quality=" + fmt(gates.min_quality_score) + " · max_critical=" + fmt(gates.max_critical) +
    " · certified=" + fmt(gates.require_certified) + " · ess≥" + fmt(gates.min_expected_ess_pct) + "%"
  ));
  host.append(line);
  for (const [name, rule] of Object.entries(policy.tools || {})) {
    const row = el("div");
    row.append(el("b", null, name), document.createTextNode(
      "  " + rule.decision + " · " + rule.action + (rule.gates && rule.gates.length ? " · gates: " + rule.gates.join(",") : "")
    ));
    host.append(row);
  }
}

function renderEvents(events) {
  const host = document.getElementById("stream");
  document.getElementById("events-count").textContent = events.length;
  if (!events.length) { host.replaceChildren(el("div", "empty", "Waiting for traffic…")); return; }
  host.replaceChildren(...events.slice().reverse().map((event) => {
    const row = el("div", "row");
    row.append(el("div", "when", timeOf(event.recorded_at)));
    const middle = el("div");
    const payload = event.payload || {};
    middle.append(el("div", "tool", event.tool + "  ·  " + event.kind));
    const bits = [];
    if (payload.reason_code) bits.push(payload.reason_code);
    if (payload.outcome) bits.push(payload.outcome);
    if (payload.approval_id) bits.push(payload.approval_id);
    if (payload.latency_ms !== undefined) bits.push(payload.latency_ms + " ms");
    if (payload.error) bits.push("error: " + payload.error);
    middle.append(el("div", "reason", bits.join("  ·  ")));
    row.append(middle, el("span", "badge " + event.decision, event.decision));
    row.addEventListener("click", () => showRequest(event.request_id));
    return row;
  }));
}

function renderApprovals(approvals, pending) {
  const host = document.getElementById("approvals");
  document.getElementById("pending-count").textContent = pending.length;
  const active = approvals.filter((row) => row.status === "pending" || row.status === "approved");
  if (!active.length) { host.replaceChildren(el("div", "empty", "No pending approvals.")); return; }
  host.replaceChildren(...active.map((row) => {
    const box = el("div", "apr");
    const top = el("div", "top");
    top.append(el("span", "id", row.approval_id), el("span", "badge REQUIRE_APPROVAL", row.status));
    box.append(top);
    box.append(el("div", "meta",
      row.tool + " · " + (row.table || "no table") + " · " + row.reason_code +
      " · expires " + timeOf(row.expires_at)
    ));
    const reason = el("div", "meta", row.reason);
    box.append(reason);
    const btns = el("div", "btns");
    const ok = el("button", "ok", "Approve & execute");
    const no = el("button", "no", "Reject");
    const decide = async (approve) => {
      ok.disabled = true; no.disabled = true;
      try {
        await api("/api/approvals/" + encodeURIComponent(row.approval_id) + (approve ? "/approve" : "/reject"),
                  "POST", { reviewer, note: approve ? "approved in console" : "rejected in console" });
        await refresh();
      } catch (err) {
        alert(String(err.message || err));
        ok.disabled = false; no.disabled = false;
      }
    };
    ok.addEventListener("click", () => decide(true));
    no.addEventListener("click", () => decide(false));
    btns.append(ok, no);
    box.append(btns);
    return box;
  }));
}

async function showRequest(requestId) {
  const body = document.getElementById("modal-body");
  document.getElementById("modal-title").textContent = requestId;
  body.replaceChildren(el("div", "empty", "loading…"));
  document.getElementById("modal").showModal();
  try {
    const detail = await api("/api/requests/" + encodeURIComponent(requestId));
    renderDetail(body, detail);
  } catch (err) {
    body.replaceChildren(el("div", "empty", String(err.message || err)));
  }
}

function renderDetail(host, detail) {
  host.replaceChildren();
  for (const event of detail.events || []) {
    const head = el("div", "kv");
    const payload = event.payload || {};
    const facts = payload.evidence || {};
    const rows = [
      ["event", event.kind + " · " + event.decision],
      ["request", event.request_id],
      ["rule", payload.matched_rule || "—"],
      ["reason", payload.reason_code || "—"],
      ["quality_score", fmt(facts.quality_score)],
      ["critical_issues", fmt(facts.critical_issues)],
      ["confounding_detected", fmt(facts.confounding_detected)],
      ["certification", fmt(facts.certification_status)],
      ["upper_bound", fmt(facts.error_upper_bound)],
      ["approval", payload.approval_id || "—"],
      ["latency_ms", fmt(payload.latency_ms)],
    ];
    for (const [k, v] of rows) {
      head.append(el("div", "k", k), el("div", null, v));
    }
    host.append(head);
    const gates = payload.gates || [];
    if (gates.length) {
      gates.forEach((gate) => {
        const row = el("div", "gate");
        row.append(el("div", "g-name", gate.gate));
        row.append(el("div", "g-pass " + (gate.passed ? "pass" : "fail"), gate.passed ? "PASS" : "FAIL"));
        row.append(el("div", "g-detail", gate.detail));
        host.append(row);
      });
    }
    const pre = el("pre", null, JSON.stringify(payload, null, 2));
    host.append(pre);
  }
}

async function refresh() {
  try {
    const state = await api("/api/state?limit=200");
    renderStats(state);
    renderEvents(state.events || []);
    renderApprovals(state.approvals || [], state.pending || []);
    renderPolicy(state.policy);
  } catch (err) {
    const text = document.getElementById("ledger-text");
    document.getElementById("ledger-dot").className = "dot bad";
    text.textContent = "gateway unavailable";
  }
}

document.getElementById("modal-close").addEventListener("click", () => document.getElementById("modal").close());
document.getElementById("demo-run").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = "running scenario…";
  try {
    const result = await api("/api/demo/run", "POST", {});
    await refresh();
    const summary = (result.steps || []).map((s) => s.step + ". " + s.label + " → " + s.status).join("\\n");
    alert("Demo complete.\\nblocked=" + result.blocked + "  pending=" + result.pending +
          "\\nledger verified=" + (result.ledger || {}).verified + "\\n\\n" + summary);
  } catch (err) {
    alert("Demo failed: " + String(err.message || err));
  } finally {
    button.disabled = false;
    button.textContent = "▶ Run demo scenario";
  }
});
gwUrl.textContent = location.host;
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""
