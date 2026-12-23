const SPORT_META = {
  man_utd: { name: "Manchester United", short: "Man Utd", color: "#DA291C" },
  pakistan_cricket: { name: "Pakistan Cricket", short: "Pakistan", color: "#016D3C" },
  f1: { name: "Formula 1", short: "F1", color: "#E10600" },
  ufc: { name: "UFC", short: "UFC", color: "#2563EB" },
};

const state = {
  sport: "all",
  search: "",
  events: [],
  counts: {},
  status: null,
  calendars: [],
};

const $ = (id) => document.getElementById(id);

function showToast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3600);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeUrl(url) {
  if (!url) return "";
  try {
    const u = new URL(url, window.location.origin);
    if (u.protocol === "https:" || u.protocol === "http:") return u.href;
  } catch {
    // invalid URL
  }
  return "";
}

function formatCountdown(isoUtc) {
  const diffMs = new Date(isoUtc).getTime() - Date.now();
  if (diffMs <= 0) return "Live / Started";
  const mins = Math.floor(diffMs / 60000);
  const days = Math.floor(mins / 1440);
  const hours = Math.floor((mins % 1440) / 60);
  const remMins = mins % 60;
  if (days > 0) return `In ${days}d ${hours}h`;
  if (hours > 0) return `In ${hours}h ${remMins}m`;
  return `In ${remMins}m`;
}

function formatDateTimeFull(isoUtc) {
  return new Date(isoUtc).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatMonthYear(isoUtc) {
  return new Date(isoUtc).toLocaleDateString(undefined, {
    month: "long",
    year: "numeric",
  });
}

function formatDayParts(isoUtc) {
  const d = new Date(isoUtc);
  return {
    dayName: d.toLocaleDateString(undefined, { weekday: "short" }),
    dayNum: d.getDate(),
    time: d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }),
  };
}

function renderCounts() {
  const total = Object.values(state.counts).reduce((a, b) => a + b, 0);
  $("count-all").textContent = total;
  for (const key of Object.keys(SPORT_META)) {
    const el = $(`count-${key}`);
    if (el) el.textContent = state.counts[key] || 0;
  }
}

function renderNextUp() {
  const section = $("nextUpSection");
  const next = state.events.find((e) => new Date(e.end_utc).getTime() > Date.now());
  if (!next) {
    section.classList.add("hidden");
    return;
  }
  const meta = SPORT_META[next.sport] || { short: next.sport, color: "#111827" };
  $("nextUpBadge").textContent = meta.short;
  $("nextUpBadge").style.background = meta.color;
  $("nextUpTitle").textContent = next.title;
  $("nextUpMeta").textContent = [next.competition, next.venue].filter(Boolean).join(" · ");
  $("nextUpCountdown").textContent = formatCountdown(next.start_utc);
  $("nextUpDate").textContent = formatDateTimeFull(next.start_utc);
  section.classList.remove("hidden");
}

function syncBadgeHtml(ev) {
  if (ev.status === "cancelled") return `<span class="badge badge-cancelled">Cancelled</span>`;
  if (ev.status === "postponed") return `<span class="badge badge-update">Postponed</span>`;
  const u = state.status?.user;
  if (!u || !u.selected_calendar_id) return "";
  if (ev.sync_state === "synced") return `<span class="badge badge-synced">Synced</span>`;
  if (ev.sync_state === "needs_update") return `<span class="badge badge-update">Update pending</span>`;
  return `<span class="badge badge-muted">Not synced</span>`;
}

