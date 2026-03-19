const form = document.querySelector("#search-form");
const resultsRoot = document.querySelector("#search-results");
const recentErrorsRoot = document.querySelector("#recent-errors");
const resultsTitle = document.querySelector("#results-title");
const resultsMeta = document.querySelector("#results-meta");
const emptyStateTemplate = document.querySelector("#empty-state-template");
const refreshErrorsButton = document.querySelector("#refresh-errors");

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function readFilters() {
  const data = new FormData(form);
  return {
    q: (data.get("q") || "").trim(),
    hours: data.get("hours") || "168",
    pipeline: (data.get("pipeline") || "").trim(),
    branch: (data.get("branch") || "").trim(),
  };
}

function writeFilters(filters) {
  for (const [key, value] of Object.entries(filters)) {
    const input = form.elements.namedItem(key);
    if (input) {
      input.value = value || "";
    }
  }
}

function syncUrl(filters) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value) {
      params.set(key, value);
    }
  }
  const query = params.toString();
  history.replaceState({}, "", query ? `/?${query}` : "/");
}

function parseFiltersFromUrl() {
  const params = new URLSearchParams(window.location.search);
  return {
    q: params.get("q") || "",
    hours: params.get("hours") || "168",
    pipeline: params.get("pipeline") || "",
    branch: params.get("branch") || "",
  };
}

function renderEmpty(target) {
  target.replaceChildren(emptyStateTemplate.content.cloneNode(true));
}

function resultMarkup(item) {
  const buildLink = item.build_url
    ? `<a href="${escapeHtml(item.build_url)}" target="_blank" rel="noreferrer">Open build</a>`
    : "";
  const jobLink = item.job_url
    ? `<a href="${escapeHtml(item.job_url)}" target="_blank" rel="noreferrer">Open job</a>`
    : "";
  const highlights =
    item.highlight && item.highlight.length
      ? item.highlight.map((fragment) => `<p class="highlight">${fragment}</p>`).join("")
      : `<p class="preview">${escapeHtml(item.text_preview || "")}</p>`;

  return `
    <article class="result-card">
      <div class="card-meta">
        <span class="badge">${escapeHtml(item.pipeline_name || item.pipeline_slug || "unknown pipeline")}</span>
        <span class="muted">Build #${escapeHtml(item.build_number || "n/a")}</span>
        <span class="muted">${escapeHtml(item.job_label || "unknown job")}</span>
      </div>
      <h3>${escapeHtml(item.build_state || "unknown state")} on ${escapeHtml(item.branch || "unknown branch")}</h3>
      ${highlights}
      <div class="result-footer">
        <span>Lines ${escapeHtml(item.line_start)}-${escapeHtml(item.line_end)}</span>
        <span>${escapeHtml(item.observed_at || "")}</span>
        <span class="spacer"></span>
        ${buildLink}
        ${jobLink}
      </div>
    </article>
  `;
}

function recentErrorMarkup(item) {
  const buildLink = item.build_url
    ? `<a href="${escapeHtml(item.build_url)}" target="_blank" rel="noreferrer">Open build</a>`
    : "";
  const jobLink = item.job_url
    ? `<a href="${escapeHtml(item.job_url)}" target="_blank" rel="noreferrer">Open job</a>`
    : "";

  return `
    <article class="error-card ${escapeHtml(item.severity || "error")}">
      <div class="card-meta">
        <span class="badge">${escapeHtml(item.pipeline_name || "unknown pipeline")}</span>
        <span class="muted">${escapeHtml(item.count)} hits</span>
      </div>
      <h3>${escapeHtml(item.matched_line || "Error signature")}</h3>
      <pre>${escapeHtml(item.context || "")}</pre>
      <div class="result-footer">
        <span>${escapeHtml(item.observed_at || "")}</span>
        <span class="spacer"></span>
        ${buildLink}
        ${jobLink}
      </div>
    </article>
  `;
}

async function loadSearch() {
  const filters = readFilters();
  syncUrl(filters);
  resultsTitle.textContent = filters.q ? `Matches for "${filters.q}"` : "Latest indexed chunks";
  resultsMeta.textContent = "Searching…";

  const params = new URLSearchParams(filters);
  const response = await fetch(`/api/search?${params.toString()}`);
  if (!response.ok) {
    resultsMeta.textContent = `Search failed (${response.status})`;
    return;
  }

  const payload = await response.json();
  if (!payload.items || payload.items.length === 0) {
    resultsMeta.textContent = "0 matches";
    renderEmpty(resultsRoot);
    return;
  }

  resultsRoot.innerHTML = payload.items.map(resultMarkup).join("");
  resultsMeta.textContent = `${payload.total} matches`;
}

async function loadRecentErrors() {
  recentErrorsRoot.innerHTML = `<article class="empty-state"><h3>Loading</h3><p>Scanning recent indexed errors.</p></article>`;

  const hours = form.elements.namedItem("hours").value || "24";
  const response = await fetch(`/api/recent-errors?hours=${encodeURIComponent(hours)}`);
  if (!response.ok) {
    recentErrorsRoot.innerHTML = `<article class="empty-state"><h3>Request failed</h3><p>Status ${response.status}</p></article>`;
    return;
  }

  const payload = await response.json();
  if (!payload.items || payload.items.length === 0) {
    renderEmpty(recentErrorsRoot);
    return;
  }
  recentErrorsRoot.innerHTML = payload.items.map(recentErrorMarkup).join("");
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  await loadSearch();
});

refreshErrorsButton.addEventListener("click", async () => {
  await loadRecentErrors();
});

window.addEventListener("DOMContentLoaded", async () => {
  const filters = parseFiltersFromUrl();
  writeFilters(filters);
  await loadSearch();
  await loadRecentErrors();
});

