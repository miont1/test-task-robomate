"use strict";

const PAGE_SIZE = 20;
const API_KEY_STORAGE_KEY = "robomate_api_key";

const state = {
  offset: 0,
  total: 0,
  authRequired: false,
  searchTimer: null,
};

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeHttpUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl));
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch {
    return "#";
  }
  return "#";
}

function formatUtcDate(isoString) {
  if (!isoString) return "—";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return escapeHtml(isoString);
  return date.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

function getApiKey() {
  return sessionStorage.getItem(API_KEY_STORAGE_KEY) || "";
}

function setApiKey(key) {
  const trimmed = key.trim();
  if (trimmed) {
    sessionStorage.setItem(API_KEY_STORAGE_KEY, trimmed);
  } else {
    sessionStorage.removeItem(API_KEY_STORAGE_KEY);
  }
}

function showToast(message, variant = "info") {
  const container = document.getElementById("toast-container");
  const colors = {
    success: "bg-emerald-900 text-emerald-50 border-emerald-700",
    error: "bg-rose-900 text-rose-50 border-rose-700",
    info: "bg-slate-900 text-slate-50 border-slate-700",
  };
  const toast = document.createElement("div");
  toast.className = `px-4 py-3 rounded-xl border shadow-lg text-xs font-medium transition ${colors[variant] || colors.info}`;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, 4500);
}

async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const apiKey = getApiKey();
  if (apiKey) {
    headers.set("X-API-Key", apiKey);
  }
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, { ...options, headers });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const errData = await response.json();
      if (errData && errData.detail) detail = errData.detail;
    } catch {
      // Keep generic HTTP error text when body is not JSON.
    }
    if (response.status === 401) {
      openApiKeyModal();
    }
    throw new Error(detail);
  }
  return response.json();
}

function openApiKeyModal() {
  const modal = document.getElementById("api-key-modal");
  const input = document.getElementById("api-key-input");
  input.value = getApiKey();
  modal.classList.remove("hidden");
  input.focus();
}

function closeApiKeyModal() {
  document.getElementById("api-key-modal").classList.add("hidden");
}

function updateApiKeyButton() {
  const btn = document.getElementById("api-key-btn");
  const hasKey = Boolean(getApiKey());
  if (state.authRequired && !hasKey) {
    btn.className =
      "px-3 py-2 rounded-lg text-xs font-semibold bg-amber-500/20 hover:bg-amber-500/30 text-amber-200 border border-amber-400/50 transition";
    btn.textContent = "API Key Required";
  } else if (hasKey) {
    btn.className =
      "px-3 py-2 rounded-lg text-xs font-medium bg-emerald-500/20 hover:bg-emerald-500/30 text-emerald-200 border border-emerald-500/40 transition";
    btn.textContent = "API Key Set";
  } else {
    btn.className =
      "px-3 py-2 rounded-lg text-xs font-medium bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition";
    btn.textContent = "API Key";
  }
}

function renderHealth(health) {
  state.authRequired = Boolean(health.auth_required);
  updateApiKeyButton();

  const el = document.getElementById("health-badges");
  const dbOk = health.database === "ok";
  const schedOn = Boolean(health.scheduler_running);
  const notifiers = health.active_notifiers.length
    ? health.active_notifiers.join(", ")
    : "none";

  el.innerHTML = [
    `<span class="px-2.5 py-1 rounded-full border ${
      dbOk
        ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
        : "bg-rose-500/15 text-rose-300 border-rose-500/30"
    }">DB: ${escapeHtml(health.database)}</span>`,
    `<span class="px-2.5 py-1 rounded-full border ${
      schedOn
        ? "bg-sky-500/15 text-sky-300 border-sky-500/30"
        : "bg-slate-800 text-slate-300 border-slate-700"
    }">Scheduler: ${schedOn ? "on" : "off"}</span>`,
    `<span class="px-2.5 py-1 rounded-full bg-slate-800 text-slate-300 border border-slate-700">LLM: ${escapeHtml(
      health.llm_provider
    )}</span>`,
    `<span class="px-2.5 py-1 rounded-full bg-slate-800 text-slate-300 border border-slate-700">Alerts: ${escapeHtml(
      notifiers
    )}</span>`,
  ].join("");
}