function renderTimeline() {
  const container = $("timeline");
  if (!state.events.length) {
    container.innerHTML = `<div class="empty-state">No upcoming events match your filter. Try clicking <strong>Refresh</strong> to fetch latest schedules.</div>`;
    return;
  }

  const groups = new Map();
  for (const ev of state.events) {
    const label = formatMonthYear(ev.start_utc);
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(ev);
  }

  let html = "";
  for (const [month, evs] of groups.entries()) {
    html += `<section class="month-group"><h3 class="month-heading">${escapeHtml(month)}</h3><div class="event-list">`;
    for (const ev of evs) {
      const meta = SPORT_META[ev.sport] || { short: ev.sport, color: "#111827" };
      const dp = formatDayParts(ev.start_utc);
      html += `
        <article class="event-row">
          <div class="event-date">
            <div class="event-day-name">${escapeHtml(dp.dayName)}</div>
            <div class="event-day-num">${escapeHtml(dp.dayNum)}</div>
            <div class="event-time">${escapeHtml(dp.time)}</div>
          </div>
          <div class="event-main">
            <div class="event-top">
              <span class="sport-badge" style="background:${meta.color}">${escapeHtml(meta.short)}</span>
              <span class="event-comp">${escapeHtml(ev.competition)}</span>
            </div>
            <h4 class="event-title">${escapeHtml(ev.title)}</h4>
            ${ev.venue ? `<div class="event-venue">${escapeHtml(ev.venue)}</div>` : ""}
          </div>
          <div class="event-right">
            ${syncBadgeHtml(ev)}
            ${safeUrl(ev.source_url) ? `<a class="source-link" href="${escapeHtml(safeUrl(ev.source_url))}" target="_blank" rel="noopener noreferrer">Details ↗</a>` : ""}
          </div>
        </article>`;
    }
    html += `</div></section>`;
  }

  container.innerHTML = html;
}

function updateIcsUrl() {
  const base = state.status?.base_url || window.location.origin;
  const checked = [...document.querySelectorAll(".ics-sport-check:checked")].map((el) => el.value);
  const f1Sessions = $("icsF1Sessions").checked;
  const params = new URLSearchParams();
  if (checked.length && checked.length < 4) params.set("sports", checked.join(","));
  if (!f1Sessions) params.set("f1_sessions", "0");
  const qs = params.toString();
  const url = `${base}/feed.ics${qs ? "?" + qs : ""}`;
  $("icsUrlText").textContent = url;
  const dl = new URLSearchParams(params);
  dl.set("download", "1");
  $("btnDownloadIcs").href = `/feed.ics?${dl.toString()}`;
}

function renderStatus() {
  const st = state.status;
  if (!st) return;
  const u = st.user;

  if (u) {
    $("googleDot").classList.add("online");
    $("googleBtnLabel").textContent = u.selected_calendar_name || "Pick Calendar";
    $("signedOutView").classList.add("hidden");
    $("signedInView").classList.remove("hidden");
    $("connectedEmail").textContent = u.email;
    $("connectedName").textContent = u.name ? `Signed in as ${u.name}` : "Signed in with Google";

    const enabled = new Set(u.enabled_sports || Object.keys(SPORT_META));
    document.querySelectorAll(".sync-sport-check").forEach((cb) => {
      cb.checked = enabled.has(cb.value);
    });
    $("prefF1Sessions").checked = Boolean(u.f1_include_sessions);
    $("prefReminder").value = String(u.reminder_minutes ?? 30);

    if (u.selected_calendar_id) {
      $("syncBar").classList.remove("hidden");
      $("syncCalName").textContent = u.selected_calendar_name || u.selected_calendar_id;
      const hrs = Number(st.auto_sync_hours ?? 6);
      $("syncSummaryText").textContent = hrs > 0 ? `Auto-updates every ${hrs}h` : "Manual sync";
    } else {
      $("syncBar").classList.add("hidden");
    }
  } else {
    $("googleDot").classList.remove("online");
    $("googleBtnLabel").textContent = "Sync Google Calendar";
    $("syncBar").classList.add("hidden");
    $("signedOutView").classList.remove("hidden");
    $("signedInView").classList.add("hidden");

    if (st.google_configured) {
      $("googleLoginWrap").classList.remove("hidden");
      $("googleNotConfiguredMsg").classList.add("hidden");
    } else {
      $("googleLoginWrap").classList.add("hidden");
      $("googleNotConfiguredMsg").classList.remove("hidden");
    }
  }

  updateIcsUrl();
}

