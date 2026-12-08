// Free-text task search for the panel: pure functions, no DOM (tested with node).

export function normalize(text) {
  return String(text ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

// Every word must match: "#12" (or "12" alone) is the task id; any other word must
// appear in the title or description, ignoring case and accents.
export function matchesSearch(task, query) {
  const terms = normalize(query).split(/\s+/).filter(Boolean);
  if (!terms.length) return true;
  const text = normalize(`${task.title} ${task.description}`);
  return terms.every((term) => {
    const id = term.match(/^#(\d+)$/);
    if (id) return String(task.id) === id[1];
    if (/^\d+$/.test(term) && String(task.id) === term) return true;
    return text.includes(term);
  });
}
