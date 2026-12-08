const TOKEN_KEY = "astroApiToken";

export function getToken() {
  try {
    return window.localStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setToken(token) {
  try {
    if (token) window.localStorage.setItem(TOKEN_KEY, token);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    // storage blocked: the token lasts until the page reloads
  }
}

function authHeaders(headers) {
  const token = getToken();
  return token ? { ...headers, Authorization: `Bearer ${token}` } : headers;
}

function checkAuth(response) {
  if (response.status === 401) {
    window.dispatchEvent(new CustomEvent("astro-auth-required", { detail: { hadToken: !!getToken() } }));
  }
}

export async function fetchWithToken(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: authHeaders(options.headers || {}),
    credentials: "same-origin",
  });
  checkAuth(response);
  return response;
}

async function getJson(path) {
  const response = await fetchWithToken(path, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    const error = new Error(`Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function sendJson(method, path, body) {
  const response = await fetchWithToken(path, {
    method,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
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
  compare: (taskId) => getJson(`/tasks/${taskId}/compare`),
  code: (taskId) => getJson(`/tasks/${taskId}/code`),
  create: (title, description, model) =>
    sendJson("POST", "/tasks", model ? { title, description, model } : { title, description }),
  orchestrate: (taskId) => sendJson("POST", `/tasks/${taskId}/orchestrate?background=true`),
  edit: (taskId, fields) => sendJson("PATCH", `/tasks/${taskId}`, fields),
  duplicate: (taskId, model, orchestrate = false) =>
    sendJson("POST", `/tasks/${taskId}/duplicate${orchestrate ? "?orchestrate=true" : ""}`,
      model === undefined ? {} : { model }),
  retry: (taskId) => sendJson("POST", `/tasks/${taskId}/retry`),
  cancel: (taskId, note) =>
    sendJson("POST", `/tasks/${taskId}/cancel`, note ? { note } : {}),
  review: (taskId, action, note) =>
    sendJson("POST", `/tasks/${taskId}/review`, note ? { action, note } : { action }),
};

export const healthApi = {
  ai: () => getJson("/health/ai"),
  sandbox: () => getJson("/health/sandbox"),
  backup: () => getJson("/health/backup"),
  backupNow: () => sendJson("POST", "/backups"),
};

export const dashboardApi = {
  quality: (days = 30) => getJson(`/dashboard/quality?days=${days}`),
  overview: () => getJson("/dashboard/overview"),
  agents: () => getJson("/dashboard/agents"),
  activity: (limit = 8, offset = 0) =>
    getJson(`/dashboard/activity?limit=${limit}&offset=${offset}`),
  monitoring: (limit = 8, offset = 0) =>
    getJson(`/dashboard/monitoring?limit=${limit}&offset=${offset}`),
};
