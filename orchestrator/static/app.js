/**
 * Computer Use Agent – Orchestrator UI
 *
 * Architecture:
 *  - Orchestrator (this server, port 7000) manages sessions via REST.
 *  - Each session runs in its own Docker container that exposes:
 *      • An API server (random host port)  – /run, /history, /events/stream
 *      • A noVNC server (random host port) – /vnc.html
 *  - The browser talks directly to each container's API for tasks and SSE.
 *  - On page load, sessions are restored from the orchestrator (GET /sessions)
 *    rather than only from localStorage, so they survive page refreshes.
 */

"use strict";

// ---------------------------------------------------------------------------
// Utilities
// ---------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function esc(s) {
  return (s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/**
 * Normalise loopback so Docker-published ports work on Windows/Chrome
 * (IPv6 "localhost" → IPv4 "127.0.0.1").
 */
function fixLoopback(url) {
  return url ? url.replace("://localhost:", "://127.0.0.1:") : url;
}

function shortId(id) {
  return (id || "").split("-")[0];
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

let sessions = [];        // OrchestratorSessionInfo[]  (authoritative = server)
let activeId = null;      // session_id of the focused session
let eventSource = null;   // SSE EventSource for the active session
let deletePending = null; // session_id waiting for modal confirmation

// SSE reconnection — managed here so we control backoff instead of the browser.
let sseRetryCount = 0;    // consecutive failures since last successful open
let sseRetryTimer = null; // setTimeout handle for next scheduled reconnect

const SSE_MAX_RETRIES  = 5;       // give up after this many consecutive failures
const SSE_BASE_DELAY_MS = 2_000;  // initial retry delay; doubles each attempt

// Streaming assistant bubble
let streamBubble = null;
let streamText = "";

// ---------------------------------------------------------------------------
// Toast notifications
// ---------------------------------------------------------------------------

function showToast(message, type = "info") {
  const COLORS = {
    info:    "bg-zinc-800 border-zinc-700 text-zinc-200",
    success: "bg-emerald-900/80 border-emerald-700 text-emerald-100",
    warning: "bg-yellow-900/80 border-yellow-700 text-yellow-100",
    error:   "bg-red-900/80 border-red-700 text-red-200",
  };
  const el = document.createElement("div");
  el.className =
    `toast rounded-xl border px-4 py-3 text-sm shadow-xl max-w-xs ${COLORS[type] ?? COLORS.info}`;
  el.textContent = message;
  $("toastContainer").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

// ---------------------------------------------------------------------------
// Orchestrator health
// ---------------------------------------------------------------------------

async function checkOrchestrator() {
  try {
    const res = await fetch("/healthz");
    $("orchStatus").textContent = res.ok ? "orchestrator ok" : `error ${res.status}`;
    $("orchStatus").className = res.ok
      ? "text-[11px] px-2 py-0.5 rounded-full border border-emerald-700 text-emerald-400"
      : "text-[11px] px-2 py-0.5 rounded-full border border-red-700 text-red-400";
  } catch {
    $("orchStatus").textContent = "orchestrator offline";
  }
}

// ---------------------------------------------------------------------------
// Runtime readiness poll
// ---------------------------------------------------------------------------

/**
 * Poll the session runtime's /healthz endpoint until it responds 200 or
 * the timeout expires. The container needs ~5-15 s to start Xvfb + VNC +
 * noVNC + uvicorn before it can accept connections.
 */
async function waitForRuntime(apiBaseUrl, timeoutMs = 30000) {
  const url = `${fixLoopback(apiBaseUrl)}/healthz`;
  const deadline = Date.now() + timeoutMs;
  let attempt = 0;
  while (Date.now() < deadline) {
    attempt++;
    try {
      const res = await fetch(url, { cache: "no-store" });
      if (res.ok) return true;
    } catch {
      // Container not listening yet — keep polling
    }
    await sleep(Math.min(800, 200 + attempt * 100));
  }
  return false;
}

// ---------------------------------------------------------------------------
// Session loading from server
// ---------------------------------------------------------------------------

async function loadSessionsFromServer() {
  try {
    const res = await fetch("/sessions");
    if (!res.ok) return;
    const fresh = await res.json();

    // Detect if the currently active session was removed (e.g. max-age cleanup).
    const activeStillExists = fresh.some((s) => s.session_id === activeId);
    if (activeId && !activeStillExists) {
      closeSse();
      showToast("Session timed out and was automatically removed.", "warning");
      activeId = null;
      showNoSession();
    }

    sessions = fresh;
    renderSessionList();
  } catch {
    renderSessionList();
  }
}

// Periodically refresh the session list so the UI reflects server-side
// termination (max-age cleanup, manual docker stop, etc.).
function startSessionListRefresh(intervalMs = 30_000) {
  setInterval(async () => {
    await loadSessionsFromServer();
  }, intervalMs);
}

// ---------------------------------------------------------------------------
// Sidebar
// ---------------------------------------------------------------------------

function renderSessionList() {
  const list = $("sessionList");
  list.innerHTML = "";

  if (!sessions.length) {
    const el = document.createElement("div");
    el.className = "px-3 py-4 text-sm text-zinc-500 text-center";
    el.textContent = "No sessions yet.";
    list.appendChild(el);
    return;
  }

  for (const s of sessions) {
    const active = s.session_id === activeId;

    const btn = document.createElement("div");
    btn.className =
      "group flex items-center justify-between rounded-xl px-3 py-2.5 cursor-pointer border " +
      (active
        ? "border-emerald-600/50 bg-emerald-600/10"
        : "border-transparent hover:border-zinc-800 hover:bg-zinc-900/60");

    btn.innerHTML = `
      <div class="min-w-0 flex-1" data-id="${esc(s.session_id)}">
        <div class="truncate text-sm font-medium">Session ${esc(shortId(s.session_id))}</div>
        <div class="truncate text-[11px] text-zinc-500 mt-0.5">${esc(s.session_id)}</div>
      </div>
      <button class="delete-btn ml-2 opacity-0 group-hover:opacity-100 text-zinc-600 hover:text-red-400 text-lg leading-none transition-opacity"
              title="Delete session"
              data-id="${esc(s.session_id)}">×</button>
    `;

    btn.querySelector("[data-id]").addEventListener("click", () =>
      setActive(s.session_id)
    );
    btn.querySelector(".delete-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      openDeleteModal(s.session_id);
    });

    list.appendChild(btn);
  }
}

// ---------------------------------------------------------------------------
// Active session
// ---------------------------------------------------------------------------

function sessionById(id) {
  return sessions.find((s) => s.session_id === id) ?? null;
}

async function setActive(id) {
  if (id === activeId) return;
  closeSse();
  streamBubble = null;
  streamText = "";

  activeId = id;
  renderSessionList();

  const s = sessionById(id);
  if (!s) {
    showNoSession();
    return;
  }

  $("chatTitle").textContent = `Session ${shortId(id)}`;
  $("clearChatBtn").classList.remove("hidden");
  clearMessages();

  // Show spinner in VNC panel while the container boots.
  // Don't load the iframe yet — it would show an ugly "host not found" page.
  showVncLoading();
  setStatus("Starting container…");

  const ready = await waitForRuntime(s.api_base_url);

  if (!ready) {
    showVncPlaceholder();
    addBubble(
      "assistant",
      `The container at ${fixLoopback(s.api_base_url)} did not become ready within 30 s.\n` +
        "It may have crashed. Try deleting this session and creating a new one."
    );
    setStatus("Unreachable");
    return;
  }

  // Container is up — load the VNC iframe (auto-connects, no manual click needed)
  // and connect the SSE stream.
  showVncReady(s.vnc_web_url);
  setStatus("Loading…");
  await loadHistory(s);
  setStatus("Connecting…");
  startSse(s);
}

function showNoSession() {
  $("chatTitle").textContent = "No session";
  $("clearChatBtn").classList.add("hidden");
  clearMessages();
  showVncPlaceholder();
  setStatus("Idle");
}

// ---------------------------------------------------------------------------
// VNC panel — three display states
// ---------------------------------------------------------------------------

function _vncShowOnly(visibleId) {
  for (const id of ["vncPlaceholder", "vncLoading", "vncFrame"]) {
    $( id).classList.toggle("hidden", id !== visibleId);
    if (id === "vncFrame") {
      $( id).classList.toggle("flex-1", id === visibleId);
    }
  }
}

function showVncPlaceholder() {
  _vncShowOnly("vncPlaceholder");
  $("vncFrame").src = "";
  $("openVncBtn").classList.add("hidden");
}

function showVncLoading() {
  _vncShowOnly("vncLoading");
  $("vncFrame").src = "";
  $("openVncBtn").classList.add("hidden");
}

function showVncReady(vncWebUrl) {
  // `autoconnect=true` skips the manual Connect button.
  // `resize=scale` fits the desktop to the panel size.
  const url = fixLoopback(vncWebUrl) + "?autoconnect=true&resize=scale";
  $("vncFrame").src = url;
  $("openVncBtn").href = url;
  $("openVncBtn").classList.remove("hidden");
  _vncShowOnly("vncFrame");
}

// ---------------------------------------------------------------------------
// Chat messages
// ---------------------------------------------------------------------------

function clearMessages() {
  $("chatMessages").innerHTML = `
    <div id="chatEmpty" class="text-zinc-600 text-sm mt-8 text-center select-none">
      Create or select a session, then send a task.
    </div>`;
  streamBubble = null;
  streamText = "";
}

function hideChatEmpty() {
  const el = $("chatEmpty");
  if (el) el.remove();
}

function addBubble(role, text) {
  hideChatEmpty();
  const isUser = role === "user";
  const wrap = document.createElement("div");
  wrap.className = "flex " + (isUser ? "justify-end" : "justify-start");
  const bubble = document.createElement("div");
  bubble.className =
    "max-w-[90%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed border " +
    (isUser
      ? "bg-emerald-600/15 border-emerald-600/30 text-zinc-100"
      : "bg-zinc-900 border-zinc-800 text-zinc-200");
  bubble.innerHTML = `<div class="whitespace-pre-wrap">${esc(text)}</div>`;
  wrap.appendChild(bubble);
  $("chatMessages").appendChild(wrap);
  $("chatMessages").scrollTop = $("chatMessages").scrollHeight;
  return bubble;
}

// ---------------------------------------------------------------------------
// Event log
// ---------------------------------------------------------------------------

function logEvent(type, text) {
  const COLORS = {
    session_started: "text-emerald-400",
    assistant_chunk: "text-zinc-300",
    tool_use: "text-yellow-400",
    tool_result: "text-blue-400",
    completed: "text-emerald-400",
    error: "text-red-400",
    api_error: "text-red-400",
    queued: "text-zinc-400",
    heartbeat: "text-zinc-700",
  };
  const color = COLORS[type] ?? "text-zinc-400";
  const row = document.createElement("div");
  row.className = `event-row ${color} truncate`;
  row.textContent = `[${type}] ${text}`;
  $("eventLog").appendChild(row);
  $("eventLog").scrollTop = $("eventLog").scrollHeight;
}

// ---------------------------------------------------------------------------
// Status line
// ---------------------------------------------------------------------------

function setStatus(text) {
  $("runStatus").textContent = text;
}

// ---------------------------------------------------------------------------
// History
// ---------------------------------------------------------------------------

async function loadHistory(s) {
  try {
    const res = await fetch(`${fixLoopback(s.api_base_url)}/history`);
    if (!res.ok) return;
    const messages = await res.json();
    clearMessages();
    for (const m of messages) {
      addBubble(m.role, m.content);
    }
    setStatus("Idle");
  } catch {
    setStatus("Idle");
  }
}

// ---------------------------------------------------------------------------
// SSE
// ---------------------------------------------------------------------------

function closeSse() {
  // Cancel any pending retry before closing so switching sessions or deleting
  // a session never leaves a timer that re-opens a stale connection.
  if (sseRetryTimer) {
    clearTimeout(sseRetryTimer);
    sseRetryTimer = null;
  }
  if (eventSource) {
    eventSource.close();
    eventSource = null;
  }
  sseRetryCount = 0;
}

function startSse(s) {
  closeSse(); // reset all retry state before opening a fresh connection
  _openSse(s);
}

function _openSse(s) {
  const url = `${fixLoopback(s.api_base_url)}/events/stream`;
  const es = new EventSource(url);
  eventSource = es;

  es.onopen = () => {
    sseRetryCount = 0; // successful connection — reset the failure counter
    setStatus("Idle");
  };

  es.onerror = () => {
    // Close immediately so the *browser* does not auto-retry and spam the
    // network panel — we schedule retries ourselves with exponential backoff.
    es.close();
    if (eventSource === es) eventSource = null;

    sseRetryCount++;

    if (sseRetryCount > SSE_MAX_RETRIES) {
      setStatus("Disconnected");
      addBubble(
        "assistant",
        "⚠ Connection to the session container was lost after " +
          SSE_MAX_RETRIES +
          " retries.\nThe container may have stopped or been removed. " +
          "Try deleting this session and creating a new one."
      );
      showToast("Session disconnected.", "warning");
      return;
    }

    const delay = Math.min(SSE_BASE_DELAY_MS * 2 ** (sseRetryCount - 1), 30_000);
    setStatus(`Reconnecting… (${sseRetryCount}/${SSE_MAX_RETRIES})`);
    sseRetryTimer = setTimeout(() => {
      sseRetryTimer = null;
      // Only reconnect if this session is still the active one.
      if (activeId === s.session_id) _openSse(s);
    }, delay);
  };

  const EVENTS = [
    "queued",
    "session_started",
    "assistant_chunk",
    "tool_use",
    "tool_result",
    "api_error",
    "error",
    "completed",
    "heartbeat",
  ];

  for (const type of EVENTS) {
    es.addEventListener(type, (e) => handleSseEvent(type, e.data, s));
  }
}

function handleSseEvent(type, raw, s) {
  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    data = { payload: raw };
  }

  const payload = data.payload ?? "";

  // Heartbeat: keep-alive only
  if (type === "heartbeat") return;

  logEvent(type, payload.length > 120 ? payload.slice(0, 120) + "…" : payload);

  if (type === "assistant_chunk") {
    if (!streamBubble) {
      streamBubble = addBubble("assistant", "");
      streamText = "";
    }
    streamText += payload;
    streamBubble.firstChild.textContent = streamText;
    $("chatMessages").scrollTop = $("chatMessages").scrollHeight;
    return;
  }

  if (type === "tool_use") {
    let label = "[tool]";
    try {
      const obj = JSON.parse(payload);
      label = `[${obj.name}] ${JSON.stringify(obj.input).slice(0, 120)}`;
    } catch {
      label = `[tool] ${payload}`;
    }
    addBubble("assistant", label);
    return;
  }

  if (type === "tool_result") {
    addBubble("assistant", `[result] ${payload.slice(0, 200)}`);
    return;
  }

  if (type === "completed") {
    streamBubble = null;
    streamText = "";
    setStatus("Idle");
    loadHistory(s);
    return;
  }

  if (type === "error" || type === "api_error") {
    addBubble("assistant", `⚠ Error: ${payload}`);
    setStatus("Error");
    return;
  }

  if (type === "session_started") {
    setStatus("Running…");
    return;
  }
}

// ---------------------------------------------------------------------------
// Send message
// ---------------------------------------------------------------------------

async function sendMessage() {
  const s = sessionById(activeId);
  if (!s) return;

  const text = $("composer").value.trim();
  if (!text) return;

  $("composer").value = "";
  $("sendBtn").disabled = true;
  addBubble("user", text);
  setStatus("Sending…");

  try {
    const res = await fetch(`${fixLoopback(s.api_base_url)}/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: text }),
    });

    if (res.status === 409) {
      addBubble("assistant", "The agent is still processing a previous task. Please wait.");
      setStatus("Busy");
      return;
    }
    if (!res.ok) {
      const detail = await res.text();
      addBubble("assistant", `Failed to send: ${detail}`);
      setStatus("Error");
      return;
    }

    setStatus("Running…");
  } catch (err) {
    addBubble("assistant", `Network error: ${err.message}`);
    setStatus("Error");
  } finally {
    $("sendBtn").disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Create session
// ---------------------------------------------------------------------------

async function createSession() {
  $("newSessionBtn").disabled = true;
  try {
    const res = await fetch("/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!res.ok) {
      alert(`Failed to create session: ${await res.text()}`);
      return;
    }
    const data = await res.json();
    // Reload full list from server (newly created session appears)
    await loadSessionsFromServer();
    await setActive(data.session_id);
  } finally {
    $("newSessionBtn").disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Delete session
// ---------------------------------------------------------------------------

function openDeleteModal(id) {
  deletePending = id;
  $("deleteModal").classList.remove("hidden");
}

function closeDeleteModal() {
  deletePending = null;
  $("deleteModal").classList.add("hidden");
}

async function confirmDelete() {
  if (!deletePending) return;
  const id = deletePending;
  closeDeleteModal();

  try {
    await fetch(`/sessions/${id}`, { method: "DELETE" });
    showToast("Session removed.", "success");
  } catch {
    showToast("Could not reach orchestrator to remove session.", "error");
  }

  if (activeId === id) {
    closeSse();
    activeId = null;
    showNoSession();
  }

  await loadSessionsFromServer();
}

// ---------------------------------------------------------------------------
// Event handlers
// ---------------------------------------------------------------------------

function attachHandlers() {
  $("newSessionBtn").addEventListener("click", createSession);

  $("sendBtn").addEventListener("click", sendMessage);
  $("composer").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  $("clearChatBtn").addEventListener("click", clearMessages);
  $("clearLogBtn").addEventListener("click", () => ($("eventLog").innerHTML = ""));

  $("deleteCancelBtn").addEventListener("click", closeDeleteModal);
  $("deleteConfirmBtn").addEventListener("click", confirmDelete);
  $("deleteModal").addEventListener("click", (e) => {
    if (e.target === $("deleteModal")) closeDeleteModal();
  });
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function boot() {
  attachHandlers();
  await checkOrchestrator();
  await loadSessionsFromServer();
  startSessionListRefresh(30_000);

  if (sessions.length > 0) {
    await setActive(sessions[0].session_id);
  }
}

boot();
