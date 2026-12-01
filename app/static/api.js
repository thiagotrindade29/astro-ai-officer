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

export const dashboardApi = {
  overview: () => getJson("/dashboard/overview"),
  agents: () => getJson("/dashboard/agents"),
  activity: (limit = 8, offset = 0) =>
    getJson(`/dashboard/activity?limit=${limit}&offset=${offset}`),
  monitoring: (limit = 8, offset = 0) =>
    getJson(`/dashboard/monitoring?limit=${limit}&offset=${offset}`),
};
