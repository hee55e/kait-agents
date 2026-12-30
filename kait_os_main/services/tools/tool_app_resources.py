from __future__ import annotations

from typing import Any


CORPUS_TOOL_APP_URI = "ui://kait/tool-app/corpus-command-center.html"


CORPUS_TOOL_APP_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Corpus Command Center</title>
  <style>
    :root {
      --bg: #f4f7fb;
      --panel: #ffffff;
      --text: #112240;
      --muted: #53657e;
      --line: #d5dfeb;
      --accent: #0b7fab;
      --accent-soft: #e4f4fb;
      --ok: #148a52;
      --warn: #a46700;
      --bad: #b63a3a;
      --shadow: 0 10px 30px rgba(16, 40, 72, 0.12);
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
      --sans: "IBM Plex Sans", "Noto Sans KR", "Pretendard", "Segoe UI", sans-serif;
    }
    :root[data-theme="dark"] {
      --bg: #0d1421;
      --panel: #131d2d;
      --text: #e8f0ff;
      --muted: #9db0ca;
      --line: #2a3a52;
      --accent: #4fc3ea;
      --accent-soft: #143248;
      --ok: #31c97a;
      --warn: #f6b34a;
      --bad: #ff7b7b;
      --shadow: 0 14px 34px rgba(0, 0, 0, 0.35);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: radial-gradient(1200px 520px at -10% -15%, rgba(79,195,234,0.2), transparent 55%),
                  radial-gradient(900px 460px at 120% -20%, rgba(11,127,171,0.16), transparent 54%),
                  var(--bg);
      color: var(--text);
      font-family: var(--sans);
      line-height: 1.45;
    }
    .wrap {
      max-width: 1100px;
      margin: 0 auto;
      padding: 18px 16px 20px;
    }
    .hero {
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 14px 16px 12px;
      background: linear-gradient(145deg, color-mix(in oklab, var(--panel) 92%, var(--accent-soft) 8%), var(--panel));
      box-shadow: var(--shadow);
      display: grid;
      gap: 10px;
    }
    .hero-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .title {
      margin: 0;
      font-size: 18px;
      font-weight: 700;
      letter-spacing: 0.02em;
    }
    .subtitle {
      margin: 2px 0 0;
      color: var(--muted);
      font-size: 12px;
    }
    .badge-row {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }
    .badge {
      border-radius: 999px;
      padding: 4px 10px;
      border: 1px solid var(--line);
      font-size: 11px;
      letter-spacing: 0.02em;
      color: var(--muted);
      background: var(--panel);
    }
    .badge.ok { border-color: color-mix(in oklab, var(--ok) 45%, var(--line)); color: var(--ok); }
    .badge.warn { border-color: color-mix(in oklab, var(--warn) 45%, var(--line)); color: var(--warn); }
    .badge.bad { border-color: color-mix(in oklab, var(--bad) 45%, var(--line)); color: var(--bad); }
    .toolbar {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    button {
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 6px 10px;
      font-size: 12px;
      font-weight: 600;
      background: var(--panel);
      color: var(--text);
      cursor: pointer;
    }
    button.primary {
      border-color: color-mix(in oklab, var(--accent) 55%, var(--line));
      background: linear-gradient(180deg, color-mix(in oklab, var(--accent-soft) 65%, var(--panel)), var(--panel));
    }
    button:disabled { opacity: 0.6; cursor: wait; }
    .grid {
      margin-top: 14px;
      display: grid;
      gap: 10px;
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }
    .card {
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 10px 12px;
      background: var(--panel);
      min-height: 74px;
    }
    .label {
      font-size: 11px;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      font-weight: 700;
    }
    .value {
      margin-top: 6px;
      font-size: 14px;
      font-weight: 700;
      word-break: break-word;
    }
    .value.mono { font-family: var(--mono); font-size: 12px; font-weight: 600; }
    .section {
      margin-top: 12px;
      border: 1px solid var(--line);
      border-radius: 14px;
      background: var(--panel);
      overflow: hidden;
    }
    .section-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      background: color-mix(in oklab, var(--panel) 92%, var(--accent-soft) 8%);
    }
    .section-title {
      margin: 0;
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      font-weight: 700;
    }
    .section-body { padding: 10px 12px 12px; }
    .controls {
      display: flex;
      gap: 8px;
      margin-bottom: 10px;
      flex-wrap: wrap;
    }
    input[type="search"] {
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 7px 10px;
      font-size: 12px;
      background: var(--panel);
      color: var(--text);
      min-width: 220px;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }
    th, td {
      border-bottom: 1px solid var(--line);
      text-align: left;
      padding: 7px 6px;
      vertical-align: top;
    }
    th {
      color: var(--muted);
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      font-size: 10px;
    }
    tr:last-child td { border-bottom: none; }
    .code {
      margin: 0;
      padding: 10px;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: color-mix(in oklab, var(--panel) 88%, black 12%);
      color: color-mix(in oklab, var(--text) 88%, white 12%);
      font-family: var(--mono);
      font-size: 11px;
      white-space: pre-wrap;
      max-height: 320px;
      overflow: auto;
    }
    .hint {
      font-size: 11px;
      color: var(--muted);
    }
    .error-box {
      margin-top: 10px;
      border: 1px solid color-mix(in oklab, var(--bad) 45%, var(--line));
      border-radius: 12px;
      padding: 10px;
      color: var(--bad);
      background: color-mix(in oklab, var(--bad) 8%, var(--panel));
      font-size: 12px;
    }
    @media (max-width: 980px) {
      .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 640px) {
      .grid { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <section class="hero">
      <div class="hero-top">
        <div>
          <h1 class="title">Corpus Command Center</h1>
          <p class="subtitle">Single-tool workflow dashboard for list/read/write/patch/delete/context_projection</p>
        </div>
        <div class="badge-row" id="badges"></div>
      </div>
      <div class="toolbar">
        <button id="rerunBtn" class="primary">Rerun Action</button>
        <button id="copyJsonBtn">Copy Result JSON</button>
        <span class="hint" id="statusHint">Waiting for tool payload...</span>
      </div>
    </section>

    <section class="grid" id="summaryGrid"></section>

    <section class="section">
      <div class="section-head">
        <h2 class="section-title">Corpus Items</h2>
      </div>
      <div class="section-body">
        <div class="controls">
          <input id="itemFilter" type="search" placeholder="Filter by path / kind / status" />
        </div>
        <div id="itemsRoot" class="hint">No items in current result.</div>
      </div>
    </section>

    <section class="section">
      <div class="section-head">
        <h2 class="section-title">Raw Payload</h2>
      </div>
      <div class="section-body">
        <pre id="rawPayload" class="code">{}</pre>
      </div>
    </section>
  </div>

  <script>
    const state = {
      hostContext: null,
      toolName: "corpus",
      input: null,
      result: null,
      filter: "",
      pending: new Map(),
      rpcSeq: 1,
      busy: false,
    };

    const ui = {
      badges: document.getElementById("badges"),
      statusHint: document.getElementById("statusHint"),
      summaryGrid: document.getElementById("summaryGrid"),
      itemsRoot: document.getElementById("itemsRoot"),
      rawPayload: document.getElementById("rawPayload"),
      itemFilter: document.getElementById("itemFilter"),
      rerunBtn: document.getElementById("rerunBtn"),
      copyJsonBtn: document.getElementById("copyJsonBtn"),
    };

    function isRecord(value) {
      return !!value && typeof value === "object" && !Array.isArray(value);
    }

    function safeStringify(value) {
      try {
        return JSON.stringify(value, null, 2);
      } catch {
        return String(value);
      }
    }

    function parsePossiblyJsonText(text) {
      if (typeof text !== "string") return null;
      const trimmed = text.trim();
      if (!trimmed) return null;
      try {
        return JSON.parse(trimmed);
      } catch {
        return null;
      }
    }

    function normalizeToolResult(resultPayload) {
      if (isRecord(resultPayload)) {
        if (resultPayload.structuredContent !== undefined) {
          return resultPayload.structuredContent;
        }
        if (Array.isArray(resultPayload.content)) {
          const textBlock = resultPayload.content.find((item) => isRecord(item) && item.type === "text" && typeof item.text === "string");
          const parsed = textBlock ? parsePossiblyJsonText(textBlock.text) : null;
          return parsed !== null ? parsed : resultPayload;
        }
      }
      return resultPayload;
    }

    function statusBadgeClass(success) {
      if (success === true) return "ok";
      if (success === false) return "bad";
      return "warn";
    }

    function deriveSummary(result) {
      const input = isRecord(state.input) ? state.input : {};
      const data = isRecord(result) ? result : {};
      const action = String(input.action || data.operation || "-");
      const success = typeof data.success === "boolean" ? data.success : null;
      const path = String(input.path || data.path || data.focus_path || "-");
      const op = String(data.operation || "-");
      const count = data.count ?? data.total_filtered ?? (Array.isArray(data.items) ? data.items.length : "-");
      return { action, success, path, op, count };
    }

    function listCandidateItems(result) {
      if (!isRecord(result)) return [];
      if (Array.isArray(result.items)) return result.items.filter(isRecord);
      if (isRecord(result.imprint)) return [result.imprint];
      if (isRecord(result.receipt)) return [result.receipt];
      if (isRecord(result.patch_result)) return [result.patch_result];
      return [];
    }

    function normalizeCell(value) {
      if (value === null || value === undefined) return "-";
      if (typeof value === "string") return value;
      if (typeof value === "number" || typeof value === "boolean") return String(value);
      return safeStringify(value);
    }

    function renderItems(items) {
      const needle = state.filter.trim().toLowerCase();
      const filtered = needle
        ? items.filter((item) => safeStringify(item).toLowerCase().includes(needle))
        : items;

      if (!filtered.length) {
        ui.itemsRoot.className = "hint";
        ui.itemsRoot.textContent = "No items match current filter.";
        return;
      }

      const columns = ["path", "kind", "status", "is_on", "version", "updated_at"];
      const table = document.createElement("table");
      const thead = document.createElement("thead");
      const hRow = document.createElement("tr");
      columns.forEach((col) => {
        const th = document.createElement("th");
        th.textContent = col;
        hRow.appendChild(th);
      });
      thead.appendChild(hRow);
      table.appendChild(thead);

      const tbody = document.createElement("tbody");
      filtered.forEach((item) => {
        const row = document.createElement("tr");
        columns.forEach((col) => {
          const td = document.createElement("td");
          td.textContent = normalizeCell(item[col]);
          if (col === "path") td.style.fontFamily = "var(--mono)";
          row.appendChild(td);
        });
        tbody.appendChild(row);
      });
      table.appendChild(tbody);

      ui.itemsRoot.className = "";
      ui.itemsRoot.innerHTML = "";
      ui.itemsRoot.appendChild(table);
    }

    function renderSummary(result) {
      const { action, success, path, op, count } = deriveSummary(result);
      const cards = [
        { label: "Action", value: action },
        { label: "Status", value: success === null ? "unknown" : success ? "success" : "failed" },
        { label: "Path", value: path, mono: true },
        { label: "Operation", value: op },
        { label: "Count", value: String(count) },
      ];

      ui.summaryGrid.innerHTML = "";
      cards.forEach((card) => {
        const el = document.createElement("article");
        el.className = "card";
        const label = document.createElement("div");
        label.className = "label";
        label.textContent = card.label;
        const value = document.createElement("div");
        value.className = "value" + (card.mono ? " mono" : "");
        value.textContent = card.value;
        el.appendChild(label);
        el.appendChild(value);
        ui.summaryGrid.appendChild(el);
      });

      ui.badges.innerHTML = "";
      const actionBadge = document.createElement("span");
      actionBadge.className = "badge";
      actionBadge.textContent = "action: " + action;
      ui.badges.appendChild(actionBadge);

      const statusBadge = document.createElement("span");
      statusBadge.className = "badge " + statusBadgeClass(success);
      statusBadge.textContent = "status: " + (success === null ? "unknown" : success ? "success" : "failed");
      ui.badges.appendChild(statusBadge);

      if (isRecord(result) && typeof result.error_code === "string" && result.error_code) {
        const errBadge = document.createElement("span");
        errBadge.className = "badge bad";
        errBadge.textContent = "error_code: " + result.error_code;
        ui.badges.appendChild(errBadge);
      }
    }

    function renderResult() {
      const result = state.result;
      renderSummary(result);
      const items = listCandidateItems(result);
      renderItems(items);
      ui.rawPayload.textContent = safeStringify(result || {});

      const hasError = isRecord(result) && (result.success === false || result.error_code || result.error_message);
      const oldError = document.getElementById("errorBox");
      if (oldError) oldError.remove();
      if (hasError) {
        const errorText = String(result.error_message || result.message || result.error_code || "Tool returned an error.");
        const box = document.createElement("div");
        box.id = "errorBox";
        box.className = "error-box";
        box.textContent = errorText;
        ui.rawPayload.parentElement.appendChild(box);
      }
    }

    function applyTheme(theme) {
      const normalized = String(theme || "").toLowerCase() === "dark" ? "dark" : "light";
      document.documentElement.setAttribute("data-theme", normalized);
    }

    function rpcCall(method, params) {
      return new Promise((resolve, reject) => {
        const id = state.rpcSeq++;
        state.pending.set(id, { resolve, reject, method, ts: Date.now() });
        window.parent.postMessage({ jsonrpc: "2.0", id, method, params }, "*");
      });
    }

    function notify(method, params) {
      window.parent.postMessage({ jsonrpc: "2.0", method, params }, "*");
    }

    async function rerunCurrentAction() {
      if (state.busy || !isRecord(state.input)) return;
      state.busy = true;
      ui.rerunBtn.disabled = true;
      ui.statusHint.textContent = "Running " + state.toolName + "...";
      try {
        const rpcResult = await rpcCall("tools/call", {
          name: state.toolName,
          arguments: state.input,
        });
        state.result = normalizeToolResult(rpcResult);
        ui.statusHint.textContent = "Execution completed.";
        renderResult();
      } catch (error) {
        ui.statusHint.textContent = "Execution failed.";
        const err = isRecord(error) && typeof error.message === "string" ? error.message : String(error);
        state.result = { success: false, error_message: err };
        renderResult();
      } finally {
        state.busy = false;
        ui.rerunBtn.disabled = false;
      }
    }

    async function initialize() {
      ui.statusHint.textContent = "Initializing host bridge...";
      try {
        const initResult = await rpcCall("ui/initialize", {});
        if (isRecord(initResult) && isRecord(initResult.hostContext)) {
          state.hostContext = initResult.hostContext;
          const info = initResult.hostContext.toolInfo;
          if (isRecord(info) && isRecord(info.tool) && typeof info.tool.name === "string" && info.tool.name.trim()) {
            state.toolName = info.tool.name.trim();
          }
          if (typeof initResult.hostContext.theme === "string") {
            applyTheme(initResult.hostContext.theme);
          }
        }
      } finally {
        notify("ui/notifications/initialized", {});
        ui.statusHint.textContent = "Waiting for tool payload...";
      }
    }

    window.addEventListener("message", (event) => {
      const msg = event.data;
      if (!isRecord(msg)) return;

      if ((typeof msg.id === "number" || typeof msg.id === "string") && (msg.result !== undefined || msg.error !== undefined)) {
        const pending = state.pending.get(msg.id);
        if (!pending) return;
        state.pending.delete(msg.id);
        if (msg.error !== undefined) pending.reject(msg.error);
        else pending.resolve(msg.result);
        return;
      }

      if (msg.method === "ui/notifications/tool-input") {
        const params = isRecord(msg.params) ? msg.params : {};
        state.input = isRecord(params.arguments) ? params.arguments : {};
        ui.statusHint.textContent = "Input received.";
        return;
      }

      if (msg.method === "ui/notifications/tool-result") {
        state.result = normalizeToolResult(msg.params);
        ui.statusHint.textContent = "Result received.";
        renderResult();
      }
    });

    ui.itemFilter.addEventListener("input", () => {
      state.filter = ui.itemFilter.value || "";
      renderItems(listCandidateItems(state.result));
    });
    ui.rerunBtn.addEventListener("click", rerunCurrentAction);
    ui.copyJsonBtn.addEventListener("click", async () => {
      const text = safeStringify(state.result || {});
      try {
        await navigator.clipboard.writeText(text);
        ui.statusHint.textContent = "Result JSON copied.";
      } catch {
        ui.statusHint.textContent = "Copy failed.";
      }
    });

    initialize();
  </script>
</body>
</html>
"""


def resolve_builtin_tool_app_resource(uri: str) -> dict[str, Any] | None:
    normalized_uri = str(uri or "").strip()
    if not normalized_uri:
        return None

    if normalized_uri == CORPUS_TOOL_APP_URI:
        return {
            "uri": CORPUS_TOOL_APP_URI,
            "mimeType": "text/html",
            "text": CORPUS_TOOL_APP_HTML,
        }
    return None