async function apiGet(url) {
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

async function loadStatus() {
  state.status = await apiGet("/api/status");
  renderStatus();
  if (state.status.user) {
    loadCalendars().catch(() => {});
  }
}

async function loadEvents() {
  const params = new URLSearchParams();
  if (state.sport !== "all") params.set("sports", state.sport);
  if (state.search.trim()) params.set("q", state.search.trim());
  const data = await apiGet(`/api/events?${params.toString()}`);
  state.events = data.events || [];
  state.counts = data.counts || {};
  renderCounts();
  renderNextUp();
  renderTimeline();

  if (data.last_refresh) {
    $("lastRefreshInfo").textContent = `Last updated: ${formatDateTimeFull(data.last_refresh)}`;
  }
}

async function loadCalendars() {
  const data = await apiGet("/api/google/calendars");
  state.calendars = data.calendars || [];
  const select = $("calendarSelect");
  const currentId = state.status?.user?.selected_calendar_id || "";
  select.innerHTML = state.calendars
    .map(
      (c) =>
        `<option value="${escapeHtml(c.id)}" ${c.id === currentId ? "selected" : ""}>${escapeHtml(
          c.summary + (c.primary ? " (Primary)" : "")
        )}</option>`
    )
    .join("");
}

async function refreshSchedules() {
  const btn = $("btnRefresh");
  const icon = $("refreshIcon");
  const label = $("refreshLabel");
  btn.disabled = true;
  icon.classList.add("spin");
  label.textContent = "Refreshing…";
  try {
    const res = await apiPost("/api/refresh");
    await loadEvents();
    const s = res.stats || {};
    let msg = `Updated: ${s.added || 0} new, ${s.updated || 0} changed`;
    if (res.user_sync && !res.user_sync.error) {
      msg += ` · Synced (${res.user_sync.created} added, ${res.user_sync.updated} updated)`;
    }
    showToast(msg);
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    icon.classList.remove("spin");
    label.textContent = "Refresh";
  }
}

function selectedSyncSports() {
  return [...document.querySelectorAll(".sync-sport-check:checked")].map((cb) => cb.value);
}

async function saveUserPrefs(silent = false) {
  const sports = selectedSyncSports();
  if (!sports.length) {
    showToast("Select at least one sport to sync.", true);
    return false;
  }
  const res = await apiPost("/api/user/preferences", {
    enabled_sports: sports,
    f1_include_sessions: $("prefF1Sessions").checked,
    reminder_minutes: Number($("prefReminder").value),
  });
  state.status.user = res.user;
  renderStatus();
  if (!silent) showToast("Preferences saved!");
  return true;
}

async function syncGoogleNow() {
  const sel = $("calendarSelect");
  const calId = sel && sel.value ? sel.value : state.status?.user?.selected_calendar_id;
  const calObj = state.calendars.find((c) => c.id === calId);
  if (!calId) {
    showToast("Please pick a Google Calendar first.", true);
    return;
  }
  const btn1 = $("btnSyncNow");
  const btn2 = $("btnSaveAndSync");
  btn1.disabled = true;
  btn2.disabled = true;
  try {
    await saveUserPrefs(true);
    const res = await apiPost("/api/google/sync", {
      calendar_id: calId,
      calendar_name: calObj ? calObj.summary : state.status?.user?.selected_calendar_name || calId,
    });
    await loadStatus();
    await loadEvents();
    const r = res.result;
    showToast(`Synced to ${r.calendar_name}: ${r.created} added, ${r.updated} updated`);
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn1.disabled = false;
    btn2.disabled = false;
  }
}

function openModal(id) {
  $(id).classList.remove("hidden");
}

function closeModal(id) {
  $(id).classList.add("hidden");
}

async function openLogs() {
  openModal("logsModal");
  const container = $("logsList");
  try {
    const data = await apiGet("/api/logs");
    const logs = data.logs || [];
    if (!logs.length) {
      container.innerHTML = `<p class="hint">No activity yet.</p>`;
      return;
    }
    container.innerHTML = logs
      .map(
        (l) => `
      <div class="log-item">
        <div class="log-top">
          <span>${escapeHtml(l.summary)}</span>
          <span class="log-time">${escapeHtml(formatDateTimeFull(l.created_at))}</span>
        </div>
        ${l.details ? `<pre class="log-details">${escapeHtml(l.details)}</pre>` : ""}
      </div>`
      )
      .join("");
  } catch (err) {
    container.innerHTML = `<p class="hint">${escapeHtml(err.message)}</p>`;
  }
}

function bindEvents() {
  $("filterPills").addEventListener("click", (e) => {
    const pill = e.target.closest(".pill");
    if (!pill) return;
    document.querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
    pill.classList.add("active");
    state.sport = pill.dataset.sport;
    loadEvents().catch((err) => showToast(err.message, true));
  });

  let searchTimer;
  $("searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadEvents().catch(() => {}), 180);
  });

  $("btnRefresh").addEventListener("click", refreshSchedules);
  $("btnGoogle").addEventListener("click", () => {
    openModal("googleModal");
    updateIcsUrl();
    if (state.status?.user) loadCalendars().catch(() => {});
  });
  $("btnChangeCal").addEventListener("click", () => openModal("googleModal"));
  $("btnSyncNow").addEventListener("click", syncGoogleNow);
  $("btnLogs").addEventListener("click", openLogs);

  document.querySelectorAll("[data-close]").forEach((el) => {
    el.addEventListener("click", () => closeModal(el.dataset.close));
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeModal("googleModal");
      closeModal("logsModal");
    }
  });

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
      tab.classList.add("active");
      $(`tab-${tab.dataset.tab}`).classList.remove("hidden");
    });
  });

  $("btnSignOut").addEventListener("click", async () => {
    try {
      await apiPost("/api/google/logout");
      await loadStatus();
      await loadEvents();
      showToast("Signed out.");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btnReloadCals").addEventListener("click", async () => {
    try {
      await loadCalendars();
      showToast("Calendar list refreshed.");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btnSaveAndSync").addEventListener("click", syncGoogleNow);

  $("btnCreateCal").addEventListener("click", async () => {
    const name = $("newCalName").value.trim();
    if (!name) {
      showToast("Enter a name for the new calendar.", true);
      return;
    }
    try {
      const res = await apiPost("/api/google/create-calendar", { summary: name });
      $("newCalName").value = "";
      await loadStatus();
      await loadCalendars();
      showToast(`Created calendar "${res.calendar.summary}"!`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btnSavePrefs").addEventListener("click", async () => {
    try {
      await saveUserPrefs(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Live .ics URL controls
  $("icsSportChecks").addEventListener("change", updateIcsUrl);
  $("icsF1Sessions").addEventListener("change", updateIcsUrl);
  $("btnCopyIcs").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("icsUrlText").textContent);
      showToast("Calendar URL copied! Paste it in Google Calendar → From URL.");
    } catch {
      showToast("Copy the URL manually from the box.", true);
    }
  });
}

async function init() {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  $("tzInfo").textContent = `Times shown in ${tz}`;
  bindEvents();

  const qs = new URLSearchParams(window.location.search);
  if (qs.get("gcal_connected") === "1") {
    showToast("Signed in with Google! Pick a calendar to sync.");
    openModal("googleModal");
    history.replaceState({}, "", "/");
  } else if (qs.get("gcal_error")) {
    showToast(`Google sign-in error: ${qs.get("gcal_error")}`, true);
    history.replaceState({}, "", "/");
  }

  try {
    await loadStatus();
    await loadEvents();
    if (state.events.length === 0) {
      await refreshSchedules();
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

init();
