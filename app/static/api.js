async function getJson(path) {
  const response = await fetch(path, {
    headers: { Accept: "application/json" },
    credentials: "same-origin",
  });
  if (!response.ok) {
    throw new Error(`Request failed (${response.status})`);
  }
  return response.json();
}

async function sendJson(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === "string"
      ? detail
      : Array.isArray(detail)
        ? detail.map((item) => item.msg).join("; ")
        : detail?.message || `Request failed (${response.status})`;
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

export const tasksApi = {
  list: () => getJson("/tasks"),
  get: (taskId) => getJson(`/tasks/${taskId}`),
  plan: (taskId) => getJson(`/tasks/${taskId}/plan`),
  executions: (taskId) => getJson(`/tasks/${taskId}/executions`),
  create: (title, description) => sendJson("POST", "/tasks", { title, description }),
  orchestrate: (taskId) => sendJson("POST", `/tasks/${taskId}/orchestrate?background=true`),
  edit: (taskId, fields) => sendJson("PATCH", `/tasks/${taskId}`, fields),
  retry: (taskId) => sendJson("POST", `/tasks/${taskId}/retry`),
  cancel: (taskId, note) =>
    sendJson("POST", `/tasks/${taskId}/cancel`, note ? { note } : {}),
  review: (taskId, action, note) =>
    sendJson("POST", `/tasks/${taskId}/review`, note ? { action, note } : { action }),
};

export const healthApi = {
  ai: () => getJson("/health/ai"),
  sandbox: () => getJson("/health/sandbox"),
};

export const dashboardApi = {
  overview: () => getJson("/dashboard/overview"),
  agents: () => getJson("/dashboard/agents"),
  activity: (limit = 8, offset = 0) =>
    getJson(`/dashboard/activity?limit=${limit}&offset=${offset}`),
  monitoring: (limit = 8, offset = 0) =>
    getJson(`/dashboard/monitoring?limit=${limit}&offset=${offset}`),
};