function renderStats(stats) {
  document.getElementById("kpi-hot").textContent = String(stats.hot_leads);
  document.getElementById("kpi-qualified").textContent = String(stats.qualified_leads);

  const sourcesText = Object.entries(stats.by_source || {})
    .map(([src, count]) => `${src}: ${count}`)
    .join(" · ");
  document.getElementById("kpi-sources").textContent = sourcesText || "No qualified leads yet";

  const crm = stats.by_crm_status || {};
  document.getElementById("kpi-funnel").textContent = `${crm.new || 0} / ${crm.contacted || 0} / ${
    crm.rejected || 0
  }`;

  document.getElementById("kpi-filtered").textContent = String(stats.filtered_out_posts);
  document.getElementById("kpi-total-seen").textContent = `${stats.total_posts_seen} total posts deduplicated`;
}

function scoreBadgeHtml(lead) {
  if (lead.processing_status === "filtered_out") {
    return `<span class="px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-100 text-slate-600 border border-slate-200">Filtered Out</span>`;
  }
  if (lead.processing_status === "llm_error" || lead.score === null) {
    return `<span class="px-2.5 py-1 rounded-lg text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200">LLM Error</span>`;
  }
  const s = lead.score;
  let classes = "bg-slate-100 text-slate-700 border-slate-200";
  if (s >= 8) classes = "bg-emerald-50 text-emerald-700 border-emerald-200";
  else if (s === 7) classes = "bg-amber-50 text-amber-700 border-amber-200";
  else if (s >= 5) classes = "bg-sky-50 text-sky-700 border-sky-200";

  return `<span class="px-2.5 py-1 rounded-lg text-xs font-bold border ${classes}">${s}/10</span>`;
}

function statusButtonsHtml(lead) {
  const statuses = [
    { key: "new", label: "New", active: "bg-indigo-600 text-white border-indigo-600" },
    { key: "contacted", label: "Contacted", active: "bg-emerald-600 text-white border-emerald-600" },
    { key: "rejected", label: "Rejected", active: "bg-rose-600 text-white border-rose-600" },
  ];
  return statuses
    .map((st) => {
      const isCurrent = lead.crm_status === st.key;
      const cls = isCurrent
        ? st.active
        : "bg-white text-slate-600 border-slate-300 hover:bg-slate-50";
      return `<button
        type="button"
        data-action="set-status"
        data-lead-id="${lead.id}"
        data-status="${st.key}"
        class="px-2.5 py-1 rounded-md text-xs font-medium border transition ${cls}"
      >${st.label}</button>`;
    })
    .join("");
}

