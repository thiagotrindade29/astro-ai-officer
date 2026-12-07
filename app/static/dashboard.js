import { dashboardApi } from "./api.js";

const ACTIVITY_PAGE_SIZE = 8;
const REFRESH_INTERVAL_MS = 5_000;
let activityOffset = 0;
let activityHasMore = false;
let toastTimer;
let isRefreshing = false;

const $ = (selector) => document.querySelector(selector);

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function setMetric(path, value) {
  document.querySelectorAll(`[data-metric="${path}"]`).forEach((element) => {
    element.textContent = value ?? "—";
  });
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("en", {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(date);
}

function formatDuration(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return "—";
  const value = Number(seconds);
  if (value < 60) return `${value.toFixed(value < 10 ? 1 : 0)}s`;
  const minutes = Math.floor(value / 60);
  const remainder = Math.floor(value % 60);
  return `${minutes}m ${String(remainder).padStart(2, "0")}s`;
}

function statusClass(status) {
  const known = ["completed", "failed", "running", "executing", "pending", "idle", "in_progress"];
  return known.includes(status) ? status.replace("_", "-") : "unknown";
}

function showToast(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 3200);
}

function renderOverview(data) {
  const tasks = data.tasks ?? {};
  const agents = data.agents ?? {};
  ["total", "pending", "in_progress", "completed", "failed"].forEach((key) => {
    setMetric(`tasks.${key}`, tasks[key] ?? 0);
  });
  setMetric("agents.total", agents.total ?? 0);
  setMetric("agents.currently_executing", agents.currently_executing ?? 0);
  $("#nav-agent-count").textContent = agents.total ?? 0;

  const total = Number(tasks.total) || 0;
  const rows = [
    ["In progress", Number(tasks.in_progress) || 0, "blue"],
    ["Pending", Number(tasks.pending) || 0, "amber"],
    ["Completed", Number(tasks.completed) || 0, "green"],
    ["Failed", Number(tasks.failed) || 0, "red"],
    ["Needs human", Number(tasks.needs_human) || 0, "amber"],
  ];
  $("#summary-bars").innerHTML = rows.map(([label, count, color]) => {
    const width = total ? Math.min(100, (count / total) * 100) : 0;
    return `<div class="summary-row"><div class="summary-row-top"><span><i class="status-dot ${color}-dot"></i>${label}</span><strong>${count}</strong></div><div class="bar-track"><span class="bar-fill ${color}" style="width:${width}%"></span></div></div>`;
  }).join("");
  $("#pulse-caption").textContent = agents.executing_agent_ids?.length
    ? `Observed active: ${agents.executing_agent_ids.join(", ")}`
    : "Derived from running execution records";
}

function renderAgents(agents) {
  $("#agent-grid").dataset.loaded = "true";
  $("#agent-section-count").textContent = `${agents.length} agents`;
  if (!agents.length) {
    $("#agent-grid").innerHTML = '<div class="empty-state agent-empty"><span class="empty-icon">✳</span><strong>No registered agents</strong><span>Registered agents will appear here.</span></div>';
    return;
  }
  const symbols = ["◈", "⌘", "✳"];
  $("#agent-grid").innerHTML = agents.map((agent, index) => {
    const state = agent.current_status ?? "unknown";
    const tasks = agent.current_tasks ?? [];
    const activeTask = agent.current_task;
    const currentTaskMarkup = activeTask
      ? `<span class="task-link">#${escapeHtml(activeTask.id)} · ${escapeHtml(activeTask.title || "Untitled task")}</span>`
      : tasks.length > 1
        ? `<span class="muted-value">${tasks.length} active tasks</span>`
        : '<span class="muted-value">No active task</span>';
    const last = agent.last_execution;
    return `<article class="agent-card"><div class="agent-card-top"><div class="agent-avatar avatar-${index % 3}">${symbols[index % 3]}</div><span class="status-pill ${statusClass(state)}"><i></i>${escapeHtml(state)}</span></div><div class="agent-identity"><h3>${escapeHtml(agent.name || agent.agent_id)}</h3><span class="agent-id">${escapeHtml(agent.agent_id)}</span></div><div class="agent-meta"><div class="meta-row"><span>Current task</span>${currentTaskMarkup}</div><div class="meta-row"><span>Last execution</span><strong>${last ? escapeHtml(formatDate(last.started_at)) : "—"}</strong></div><div class="meta-row"><span>Last status</span>${agent.last_execution_status ? `<span class="mini-status ${statusClass(agent.last_execution_status)}">${escapeHtml(agent.last_execution_status.replace("_", " "))}</span>` : '<span class="muted-value">No history</span>'}</div></div><div class="agent-card-foot"><span>Registry: ${escapeHtml(agent.persisted_status || "—")}</span><span class="derived-label">Derived status</span></div></article>`;
  }).join("");
  $("#agent-pips").innerHTML = agents.map((agent) =>
    `<span class="${agent.current_status === "executing" ? "active" : ""}" title="${escapeHtml(agent.name || agent.agent_id)}"></span>`
  ).join("");
}

function pytestBadge(sandbox) {
  if (!sandbox || !sandbox.status) return "";
  const tone = { passed: "completed", failed: "failed", error: "failed" }[sandbox.status] ?? "pending";
  const title = sandbox.summary ? ` title="${escapeHtml(sandbox.summary)}"` : "";
  return `<span class="mini-status pytest-badge ${tone}"${title}>pytest ${escapeHtml(sandbox.status.replace("_", " "))}</span>`;
}

function renderActivity(data) {
  $("#activity-body").dataset.loaded = "true";
  const items = data.items ?? [];
  activityHasMore = Boolean(data.has_more);
  const start = items.length ? data.offset + 1 : 0;
  const end = data.offset + items.length;
  $("#activity-page-label").textContent = items.length
    ? `Showing ${start}–${end}`
    : "No activity";
  $("#prev-page").disabled = data.offset <= 0;
  $("#next-page").disabled = !activityHasMore;

  if (!items.length) {
    $("#activity-body").innerHTML = '<tr><td colspan="5"><div class="empty-state table-empty"><span class="empty-icon">⌁</span><strong>No executions yet</strong><span>Execution activity will appear here.</span></div></td></tr>';
    return;
  }
  $("#activity-body").innerHTML = items.map((item) => {
    const status = item.status ?? "unknown";
    const taskLabel = item.task_id == null ? "Unlinked task" : `Task #${item.task_id}`;
    return `<tr><td><div class="activity-agent"><span class="table-agent-mark">✳</span><div><strong>${escapeHtml(item.agent_id || "Unknown agent")}</strong><small>Execution ${escapeHtml(item.id ?? "—")}</small></div></div></td><td><span class="task-reference">${escapeHtml(taskLabel)}</span></td><td><span class="status-pill table-status ${statusClass(status)}"><i></i>${escapeHtml(status.replace("_", " "))}</span>${pytestBadge(item.sandbox_tests)}</td><td><span class="time-cell">${escapeHtml(formatDate(item.started_at))}</span></td><td><span class="duration-cell">${escapeHtml(formatDuration(item.duration_seconds))}</span></td></tr>`;
  }).join("");
}

async function loadDashboard({ keepPage = true, quiet = false } = {}) {
  if (isRefreshing) return;
  isRefreshing = true;
  if (!keepPage) activityOffset = 0;
  const button = $("#refresh-button");
  button.disabled = true;
  button.classList.add("is-loading");
  try {
    const snapshot = await dashboardApi.monitoring(ACTIVITY_PAGE_SIZE, activityOffset);
    renderOverview(snapshot.overview);
    renderAgents(snapshot.agents);
    renderActivity(snapshot.activity);
    $("#agents-error").classList.add("hidden");
    $("#activity-error").classList.add("hidden");
    $("#dashboard-error").classList.add("hidden");
    $("#connection-dot").classList.add("connected");
    $("#connection-label").textContent = "Office connected";
    $("#updated-label").textContent = `Updated ${new Intl.DateTimeFormat("en", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date())}`;
  } catch (error) {
    $("#connection-dot").classList.remove("connected");
    $("#connection-label").textContent = "Connection unavailable";
    if (!quiet) showToast("Could not refresh dashboard data. Check the office API and retry.");
    $("#dashboard-error").classList.remove("hidden");
    $("#dashboard-error").querySelector("span").textContent =
      "Dashboard data could not be refreshed. Showing the latest available values.";
    if (!$("#agent-grid").dataset.loaded) {
      $("#agent-grid").innerHTML = '<div class="inline-error">Agent data is unavailable. Use Refresh to try again.</div>';
    }
    if (!$("#activity-body").dataset.loaded) {
      $("#activity-body").innerHTML = '<tr><td colspan="5"><div class="inline-error">Activity data is unavailable. Use Refresh to try again.</div></td></tr>';
    }
    console.error("Dashboard refresh failed", error);
  } finally {
    isRefreshing = false;
    button.disabled = false;
    button.classList.remove("is-loading");
  }
}

$("#refresh-button").addEventListener("click", () => loadDashboard({ quiet: false }));
$("#retry-button").addEventListener("click", () => loadDashboard({ quiet: false }));
$("#prev-page").addEventListener("click", () => {
  activityOffset = Math.max(0, activityOffset - ACTIVITY_PAGE_SIZE);
  loadDashboard({ quiet: true });
});
$("#next-page").addEventListener("click", () => {
  if (!activityHasMore) return;
  activityOffset += ACTIVITY_PAGE_SIZE;
  loadDashboard({ quiet: true });
});

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach((link) => link.classList.remove("active"));
    item.classList.add("active");
  });
});

loadDashboard({ quiet: true });
window.setInterval(() => {
  if (document.visibilityState === "visible") loadDashboard({ quiet: true });
}, REFRESH_INTERVAL_MS);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") loadDashboard({ quiet: true });
});
