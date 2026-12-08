import { dashboardApi, fetchWithToken, healthApi, setToken, tasksApi } from "./api.js";
import { matchesSearch } from "./task_search.js";

const ACTIVITY_PAGE_SIZE = 8;
const REFRESH_INTERVAL_MS = 5_000;
const TASKS_PAGE_SIZE = 10;
const TASK_FILTERS = {
  all: () => true,
  pending: (task) => task.status === "pending",
  in_progress: (task) => task.status === "in_progress",
  completed: (task) => task.status === "completed",
  failed: (task) => task.status === "failed",
  cancelled: (task) => task.status === "cancelled",
  needs_human: (task) => Boolean(task.needs_human_reason),
};
let taskFilter = "all";
let taskSearch = "";
let taskPage = 0;
let lastTasks = [];
const orchestrating = new Set();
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

function elapsedSince(startedAt) {
  const started = Date.parse(startedAt);
  if (!Number.isFinite(started)) return "—";
  return formatDuration(Math.max(0, Math.floor((Date.now() - started) / 1000)));
}

function tickProgress() {
  document.querySelectorAll(".progress-elapsed").forEach((span) => {
    span.textContent = elapsedSince(span.dataset.started);
  });
}

function statusClass(status) {
  const known = ["completed", "failed", "running", "executing", "pending", "idle", "in_progress", "cancelled"];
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

function taskActions(task) {
  const id = escapeHtml(task.id);
  if (task.waiting_for_ai && task.status === "pending") {
    const since = task.waiting_for_ai.since;
    const what = task.waiting_for_ai.status === "model_missing" ? "Ollama model" : "Ollama";
    return `<span class="muted-value task-progress"><span class="spinner"></span> Waiting for ${what} · <span class="progress-elapsed" data-started="${escapeHtml(since)}">${escapeHtml(elapsedSince(since))}</span></span><button class="task-action cancel" type="button" data-action="cancel" data-task="${id}">Cancel</button>`;
  }
  if (task.queue_position && task.status === "pending") {
    return `<span class="muted-value"><span class="spinner"></span> Queued · #${escapeHtml(task.queue_position)}</span><button class="task-action cancel" type="button" data-action="cancel" data-task="${id}">Cancel</button>`;
  }
  if (task.status === "in_progress" && task.progress) {
    const { agent_id: agent, step, total_steps: total, started_at: started } = task.progress;
    const stepLabel = step && total ? ` (${escapeHtml(step)}/${escapeHtml(total)})` : "";
    const what = task.progress.phase === "pytest" ? "pytest" : escapeHtml(agent);
    return `<span class="muted-value task-progress"><span class="spinner"></span> Orchestrating · ${what}${stepLabel} · <span class="progress-elapsed" data-started="${escapeHtml(started)}">${escapeHtml(elapsedSince(started))}</span></span>`;
  }
  if (orchestrating.has(task.id) || task.status === "in_progress") {
    return '<span class="muted-value"><span class="spinner"></span> Orchestrating…</span>';
  }
  const buttons = [];
  if (task.status === "pending") {
    buttons.push(`<button class="task-action" type="button" data-action="orchestrate" data-task="${id}">Orchestrate</button>`);
  }
  if (task.needs_human_reason) {
    buttons.push(`<button class="task-action approve" type="button" data-action="approve" data-task="${id}">Approve</button>`);
    buttons.push(`<button class="task-action reopen" type="button" data-action="reopen" data-task="${id}">Reopen</button>`);
  }
  if (task.status === "failed" && !task.needs_human_reason) {
    buttons.push(`<button class="task-action retry" type="button" data-action="retry" data-task="${id}">Retry</button>`);
  }
  if (["pending", "failed"].includes(task.status)) {
    buttons.push(`<button class="task-action cancel" type="button" data-action="cancel" data-task="${id}">Cancel</button>`);
  }
  buttons.push(`<button class="task-action details" type="button" data-action="details" data-task="${id}">Details</button>`);
  return buttons.join("");
}

let lastTasksSignature = "";

function updateFilterCounts(tasks) {
  document.querySelectorAll("#task-filter option").forEach((option) => {
    const label = option.textContent.replace(/ \(\d+\)$/, "");
    option.textContent = `${label} (${tasks.filter(TASK_FILTERS[option.value]).length})`;
  });
}

function renderTasks(tasks) {
  lastTasks = tasks;
  const searched = tasks.filter((task) => matchesSearch(task, taskSearch));
  const filtered = searched.filter(TASK_FILTERS[taskFilter] || TASK_FILTERS.all);
  const lastPage = Math.max(0, Math.ceil(filtered.length / TASKS_PAGE_SIZE) - 1);
  taskPage = Math.min(taskPage, lastPage);
  const start = taskPage * TASKS_PAGE_SIZE;
  const shown = filtered.slice(start, start + TASKS_PAGE_SIZE);
  // Re-render only on change, so buttons are not replaced under the user's click.
  const signature = JSON.stringify([tasks, taskFilter, taskSearch, taskPage, [...orchestrating]]);
  if (signature === lastTasksSignature && $("#tasks-body").dataset.loaded) return;
  lastTasksSignature = signature;
  $("#tasks-body").dataset.loaded = "true";
  $("#task-section-count").textContent = `${tasks.length} tasks`;
  $("#nav-task-count").textContent = tasks.length;
  updateFilterCounts(searched);
  $("#tasks-page-label").textContent = filtered.length
    ? `Showing ${start + 1}–${start + shown.length} of ${filtered.length}`
    : "No tasks";
  $("#tasks-prev-page").disabled = taskPage === 0;
  $("#tasks-next-page").disabled = taskPage >= lastPage;
  if (!shown.length) {
    const message = taskSearch.trim() && tasks.length
      ? "<strong>No tasks match your search</strong><span>Try other words or press Esc to clear.</span>"
      : tasks.length
      ? "<strong>No tasks with this status</strong><span>Choose another filter.</span>"
      : "<strong>No tasks yet</strong><span>Create a task above to start.</span>";
    $("#tasks-body").innerHTML = `<tr><td colspan="4"><div class="empty-state table-empty"><span class="empty-icon">☰</span>${message}</div></td></tr>`;
    return;
  }
  $("#tasks-body").innerHTML = shown.map((task) => {
    const status = orchestrating.has(task.id) ? "in_progress" : (task.status ?? "unknown");
    const flag = task.needs_human_reason
      ? `<span class="mini-status needs-human-badge" title="${escapeHtml(task.needs_human_reason)}">Needs human · ${escapeHtml(task.needs_human_reason)}</span>`
      : task.human_review
        ? `<span class="mini-status review-badge">Human review: ${escapeHtml(task.human_review)}</span>`
        : "";
    return `<tr><td><span class="task-reference">#${escapeHtml(task.id)}</span></td><td><div class="task-cell"><strong>${escapeHtml(task.title)}</strong><small>${escapeHtml(task.description)}</small></div></td><td><span class="status-pill table-status ${statusClass(status)}"><i></i>${escapeHtml(status.replace("_", " "))}</span>${modelBadge(task)}${flag}</td><td><div class="task-actions">${taskActions(task)}</div></td></tr>`;
  }).join("");
}

function announceFinished(tasks) {
  // Background runs end on the server: tell the user when a queued task leaves the queue.
  tasks.forEach((task) => {
    if (!orchestrating.has(task.id) || ["pending", "in_progress"].includes(task.status)) return;
    orchestrating.delete(task.id);
    if (task.status === "cancelled") return;
    if (task.needs_human_reason) {
      showToast(`Task #${task.id} completed and needs human review: ${task.needs_human_reason}`);
    } else {
      showToast(`Task #${task.id} ${task.status === "failed" ? "failed" : "completed"}.`);
    }
  });
}

async function loadTasks() {
  try {
    const tasks = await tasksApi.list();
    announceFinished(tasks);
    renderTasks(tasks);
  } catch (error) {
    if (!$("#tasks-body").dataset.loaded) {
      $("#tasks-body").innerHTML = '<tr><td colspan="4"><div class="inline-error">Tasks are unavailable. Use Refresh to try again.</div></td></tr>';
    }
    console.error("Tasks refresh failed", error);
  }
}

async function orchestrateTask(taskId, { retry = false } = {}) {
  orchestrating.add(taskId);
  await loadTasks();
  try {
    const queued = await (retry ? tasksApi.retry(taskId) : tasksApi.orchestrate(taskId));
    const busy = queued.queue_position > 1
      || lastTasks.some((task) => task.status === "in_progress" && task.id !== taskId);
    showToast(busy
      ? `Task #${taskId} queued (#${queued.queue_position}). It runs when the current orchestration finishes.`
      : `Task #${taskId}: orchestration queued. The panel updates when it finishes.`);
  } catch (error) {
    orchestrating.delete(taskId);
    showToast(`Task #${taskId} could not start: ${error.message}`);
  }
  loadDashboard({ quiet: true });
}

async function cancelTask(taskId) {
  const note = window.prompt(`Cancel task #${taskId}? Its history is kept. Optional note:`, "");
  if (note === null) {
    loadDashboard({ quiet: true });
    return;
  }
  try {
    await tasksApi.cancel(taskId, note.trim().slice(0, 500));
    orchestrating.delete(taskId);
    showToast(`Task #${taskId} cancelled.`);
  } catch (error) {
    showToast(`Cancel failed: ${error.message}`);
  }
  lastTasksSignature = "";
  loadDashboard({ quiet: true });
}

async function reviewTask(taskId, action) {
  const label = action === "approve" ? "Approve" : "Reopen";
  const note = window.prompt(`${label} task #${taskId}. Optional note:`, "");
  if (note === null) return;
  try {
    await tasksApi.review(taskId, action, note.trim().slice(0, 500));
    showToast(action === "approve"
      ? `Task #${taskId} approved.`
      : `Task #${taskId} reopened. Use Orchestrate to run it again.`);
  } catch (error) {
    showToast(`Review failed: ${error.message}`);
  }
  loadDashboard({ quiet: true });
  if ($("#task-detail").open && Number($("#task-detail").dataset.task) === taskId) {
    openTaskDetail(taskId);
  }
}

function detailBlock(label, text) {
  if (!text) return "";
  return `<details class="detail-text"><summary>${escapeHtml(label)}</summary><pre>${escapeHtml(text)}</pre></details>`;
}

function executionCard(execution, isCorrection) {
  const status = execution.status ?? "unknown";
  const sandbox = execution.sandbox_status
    ? { status: execution.sandbox_status, summary: execution.sandbox_summary }
    : null;
  const failure = execution.failure_code
    ? `<p class="detail-failure">${escapeHtml(execution.failure_category || "failure")} · ${escapeHtml(execution.failure_code)}${execution.error ? ` · ${escapeHtml(execution.error)}` : ""}</p>`
    : "";
  const role = isCorrection ? '<span class="mini-status review-badge">correção</span>' : "";
  const pytest = sandbox
    ? `<p class="detail-meta">pytest: ${escapeHtml(sandbox.status)}${sandbox.summary ? ` (${escapeHtml(sandbox.summary)})` : ""}</p>`
    : "";
  return `<article class="detail-execution"><header><strong>${escapeHtml(execution.agent_id)}</strong> <small>#${escapeHtml(execution.id)}</small> ${role}<span class="status-pill table-status ${statusClass(status)}"><i></i>${escapeHtml(status.replace("_", " "))}</span>${pytestBadge(sandbox)}</header><p class="detail-meta">${escapeHtml(formatDate(execution.started_at))} → ${escapeHtml(formatDate(execution.finished_at))}${execution.model ? ` · ${escapeHtml(execution.model)}` : ""}</p>${pytest}${failure}${detailBlock("Saída do pytest", execution.sandbox_output)}${detailBlock(execution.agent_id === "software_engineer" ? "Código / resposta" : "Resposta", execution.output)}</article>`;
}

function renderExecutions(executions) {
  if (!executions.length) return '<p class="muted-value">No executions yet.</p>';
  const plans = new Map();
  [...executions].sort((a, b) => Number(a.id) - Number(b.id)).forEach((execution) => {
    const key = execution.plan_id ?? "none";
    if (!plans.has(key)) plans.set(key, []);
    plans.get(key).push(execution);
  });
  return [...plans.entries()].reverse().map(([planId, items], index) => {
    const seen = new Set();
    const cards = items.map((execution) => {
      const isCorrection = execution.agent_id === "software_engineer" && seen.has("software_engineer");
      seen.add(execution.agent_id);
      return executionCard(execution, isCorrection);
    }).join("");
    const label = planId === "none" ? "Without plan" : `Plan #${escapeHtml(planId)}${index === 0 ? " (latest)" : ""}`;
    return `<section class="detail-plan"><h4>${label}</h4>${cards}</section>`;
  }).join("");
}

let detailTask = null;
let detailCode = null;

// S6-29: the code the task produced, ready to copy or download.
function renderFinalCode(code, taskId) {
  if (!code) return "";
  const id = escapeHtml(taskId);
  const pytest = code.pytest
    ? `pytest ${escapeHtml(code.pytest.status)}${code.pytest.summary ? ` (${escapeHtml(code.pytest.summary)})` : ""}`
    : "no pytest result";
  const meta = [escapeHtml(code.filename), pytest, code.model ? escapeHtml(code.model) : null,
    `execution #${escapeHtml(code.execution_id)}`].filter(Boolean).join(" · ");
  return `<h3>Final code</h3><p class="detail-meta">${meta}</p><pre class="final-code">${escapeHtml(code.code)}</pre><div class="task-actions detail-actions"><button class="task-action" type="button" data-action="code-copy" data-task="${id}">Copy</button><button class="task-action" type="button" data-action="code-download" data-task="${id}">Download ${escapeHtml(code.filename)}</button></div>`;
}

async function copyFinalCode() {
  if (!detailCode) return;
  try {
    await navigator.clipboard.writeText(detailCode.code);
  } catch {
    const area = document.createElement("textarea");
    area.value = detailCode.code;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  showToast(`Code of task #${detailCode.task_id} copied.`);
}

function downloadFinalCode() {
  if (!detailCode) return;
  const url = URL.createObjectURL(new Blob([detailCode.code], { type: "text/plain" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = detailCode.filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// S6-27: the task, its original and its copies side by side (latest run of each).
function renderCompare(family, currentId) {
  const tasks = family?.tasks || [];
  if (tasks.length < 2) return "";
  const pytest = (run) => {
    if (!run?.pytest_first) return "—";
    return run.pytest_first === run.pytest_final
      ? escapeHtml(run.pytest_first)
      : `${escapeHtml(run.pytest_first)} → ${escapeHtml(run.pytest_final)}`;
  };
  const rows = tasks.map((item) => {
    const run = item.last_run;
    const model = run?.model || item.model || "default";
    const current = item.id === currentId;
    return `<tr class="compare-row${current ? " current" : ""}" data-task="${escapeHtml(item.id)}" tabindex="0" title="Open task #${escapeHtml(item.id)}"><td>#${escapeHtml(item.id)}${item.duplicated_from ? "" : " <small>original</small>"}</td><td>${escapeHtml(model)}</td><td><span class="status-pill table-status ${statusClass(item.status)}"><i></i>${escapeHtml(String(item.status).replace("_", " "))}</span></td><td>${pytest(run)}</td><td>${escapeHtml(formatDuration(run?.seconds))}</td><td>${escapeHtml(item.runs)}</td></tr>`;
  }).join("");
  return `<h3>Compare</h3><div class="table-wrap compare-table"><table><thead><tr><th>Task</th><th>Model</th><th>Status</th><th>Pytest (first → end)</th><th>Last run</th><th>Runs</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function showEditForm(taskId) {
  if (!detailTask || detailTask.id !== taskId) return;
  const description = $("#task-detail-body .detail-description");
  if (!description || $("#task-edit-form")) return;
  description.outerHTML = `<form class="task-form task-edit-form" id="task-edit-form" data-task="${escapeHtml(taskId)}"><label>Title<input name="title" required minlength="3" maxlength="200" value="${escapeHtml(detailTask.title)}"></label><label>Description<textarea name="description" required minlength="3" maxlength="5000" rows="4">${escapeHtml(detailTask.description)}</textarea></label>${aiHealth?.provider === "ollama" ? `<span class="task-model-field"><label>Model<select name="model">${modelOptions(detailTask.model)}</select></label></span>` : ""}<div class="task-actions"><button class="task-action" type="submit">Save</button><button class="task-action cancel" type="button" data-action="edit-cancel" data-task="${escapeHtml(taskId)}">Cancel</button></div></form>`;
  $("#task-edit-form textarea").focus();
}

// S6-26: copy of the task (same text), e.g. to run it with another model.
function showDuplicateForm(taskId) {
  if (!detailTask || detailTask.id !== taskId || $("#task-duplicate-form")) return;
  const actions = $("#task-detail-body .detail-actions");
  if (!actions) return;
  const model = aiHealth?.provider === "ollama"
    ? `<span class="task-model-field"><label>Model of the copy<select name="model">${modelOptions(detailTask.model)}</select></label></span>`
    : "";
  actions.insertAdjacentHTML("afterend", `<form class="task-form task-edit-form" id="task-duplicate-form" data-task="${escapeHtml(taskId)}">${model}<label class="duplicate-run"><input type="checkbox" name="orchestrate" checked> Orchestrate the copy now</label><div class="task-actions"><button class="task-action" type="submit">Create copy</button><button class="task-action cancel" type="button" data-action="edit-cancel" data-task="${escapeHtml(taskId)}">Cancel</button></div></form>`);
  $("#task-duplicate-form button[type=submit]").focus();
}

async function duplicateTask(form) {
  const taskId = Number(form.dataset.task);
  const model = form.elements.model;
  form.querySelectorAll("button").forEach((button) => { button.disabled = true; });
  try {
    const run = form.elements.orchestrate.checked;
    const copy = await tasksApi.duplicate(taskId, model ? model.value : undefined, run);
    if (run) orchestrating.add(copy.id); // announced when it finishes, like Orchestrate
    showToast(run
      ? `Task #${copy.id} created (copy of #${taskId}) and queued (#${copy.queue_position}).`
      : `Task #${copy.id} created (copy of #${taskId}). Use Orchestrate to run it.`);
    lastTasksSignature = "";
    loadDashboard({ quiet: true });
    openTaskDetail(copy.id);
  } catch (error) {
    showToast(`Duplicate failed: ${error.message}`);
    form.querySelectorAll("button").forEach((button) => { button.disabled = false; });
  }
}

async function downloadReport(taskId) {
  // fetch (not a plain link) so the API token goes in the header, never in the URL.
  try {
    const response = await fetchWithToken(`/tasks/${taskId}/report`);
    if (!response.ok) throw new Error(`Request failed (${response.status})`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = `task_${taskId}.md`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    showToast(`Report failed: ${error.message}`);
  }
}

let tokenDialogDismissed = false;

function askForToken({ hadToken }) {
  const dialog = $("#token-dialog");
  // Closed with Esc: do not reopen on every 5 s refresh; the Refresh button asks again.
  if (dialog.open || tokenDialogDismissed) return;
  $("#token-dialog-message").textContent = hadToken
    ? "The saved token was rejected. Enter the current ASTRO_API_TOKEN."
    : "This office asks for a token (ASTRO_API_TOKEN). It stays in this browser.";
  $("#token-input").value = "";
  dialog.showModal();
}

window.addEventListener("astro-auth-required", (event) => askForToken(event.detail || {}));
$("#token-dialog").addEventListener("cancel", () => { tokenDialogDismissed = true; });
$("#refresh-button").addEventListener("click", () => { tokenDialogDismissed = false; });
$("#token-form").addEventListener("submit", () => {
  setToken($("#token-input").value.trim());
  lastTasksSignature = "";
  loadDashboard({ quiet: true });
});
$("#token-forget").addEventListener("click", () => {
  setToken("");
  $("#token-dialog").close();
  showToast("Token forgotten in this browser.");
  loadDashboard({ quiet: true });
});

async function saveTaskEdit(form) {
  const taskId = Number(form.dataset.task);
  const title = form.elements.title.value.trim();
  const description = form.elements.description.value.trim();
  const fields = {};
  if (title !== detailTask?.title) fields.title = title;
  if (description !== detailTask?.description) fields.description = description;
  const model = form.elements.model;
  if (model && model.value !== (detailTask?.model || "")) fields.model = model.value;
  if (!Object.keys(fields).length) {
    openTaskDetail(taskId);
    return;
  }
  form.querySelectorAll("button").forEach((button) => { button.disabled = true; });
  try {
    await tasksApi.edit(taskId, fields);
    showToast(`Task #${taskId} updated.`);
  } catch (error) {
    showToast(`Edit failed: ${error.message}`);
  }
  lastTasksSignature = "";
  loadDashboard({ quiet: true });
  openTaskDetail(taskId);
}

async function openTaskDetail(taskId) {
  const dialog = $("#task-detail");
  dialog.dataset.task = String(taskId);
  $("#task-detail-body").innerHTML = '<div class="table-loading"><span class="spinner"></span>Loading task…</div>';
  if (!dialog.open) dialog.showModal();
  try {
    const [task, plan, executions, family, code] = await Promise.all([
      tasksApi.get(taskId),
      tasksApi.plan(taskId).catch(() => null),
      tasksApi.executions(taskId).catch(() => []),
      tasksApi.compare(taskId).catch(() => null),
      tasksApi.code(taskId).catch(() => null),
    ]);
    detailCode = code?.code ? code : null;
    if (Number(dialog.dataset.task) !== taskId) return;
    $("#task-detail-title").textContent = `#${task.id} ${task.title}`;
    const flag = task.needs_human_reason
      ? `<p class="mini-status needs-human-badge">Needs human · ${escapeHtml(task.needs_human_reason)}</p>`
      : "";
    const review = task.human_review
      ? `<p class="detail-meta">Human review: ${escapeHtml(task.human_review)} · ${escapeHtml(formatDate(task.human_reviewed_at))}${task.human_review_note ? ` · “${escapeHtml(task.human_review_note)}”` : ""}</p>`
      : "";
    const id = escapeHtml(task.id);
    const buttons = [];
    if (task.needs_human_reason) {
      buttons.push(`<button class="task-action approve" type="button" data-action="approve" data-task="${id}">Approve</button>`);
      buttons.push(`<button class="task-action reopen" type="button" data-action="reopen" data-task="${id}">Reopen</button>`);
    } else if (task.status === "failed") {
      buttons.push(`<button class="task-action retry" type="button" data-action="retry" data-task="${id}">Retry</button>`);
    }
    if (["pending", "failed"].includes(task.status)) {
      buttons.push(`<button class="task-action edit" type="button" data-action="edit" data-task="${id}">Edit</button>`);
    }
    buttons.push(`<button class="task-action duplicate" type="button" data-action="duplicate" data-task="${id}">Duplicate</button>`);
    buttons.push(`<button class="task-action report" type="button" data-action="report" data-task="${id}">Download report</button>`);
    const actions = `<div class="task-actions detail-actions">${buttons.join("")}</div>`;
    detailTask = task;
    const planHtml = plan
      ? `<p class="detail-meta">Plan #${escapeHtml(plan.plan_id)} · ${escapeHtml(plan.status)} · ${(plan.execution_order || []).map(escapeHtml).join(" → ")}</p>`
      : '<p class="detail-meta">No plan yet.</p>';
    $("#task-detail-body").innerHTML = `<p class="detail-description">${escapeHtml(task.description)}</p><p><span class="status-pill table-status ${statusClass(task.status)}"><i></i>${escapeHtml(String(task.status).replace("_", " "))}</span>${modelBadge(task)}</p>${task.duplicated_from ? `<p class="detail-meta">Copy of #${escapeHtml(task.duplicated_from)}</p>` : ""}${flag}${review}${actions}${renderFinalCode(detailCode, task.id)}${renderCompare(family, task.id)}<h3>Plan</h3>${planHtml}<h3>Executions</h3>${renderExecutions(executions)}`;
  } catch (error) {
    $("#task-detail-body").innerHTML = `<div class="inline-error">Task details are unavailable: ${escapeHtml(error.message)}</div>`;
  }
}

const AI_LABELS = {
  ready: (health) => `${health.provider === "ollama" ? "Ollama" : health.provider} · ${health.model}`,
  offline: () => "Ollama offline",
  model_missing: (health) => `Model not installed · ${health.model}`,
  not_checked: (health) => `AI provider · ${health.provider}`,
};

let aiHealth = null;

function modelBadge(task) {
  return task.model ? `<span class="mini-status model-badge" title="Ollama model of this task">${escapeHtml(task.model)}</span>` : "";
}

// Options for a task's model: Default (OLLAMA_MODEL) plus the installed models (S6-25).
function modelOptions(selected) {
  const installed = aiHealth?.models || [];
  const names = selected && !installed.includes(selected) ? [selected, ...installed] : installed;
  const label = (name) => installed.includes(name) ? name : `${name} (not installed)`;
  return [`<option value="">Default${aiHealth?.model ? ` (${escapeHtml(aiHealth.model)})` : ""}</option>`,
    ...names.map((name) => `<option value="${escapeHtml(name)}"${name === selected ? " selected" : ""}>${escapeHtml(label(name))}</option>`)].join("");
}

function updateModelSelect() {
  const select = $("#task-model");
  $("#task-model-field").hidden = aiHealth?.provider !== "ollama";
  if (document.activeElement === select) return;
  const options = modelOptions(select.value || null);
  if (select.dataset.options !== options) {
    select.innerHTML = options;
    select.dataset.options = options;
  }
}

async function loadAiHealth() {
  try {
    const health = await healthApi.ai();
    aiHealth = health;
    updateModelSelect();
    const label = (AI_LABELS[health.status] || AI_LABELS.not_checked)(health);
    $("#ai-label").textContent = label;
    $("#ai-state").title = health.message || "";
    $("#ai-dot").classList.toggle("connected", health.status === "ready");
    $("#ai-dot").classList.toggle("problem", ["offline", "model_missing"].includes(health.status));
  } catch {
    $("#ai-label").textContent = "AI provider unknown";
    $("#ai-state").title = "";
    $("#ai-dot").classList.remove("connected");
    $("#ai-dot").classList.add("problem");
  }
}

const SANDBOX_LABELS = { ready: "Sandbox · pytest", offline: "Sandbox offline", disabled: "Sandbox disabled" };

function ageLabel(seconds) {
  if (seconds == null) return "";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

// S6-30: is the daily database backup up to date?
async function loadBackupHealth() {
  let health = null;
  try {
    health = await healthApi.backup();
  } catch {
    // shown as unknown below
  }
  const status = health?.status;
  const labels = {
    ok: () => `Backup · ${ageLabel(health.last.age_seconds)}`,
    stale: () => `Backup old · ${ageLabel(health.last.age_seconds)}`,
    none: () => "No backup yet",
    disabled: () => "Backup disabled",
  };
  $("#backup-label").textContent = (labels[status] || (() => "Backup unknown"))();
  $("#backup-state").title = health?.last
    ? `${health.last.file} · ${health.count} of ${health.keep} kept. Click to back up now.`
    : "Click to back up now.";
  $("#backup-dot").classList.toggle("connected", status === "ok");
  $("#backup-dot").classList.toggle("problem", ["stale", "none"].includes(status) || !health);
}

async function backupNow() {
  if (!window.confirm("Back up the office database now?")) return;
  const button = $("#backup-state");
  button.disabled = true;
  try {
    const copy = await healthApi.backupNow();
    showToast(`Backup saved: ${copy.file}.`);
  } catch (error) {
    showToast(`Backup failed: ${error.message}`);
  }
  button.disabled = false;
  loadBackupHealth();
}

async function loadSandboxHealth() {
  let health = { status: "offline", message: "Sandbox status is unavailable." };
  try {
    health = await healthApi.sandbox();
  } catch {
    // keep the offline default
  }
  $("#sandbox-label").textContent = SANDBOX_LABELS[health.status] || "Sandbox unknown";
  $("#sandbox-state").title = health.message || "";
  $("#sandbox-dot").classList.toggle("connected", health.status === "ready");
  $("#sandbox-dot").classList.toggle("problem", health.status === "offline");
}

function percent(rate) {
  return rate == null ? "—" : `${Math.round(rate * 100)}%`;
}

async function loadQuality() {
  try {
    const quality = await dashboardApi.quality(30);
    const pytest = quality.pytest;
    $("#quality-first-try").textContent = percent(pytest.first_try_rate);
    $("#quality-first-try-count").textContent = `${pytest.passed_first_try} of ${pytest.runs} runs with pytest`;
    $("#quality-final").textContent = percent(pytest.final_pass_rate);
    $("#quality-final-count").textContent = `+${pytest.passed_after_correction} fixed by correction · ${pytest.not_passed} not passed`;
    $("#quality-success").textContent = percent(quality.success_rate);
    $("#quality-success-count").textContent = `${quality.completed} completed · ${quality.failed} failed`;
    $("#quality-duration").textContent = formatDuration(quality.average_run_seconds);
    $("#quality-runs").textContent = `${quality.runs} runs in ${quality.days} days`;
    const models = quality.by_model || [];
    $("#quality-models-body").innerHTML = models.length
      ? models.map((item) => `<tr><td>${escapeHtml(item.model || "unknown (before S6-24)")}</td><td>${escapeHtml(item.runs)}</td><td>${percent(item.pytest.first_try_rate)} <small>(${escapeHtml(item.pytest.passed_first_try)}/${escapeHtml(item.pytest.runs)})</small></td><td>${percent(item.pytest.final_pass_rate)}</td><td>${percent(item.success_rate)}</td><td>${escapeHtml(formatDuration(item.average_run_seconds))}</td></tr>`).join("")
      : '<tr><td colspan="6">No runs in this period.</td></tr>';
  } catch {
    // keep the last values; the dashboard error banner already reports refresh problems
  }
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
    await loadTasks();
    loadAiHealth();
    loadSandboxHealth();
    loadBackupHealth();
    loadQuality();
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

$("#task-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const title = $("#task-title").value.trim();
  const description = $("#task-description").value.trim();
  if (title.length < 3 || description.length < 3) {
    showToast("Title and description need at least 3 characters.");
    return;
  }
  const submit = $("#task-submit");
  submit.disabled = true;
  try {
    const model = $("#task-model").value;
    const task = await tasksApi.create(title, description, model);
    event.target.reset();
    $("#task-model").value = model; // keep the choice for the next task (A/B runs)
    showToast(`Task #${task.id} created. Use Orchestrate to run it.`);
    loadDashboard({ quiet: true });
  } catch (error) {
    showToast(`Could not create task: ${error.message}`);
  } finally {
    submit.disabled = false;
  }
});
function handleTaskAction(event) {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const taskId = Number(button.dataset.task);
  if (!Number.isInteger(taskId)) return;
  if (button.dataset.action === "details" || button.dataset.action === "edit-cancel") {
    openTaskDetail(taskId);
    return;
  }
  if (button.dataset.action === "edit") {
    showEditForm(taskId);
    return;
  }
  if (button.dataset.action === "report") {
    downloadReport(taskId);
    return;
  }
  if (button.dataset.action === "duplicate") {
    showDuplicateForm(taskId);
    return;
  }
  if (button.dataset.action === "code-copy") {
    copyFinalCode();
    return;
  }
  if (button.dataset.action === "code-download") {
    downloadFinalCode();
    return;
  }
  button.disabled = true;
  if (button.dataset.action === "orchestrate") orchestrateTask(taskId);
  else if (button.dataset.action === "retry") {
    orchestrateTask(taskId, { retry: true });
    if ($("#task-detail").open) $("#task-detail").close();
  }
  else if (button.dataset.action === "cancel") cancelTask(taskId);
  else reviewTask(taskId, button.dataset.action);
}
$("#tasks-body").addEventListener("click", handleTaskAction);
$("#task-detail-body").addEventListener("click", handleTaskAction);
function openCompareRow(event) {
  const row = event.target.closest(".compare-row");
  if (!row || row.classList.contains("current")) return;
  if (event.type === "keydown" && event.key !== "Enter") return;
  openTaskDetail(Number(row.dataset.task));
}
$("#task-detail-body").addEventListener("click", openCompareRow);
$("#task-detail-body").addEventListener("keydown", openCompareRow);
$("#task-detail-body").addEventListener("submit", (event) => {
  if (event.target.id === "task-duplicate-form") {
    event.preventDefault();
    duplicateTask(event.target);
    return;
  }
  if (event.target.id !== "task-edit-form") return;
  event.preventDefault();
  saveTaskEdit(event.target);
});
$("#task-detail-close").addEventListener("click", () => $("#task-detail").close());
$("#backup-state").addEventListener("click", backupNow);
$("#task-filter").addEventListener("change", (event) => {
  taskFilter = event.target.value;
  taskPage = 0;
  renderTasks(lastTasks);
});
$("#task-search").addEventListener("input", (event) => {
  taskSearch = event.target.value;
  taskPage = 0;
  renderTasks(lastTasks);
});
$("#task-search").addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !event.target.value) return;
  event.target.value = "";
  taskSearch = "";
  taskPage = 0;
  renderTasks(lastTasks);
});
$("#tasks-prev-page").addEventListener("click", () => {
  taskPage = Math.max(0, taskPage - 1);
  renderTasks(lastTasks);
});
$("#tasks-next-page").addEventListener("click", () => {
  taskPage += 1;
  renderTasks(lastTasks);
});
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
window.setInterval(tickProgress, 1000);
window.setInterval(() => {
  if (document.visibilityState === "visible") loadDashboard({ quiet: true });
}, REFRESH_INTERVAL_MS);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") loadDashboard({ quiet: true });
});