function renderLeads(data) {
  state.total = data.total;
  const container = document.getElementById("leads-container");
  const countEl = document.getElementById("leads-count");
  const pageInfo = document.getElementById("page-info");
  const prevBtn = document.getElementById("prev-page-btn");
  const nextBtn = document.getElementById("next-page-btn");

  const start = data.total === 0 ? 0 : state.offset + 1;
  const end = Math.min(state.offset + data.items.length, data.total);
  countEl.textContent = `(${start}–${end} of ${data.total})`;

  const currentPage = Math.floor(state.offset / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(data.total / PAGE_SIZE));
  pageInfo.textContent = `Page ${currentPage} of ${totalPages}`;
  prevBtn.disabled = state.offset <= 0;
  nextBtn.disabled = state.offset + PAGE_SIZE >= data.total;

  if (!data.items.length) {
    container.innerHTML = `
      <div class="bg-white rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-500">
        No leads match the current filters. Try clicking <strong>Run Scrape</strong> or toggling <strong>Show all</strong>.
      </div>
    `;
    return;
  }

  container.innerHTML = data.items
    .map((lead) => {
      const safeUrl = safeHttpUrl(lead.url);
      const notifsHtml = (lead.notifications || [])
        .map((n) => {
          const badgeCls =
            n.status === "sent"
              ? "bg-emerald-50 text-emerald-700 border-emerald-200"
              : "bg-rose-50 text-rose-700 border-rose-200";
          return `<span class="px-2 py-0.5 rounded text-[11px] font-medium border ${badgeCls}">${escapeHtml(
            n.channel
          )}: ${escapeHtml(n.status)}</span>`;
        })
        .join("");

      const filterBadge = lead.filter_reason
        ? `<span class="px-2 py-0.5 rounded text-[11px] font-mono bg-slate-100 text-slate-600 border border-slate-200">${escapeHtml(
            lead.filter_reason
          )}</span>`
        : "";

      const pitchBlock = lead.pitch_draft
        ? `
          <div class="mt-3 rounded-lg bg-slate-50 border border-slate-200 p-3">
            <div class="flex items-center justify-between gap-2 mb-1.5">
              <span class="text-xs font-semibold text-slate-700">Outreach Pitch Draft</span>
              <button
                type="button"
                data-action="copy-pitch"
                data-lead-id="${lead.id}"
                class="px-2.5 py-1 rounded-md text-xs font-medium bg-white border border-slate-300 hover:bg-slate-100 text-slate-700 transition"
              >
                Copy Pitch
              </button>
            </div>
            <p id="pitch-text-${lead.id}" class="text-xs text-slate-700 whitespace-pre-wrap leading-relaxed">${escapeHtml(
              lead.pitch_draft
            )}</p>
          </div>
        `
        : lead.processing_status === "qualified"
        ? `<p class="mt-3 text-xs italic text-slate-400">No pitch generated (score below outreach threshold).</p>`
        : "";

      return `
        <article class="bg-white rounded-xl border border-slate-200 p-5 shadow-sm hover:border-slate-300 transition">
          <div class="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
            <div class="space-y-1.5 min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                ${scoreBadgeHtml(lead)}
                <span class="px-2 py-0.5 rounded text-xs font-medium bg-indigo-50 text-indigo-700 border border-indigo-200">${escapeHtml(
                  lead.source
                )}</span>
                ${
                  lead.source_channel
                    ? `<span class="text-xs text-slate-500">${escapeHtml(lead.source_channel)}</span>`
                    : ""
                }
                ${notifsHtml}
                ${filterBadge}
              </div>

              <h3 class="text-base font-semibold text-slate-900 break-words">
                <a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="hover:text-indigo-600 transition">
                  ${escapeHtml(lead.title)}
                </a>
              </h3>

              <p class="text-xs text-slate-500">
                ${lead.author ? `By <strong>${escapeHtml(lead.author)}</strong> · ` : ""}
                Published ${formatUtcDate(lead.published_at)}
              </p>
            </div>

            <div class="flex items-center gap-1.5 shrink-0">
              ${statusButtonsHtml(lead)}
            </div>
          </div>

          ${
            lead.pain_summary || lead.budget_stage_estimate
              ? `
            <div class="mt-3 grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
              <div class="md:col-span-2">
                <span class="font-semibold text-slate-700">Pain / Need:</span>
                <span class="text-slate-600">${escapeHtml(lead.pain_summary || "—")}</span>
              </div>
              <div>
                <span class="font-semibold text-slate-700">Budget / Stage:</span>
                <span class="text-slate-600">${escapeHtml(lead.budget_stage_estimate || "—")}</span>
              </div>
            </div>
          `
              : ""
          }

          ${pitchBlock}

          <details class="mt-3 text-xs text-slate-500">
            <summary class="cursor-pointer font-medium hover:text-slate-800 select-none">
              View post details &amp; qualification reasoning
            </summary>
            <div class="mt-2 space-y-2 border-t border-slate-100 pt-2">
              ${
                lead.qualification_reasoning
                  ? `<p><strong class="text-slate-700">AI Reasoning (${escapeHtml(
                      lead.llm_model || "llm"
                    )}):</strong> ${escapeHtml(lead.qualification_reasoning)}</p>`
                  : ""
              }
              <pre class="whitespace-pre-wrap font-sans text-slate-600 bg-slate-50 p-3 rounded-lg border border-slate-200 max-h-60 overflow-y-auto">${escapeHtml(
                lead.body || "(no body)"
              )}</pre>
            </div>
          </details>
        </article>
      `;
    })
    .join("");
}

function renderRuns(runs) {
  const tbody = document.getElementById("runs-tbody");
  if (!runs.length) {
    tbody.innerHTML = `<tr><td colspan="13" class="px-4 py-6 text-center text-slate-400">No scrape runs recorded yet.</td></tr>`;
    return;
  }

  tbody.innerHTML = runs
    .map((run) => {
      const statusCls =
        run.status === "completed"
          ? "bg-emerald-50 text-emerald-700 border-emerald-200"
          : run.status === "failed"
          ? "bg-rose-50 text-rose-700 border-rose-200"
          : "bg-amber-50 text-amber-700 border-amber-200";
      const duration = run.duration_seconds !== null ? `${run.duration_seconds}s` : "—";
      return `
        <tr class="hover:bg-slate-50">
          <td class="px-4 py-2.5 font-mono text-slate-700">#${run.id}</td>
          <td class="px-4 py-2.5 text-slate-700">${escapeHtml(run.trigger)}</td>
          <td class="px-4 py-2.5">
            <span class="px-2 py-0.5 rounded border text-[11px] font-medium ${statusCls}">${escapeHtml(
              run.status
            )}</span>
          </td>
          <td class="px-4 py-2.5 text-slate-500">${formatUtcDate(run.started_at)}</td>
          <td class="px-4 py-2.5 text-right text-slate-600">${escapeHtml(duration)}</td>
          <td class="px-4 py-2.5 text-right">${run.fetched_count}</td>
          <td class="px-4 py-2.5 text-right">${run.new_posts_count}</td>
          <td class="px-4 py-2.5 text-right text-slate-500">${run.pre_filtered_count}</td>
          <td class="px-4 py-2.5 text-right text-slate-500">${run.budget_deferred_count}</td>
          <td class="px-4 py-2.5 text-right font-semibold">${run.qualified_count}</td>
          <td class="px-4 py-2.5 text-right font-semibold text-emerald-600">${run.hot_leads_count}</td>
          <td class="px-4 py-2.5 text-right">${run.notified_count}</td>
          <td class="px-4 py-2.5 text-right ${run.error_count > 0 ? "text-rose-600 font-semibold" : "text-slate-400"}">${
            run.error_count
          }</td>
        </tr>
      `;
    })
    .join("");
}

function buildLeadsQuery() {
  const params = new URLSearchParams();
  params.set("limit", String(PAGE_SIZE));
  params.set("offset", String(state.offset));

  const showAll = document.getElementById("filter-show-all").checked;
  params.set("qualified_only", showAll ? "false" : "true");

  const minScore = document.getElementById("filter-min-score").value;
  if (minScore) params.set("min_score", minScore);

  const crmStatus = document.getElementById("filter-crm-status").value;
  if (crmStatus) params.set("crm_status", crmStatus);

  const source = document.getElementById("filter-source").value;
  if (source) params.set("source", source);

  const search = document.getElementById("filter-search").value.trim();
  if (search) params.set("search", search);

  return `/api/leads?${params.toString()}`;
}

async function refreshAll() {
  try {
    const health = await apiFetch("/api/health");
    renderHealth(health);

    if (state.authRequired && !getApiKey()) {
      document.getElementById("leads-container").innerHTML = `
        <div class="bg-white rounded-xl border border-amber-200 p-8 text-center text-sm text-slate-600">
          Authentication is enabled. Click <strong>API Key</strong> in the header to view leads, KPIs, and run history.
        </div>
      `;
      document.getElementById("runs-tbody").innerHTML = `
        <tr><td colspan="13" class="px-4 py-6 text-center text-slate-400">API key required to load run history.</td></tr>
      `;
      openApiKeyModal();
      return;
    }

    const [stats, leads, runs] = await Promise.all([
      apiFetch("/api/stats"),
      apiFetch(buildLeadsQuery()),
      apiFetch("/api/runs?limit=15"),
    ]);
    renderStats(stats);
    renderLeads(leads);
    renderRuns(runs);
  } catch (err) {
    showToast(err.message || "Failed to load dashboard data.", "error");
  }
}

async function refreshLeadsOnly() {
  try {
    const leads = await apiFetch(buildLeadsQuery());
    renderLeads(leads);
  } catch (err) {
    showToast(err.message || "Failed to load leads.", "error");
  }
}

async function handleRunScrape() {
  const btn = document.getElementById("run-scrape-btn");
  const spinner = document.getElementById("run-scrape-spinner");
  const label = document.getElementById("run-scrape-label");

  btn.disabled = true;
  spinner.classList.remove("hidden");
  label.textContent = "Running...";

  try {
    const run = await apiFetch("/api/pipeline/run", { method: "POST" });
    showToast(
      `Run #${run.id} completed: ${run.qualified_count} qualified, ${run.hot_leads_count} hot, ${run.notified_count} notified.`,
      "success"
    );
    state.offset = 0;
    await refreshAll();
  } catch (err) {
    showToast(err.message || "Pipeline run failed.", "error");
  } finally {
    btn.disabled = false;
    spinner.classList.add("hidden");
    label.textContent = "Run Scrape";
  }
}

async function handleCopyPitch(leadId) {
  const textEl = document.getElementById(`pitch-text-${leadId}`);
  if (!textEl) return;
  const text = textEl.textContent || "";

  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    showToast("Pitch draft copied to clipboard.", "success");
  } catch {
    showToast("Could not copy pitch automatically.", "error");
  }
}

async function handleStatusUpdate(leadId, crmStatus) {
  try {
    await apiFetch(`/api/leads/${leadId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ crm_status: crmStatus }),
    });
    showToast(`Lead #${leadId} marked as ${crmStatus}.`, "success");
    await refreshAll();
  } catch (err) {
    showToast(err.message || "Status update failed.", "error");
  }
}

function bindEvents() {
  document.getElementById("run-scrape-btn").addEventListener("click", handleRunScrape);
  document.getElementById("refresh-btn").addEventListener("click", refreshAll);

  document.getElementById("api-key-btn").addEventListener("click", openApiKeyModal);
  document.getElementById("api-key-cancel").addEventListener("click", closeApiKeyModal);
  document.getElementById("api-key-clear").addEventListener("click", () => {
    setApiKey("");
    updateApiKeyButton();
    closeApiKeyModal();
    showToast("API key cleared.", "info");
  });
  document.getElementById("api-key-save").addEventListener("click", () => {
    const val = document.getElementById("api-key-input").value;
    setApiKey(val);
    updateApiKeyButton();
    closeApiKeyModal();
    showToast("API key saved for this session.", "success");
    refreshAll();
  });

  const onFilterChange = () => {
    state.offset = 0;
    refreshLeadsOnly();
  };

  document.getElementById("filter-min-score").addEventListener("change", onFilterChange);
  document.getElementById("filter-crm-status").addEventListener("change", onFilterChange);
  document.getElementById("filter-source").addEventListener("change", onFilterChange);
  document.getElementById("filter-show-all").addEventListener("change", onFilterChange);

  document.getElementById("filter-search").addEventListener("input", () => {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(onFilterChange, 300);
  });

  document.getElementById("prev-page-btn").addEventListener("click", () => {
    state.offset = Math.max(0, state.offset - PAGE_SIZE);
    refreshLeadsOnly();
  });
  document.getElementById("next-page-btn").addEventListener("click", () => {
    if (state.offset + PAGE_SIZE < state.total) {
      state.offset += PAGE_SIZE;
      refreshLeadsOnly();
    }
  });

  document.getElementById("leads-container").addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const leadId = btn.dataset.leadId;
    if (action === "copy-pitch" && leadId) {
      handleCopyPitch(leadId);
    } else if (action === "set-status" && leadId && btn.dataset.status) {
      handleStatusUpdate(leadId, btn.dataset.status);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  refreshAll();
});
