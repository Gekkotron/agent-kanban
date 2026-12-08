/* agent-kanban frontend.
 * Multi-project (URL /p/{slug}, card links /p/{slug}/t/{id} and /t/{id}),
 * drag-drop, search+filter, collapsible cols, compact mode, quick-add,
 * keyboard shortcuts, polling /api/board every 10 s.
 */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const STATUS_TITLE = {
  backlog: "Backlog",
  approved: "Approved",
  analyst: "Analyst",
  in_progress: "In progress",
  testing: "Testing",
  uat: "UAT",
  done: "Done",
  blocked: "Blocked",
  cancelled: "Cancelled",
};

const LS = {
  SIDEBAR: "kb.sidebar",
  COLLAPSED_COLS: "kb.collapsedCols",
  EXPANDED_COLS: "kb.expandedCols",
  ARCHIVE_OPEN: "kb.archiveOpen",
  THEME: "kb.theme",
  PROFILE: "kb.profile",
  LAST_PROJECT: "kb.lastProject",
  STATS_PERIOD: "kb.statsPeriod",
};

const PROFILES = ["standard", "cyberpunk", "horizon"];
const PROFILE_LABELS = {
  standard: "Standard",
  cyberpunk: "Cyberpunk",
  horizon:   "Horizon",
};

// ----------------------------------------------------------- State

const state = {
  projectId: null,                  // picked from URL or the first project
  project: null,                   // full metadata for the current project
  projects: [],                    // all projects (active + archived)
  board: { columns: [], tasks: {} },
  search: "",
  filters: new Set(),              // 'prio:high', 'blocked', 'assignee:claude', ...
  theme: document.documentElement.getAttribute("data-theme") || "dark",
  sidebarCollapsed: localStorage.getItem(LS.SIDEBAR) === "collapsed",
  collapsedCols: _loadJSON(LS.COLLAPSED_COLS),
  expandedCols:  _loadJSON(LS.EXPANDED_COLS),
  isDragging: false,
  showArchived: false,             // include archived cards on the board
  automationPaused: false,
  modalTask: null,                 // task currently open in the modal
  uploading: new Map(),            // task id -> images still uploading
  pendingImages: [],               // New task dialog: [{file, name, url}] sent after create
};

// Columns where "how long has it been sitting here" matters.
const AGE_COLUMNS = new Set(["approved", "analyst", "in_progress", "testing", "uat", "blocked"]);

function _loadJSON(key) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : {};
  } catch { return {}; }
}
function saveCollapsed() {
  localStorage.setItem(LS.COLLAPSED_COLS, JSON.stringify(state.collapsedCols));
  localStorage.setItem(LS.EXPANDED_COLS, JSON.stringify(state.expandedCols));
}

// ----------------------------------------------------------- API

async function api(method, path, body) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const r = await fetch(path, opts);
  if (!r.ok) {
    const text = await r.text();
    throw new Error(`HTTP ${r.status}: ${text}`);
  }
  if (r.status === 204) return null;
  return r.json();
}

// ----------------------------------------------------------- Toast

function toast(msg, kind = "info") {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("toast--err", kind === "err");
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 2400);
}

// ----------------------------------------------------------- URL routing

function parseRoute() {
  const m = location.pathname.match(/^\/p\/([a-z][a-z0-9-]*)(?:\/t\/[^/]+)?\/?$/);
  return m ? m[1] : null;     // null = not picked yet, will fall back to first project
}

function parseTaskRoute() {
  const m = location.pathname.match(/^(?:\/p\/[a-z][a-z0-9-]*)?\/t\/([^/]+)\/?$/);
  return m ? decodeURIComponent(m[1]) : null;
}

function navigateTo(projectId, { replace = false } = {}) {
  const url = `/p/${projectId}`;
  if (replace) history.replaceState({ projectId }, "", url);
  else history.pushState({ projectId }, "", url);
  state.projectId = projectId;
  localStorage.setItem(LS.LAST_PROJECT, projectId);
}

// ----------------------------------------------------------- Helpers

function escapeHTML(s) {
  return String(s ?? "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[m]);
}

function localTime(ts, withDate = true) {
  // History timestamps are UTC ISO strings; show them in the viewer's zone.
  const d = new Date(ts);
  if (isNaN(d)) return ts;
  const opts = { hour: "2-digit", minute: "2-digit" };
  if (withDate) Object.assign(opts, { day: "2-digit", month: "2-digit" });
  return d.toLocaleString(undefined, opts);
}

function ageLabel(ts) {
  const ms = Date.now() - new Date(ts).getTime();
  if (!(ms >= 0)) return "";
  const h = ms / 3600000;
  if (h < 1) return `${Math.max(1, Math.round(ms / 60000))}m`;
  if (h < 48) return `${Math.round(h)}h`;
  return `${Math.round(h / 24)}d`;
}

function ownerLabel(owner) {
  if (owner === "user") return "user";
  if (owner === "agent") return "agent";
  if (owner === "any") return "—";
  return "";
}

// ----------------------------------------------------------- Sidebar

function renderSidebar() {
  const list = $("#proj-list");
  list.innerHTML = "";
  const active = state.projects.filter(p => !p.archived);
  for (const p of active) list.appendChild(projectEl(p));

  // archive section
  const archived = state.projects.filter(p => p.archived);
  const archiveBox = $("#proj-archive");
  if (archived.length === 0) {
    archiveBox.hidden = true;
  } else {
    archiveBox.hidden = false;
    $("#archive-count").textContent = archived.length;
    const archList = $("#proj-archive-list");
    archList.innerHTML = "";
    for (const p of archived) archList.appendChild(projectEl(p));
    const open = localStorage.getItem(LS.ARCHIVE_OPEN) === "1";
    archiveBox.classList.toggle("is-open", open);
    archList.hidden = !open;
  }

  // sidebar collapsed state
  $("#sidebar").classList.toggle("is-collapsed", state.sidebarCollapsed);
  updateNeedsMe();
}

function updateNeedsMe() {
  syncAutoMerge();
  const cur = state.projects.find(p => p.id === state.projectId);
  const mine = cur ? (cur.needs_me || 0) : 0;
  const chip = document.querySelector('#filters .filter-chip[data-filter="needs-me"]');
  if (chip) {
    chip.innerHTML = mine > 0
      ? `Needs me <span class="filter-chip__count">❓${mine}</span>`
      : "Needs me";
  }
  const total = state.projects
    .filter(p => !p.archived)
    .reduce((n, p) => n + (p.needs_me || 0), 0);
  const name = (cur && cur.name) || (state.project && state.project.name);
  if (name) {
    document.title = `${total > 0 ? `(${total}) ` : ""}Kanban — ${name}`;
  }
}

function projectEl(p) {
  const a = document.createElement("a");
  a.className = "proj";
  if (p.id === state.projectId) a.classList.add("proj--active");
  a.dataset.proj = p.id;
  a.href = `/p/${p.id}`;
  a.title = p.path ? `${p.name} — ${p.path}` : p.name;
  a.innerHTML = `
    <span class="proj__mark" style="background:${escapeHTML(p.color)}">${escapeHTML((p.icon || p.name[0] || "?").toUpperCase().slice(0,2))}</span>
    <span class="proj__name">${escapeHTML(p.name)}</span>
    <span class="proj__count">${p.total_tasks || 0}</span>
    ${p.priority === "high" ? `<span class="proj__prio" title="High priority">▲</span>` : ""}
    ${p.priority === "low" ? `<span class="proj__prio proj__prio--low" title="Low priority">▼</span>` : ""}
    ${p.auto_merge ? `<span class="proj__auto" title="Auto-merge on">⚡</span>` : ""}
    ${p.needs_me > 0 ? `<span class="proj__needs" title="${p.needs_me} worker(s) waiting on you">❓${p.needs_me}</span>` : ""}
    <button class="proj__menu" title="Edit" aria-label="Edit">⋯</button>
  `;
  setRunningBadge(a, runningWorkers(p.id));
  a.addEventListener("click", (e) => {
    if (e.target.closest(".proj__menu")) {
      e.preventDefault();
      e.stopPropagation();
      openEditProj(p);
      return;
    }
    e.preventDefault();
    if (p.id === state.projectId) return;
    navigateTo(p.id);
    loadBoard();
    renderSidebar();
  });
  return a;
}

function runningWorkers(projectId) {
  const by = agentsData && agentsData.counts && agentsData.counts.workers_by_project;
  return (by && by[projectId]) || 0;
}

// The "● n" pill of workers running for a project; also shown, as a corner
// badge on the mark, when the sidebar is collapsed.
function setRunningBadge(row, n) {
  let el = row.querySelector(".proj__running");
  if (n <= 0) { if (el) el.remove(); return; }
  if (!el) {
    el = document.createElement("span");
    el.className = "proj__running";
    row.insertBefore(el, row.querySelector(".proj__count"));
  }
  const label = `${n} worker${n === 1 ? "" : "s"} running`;
  el.title = label;
  el.setAttribute("aria-label", label);
  el.innerHTML = `<span class="proj__running-dot" aria-hidden="true"></span>${n}`;
}

function updateRunningBadges() {
  $$("#sidebar .proj[data-proj]").forEach((row) => setRunningBadge(row, runningWorkers(row.dataset.proj)));
}

// ----------------------------------------------------------- Board render

let renderedProject = null;  // project whose board is on screen

function render(board) {
  state.board = board;
  if (board.project) {
    state.project = board.project;
    $("#topbar-title").textContent = board.project.name;
    $("#proj-mark").style.background = board.project.color;
  }
  updateNeedsMe();
  const root = $("#board");
  // A refresh of the same project keeps where the reader was; another project
  // opens at the top. Compare the board being drawn, not the selected project.
  const drawn = board.project ? board.project.id : state.projectId;
  const sameProject = renderedProject === drawn;
  renderedProject = drawn;
  const scrollLeft = sameProject ? root.scrollLeft : 0;
  const colScroll = sameProject ? saveColumnScroll() : new Map();
  root.innerHTML = "";
  let total = 0;
  let visible = 0;
  for (const col of board.columns) {
    const list = board.tasks[col.id] || [];
    total += list.length;
    const colEl = document.createElement("section");
    colEl.className = "col";
    colEl.dataset.status = col.id;
    if (isColEffectivelyCollapsed(col.id, list.length > 0)) {
      colEl.classList.add("is-collapsed");
    }
    colEl.innerHTML = `
      <header class="col__head">
        <span class="col__chevron">▾</span>
        <span class="col__title">${escapeHTML(col.title)}</span>
        <span class="col__count">${list.length}</span>
        <button class="col__quickadd" title="Quick add (n)" aria-label="Add">+</button>
      </header>
      <div class="col__list" data-status="${col.id}"></div>
    `;
    root.appendChild(colEl);
    const listEl = colEl.querySelector(".col__list");
    for (const t of list) {
      const card = cardEl(t);
      if (!matchesFilters(t)) card.classList.add("is-hidden");
      else visible++;
      listEl.appendChild(card);
    }
    Sortable.create(listEl, {
      group: "tasks",
      animation: 140,
      ghostClass: "sortable-ghost",
      chosenClass: "sortable-chosen",
      dragClass: "sortable-drag",
      onStart: () => { state.isDragging = true; },
      onEnd: handleDrop,
    });
    // col head click toggles collapse
    colEl.querySelector(".col__head").addEventListener("click", (e) => {
      if (e.target.closest(".col__quickadd")) return;
      toggleColCollapse(col.id, list.length > 0);
    });
    colEl.querySelector(".col__quickadd").addEventListener("click", (e) => {
      e.stopPropagation();
      // If the column is collapsed — expand first, then open quickadd
      if (colEl.classList.contains("is-collapsed")) {
        toggleColCollapse(col.id, list.length > 0);
        setTimeout(() => openQuickAdd(col.id, colEl), 220);
      } else {
        openQuickAdd(col.id, colEl);
      }
    });
  }
  root.scrollLeft = scrollLeft;
  restoreColumnScroll(colScroll);
  // stats
  renderTaskCount(visible, total);
}

// render() rebuilds every column, so each new list would start at the top.
// Note, per column, the first card in view and how far it sat from the top.
function saveColumnScroll() {
  const saved = new Map();
  for (const list of $$("#board .col__list")) {
    const top = list.getBoundingClientRect().top;
    const card = $$(".card:not(.is-hidden)", list)
      .find(c => c.getBoundingClientRect().bottom > top);
    saved.set(list.dataset.status, {
      scrollTop: list.scrollTop,
      taskId: card ? card.dataset.taskId : null,
      offset: card ? card.getBoundingClientRect().top - top : 0,
    });
  }
  return saved;
}

// Put that card back where it was, so a card added or moved above it doesn't
// push the list down. If it has left the column, keep the old scroll offset.
// A column read from the top stays at the top, showing what arrived there.
function restoreColumnScroll(saved) {
  for (const list of $$("#board .col__list")) {
    const s = saved.get(list.dataset.status);
    if (!s || s.scrollTop === 0) continue;
    const card = s.taskId
      && $$(".card:not(.is-hidden)", list).find(c => c.dataset.taskId === s.taskId);
    if (card) {
      list.scrollTop += card.getBoundingClientRect().top
        - list.getBoundingClientRect().top - s.offset;
    } else {
      list.scrollTop = s.scrollTop;
    }
  }
}

function renderTaskCount(visible, total) {
  const filterLabel = (state.search || state.filters.size > 0)
    ? `${visible} / ${total}` : `${total}`;
  const el = $("#stats");
  el.textContent = `${filterLabel} tasks`;
  const archived = state.board.archived_count || 0;
  if (archived || state.showArchived) {
    const a = document.createElement("button");
    a.className = "stats__archived";
    a.title = "Archived cards are hidden from the board; their status is kept";
    a.textContent = state.showArchived ? " · hide archived" : ` · ${archived} archived`;
    a.addEventListener("click", () => {
      state.showArchived = !state.showArchived;
      loadBoard();
    });
    el.appendChild(a);
  }
}

function elapsedMin(iso) {
  const ms = Date.now() - new Date(iso).getTime();
  return isNaN(ms) ? 0 : Math.max(0, Math.floor(ms / 60000));
}

function elapsedLong(iso) {
  const m = elapsedMin(iso);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min`;
  if (m < 1440) return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
  return `${Math.floor(m / 1440)} d ${Math.floor((m % 1440) / 60)} h`;
}

function elapsedShort(iso) {
  const m = elapsedMin(iso);
  if (m < 60) return `${m}m`;
  if (m < 1440) return `${Math.floor(m / 60)}h${String(m % 60).padStart(2, "0")}`;
  return `${Math.floor(m / 1440)}d${Math.floor((m % 1440) / 60)}h`;
}

const AGENT_ICON = { working: "⚙", question: "❓", approval: "✋", idle: "💤", unknown: "?" };
const CI_ICON = { pending: "⏳", success: "✓", failure: "✗" };
const STALE_MS = 5 * 60 * 1000;

function agentStale(a) {
  const ts = Date.parse(a.updated_at);
  return !isNaN(ts) && Date.now() - ts > STALE_MS;
}

// One lap of the working-card light. Must match --trace-duration in styles.css.
const TRACE_MS = 2600;

// "working" when a job, a worker or a fresh agent report is on the card;
// "stale" when the only signal is an agent "working" report gone quiet.
function cardWorkState(t) {
  if ((t.running || []).length > 0 || (t.worker && t.worker.started)) return "working";
  if (t.agent && t.agent.state === "working") return agentStale(t.agent) ? "stale" : "working";
  return null;
}

function safeUrl(u) {
  return /^https?:\/\//i.test(u || "") ? u : "";
}

function agentChipsHTML(a) {
  if (!a) return "";
  const stale = agentStale(a);
  const suffix = stale ? " · stale: sync not running?" : "";
  const cls = stale ? " is-stale" : "";
  let out = "";
  if (a.state !== "gone" && AGENT_ICON[a.state]) {
    const title = `${a.state} · ${a.worktree || "-"} · updated ${localTime(a.updated_at)}${suffix}`;
    out += `<span class="chip chip--agent chip--agent-${escapeHTML(a.state)}${cls}" title="${escapeHTML(title)}">${AGENT_ICON[a.state]}</span>`;
  }
  if (a.pr_number != null && CI_ICON[a.ci]) {
    const title = `PR #${a.pr_number} · CI ${a.ci}${suffix}`;
    out += `<span class="chip chip--pr chip--pr-${escapeHTML(a.ci)}${cls}" data-pr-url="${escapeHTML(safeUrl(a.pr_url))}" title="${escapeHTML(title)}">#${escapeHTML(String(a.pr_number))} ${CI_ICON[a.ci]}</span>`;
  }
  return out;
}

// Same glyphs as the project markers in the sidebar: ▲ above normal, ▼ below.
const PRIO_CHIP = {
  critical: ["▲▲ CRIT", "Critical priority"],
  high: ["▲ HIGH", "High priority"],
  low: ["▼ LOW", "Low priority"],
};
function prioChipHTML(priority) {
  const c = PRIO_CHIP[priority];
  return c ? `<span class="chip chip--prio chip--prio-${priority}" title="${c[1]}">${c[0]}</span>` : "";
}

function cardEl(t) {
  const div = document.createElement("article");
  div.className = "card";
  if (t.priority === "high" || t.priority === "critical") div.classList.add("is-prio-high");
  if (t.priority === "critical") div.classList.add("is-prio-critical");
  if (t.archived_at) div.classList.add("is-archived");
  const work = cardWorkState(t);
  if (work === "working") {
    div.classList.add("is-working");
    // Shared clock: a re-rendered card picks the light up where it was.
    div.style.setProperty("--trace-delay", `-${Date.now() % TRACE_MS}ms`);
  } else if (work === "stale") {
    div.classList.add("is-work-stale");
  }
  div.dataset.taskId = t.id;
  const running = (t.running || []).length > 0;
  const age = AGE_COLUMNS.has(t.status) && t.moved_at ? ageLabel(t.moved_at) : "";
  div.innerHTML = `
    <div class="card__row">
      <span class="card__id">${t.id}</span>
      ${prioChipHTML(t.priority)}
      <span class="chip chip--size-${escapeHTML(t.size)}">${escapeHTML(t.size)}</span>
      ${t.assignee ? `<span class="chip chip--assignee">${escapeHTML(t.assignee)}</span>` : ""}
      ${running ? `<span class="chip chip--running" title="Running now: ${escapeHTML(t.running.join(", "))}">${t.running.includes("review") ? "🔍 review" : "▶ agent"}</span>` : ""}
      ${queuedChipHTML(t)}
      ${age ? `<span class="chip chip--age" title="In this column since ${escapeHTML(localTime(t.moved_at))}">${age}</span>` : ""}
      ${t.attachments > 0 ? `<span class="chip chip--images" title="${t.attachments} image${t.attachments === 1 ? "" : "s"}">\u{1F5BC} ${t.attachments}</span>` : ""}
      ${t.archived_at ? `<span class="chip chip--age" title="Archived ${escapeHTML(localTime(t.archived_at))}">archived</span>` : ""}
      ${agentChipsHTML(t.agent)}
      ${t.worker && t.worker.started ? `<span class="chip chip--elapsed" title="Worker running since ${escapeHTML(localTime(t.worker.started))}">\u23F1 ${elapsedShort(t.worker.started)}</span>` : ""}
    </div>
    <div class="card__title">${escapeHTML(t.title)}</div>
    ${t.agent && t.agent.state === "question" && t.agent.detail ? `<div class="card__question" title="${escapeHTML(t.agent.detail)}">${escapeHTML(t.agent.detail.split("\n")[0])}</div>` : ""}
    ${t.external_blocker ? `<div class="card__meta"><span class="card__blocker" title="${escapeHTML(t.external_blocker)}">${escapeHTML(t.external_blocker)}</span></div>` : ""}
  `;
  const pr = div.querySelector(".chip--pr");
  if (pr) {
    pr.addEventListener("click", (e) => {
      e.stopPropagation();
      const u = pr.dataset.prUrl;
      if (u) window.open(u, "_blank", "noopener");
    });
    if (pr.dataset.prUrl) pr.classList.add("is-link");
  }
  div.addEventListener("click", () => {
    if (state.isDragging) return;
    openTaskModal(t.id);
  });
  return div;
}

// ----------------------------------------------------------- Filters

function matchesFilters(t) {
  // search
  if (state.search) {
    const q = state.search.toLowerCase();
    const hay = `${t.id} ${t.title}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  // filter chips
  for (const f of state.filters) {
    if (f === "prio:high" && t.priority !== "high") return false;
    if (f === "blocked" && !t.external_blocker) return false;
    if (f === "unassigned" && t.assignee) return false;
    if (f === "needs-me" && !(t.agent && (t.agent.state === "question" || t.agent.state === "approval") && !agentStale(t.agent))) return false;
    if (f.startsWith("assignee:")) {
      const want = f.slice("assignee:".length);
      const have = t.assignee || "";
      if (want === "agent") {
        if (!(have === "claude" || have.startsWith("agent:"))) return false;
      } else if (have !== want) return false;
    }
  }
  return true;
}

function applyFilters() {
  // hide/unhide cards without a full re-render (faster)
  let visible = 0; let total = 0;
  for (const col of state.board.columns) {
    const tasks = state.board.tasks[col.id] || [];
    total += tasks.length;
    for (const t of tasks) {
      const card = $(`.card[data-task-id="${t.id}"]`);
      if (!card) continue;
      if (matchesFilters(t)) {
        card.classList.remove("is-hidden");
        visible++;
      } else {
        card.classList.add("is-hidden");
      }
    }
  }
  renderTaskCount(visible, total);
}

// ----------------------------------------------------------- Collapsed columns
//
// "Effectively collapsed" logic:
//   - manually collapsed (in collapsedCols) → ALWAYS collapsed
//   - manually expanded (in expandedCols)   → ALWAYS expanded
//   - default: empty column → collapsed, non-empty → expanded
//
// This auto-collapses empty columns but still respects an explicit user choice
// (click on the header).

function isColEffectivelyCollapsed(colId, hasTasks) {
  const proj = state.projectId;
  const manualC = (state.collapsedCols[proj] || []).includes(colId);
  if (manualC) return true;
  const manualE = (state.expandedCols[proj] || []).includes(colId);
  if (manualE) return false;
  return !hasTasks;
}

function toggleColCollapse(colId, hasTasks) {
  const proj = state.projectId;
  const collapsedList = state.collapsedCols[proj] || [];
  const expandedList = state.expandedCols[proj] || [];
  const wasCollapsed = isColEffectivelyCollapsed(colId, hasTasks);

  // remove colId from both lists (for cleanliness)
  const cIdx = collapsedList.indexOf(colId);
  if (cIdx >= 0) collapsedList.splice(cIdx, 1);
  const eIdx = expandedList.indexOf(colId);
  if (eIdx >= 0) expandedList.splice(eIdx, 1);

  // add to the opposite list
  if (wasCollapsed) expandedList.push(colId);
  else              collapsedList.push(colId);

  state.collapsedCols[proj] = collapsedList;
  state.expandedCols[proj]  = expandedList;
  saveCollapsed();

  const colEl = $(`.col[data-status="${colId}"]`);
  if (colEl) colEl.classList.toggle("is-collapsed");
}

// ----------------------------------------------------------- Quick-add

function openQuickAdd(status, colEl) {
  // If a quickadd-form already exists — focus it
  let form = colEl.querySelector(".col__quickadd-form");
  if (form) { form.querySelector("input").focus(); return; }
  form = document.createElement("div");
  form.className = "col__quickadd-form";
  form.innerHTML = `<input type="text" placeholder="Title (Enter — create, Esc — cancel)" />`;
  const list = colEl.querySelector(".col__list");
  colEl.insertBefore(form, list);
  const input = form.querySelector("input");
  input.focus();
  input.addEventListener("keydown", async (e) => {
    if (e.key === "Enter") {
      const title = input.value.trim();
      if (!title) return;
      try {
        await api("POST", "/api/tasks", {
          title,
          status,
          priority: "normal",
          size: "M",
          project_id: state.projectId,
        });
        toast("Created");
        form.remove();
        await loadBoard();
        await loadProjects();
      } catch (err) {
        toast(`Error: ${err.message}`, "err");
      }
    } else if (e.key === "Escape") {
      form.remove();
      catchUpBoard();
    }
  });
  input.addEventListener("blur", () => {
    if (!input.value.trim()) { form.remove(); catchUpBoard(); }
  });
}

// ----------------------------------------------------------- Drag-drop

async function handleDrop(evt) {
  setTimeout(() => { state.isDragging = false; catchUpBoard(); }, 80);
  const taskId = evt.item.dataset.taskId;
  const toStatus = evt.to.dataset.status;
  // newDraggableIndex is among non-hidden; we pass newIndex relative to all elements
  const newOrder = evt.newDraggableIndex;
  try {
    await api("POST", `/api/tasks/${taskId}/move`, {
      to_status: toStatus,
      column_order: newOrder,
    });
    toast(`${taskId} → ${STATUS_TITLE[toStatus] || toStatus}`);
    await loadBoard();
    await loadProjects();
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
    await loadBoard();
  }
}

// ----------------------------------------------------------- Task modal

const HISTORY_LIMIT = 200;

// Every dialog fetch is numbered. Live updates close together start fetches
// whose answers can land out of order: an answer older than the one on screen,
// or older than a later open, is dropped instead of drawing a stale card.
let taskFetchSeq = 0;
let taskOpenSeq = 0;   // the latest openTaskModal
let taskShownSeq = 0;  // the fetch whose answer the dialog shows

// Each live section's data as last drawn: a refresh that brings nothing new
// leaves the section's DOM alone (text selection, hover, an armed Remove kept).
let taskPainted = {};

function paintSection(name, data, paint) {
  const key = JSON.stringify(data);
  if (taskPainted[name] === key) return;
  taskPainted[name] = key;
  paint();
}

function paintImages(t) {
  const busy = state.uploading.get(t.id) || 0;
  paintSection("images", [t.attachments, busy], () => renderImages(t.attachments));
}

function paintTaskSections(t) {
  paintSection("links", t.links, () => renderLinks(t.links));
  paintImages(t);
  const w = t.worker;
  const a = t.agent;
  // The worker rows show "N min ago" and a stale flag: both count as data.
  const clock = [w && w.started ? elapsedLong(w.started) : null, a && a.updated_at ? agentStale(a) : null];
  paintSection("worker", [a, w, clock], () => renderWorker(a, w));
  paintSection("history", [t.history, t.history_total], () => renderHistory(t.history, t.history_total));
  renderApprove(t);
  renderReview(t);
}

async function openTaskModal(taskId) {
  const seq = ++taskFetchSeq;
  taskOpenSeq = seq;
  let t;
  try {
    t = await api("GET", `/api/tasks/${encodeURIComponent(taskId)}?history_limit=${HISTORY_LIMIT}`);
  } catch (e) {
    if (seq === taskOpenSeq) toast(`Failed to load ${taskId}`, "err");
    return;
  }
  if (seq !== taskOpenSeq) return;
  taskShownSeq = seq;
  state.modalTask = t;
  $("#modal").dataset.taskId = t.id;
  $("#m-id").textContent = t.id;
  $("#m-id").title = "Copy link to this card";
  $("#m-status").textContent = STATUS_TITLE[t.status] || t.status;
  $("#m-status").dataset.status = t.status;
  $("#m-archived").hidden = !t.archived_at;
  $("#m-title").value = t.title || "";
  $("#m-priority").value = t.priority || "normal";
  $("#m-size").value = t.size || "M";
  $("#m-assignee").value = t.assignee || "";
  $("#m-description").value = t.description || "";
  $("#m-acceptance").value = t.acceptance || "";
  $("#m-blocker").value = t.external_blocker || "";
  $("#btn-archive-task").textContent = t.archived_at ? "Unarchive" : "Archive";
  taskPainted = {};
  paintTaskSections(t);
  $("#m-comment").value = "";
  syncModalPriority();
  $("#modal").hidden = false;
  $(".td__body").scrollTop = 0;
  fitTitle();
  history.replaceState(history.state, "", `/p/${t.project_id}/t/${encodeURIComponent(t.id)}`);
}

// Re-fetch the open card and refresh its live sections (status, links, worker,
// review, history) without closing the modal. Form fields the user may be
// editing (title, description, ..., the comment box) are left untouched, and the
// panel's scroll position is kept. A failed fetch (e.g. 404) leaves the modal as is.
async function reloadOpenTask(id) {
  const seq = ++taskFetchSeq;
  let t;
  try {
    t = await api("GET", `/api/tasks/${encodeURIComponent(id)}?history_limit=${HISTORY_LIMIT}`);
  } catch {
    return;
  }
  if (seq < taskOpenSeq || seq < taskShownSeq) return;
  if (!state.modalTask || state.modalTask.id !== id) return;
  taskShownSeq = seq;
  const body = $(".td__body");
  const top = body.scrollTop;
  const active = document.activeElement;
  const sel = active && "selectionStart" in active ? [active.selectionStart, active.selectionEnd] : null;
  // Keep the editable-field baseline (assignee) so saveModal's diff stays correct.
  state.modalTask = { ...t, assignee: state.modalTask.assignee };
  $("#m-status").textContent = STATUS_TITLE[t.status] || t.status;
  $("#m-status").dataset.status = t.status;
  $("#m-archived").hidden = !t.archived_at;
  $("#btn-archive-task").textContent = t.archived_at ? "Unarchive" : "Archive";
  paintTaskSections(t);
  body.scrollTop = top;
  if (active && active !== document.activeElement && document.contains(active)) {
    active.focus({ preventScroll: true });
    if (sel) { try { active.setSelectionRange(sel[0], sel[1]); } catch {} }
  }
}

async function copyTaskLink() {
  const t = state.modalTask;
  if (!t) return;
  const url = `${location.origin}/p/${t.project_id}/t/${encodeURIComponent(t.id)}`;
  try {
    await navigator.clipboard.writeText(url);
    toast("Link copied");
  } catch {
    toast(url);
  }
}

async function toggleArchiveTask() {
  const t = state.modalTask;
  if (!t) return;
  try {
    await api("POST", `/api/tasks/${encodeURIComponent(t.id)}/archive`, { archived: !t.archived_at });
    toast(t.archived_at ? `${t.id} restored to the board` : `${t.id} archived`);
    closeModal();
    await loadBoard();
    await loadProjects();
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
}

// Grow the title and prose fields to fit their text, so the sheet scrolls, not each field.
const FIT_FIELDS = ["#m-title", "#m-description", "#m-acceptance", "#m-blocker"];
function fitField(el) {
  const border = el.offsetHeight - el.clientHeight;
  el.style.height = "auto";
  el.style.height = `${el.scrollHeight + border}px`;
}
function fitTitle() {
  FIT_FIELDS.forEach((sel) => fitField($(sel)));
}

function syncModalPriority() {
  $("#m-panel").dataset.priority = $("#m-priority").value;
}

const WORKER_HINT = {
  question: "Reply in a comment below to answer.",
  approval: "Open the worker's tab in super.engineering to approve.",
  gone: "Worker session closed.",
};

function renderWorker(a, w) {
  const field = $("#m-worker-field");
  const el = $("#m-worker");
  if (!a && w) a = { state: "unknown" };
  if (!a) {
    field.hidden = true;
    el.innerHTML = "";
    return;
  }
  const stale = a.updated_at && agentStale(a) ? `<span class="worker__stale">Stale: is sync running?</span>` : "";
  const row = (k, v) => `<div class="worker__row"><dt>${k}</dt><dd>${v}</dd></div>`;
  const dl = [
    row("State", `<span class="worker__state worker__state--${escapeHTML(a.state)}">${AGENT_ICON[a.state] || ""} ${escapeHTML(a.state)}</span>`),
    w && w.started ? row("Started", `${escapeHTML(localTime(w.started))} (${escapeHTML(elapsedLong(w.started))} ago)`) : "",
    w && w.branch ? row("Branch", `<code>${escapeHTML(w.branch)}</code>`) : "",
    a.worktree ? row("Worktree", `<code>${escapeHTML(a.worktree)}</code>`) : "",
  ];
  if (a.pr_number != null) {
    const label = `#${escapeHTML(String(a.pr_number))}`;
    const u = safeUrl(a.pr_url);
    const link = u ? `<a href="${escapeHTML(u)}" target="_blank" rel="noopener">${label}</a>` : label;
    const ci = a.ci ? ` <span class="worker__ci worker__ci--${escapeHTML(a.ci)}">CI ${escapeHTML(a.ci)} ${CI_ICON[a.ci] || ""}</span>` : "";
    dl.push(row("PR", link + ci));
  }
  if (a.updated_at) dl.push(row("Updated", escapeHTML(localTime(a.updated_at)) + stale));
  const rows = [`<dl class="worker__rows">${dl.join("")}</dl>`];
  if (a.state === "question" && a.detail) {
    rows.push(`<pre class="worker__detail">${escapeHTML(a.detail)}</pre>`);
  }
  if (WORKER_HINT[a.state]) rows.push(`<div class="worker__hint">${WORKER_HINT[a.state]}</div>`);
  el.innerHTML = rows.join("");
  field.hidden = false;
}

function renderApprove(t) {
  $("#m-approve-field").hidden = t.status !== "backlog";
  $("#btn-approve").disabled = false;
}

// The human's own Backlog → Approved, sent without an actor header so it is
// recorded as the user, like a drag. The dialog stays open with unsaved edits kept.
async function approveTask() {
  const t = state.modalTask;
  if (!t) return;
  $("#btn-approve").disabled = true;
  try {
    await api("POST", `/api/tasks/${encodeURIComponent(t.id)}/move`, {
      to_status: "approved",
      expected_from: "backlog",
    });
    toast(`${t.id} → ${STATUS_TITLE.approved}`);
  } catch (e) {
    toast(e.message.startsWith("HTTP 409") ? `${t.id} was moved meanwhile, not approved` : `Error: ${e.message}`, "err");
  }
  await reloadOpenTask(t.id);
  await loadBoard();
  await loadProjects();
}

function taskPrUrl(t) {
  if (t.agent && t.agent.pr_url) return t.agent.pr_url;
  const l = (t.links || []).find(x => x.type === "pr");
  return l ? l.value : null;
}

function queuedLabel(q) {
  return q.position === 1 ? "next in line" : `${q.position - 1} ahead`;
}

function queuedChipHTML(t) {
  const q = (t.queued || [])[0];
  if (!q || (t.running || []).length) return "";
  const what = q.rule === "review" ? "review" : "agent";
  const all = t.queued.map(x => `${x.rule}: ${queuedLabel(x)}`).join(", ");
  return `<span class="chip chip--queued" title="Waiting for a free slot (${escapeHTML(all)})">⏳ ${what} · ${escapeHTML(queuedLabel(q))}</span>`;
}

function renderReview(t) {
  const field = $("#m-review-field");
  const hasPr = !!taskPrUrl(t);
  field.hidden = !(t.status === "testing" && hasPr);
  if (field.hidden) return;
  const card = Object.values((state.board && state.board.tasks) || {}).flat().find(x => x.id === t.id);
  paintReview(t, card);
}

// Refresh only the review section of the open card: the board is frozen while
// the modal is open, so a `jobs` message fetches fresh job state itself.
async function refreshOpenReview(id) {
  if (!state.projectId) return;
  try {
    const qs = `project=${encodeURIComponent(state.projectId)}` +
      (state.showArchived ? "&include_archived=true" : "");
    const board = await api("GET", `/api/board?${qs}`);
    if (!state.modalTask || state.modalTask.id !== id) return;
    state.board = board;
    renderReview(state.modalTask);
  } catch {}
}

function paintReview(t, card) {
  const btn = $("#btn-review");
  const hint = $("#m-review-hint");
  const busy = !!(card && (card.running || []).includes("review"));
  const waiting = card && (card.queued || []).find(q => q.rule === "review");
  btn.disabled = busy || !!waiting;
  btn.title = busy ? "A review is already running"
    : waiting ? "A review is already queued for this card"
    : "Review the PR with Claude, fix if needed, and merge";
  hint.textContent = busy ? "Review in progress…"
    : waiting ? `Review queued, waiting for a free reviewer slot (${queuedLabel(waiting)})`
    : "";
}

async function reviewTask() {
  const t = state.modalTask;
  if (!t) return;
  const btn = $("#btn-review");
  btn.disabled = true;
  try {
    const r = await api("POST", `/api/tasks/${encodeURIComponent(t.id)}/review`);
    toast(r.result || "Review started");
  } catch (e) {
    let msg = e.message;
    const m = msg.match(/^HTTP \d+: (.*)$/s);
    if (m) {
      try { msg = JSON.parse(m[1]).detail || msg; } catch { msg = m[1]; }
    }
    toast(msg, "err");
  }
  closeModal();
  await loadBoard();
}

function syncAutoMerge() {
  const btn = $("#btn-automerge");
  if (!btn) return;
  const cur = state.projects.find(p => p.id === state.projectId);
  const on = !!(cur && cur.auto_merge);
  btn.classList.toggle("is-on", on);
  btn.setAttribute("aria-checked", on ? "true" : "false");
  btn.hidden = !cur;
}

async function toggleAutoMerge() {
  const cur = state.projects.find(p => p.id === state.projectId);
  if (!cur) return;
  try {
    await api("PATCH", `/api/projects/${encodeURIComponent(cur.id)}`, { auto_merge: !cur.auto_merge });
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
  await loadProjects();
}

function renderLinks(links) {
  const el = $("#m-links");
  el.innerHTML = "";
  for (const l of (links || [])) {
    const a = document.createElement("a");
    if (l.type === "url" || l.type === "pr") a.href = l.value;
    a.target = "_blank";
    a.rel = "noopener";
    a.title = l.value;
    a.innerHTML = `<span class="link-type">${escapeHTML(l.type)}</span><span class="link-value">${escapeHTML(linkLabel(l))}</span>`;
    el.appendChild(a);
  }
}

// GitHub PR URLs read better as owner/repo#123.
function linkLabel(l) {
  const m = /^https?:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/.exec(l.value || "");
  return m ? `${m[1]}#${m[2]}` : l.value;
}

// ----------------------------------------------------------- Images (T-323)
// Screenshots on a card: pasted (Cmd/Ctrl+V), dropped or picked. The board
// reads the file's type from its bytes; PNG, JPEG, GIF and WebP, 10 MB each.

function imageFiles(list) {
  return Array.from(list || []).filter((f) => f && (f.type || "").startsWith("image/"));
}

// Clipboard images arrive as "image.png": give them a name that says when.
function pastedName(file) {
  if (file.name && !/^image\.\w+$/i.test(file.name)) return file.name;
  const ext = (file.type.split("/")[1] || "png").replace("jpeg", "jpg");
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `paste-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-`
    + `${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.${ext}`;
}

async function uploadImage(taskId, file, name) {
  const qs = new URLSearchParams({ filename: name || file.name || "" });
  const r = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/attachments?${qs}`, {
    method: "POST",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
  if (!r.ok) {
    let detail = `HTTP ${r.status}`;
    try { detail = (await r.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return r.json();
}

function thumbEl(src, name, onRemove, { href = null } = {}) {
  const el = document.createElement("div");
  el.className = "thumb";
  const img = `<img src="${escapeHTML(src)}" alt="${escapeHTML(name)}" loading="lazy" />`;
  el.innerHTML = (href
    ? `<a href="${escapeHTML(href)}" target="_blank" rel="noopener" title="${escapeHTML(name)}">${img}</a>`
    : `<span title="${escapeHTML(name)}">${img}</span>`)
    + `<button type="button" class="thumb__del" aria-label="Remove ${escapeHTML(name)}" title="Remove">×</button>`;
  el.querySelector(".thumb__del").addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    onRemove(e.currentTarget);
  });
  return el;
}

function renderImages(list) {
  const el = $("#m-images");
  el.innerHTML = "";
  for (const a of (list || [])) {
    el.appendChild(thumbEl(a.url, a.filename, (btn) => removeImage(a, btn), { href: a.url }));
  }
  const taskId = $("#modal").dataset.taskId;
  const busy = state.uploading.get(taskId) || 0;
  for (let i = 0; i < busy; i++) {
    const ph = document.createElement("div");
    ph.className = "thumb thumb--uploading";
    ph.textContent = "Uploading…";
    el.appendChild(ph);
  }
  el.hidden = !el.children.length;
}

// A saved image is gone for good once removed: the first click arms the
// button, the second (within 3 s) removes it.
async function removeImage(a, btn) {
  if (!btn.classList.contains("is-armed")) {
    btn.classList.add("is-armed");
    btn.textContent = "Remove?";
    clearTimeout(btn._disarm);
    btn._disarm = setTimeout(() => {
      btn.classList.remove("is-armed");
      btn.textContent = "×";
    }, 3000);
    return;
  }
  const taskId = $("#modal").dataset.taskId;
  try {
    await api("DELETE", a.url);
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
  if (taskId) await reloadOpenTask(taskId);
}

async function attachImages(files, { pasted = false } = {}) {
  const taskId = $("#modal").dataset.taskId;
  if (!taskId) return;
  if (!files.length) {
    toast("Only images can be attached", "err");
    return;
  }
  state.uploading.set(taskId, (state.uploading.get(taskId) || 0) + files.length);
  if (state.modalTask && state.modalTask.id === taskId) paintImages(state.modalTask);
  for (const f of files) {
    const name = pasted ? pastedName(f) : f.name;
    try {
      await uploadImage(taskId, f, name);
    } catch (e) {
      toast(`${name || "Image"}: ${e.message}`, "err");
    }
    const left = (state.uploading.get(taskId) || 1) - 1;
    if (left > 0) state.uploading.set(taskId, left);
    else state.uploading.delete(taskId);
  }
  if (state.modalTask && state.modalTask.id === taskId) await reloadOpenTask(taskId);
}

// New task dialog: images wait in the browser until the card exists.
function renderPendingImages() {
  const el = $("#n-images");
  el.innerHTML = "";
  state.pendingImages.forEach((p) => {
    el.appendChild(thumbEl(p.url, p.name, () => {
      URL.revokeObjectURL(p.url);
      state.pendingImages = state.pendingImages.filter((x) => x !== p);
      renderPendingImages();
    }));
  });
  el.hidden = !state.pendingImages.length;
}

function addPendingImages(files, { pasted = false } = {}) {
  if (!files.length) {
    toast("Only images can be attached", "err");
    return;
  }
  for (const f of files) {
    state.pendingImages.push({ file: f, name: pasted ? pastedName(f) : f.name, url: URL.createObjectURL(f) });
  }
  renderPendingImages();
}

function clearPendingImages() {
  state.pendingImages.forEach((p) => URL.revokeObjectURL(p.url));
  state.pendingImages = [];
  renderPendingImages();
}

// Which dialog a pasted or dropped image belongs to, if any is open.
function imageTarget() {
  if (!$("#modal").hidden && $("#modal").dataset.taskId) return "task";
  if (!$("#new-modal").hidden) return "new";
  return null;
}

function takeImages(files, opts) {
  const where = imageTarget();
  if (where === "task") attachImages(files, opts);
  else if (where === "new") addPendingImages(files, opts);
}

function onPaste(e) {
  if (!imageTarget()) return;
  const files = [];
  for (const it of (e.clipboardData ? e.clipboardData.items : [])) {
    if (it.kind === "file" && (it.type || "").startsWith("image/")) {
      const f = it.getAsFile();
      if (f) files.push(f);
    }
  }
  if (!files.length) return;  // plain text: let it paste as usual
  e.preventDefault();
  takeImages(files, { pasted: true });
}

function hasFiles(e) {
  return !!e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
}

// Dropping files on an open dialog attaches them; the panel shows an outline
// while files hover over it. Card drags (SortableJS) carry no files.
function initImageDrop(modal) {
  const panel = modal.querySelector(".modal__panel");
  let depth = 0;
  const reset = () => { depth = 0; panel.classList.remove("is-dropping"); };
  modal.addEventListener("dragenter", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    depth++;
    panel.classList.add("is-dropping");
  });
  modal.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  modal.addEventListener("dragleave", (e) => {
    if (!hasFiles(e)) return;
    depth = Math.max(0, depth - 1);
    if (!depth) panel.classList.remove("is-dropping");
  });
  modal.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    reset();
    takeImages(imageFiles(e.dataTransfer.files));
  });
}

const HISTORY_VERB = {
  create: "created the card",
  comment: "commented",
  update: "edited the card",
  assign: "changed the assignee",
  archive: "archived the card",
  unarchive: "restored the card",
  attach: "attached an image",
  detach: "removed an image",
};

function statusName(s) {
  return STATUS_TITLE[s] || s || "?";
}

function renderHistory(history, total) {
  const el = $("#m-history");
  el.innerHTML = "";
  const hidden = (total || 0) - (history || []).length;
  if (hidden > 0) {
    const more = document.createElement("li");
    more.className = "tl tl--more";
    more.textContent = `${hidden} older entries not shown. GET /api/tasks/{id}/history pages through them.`;
    el.appendChild(more);
  }
  for (const h of (history || [])) {
    const li = document.createElement("li");
    li.className = `tl tl--${h.action}`;
    let what;
    if (h.action === "move") {
      what = `moved it from <span class="tl__st" data-status="${escapeHTML(h.from_status || "")}">${escapeHTML(statusName(h.from_status))}</span>`
        + ` to <span class="tl__st" data-status="${escapeHTML(h.to_status || "")}">${escapeHTML(statusName(h.to_status))}</span>`;
    } else if (h.action === "create" && h.to_status) {
      what = `created it in <span class="tl__st" data-status="${escapeHTML(h.to_status)}">${escapeHTML(statusName(h.to_status))}</span>`;
    } else {
      what = escapeHTML(HISTORY_VERB[h.action] || h.action);
    }
    if (h.action === "move" && h.to_status) li.dataset.status = h.to_status;
    const note = h.comment ? `<div class="tl__note">${escapeHTML(h.comment)}</div>` : "";
    li.innerHTML = `
      <div class="tl__line">
        <span class="tl__actor">${escapeHTML(h.actor)}</span>
        <span class="tl__what">${what}</span>
        <time class="tl__ts" datetime="${escapeHTML(h.ts)}">${escapeHTML(localTime(h.ts))}</time>
      </div>${note}`;
    el.appendChild(li);
  }
  if (!history || !history.length) {
    el.innerHTML = `<li class="tl tl--empty">No activity yet.</li>`;
  }
}

function closeModal() {
  const wasOpen = !$("#modal").hidden;
  $("#modal").hidden = true;
  delete $("#modal").dataset.taskId;
  state.modalTask = null;
  catchUpBoard();
  if (wasOpen && state.projectId && parseTaskRoute()) {
    history.replaceState(history.state, "", `/p/${state.projectId}`);
  }
}

async function saveModal() {
  const taskId = $("#modal").dataset.taskId;
  if (!taskId) return;
  const payload = {
    title: $("#m-title").value.replace(/\s*\n\s*/g, " ").trim(),
    description: $("#m-description").value,
    acceptance: $("#m-acceptance").value,
    priority: $("#m-priority").value,
    size: $("#m-size").value,
    // "" clears the blocker (null would mean "leave unchanged")
    external_blocker: $("#m-blocker").value.replace(/\s*\n\s*/g, " ").trim(),
  };
  const assignee = $("#m-assignee").value.trim();
  try {
    await api("PATCH", `/api/tasks/${taskId}`, payload);
    if (state.modalTask && (state.modalTask.assignee || "") !== assignee) {
      await api("POST", `/api/tasks/${taskId}/assign`, { assignee: assignee || null });
    }
    toast(`${taskId} saved`);
    closeModal();
    await loadBoard();
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
}

async function addLink() {
  const taskId = $("#modal").dataset.taskId;
  if (!taskId) return;
  const type = $("#m-link-type").value;
  const value = $("#m-link-value").value.trim();
  if (!value) return;
  try {
    await api("POST", `/api/tasks/${taskId}/links`, { type, value });
    $("#m-link-value").value = "";
    const t = await api("GET", `/api/tasks/${taskId}?history_limit=0`);
    renderLinks(t.links);
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
}

async function addComment() {
  const taskId = $("#modal").dataset.taskId;
  if (!taskId) return;
  const text = $("#m-comment").value.trim();
  if (!text) return;
  try {
    await api("POST", `/api/tasks/${taskId}/comment`, { text });
    $("#m-comment").value = "";
    const t = await api("GET", `/api/tasks/${taskId}?history_limit=${HISTORY_LIMIT}`);
    renderHistory(t.history, t.history_total);
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
}

// ----------------------------------------------------------- New task

function openNewModal() {
  $("#n-title").value = "";
  $("#n-description").value = "";
  $("#n-acceptance").value = "";
  $("#n-priority").value = "normal";
  $("#n-size").value = "M";
  $("#n-status").value = "backlog";
  clearPendingImages();
  $("#n-proj-chip").textContent = state.project ? state.project.name : state.projectId;
  $("#new-modal").hidden = false;
  $("#n-title").focus();
}

function closeNewModal() {
  $("#new-modal").hidden = true;
  clearPendingImages();
  catchUpBoard();
}

async function createTask() {
  const title = $("#n-title").value.trim();
  if (!title) {
    toast("Title is required", "err");
    return;
  }
  const payload = {
    title,
    description: $("#n-description").value,
    acceptance: $("#n-acceptance").value,
    priority: $("#n-priority").value,
    size: $("#n-size").value,
    status: $("#n-status").value,
    project_id: state.projectId,
  };
  try {
    const t = await api("POST", `/api/tasks`, payload);
    const images = state.pendingImages.slice();
    let failed = 0;
    for (const p of images) {
      try {
        await uploadImage(t.id, p.file, p.name);
      } catch (e) {
        failed++;
        toast(`${p.name || "Image"}: ${e.message}`, "err");
      }
    }
    if (!failed) toast(`${t.id} created`);
    closeNewModal();
    await loadBoard();
    await loadProjects();
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
}

// ----------------------------------------------------------- Project modal (create + edit)

// editingProjId — null when creating a new project, otherwise id of the project being edited.
let editingProjId = null;
// activeSourceTab — which task-source tab is selected in the wizard ('new'|'local'|'git').
let activeSourceTab = "new";
// selectedPlanFiles — Set of plan-file paths selected in the current wizard session.
let selectedPlanFiles = new Set();

function resetSourceWizard() {
  activeSourceTab = "new";
  $$(".source-tab").forEach(t =>
    t.classList.toggle("is-active", t.dataset.source === "new")
  );
  $$(".source-pane").forEach(p =>
    p.hidden = p.dataset.pane !== "new"
  );
  selectedPlanFiles = new Set();
  $("#src-git-url").value = "";
  $("#src-git-token").value = "";
  $("#source-current").hidden = true;
  $("#source-current-text").textContent = "—";
}

function selectSourceTab(name) {
  activeSourceTab = name;
  $$(".source-tab").forEach(t =>
    t.classList.toggle("is-active", t.dataset.source === name)
  );
  $$(".source-pane").forEach(p =>
    p.hidden = p.dataset.pane !== name
  );
  if (name === "local") loadPlanCandidates();
}

// ----- Plan candidates list -----

function _humanSize(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function _humanTime(ts) {
  const now = Date.now() / 1000;
  const diff = now - ts;
  if (diff < 60)        return "just now";
  if (diff < 3600)      return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400)     return `${Math.floor(diff / 3600)} h ago`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} d ago`;
  return new Date(ts * 1000).toISOString().slice(0, 10);
}

async function loadPlanCandidates() {
  const box = $("#src-candidates");
  const path = $("#p-path").value.trim();
  if (!path) {
    box.innerHTML = `
      <div class="src-candidates__empty">
        First specify the project directory.<br>
        <button type="button" class="btn btn--ghost" data-action="pick-folder" style="margin-top:8px;">Specify directory…</button>
      </div>`;
    return;
  }
  box.innerHTML = '<div class="src-candidates__empty">Scanning…</div>';
  try {
    // Always use path from input — in edit mode the user may have just
    // picked a new path via the picker, and it isn't saved to the DB yet.
    const r = await api("GET", `/api/system/list-md-files?path=${encodeURIComponent(path)}`);
    if (!r.items || r.items.length === 0) {
      box.innerHTML = `<div class="src-candidates__empty">No .md files found in the directory. Use "Choose another folder…" below.</div>`;
      $("#src-local-file").value = "";
      return;
    }
    renderCandidates(r.items);
  } catch (e) {
    box.innerHTML = `<div class="src-candidates__empty">Error: ${escapeHTML(e.message)}</div>`;
  }
}

function renderCandidates(items) {
  const box = $("#src-candidates");
  box.innerHTML = "";
  // Auto-select all plan-files (prio ≤ 5: PLAN/BACKLOG/TASKS/TODO/ROADMAP).
  // CLAUDE.md/README.md/etc. are prio 7+, left unchecked.
  selectedPlanFiles = new Set(
    items.filter(it => it.prio <= 5).map(it => it.file)
  );
  // If none qualify (all low-priority) — check the first so the wizard isn't empty.
  if (selectedPlanFiles.size === 0 && items.length > 0) {
    selectedPlanFiles.add(items[0].file);
  }
  for (const it of items) {
    box.appendChild(_candidateEl(it));
  }
  _updateCandidatesCounter();
}

function _candidateEl(it) {
  const sel = selectedPlanFiles.has(it.file);
  const el = document.createElement("div");
  el.className = "src-candidate";
  if (sel) el.classList.add("is-selected");
  el.dataset.file = it.file;
  el.innerHTML = `
    <span class="src-candidate__check">${sel ? "☑" : "☐"}</span>
    <span class="src-candidate__name">${escapeHTML(it.file)}</span>
    <span class="src-candidate__meta">${_humanSize(it.size)} · ${_humanTime(it.modified)}</span>
  `;
  el.addEventListener("click", () => toggleCandidate(it.file));
  return el;
}

function toggleCandidate(file) {
  if (selectedPlanFiles.has(file)) selectedPlanFiles.delete(file);
  else selectedPlanFiles.add(file);
  const el = $(`.src-candidate[data-file="${CSS.escape(file)}"]`);
  if (el) {
    const sel = selectedPlanFiles.has(file);
    el.classList.toggle("is-selected", sel);
    const check = el.querySelector(".src-candidate__check");
    if (check) check.textContent = sel ? "☑" : "☐";
  }
  _updateCandidatesCounter();
}

function _updateCandidatesCounter() {
  const counter = $("#src-candidates-counter");
  if (counter) counter.textContent = `Selected: ${selectedPlanFiles.size}`;
}


async function showCurrentSource(projectId) {
  // Fetch the project's current source (if any). 404 = none.
  try {
    const src = await api("GET", `/api/projects/${projectId}/source`);
    let label;
    if (src.type === "plan_md") {
      const files = src.config.files || (src.config.file ? [src.config.file] : []);
      label = files.length > 0
        ? `Plan files (${files.length}): ${files.join(", ")}`
        : `Plan: ${JSON.stringify(src.config)}`;
    } else if (src.type === "git") {
      label = `Git: ${src.config.repo_url}`;
    } else {
      label = `${src.type}: ${JSON.stringify(src.config)}`;
    }
    if (src.last_sync_at) label += ` · sync: ${src.last_sync_at.slice(5,16).replace("T"," ")}`;
    $("#source-current").hidden = false;
    $("#source-current-text").textContent = label;
  } catch (e) {
    $("#source-current").hidden = true;
  }
}

// ---- Settings (board-wide agent limits) ----
function httpErrorMessage(e) {
  let msg = e.message;
  const m = msg.match(/^HTTP \d+: (.*)$/s);
  if (m) {
    try {
      const d = JSON.parse(m[1]).detail;
      if (Array.isArray(d)) msg = (d[0] && d[0].msg) || msg;
      else if (d) msg = d;
    } catch { msg = m[1]; }
  }
  return msg;
}

const SETTINGS_FIELDS = {
  max_workers_total: "#s-max-total",
  max_workers_per_project: "#s-max-per-project",
  max_reviewers: "#s-max-reviewers",
};
let loadedSettings = null;

async function fetchSettings() {
  loadedSettings = await api("GET", "/api/settings");
  return loadedSettings;
}

// ----------------------------------------------------------- Agents panel

let agentsData = null;
let agentsClock = null;

async function loadAgents() {
  try {
    agentsData = await api("GET", "/api/agents");
  } catch { return; }
  renderAgentsButton(agentsData);
  updateRunningBadges();
  if (!$("#agents-modal").hidden) renderAgentsPanel(agentsData);
}

function renderAgentsButton(data) {
  const btn = $("#btn-agents");
  if (!btn || !data) return;
  const c = data.counts || {};
  const n = (c.workers || 0) + (c.jobs_running || 0) + (data.main && data.main.enabled && data.main.state === "working" ? 1 : 0);
  const needs = c.needs_me || 0;
  const st = needs > 0 ? "needs" : n > 0 ? "running" : "idle";
  btn.dataset.state = st;
  btn.querySelector(".agents-btn__label").textContent =
    st === "needs" ? `${needs} needs you` : st === "running" ? `${n} running` : "idle";
  btn.setAttribute("aria-label", `Running agents: ${n}` + (needs ? `, ${needs} need you` : ""));
}

function agentsRowAttrs(projectId, taskId) {
  return taskId && projectId ? ` class="agents__row is-link" role="button" tabindex="0" data-project="${escapeHTML(projectId)}" data-task="${escapeHTML(taskId)}"` : ` class="agents__row"`;
}

function renderAgentsPanel(data) {
  const body = $("#agents-body");
  if (!data) {
    body.innerHTML = `<div class="agents__empty">Couldn't load agents. Retrying\u2026</div>`;
    return;
  }
  const focused = document.activeElement && body.contains(document.activeElement) ? document.activeElement.dataset.task : null;
  const m = data.main || {};
  const t = m.tick || {};
  const parts = [];
  const stateTxt = !m.enabled ? "autopilot off"
    : m.state ? `${AGENT_ICON[m.state] || ""} ${escapeHTML(m.state)}` : "not checked yet";
  const checked = !m.enabled || !m.state_at ? ""
    : m.state ? `checked ${escapeHTML(localTime(m.state_at))}` : `not checked since ${escapeHTML(localTime(m.state_at))}`;
  parts.push(`<section class="agents__sec"><h3>kanban-main</h3>
    <div class="agents__row"><span class="agents__main-state">${stateTxt}</span>${checked ? ` <span class="agents__muted">${checked}</span>` : ""}
    ${t.last_result ? `<div class="agents__muted">${escapeHTML(t.last_result)}</div>` : ""}
    ${t.last_error ? `<div class="agents__error">${escapeHTML(t.last_error)}</div>` : ""}</div></section>`);

  const ws = data.workers || [];
  parts.push(`<section class="agents__sec"><h3>Workers</h3>` + (ws.length ? ws.map((w) => {
    const a = w.agent || {};
    const icon = a.state && AGENT_ICON[a.state] ? `<span class="chip chip--agent chip--agent-${escapeHTML(a.state)}${w.stale ? " is-stale" : ""}" title="${escapeHTML(a.state)}">${AGENT_ICON[a.state]}</span>` : "";
    const pr = a.pr_number != null && CI_ICON[a.ci] ? `<span class="chip chip--pr chip--pr-${escapeHTML(a.ci)}" title="PR #${escapeHTML(String(a.pr_number))} \u00b7 CI ${escapeHTML(a.ci)}">#${escapeHTML(String(a.pr_number))} ${CI_ICON[a.ci]}</span>` : "";
    const q = a.state === "question" && a.detail ? `<div class="agents__question">${escapeHTML(a.detail.split("\n")[0])}</div>` : "";
    const el = w.started ? `<span class="agents__muted" data-started="${escapeHTML(w.started)}">${escapeHTML(elapsedLong(w.started))}</span>` : "";
    return `<div${agentsRowAttrs(w.project_id, w.task_id)}><div class="agents__line">
      <span class="agents__muted">${escapeHTML(w.project_name || "")}</span> \u00b7 <strong>${escapeHTML(w.task_id)}</strong> \u00b7 ${escapeHTML(w.title || "")}
      ${icon} ${el} ${pr}</div>${q}</div>`;
  }).join("") : `<div class="agents__empty">No worker running</div>`) + `</section>`);

  const js = data.jobs || [];
  parts.push(`<section class="agents__sec"><h3>Board jobs</h3>` + (js.length ? js.map((j) => {
    const what = j.rule === "review" ? "\u{1F50D} review" : escapeHTML(j.rule || "");
    const st = j.status === "running"
      ? `<span class="agents__muted" data-started="${escapeHTML(j.started_at || "")}" data-job="1">running ${j.started_at ? escapeHTML(elapsedLong(j.started_at)) : "0 min"}</span>`
      : `<span class="agents__muted">queued #${escapeHTML(String(j.position ?? ""))}</span>`;
    const who = j.task_id ? `<strong>${escapeHTML(j.task_id)}</strong> \u00b7 ${escapeHTML(j.title || "")}` : `<span class="agents__muted">(card deleted)</span>`;
    return `<div${agentsRowAttrs(j.project_id, j.task_id)}><div class="agents__line">${j.project_id ? `<span class="agents__muted">${escapeHTML(projectName(j.project_id))}</span> \u00b7 ` : ""}${who} \u00b7 ${what} \u00b7 ${st}</div></div>`;
  }).join("") : `<div class="agents__empty">No board job</div>`) + `</section>`);

  body.innerHTML = parts.join("");
  if (focused) {
    const row = [...body.querySelectorAll("[data-task]")].find((el) => el.dataset.task === focused);
    if (row) row.focus();
  }
}

function projectName(id) {
  const p = (state.projects || []).find((x) => x.id === id);
  return p ? p.name : id;
}

function tickAgentsElapsed() {
  $$("#agents-body [data-started]").forEach((el) => {
    const s = el.dataset.started;
    if (!s) return;
    el.textContent = el.dataset.job ? `running ${elapsedLong(s)}` : elapsedLong(s);
  });
}

async function openAgentsPanel() {
  if (!agentsData) await loadAgents();
  renderAgentsPanel(agentsData);
  $("#agents-modal").hidden = false;
  clearInterval(agentsClock);
  agentsClock = setInterval(tickAgentsElapsed, 60000);
  loadAgents();
}

function closeAgentsPanel() {
  if ($("#agents-modal").hidden) return;
  clearInterval(agentsClock);
  agentsClock = null;
  $("#agents-modal").hidden = true;
  catchUpBoard();
}

async function onAgentsRowClick(e) {
  const row = e.target.closest(".agents__row.is-link");
  if (!row) return;
  const { project, task } = row.dataset;
  closeAgentsPanel();
  if (project !== state.projectId) {
    navigateTo(project);
    await loadBoard();
    renderSidebar();
  }
  openTaskModal(task);
}

async function openSettings() {
  try {
    await fetchSettings();
  } catch (e) {
    toast(`Failed to load settings: ${httpErrorMessage(e)}`, "err");
    return;
  }
  for (const [k, sel] of Object.entries(SETTINGS_FIELDS)) $(sel).value = loadedSettings[k];
  $("#s-autopilot-enabled").checked = !!loadedSettings.autopilot_enabled;
  const sel = $("#s-profile");
  sel.innerHTML = PROFILES.map(p => `<option value="${p}">${PROFILE_LABELS[p]}</option>`).join("");
  sel.value = currentProfile();
  $("#settings-modal").hidden = false;
  $("#s-max-total").focus();
  refreshAutopilot();
  stopAutopilotPoll();
  autopilotTimer = setInterval(refreshAutopilot, 5000);
}

function closeSettings() {
  stopAutopilotPoll();
  $("#settings-modal").hidden = true;
  catchUpBoard();
}

// ---- Autopilot (inside Settings) ----
let autopilotTimer = null;
let autopilotStatus = null;

function stopAutopilotPoll() {
  if (autopilotTimer) { clearInterval(autopilotTimer); autopilotTimer = null; }
}

function autopilotLine(part) {
  if (!part || !part.last_at) return "never";
  return `${localTime(part.last_at)} — ${part.last_result ?? ""}`;
}

function renderAutopilot() {
  const st = autopilotStatus;
  if (!st) return;
  $("#s-autopilot-tick-text").textContent = autopilotLine(st.tick);
  $("#s-autopilot-sync-text").textContent = autopilotLine(st.sync);
  $("#s-autopilot-check-text").textContent = autopilotLine(st.check);
  const errs = [st.tick, st.sync, st.check].map((p) => p && p.last_error).filter(Boolean);
  const el = $("#s-autopilot-error");
  el.textContent = errs.join(" · ");
  el.hidden = errs.length === 0;
  $("#btn-autopilot-tick").disabled = !st.enabled || !!(st.tick && st.tick.running);
}

async function refreshAutopilot() {
  try {
    autopilotStatus = await api("GET", "/api/autopilot/status");
  } catch { return; }
  if ($("#settings-modal").hidden) return;
  renderAutopilot();
}

async function toggleAutopilot() {
  const box = $("#s-autopilot-enabled");
  const want = box.checked;
  try {
    const s = await api("PATCH", "/api/settings", { autopilot_enabled: want });
    if (loadedSettings) loadedSettings.autopilot_enabled = s.autopilot_enabled;
    box.checked = !!s.autopilot_enabled;
  } catch (e) {
    box.checked = !want;
    toast(httpErrorMessage(e), "err");
    return;
  }
  refreshAutopilot();
}

async function tickAutopilotNow() {
  const btn = $("#btn-autopilot-tick");
  btn.disabled = true;
  try {
    const r = await api("POST", "/api/autopilot/tick");
    toast(`Tick: ${r.result}`);
  } catch (e) {
    toast(httpErrorMessage(e), "err");
  }
  refreshAutopilot();
}

async function saveSettings() {
  const body = {};
  for (const [k, sel] of Object.entries(SETTINGS_FIELDS)) {
    const raw = $(sel).value.trim();
    const v = raw === "" ? NaN : Number(raw);
    if (!Number.isInteger(v)) { toast("Limits must be whole numbers from 1 to 20", "err"); return; }
    if (!loadedSettings || v !== loadedSettings[k]) body[k] = v;
  }
  if (Object.keys(body).length === 0) { closeSettings(); return; }
  try {
    loadedSettings = await api("PATCH", "/api/settings", body);
  } catch (e) {
    toast(httpErrorMessage(e), "err");
    return;
  }
  toast("Settings saved");
  closeSettings();
}

function setMaxWorkersField(value) {
  const el = $("#p-max-workers");
  el.value = value == null ? "" : value;
  el.placeholder = "default";
  fetchSettings().then((s) => {
    el.placeholder = `default (${s.max_workers_per_project})`;
  }).catch(() => {});
}

function openNewProj() {
  editingProjId = null;
  setMaxWorkersField(null);
  $("#p-priority").value = "normal";
  $("#proj-modal-title").textContent = "New project";
  $("#btn-create-proj").textContent = "Create";
  $("#p-name").value = "";
  $("#p-id").value = "";
  $("#p-id").disabled = false;
  $("#p-description").value = "";
  $("#p-goal").value = "";
  $("#p-path").value = "";
  $$(".swatch").forEach(s => s.classList.toggle("is-active", s.dataset.color === "#F10D30"));
  resetSourceWizard();
  $("#p-connect").checked = true;    // new project: offer .mcp.json by default
  $("#proj-modal").hidden = false;
  $("#p-name").focus();
}

function openEditProj(p) {
  editingProjId = p.id;
  $("#proj-modal-title").textContent = `Project: ${p.name}`;
  $("#btn-create-proj").textContent = "Save";
  $("#p-name").value = p.name;
  $("#p-id").value = p.id;
  $("#p-id").disabled = true;     // id is immutable (FK on tasks)
  $("#p-description").value = p.description || "";
  $("#p-goal").value = p.goal || "";
  $("#p-path").value = p.path || "";
  setMaxWorkersField(p.max_workers);
  $("#p-priority").value = p.priority || "normal";
  $$(".swatch").forEach(s => s.classList.toggle("is-active", s.dataset.color === p.color));
  resetSourceWizard();
  showCurrentSource(p.id);
  // Editing (renaming, recolouring) must not rewrite .mcp.json behind the
  // user's back — only when they tick the box.
  $("#p-connect").checked = false;
  $("#proj-modal").hidden = false;
  $("#p-name").focus();
}

function closeNewProj() {
  $("#proj-modal").hidden = true;
  editingProjId = null;
  catchUpBoard();
}

async function saveProj() {
  const name = $("#p-name").value.trim();
  const id = $("#p-id").value.trim();
  const path = $("#p-path").value.trim();
  const description = $("#p-description").value.trim();
  const goal = $("#p-goal").value.trim();
  const colorEl = $(".swatch.is-active");
  const color = colorEl ? colorEl.dataset.color : "#F10D30";
  // The icon is auto-generated from the first letter of the name; the
  // backend does the same when icon is empty (see Store.create_project).
  const icon = "";
  if (!name) { toast("Name is required", "err"); return; }
  const mwRaw = $("#p-max-workers").value.trim();
  const maxWorkers = mwRaw === "" ? null : Number(mwRaw);
  if (maxWorkers !== null && (!Number.isInteger(maxWorkers) || maxWorkers < 1 || maxWorkers > 20)) {
    toast("Max workers: a whole number from 1 to 20, or empty", "err");
    $("#p-max-workers").focus();
    return;
  }
  const priority = $("#p-priority").value;

  // Pre-validation: types new/local require a path. Otherwise the wizard does
  // nothing and the user ends up with an empty board.
  if ((activeSourceTab === "new" || activeSourceTab === "local") && !path) {
    toast("First specify the project directory (field \"Project directory\")", "err");
    $("#p-path").focus();
    $("#p-path").classList.add("field--error");
    setTimeout(() => $("#p-path").classList.remove("field--error"), 2000);
    return;
  }
  if (activeSourceTab === "local") {
    if (selectedPlanFiles.size === 0) {
      toast("Tick at least one plan file", "err");
      return;
    }
  }
  if (activeSourceTab === "git") {
    const url = $("#src-git-url").value.trim();
    if (!url) {
      toast("Enter the repository URL (or switch to another source)", "err");
      $("#src-git-url").focus();
      return;
    }
  }

  // Save base project (create or edit)
  let savedId = editingProjId;
  if (editingProjId) {
    try {
      await api("PATCH", `/api/projects/${editingProjId}`, {
        name, color, icon, path, max_workers: maxWorkers, priority,
        description, goal,
      });
    } catch (e) {
      toast(`Error: ${e.message}`, "err");
      return;
    }
  } else {
    if (!id) { toast("ID is required", "err"); return; }
    if (!/^[a-z][a-z0-9-]{1,31}$/.test(id)) {
      toast("ID: latin lowercase, 2-32 characters", "err");
      return;
    }
    try {
      await api("POST", "/api/projects", { id, name, color, icon, path, description, goal });
      savedId = id;
    } catch (e) {
      toast(`Error: ${e.message}`, "err");
      return;
    }
    if (maxWorkers !== null || priority !== "normal") {
      const extra = { priority };
      if (maxWorkers !== null) extra.max_workers = maxWorkers;
      try {
        await api("PATCH", `/api/projects/${id}`, extra);
      } catch (e) {
        toast(`Project settings: ${httpErrorMessage(e)}`, "err");
      }
    }
  }

  // Setup source
  const results = [];
  const sourceResult = await applySourceWizard(savedId, path);
  if (sourceResult) results.push(sourceResult);
  // Give agents in that directory the kanban tools (.mcp.json + CLAUDE.md).
  if (path && $("#p-connect").checked) {
    try {
      const c = await api("POST", `/api/projects/${savedId}/connect`, {});
      results.push(`.mcp.json → server "${c.alias}"`);
    } catch (e) {
      toast(`Connect Claude Code: ${e.message}`, "err");
    }
  }
  const suffix = results.length ? " · " + results.join(" · ") : "";

  toast(editingProjId ? `Project ${name} saved${suffix}` : `Project ${name} created${suffix}`);
  closeNewProj();
  await loadProjects();
  if (!editingProjId) navigateTo(savedId);
  await loadBoard();
  renderSidebar();
}

// Apply the source-wizard outcome for `projectId`. Returns a short
// description for the toast, or null if nothing was done.
async function applySourceWizard(projectId, path) {
  const tab = activeSourceTab;
  // Types new/local need a path. Git does not.
  if ((tab === "new" || tab === "local") && !path) {
    return null;          // user did not specify a directory — skip setup
  }
  try {
    if (tab === "new") {
      const r = await api("POST", `/api/projects/${projectId}/source/plan-new`);
      return `created ${r.plan_md.split("/").pop()}`;
    }
    if (tab === "local") {
      const files = Array.from(selectedPlanFiles);
      if (files.length === 0) return null;
      const r = await api("POST", `/api/projects/${projectId}/source/plan-local`, { files });
      const c = r.imported || {};
      return `imported from ${files.length} file(s): ${c.created || 0} created, ${c.skipped || 0} skipped`;
    }
    if (tab === "git") {
      const repo_url = $("#src-git-url").value.trim();
      const token = $("#src-git-token").value;
      if (!repo_url) return null;
      await api("POST", `/api/projects/${projectId}/source/git`, { repo_url, token });
      return token ? "git connected · token saved" : "git connected";
    }
  } catch (e) {
    toast(`Task source: ${e.message}`, "err");
  }
  return null;
}

// Open the native folder picker (macOS Finder / Linux zenity / Windows FBD).
async function pickFolder() {
  const btn = $("#btn-pick-folder");
  if (btn) {
    btn.disabled = true;
    btn.dataset.oldText = btn.textContent;
    btn.textContent = "Opening…";
  }
  try {
    const r = await api("POST", "/api/system/pick-folder");
    if (r.cancelled) return;
    if (r.path) {
      $("#p-path").value = r.path;
      $("#p-path").classList.remove("field--error");
      // If local is active — reload candidates with the new path.
      if (activeSourceTab === "local") loadPlanCandidates();
    }
  } catch (e) {
    if (String(e.message).includes("HTTP 501")) {
      toast("Native picker not available — enter the path manually", "err");
    } else {
      toast(`Picker: ${e.message}`, "err");
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = btn.dataset.oldText || "Choose…";
    }
  }
}

// Auto-fill id from name (only in create mode)
function autoFillProjId() {
  if (editingProjId) return;
  const idInput = $("#p-id");
  if (idInput.value) return;
  const slug = $("#p-name").value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32);
  if (slug && /^[a-z]/.test(slug)) idInput.value = slug;
}

// ----------------------------------------------------------- Snapshot

async function snapshot() {
  try {
    const r = await api("POST", `/api/snapshot`);
    toast(`Snapshot → ${r.path.split("/").pop()}`);
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
}

// ----------------------------------------------------------- Sidebar toggle

function toggleSidebar() {
  state.sidebarCollapsed = !state.sidebarCollapsed;
  localStorage.setItem(LS.SIDEBAR, state.sidebarCollapsed ? "collapsed" : "open");
  $("#sidebar").classList.toggle("is-collapsed", state.sidebarCollapsed);
}

// ----------------------------------------------------------- Theme

function toggleTheme() {
  state.theme = state.theme === "light" ? "dark" : "light";
  localStorage.setItem(LS.THEME, state.theme);
  document.documentElement.setAttribute("data-theme", state.theme);
}

// ----------------------------------------------------------- Claude auth indicator

async function refreshClaudeAuth() {
  const btn = $("#btn-claude-auth");
  if (!btn) return;
  try {
    const r = await api("GET", "/api/system/claude-auth-status");
    btn.classList.remove("claude-auth--ok", "claude-auth--no", "claude-auth--unknown", "is-busy");
    // Shown only when it needs attention: reviews can't run without a signed-in CLI.
    btn.hidden = !!(r.available && r.loggedIn);
    if (!r.available) {
      btn.classList.add("claude-auth--no");
      btn.title = "Claude CLI not found — install Claude Code";
    } else if (r.loggedIn) {
      btn.classList.add("claude-auth--ok");
      btn.title = `Claude CLI: signed in (${r.authMethod || "ok"})`;
    } else {
      btn.classList.add("claude-auth--no");
      btn.title = "Claude CLI: NOT signed in — click to log in";
    }
  } catch (e) {
    btn.classList.remove("claude-auth--ok", "claude-auth--unknown");
    btn.classList.add("claude-auth--no");
    btn.hidden = false;
    btn.title = `Status check failed: ${e.message}`;
  }
}

async function clickClaudeAuth() {
  const btn = $("#btn-claude-auth");
  if (!btn) return;
  // If already signed in — click does nothing (just a status toast).
  if (btn.classList.contains("claude-auth--ok")) {
    toast("Claude CLI is signed in");
    return;
  }
  btn.classList.add("is-busy");
  try {
    const r = await api("POST", "/api/system/claude-auth-login");
    toast(`Browser login launched (pid ${r.pid}). Finish OAuth and wait ~10 s.`);
    // Re-poll after 10/30/60 s.
    [10, 25, 60].forEach(sec => setTimeout(refreshClaudeAuth, sec * 1000));
  } catch (e) {
    toast(`Auth login: ${e.message}`, "err");
    btn.classList.remove("is-busy");
  }
}

// ----------------------------------------------------------- Profile

function currentProfile() {
  return document.documentElement.getAttribute("data-profile") || "standard";
}
function setProfile(name) {
  if (!PROFILES.includes(name)) return;
  document.documentElement.setAttribute("data-profile", name);
  localStorage.setItem(LS.PROFILE, name);
  const sel = $("#s-profile");
  if (sel) sel.value = name;
}
function toggleProfile() {
  const next = PROFILES[(PROFILES.indexOf(currentProfile()) + 1) % PROFILES.length];
  setProfile(next);
  toast(`Theme style: ${PROFILE_LABELS[next]}`);
}

// ----------------------------------------------------------- Loaders

// ----------------------------------------------------------- Automation pause

async function refreshAutomation() {
  try {
    const st = await api("GET", "/api/automation/status");
    state.automationPaused = !!(st.rules && st.rules.paused);
  } catch { return; }
  const btn = $("#btn-automation");
  btn.classList.toggle("is-paused", state.automationPaused);
  btn.textContent = state.automationPaused ? "▶" : "⏸";
  btn.title = state.automationPaused
    ? "Automation is PAUSED — rules and agent launches are off. Click to resume."
    : "Pause automation (rules, agent launches)";
  $("#paused-banner").hidden = !state.automationPaused;
}

async function toggleAutomation() {
  const next = !state.automationPaused;
  try {
    await api("POST", "/api/automation/pause", { paused: next });
    toast(next ? "Automation paused" : "Automation resumed");
  } catch (e) {
    toast(`Error: ${e.message}`, "err");
  }
  await refreshAutomation();
}

// ----------------------------------------------------------- Live updates (/ws)

let liveSocket = null;
let liveConnected = false;
let liveRetry = 0;
let liveBoardTimer = null;
let liveBoardFirst = 0;  // when the pending debounced reload was first requested
const LIVE_DEBOUNCE_MS = 300;
const LIVE_MAX_WAIT_MS = 1000;
const LIVE_SAFETY_MS = 60000;

function setLiveDot(on) {
  liveConnected = on;
  const dot = $("#live-dot");
  if (!dot) return;
  const text = on ? "Live updates" : "Offline \u2014 polling every 10 s";
  dot.dataset.live = on ? "on" : "off";
  dot.title = text;
  dot.setAttribute("aria-label", text);
}

// Debounced reload of board and sidebar (badges, Needs me chip, tab title).
// A steady stream of messages cannot postpone it past LIVE_MAX_WAIT_MS.
function scheduleBoardReload() {
  const now = Date.now();
  if (!liveBoardTimer) liveBoardFirst = now;
  clearTimeout(liveBoardTimer);
  const wait = Math.max(0, Math.min(LIVE_DEBOUNCE_MS, liveBoardFirst + LIVE_MAX_WAIT_MS - now));
  liveBoardTimer = setTimeout(() => {
    liveBoardTimer = null;
    loadBoard();
    loadProjects();
  }, wait);
}

let liveAgentsTimer = null;
// ----------------------------------------------------------- Statistics (T-335)

const STATS_TZ = (() => {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; }
})();
const STATS_PERIODS = ["today", "7d", "30d", "all"];
const statsView = {
  period: STATS_PERIODS.includes(localStorage.getItem(LS.STATS_PERIOD)) ? localStorage.getItem(LS.STATS_PERIOD) : "7d",
  metric: "cards_done",
  project: "",
  data: null,
  failed: false,   // the last load failed: show the error, not "Loading…"
  seq: 0,          // numbers each load; only the latest one's answer is drawn
  options: null,   // the project list and body last drawn, to skip a redraw
  html: null,      // that changes nothing (an open dropdown and focus are kept)
  timer: null,
};

async function loadStats() {
  const seq = ++statsView.seq;
  const q = new URLSearchParams({ tz: STATS_TZ });
  if (statsView.project) q.set("project", statsView.project);
  let data = null;
  try {
    data = await api("GET", `/api/stats?${q}`);
  } catch {
    if (seq !== statsView.seq) return;
    statsView.data = null;
    statsView.failed = true;
    if (!$("#stats-modal").hidden) renderStats();
    return;
  }
  if (seq !== statsView.seq) return;
  statsView.data = data;
  statsView.failed = false;
  if (!$("#stats-modal").hidden) renderStats();
}

function scheduleStatsReload() {
  if ($("#stats-modal").hidden) return;
  clearTimeout(statsView.timer);
  statsView.timer = setTimeout(() => { statsView.timer = null; loadStats(); }, 1000);
}

function fmtStat(value, unit) {
  return unit === "hours" ? `${Number(value).toFixed(1)} h` : String(value);
}

function barPath(x, y, w, h) {
  // a bar with 4px rounded data end, anchored square on the baseline
  const r = Math.min(4, h, w / 2);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

function statsChart(daily, metric) {
  const W = 600, H = 120, top = 14, base = 100, gap = 2;
  const n = daily.length;
  const bw = (W - gap * (n - 1)) / n;
  const values = daily.map((d) => Number(d[metric.key]) || 0);
  const max = Math.max(...values, 0);
  const scale = max > 0 ? (base - top) / max : 0;
  const fmtDay = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const bars = daily.map((d, i) => {
    const v = values[i];
    const x = i * (bw + gap);
    const h = v * scale;
    const tip = `${fmtDay(d.date)}: ${fmtStat(v, metric.unit)}`;
    return `<g class="stats__bar"><title>${escapeHTML(tip)}</title>`
      + `<rect class="stats__hit" x="${x.toFixed(2)}" y="0" width="${bw.toFixed(2)}" height="${base}"></rect>`
      + (h > 0 ? `<path d="${barPath(+x.toFixed(2), +(base - h).toFixed(2), +bw.toFixed(2), +h.toFixed(2))}"></path>` : "")
      + `</g>`;
  }).join("");
  const label = max > 0 ? `<text class="stats__axis" x="0" y="10">${escapeHTML(fmtStat(max, metric.unit))}</text>` : "";
  return `<svg class="stats__chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${escapeHTML(metric.label)} per day, last 30 days">
    ${label}<line class="stats__baseline" x1="0" x2="${W}" y1="${base}" y2="${base}"></line>${bars}
    <text class="stats__axis" x="0" y="${H - 4}">${escapeHTML(fmtDay(daily[0].date))}</text>
    <text class="stats__axis" x="${W}" y="${H - 4}" text-anchor="end">Today</text></svg>`;
}

function statsTable(d) {
  if (!d.projects.length) return "";
  const rows = d.projects.filter((p) => d.metrics.some((m) => p.totals[statsView.period][m.key].value));
  const quiet = d.projects.length - rows.length;
  const head = `<tr><th>Project</th>${d.metrics.map((m) => `<th>${escapeHTML(m.label)}</th>`).join("")}</tr>`;
  const body = rows.map((p) => `<tr class="is-link" tabindex="0" data-project="${escapeHTML(p.id)}" title="Show only ${escapeHTML(p.name)}">
    <td>${escapeHTML(p.name)}</td>${d.metrics.map((m) => {
      const v = p.totals[statsView.period][m.key];
      return `<td>${escapeHTML(fmtStat(v.value, m.unit))}${v.exact ? "" : `<span class="stats__est" title="${escapeHTML(v.note)}">~</span>`}</td>`;
    }).join("")}</tr>`).join("");
  return `<section class="stats__sec"><h3>Per project</h3>
    ${rows.length ? `<div class="stats__table-wrap"><table class="stats__table"><thead>${head}</thead><tbody>${body}</tbody></table></div>` : ""}
    ${quiet ? `<div class="agents__muted">${quiet} project${quiet > 1 ? "s" : ""} with no activity in this period</div>` : ""}</section>`;
}

function renderStats() {
  $$("#stats-periods .stats__period").forEach((b) => {
    const on = b.dataset.period === statsView.period;
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-selected", String(on));
  });
  const sel = $("#stats-project");
  const projects = (state.projects || []).filter((p) => !p.archived || p.id === statsView.project);
  const options = `<option value="">All projects</option>`
    + projects.map((p) => `<option value="${escapeHTML(p.id)}">${escapeHTML(p.name)}</option>`).join("");
  if (statsView.options !== options) {
    statsView.options = options;
    sel.innerHTML = options;
  }
  if (sel.value !== statsView.project) sel.value = statsView.project;
  const d = statsView.data;
  if (!d) {
    paintStatsBody(statsView.failed
      ? `<div class="agents__empty">Couldn't load statistics. Retrying…</div>`
      : `<div class="agents__empty">Loading…</div>`);
    return;
  }
  const totals = d.totals[statsView.period];
  const metric = d.metrics.find((m) => m.key === statsView.metric) || d.metrics[0];
  const tiles = d.metrics.map((m) => {
    const v = totals[m.key];
    const on = m.key === metric.key;
    return `<button class="stats__tile${on ? " is-active" : ""}" data-metric="${m.key}" aria-pressed="${on}" title="${escapeHTML(v.note)}">
      <span class="stats__value">${escapeHTML(fmtStat(v.value, m.unit))}${v.exact ? "" : `<span class="stats__est" aria-label="estimate">~</span>`}</span>
      <span class="stats__label">${escapeHTML(m.label)}</span></button>`;
  }).join("");
  const selNote = totals[metric.key];
  paintStatsBody(`<div class="stats__tiles">${tiles}</div>
    <p class="stats__note">${selNote.exact ? "Exact. " : "~ Estimate. "}${escapeHTML(selNote.note)}</p>
    <section class="stats__sec"><h3>${escapeHTML(metric.label)} per day, last 30 days</h3>${statsChart(d.daily, metric)}</section>
    ${statsTable(d)}
    <p class="agents__muted stats__foot">Times in ${escapeHTML(d.tz)} · ${d.running} worker${d.running === 1 ? "" : "s"} running now</p>`);
}

// Live events redraw the dialog about once a second: skip a redraw that
// changes nothing, and keep focus on the same tile or row across one that does.
function paintStatsBody(html) {
  if (statsView.html === html) return;
  statsView.html = html;
  const body = $("#stats-body");
  const a = document.activeElement;
  const focus = a && body.contains(a)
    ? (a.dataset.metric ? `[data-metric="${a.dataset.metric}"]`
      : a.dataset.project ? `tr[data-project="${CSS.escape(a.dataset.project)}"]` : null)
    : null;
  body.innerHTML = html;
  const again = focus && body.querySelector(focus);
  if (again) again.focus({ preventScroll: true });
}

async function openStats() {
  $("#stats-modal").hidden = false;
  renderStats();
  await loadStats();
}

function closeStats() {
  if ($("#stats-modal").hidden) return;
  clearTimeout(statsView.timer);
  statsView.timer = null;
  $("#stats-modal").hidden = true;
}

function setStatsProject(id) {
  statsView.project = id || "";
  renderStats();
  loadStats();
}

function wireStats() {
  $("#btn-stats").addEventListener("click", openStats);
  $$("[data-close-stats]").forEach((el) => el.addEventListener("click", closeStats));
  $("#stats-periods").addEventListener("click", (e) => {
    const b = e.target.closest(".stats__period");
    if (!b) return;
    statsView.period = b.dataset.period;
    localStorage.setItem(LS.STATS_PERIOD, statsView.period);
    renderStats();
  });
  $("#stats-project").addEventListener("change", (e) => setStatsProject(e.target.value));
  const body = $("#stats-body");
  body.addEventListener("click", (e) => {
    const tile = e.target.closest(".stats__tile");
    if (tile) {
      statsView.metric = tile.dataset.metric;
      renderStats();
      return;
    }
    const row = e.target.closest("tr.is-link");
    if (row) setStatsProject(row.dataset.project);
  });
  body.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest("tr.is-link");
    if (!row) return;
    e.preventDefault();
    setStatsProject(row.dataset.project);
  });
}

function scheduleAgentsReload() {
  clearTimeout(liveAgentsTimer);
  liveAgentsTimer = setTimeout(() => { liveAgentsTimer = null; loadAgents(); }, LIVE_DEBOUNCE_MS);
}

function connectLive() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  let ws;
  try {
    ws = new WebSocket(`${proto}//${location.host}/ws`);
  } catch {
    setLiveDot(false);
    return;
  }
  liveSocket = ws;
  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "hello") {
      liveRetry = 0;
      setLiveDot(true);
      // Catch up on anything missed while disconnected.
      scheduleBoardReload();
      scheduleAgentsReload();
      if (state.modalTask) reloadOpenTask(state.modalTask.id);
      return;
    }
    onLiveMessage(msg);
  };
  ws.onclose = () => {
    if (liveSocket !== ws) return;
    setLiveDot(false);
    const delay = Math.min(30000, 1000 * 2 ** liveRetry++);
    setTimeout(connectLive, delay);
  };
  ws.onerror = () => { try { ws.close(); } catch {} };
}

function onLiveMessage(msg) {
  switch (msg.type) {
    case "task":
    case "agent":
    case "jobs":
      scheduleAgentsReload();
      if (msg.type !== "jobs") scheduleStatsReload();
      scheduleBoardReload();  // also refreshes badges for other projects
      if (msg.id && state.modalTask && state.modalTask.id === msg.id) {
        reloadOpenTask(msg.id);
        if (msg.type === "jobs") refreshOpenReview(msg.id);
      }
      break;
    case "project":
      if (msg.id === state.projectId) scheduleBoardReload();
      else loadProjects();
      break;
    case "autopilot":
      scheduleAgentsReload();
      if (!$("#settings-modal").hidden) refreshAutopilot();
      break;
  }
}

async function loadProjects() {
  try {
    const r = await api("GET", "/api/projects?include_archived=true");
    state.projects = r.projects;
    renderSidebar();
  } catch (e) {
    toast(`Failed to load projects: ${e.message}`, "err");
  }
}

// A board reload skipped because a modal was open or a drag was running is
// remembered here and replayed by catchUpBoard() once the blocker is gone.
let boardDirty = false;
function catchUpBoard() {
  if (boardDirty) scheduleBoardReload();
}

async function loadBoard() {
  if (!state.projectId) return;
  if (state.isDragging
    || $("#modal").hidden === false
    || $("#new-modal").hidden === false
    || $("#proj-modal").hidden === false
    || $("#settings-modal").hidden === false
    || $("#agents-modal").hidden === false
    || document.querySelector(".col__quickadd-form")) {
    boardDirty = true;
    return;
  }
  boardDirty = false;
  // The user may switch project while this request is in flight: an answer
  // for a project that is no longer selected is dropped, not drawn.
  const asked = state.projectId;
  try {
    const qs = `project=${encodeURIComponent(asked)}` +
      (state.showArchived ? "&include_archived=true" : "");
    const board = await api("GET", `/api/board?${qs}`);
    if (asked !== state.projectId) return;
    render(board);
  } catch (e) {
    if (asked !== state.projectId) return;
    if (String(e.message).includes("HTTP 404")) {
      // Project not found — fall back to the first available
      const fallback = state.projects.find(p => !p.archived);
      if (fallback && fallback.id !== state.projectId) {
        navigateTo(fallback.id, { replace: true });
        await loadBoard();
      } else {
        toast("No projects available", "err");
      }
    } else {
      toast(`Network: ${e.message}`, "err");
    }
  }
}

// ----------------------------------------------------------- Search

let searchDebounce = null;
function onSearchInput(e) {
  const v = e.target.value;
  $("#btn-search-clear").hidden = !v;
  clearTimeout(searchDebounce);
  searchDebounce = setTimeout(() => {
    state.search = v.trim();
    applyFilters();
  }, 120);
}

function clearSearch() {
  $("#search").value = "";
  $("#btn-search-clear").hidden = true;
  state.search = "";
  applyFilters();
}

// ----------------------------------------------------------- Filter chips

function toggleFilter(filter) {
  if (state.filters.has(filter)) state.filters.delete(filter);
  else state.filters.add(filter);
  $$(`#filters .filter-chip`).forEach(b => {
    b.classList.toggle("is-on", state.filters.has(b.dataset.filter));
  });
  applyFilters();
}

// ----------------------------------------------------------- Middle-click pan

function initMiddleClickPan() {
  const board = $("#board");
  if (!board) return;
  let panning = false;
  let startX = 0;
  let startScrollLeft = 0;

  board.addEventListener("mousedown", (e) => {
    if (e.button !== 1) return;     // middle button only
    e.preventDefault();             // suppress the native autoscroll cursor
    panning = true;
    startX = e.clientX;
    startScrollLeft = board.scrollLeft;
    document.body.style.cursor = "grabbing";
    board.style.cursor = "grabbing";
  });

  document.addEventListener("mousemove", (e) => {
    if (!panning) return;
    e.preventDefault();
    const dx = e.clientX - startX;
    board.scrollLeft = startScrollLeft - dx;
  });

  const stop = () => {
    if (!panning) return;
    panning = false;
    document.body.style.cursor = "";
    board.style.cursor = "";
  };
  document.addEventListener("mouseup", (e) => {
    if (e.button === 1) stop();
  });
  // Release if the window loses focus
  window.addEventListener("blur", stop);
}

// ----------------------------------------------------------- Init

document.addEventListener("DOMContentLoaded", async () => {
  state.projectId = parseRoute();

  // Modal close handlers
  $$("[data-close]").forEach((el) => el.addEventListener("click", closeModal));
  $$("[data-close-new]").forEach((el) => el.addEventListener("click", closeNewModal));
  $$("[data-close-proj]").forEach((el) => el.addEventListener("click", closeNewProj));
  $$("[data-close-settings]").forEach((el) => el.addEventListener("click", closeSettings));
  $("#btn-settings").addEventListener("click", openSettings);
  $$("[data-close-agents]").forEach((el) => el.addEventListener("click", closeAgentsPanel));
  $("#btn-agents").addEventListener("click", openAgentsPanel);
  wireStats();
  $("#agents-body").addEventListener("click", onAgentsRowClick);
  $("#agents-body").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    if (!e.target.closest(".agents__row.is-link")) return;
    e.preventDefault();
    onAgentsRowClick(e);
  });
  $("#btn-save-settings").addEventListener("click", saveSettings);
  $("#s-autopilot-enabled").addEventListener("change", toggleAutopilot);
  $("#btn-autopilot-tick").addEventListener("click", tickAutopilotNow);

  // Buttons
  $("#btn-save").addEventListener("click", saveModal);
  $("#btn-add-link").addEventListener("click", addLink);
  $("#btn-add-image").addEventListener("click", () => $("#m-image-input").click());
  $("#m-image-input").addEventListener("change", (e) => {
    attachImages(imageFiles(e.target.files));
    e.target.value = "";
  });
  $("#btn-n-add-image").addEventListener("click", () => $("#n-image-input").click());
  $("#n-image-input").addEventListener("change", (e) => {
    addPendingImages(imageFiles(e.target.files));
    e.target.value = "";
  });
  document.addEventListener("paste", onPaste);
  initImageDrop($("#modal"));
  initImageDrop($("#new-modal"));
  $("#btn-add-comment").addEventListener("click", addComment);
  $("#btn-new").addEventListener("click", openNewModal);
  $("#btn-create").addEventListener("click", createTask);
  $("#btn-settings-snapshot").addEventListener("click", snapshot);
  $("#s-profile").addEventListener("change", e => setProfile(e.target.value));
  $("#btn-theme").addEventListener("click", toggleTheme);
  $("#btn-claude-auth").addEventListener("click", clickClaudeAuth);
  $("#btn-automation").addEventListener("click", toggleAutomation);
  $("#btn-automerge").addEventListener("click", toggleAutoMerge);
  $("#btn-review").addEventListener("click", reviewTask);
  $("#btn-approve").addEventListener("click", approveTask);
  $("#btn-resume-automation").addEventListener("click", toggleAutomation);
  $("#btn-archive-task").addEventListener("click", toggleArchiveTask);
  $("#m-id").addEventListener("click", copyTaskLink);
  $("#m-priority").addEventListener("change", syncModalPriority);
  FIT_FIELDS.forEach((sel) => $(sel).addEventListener("input", (e) => fitField(e.target)));
  // Re-fit once web fonts land (glyph widths change line breaks) and on resize.
  const refit = () => { if (!$("#modal").hidden) fitTitle(); };
  if (document.fonts) document.fonts.ready.then(refit);
  window.addEventListener("resize", refit);
  ["#m-title", "#m-blocker"].forEach((sel) => $(sel).addEventListener("keydown", (e) => {
    if (e.key === "Enter") e.preventDefault();   // one-line values; the field only wraps
  }));
  $("#m-comment").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); addComment(); }
  });
  $("#m-link-value").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); addLink(); }
  });
  refreshAutomation();
  setInterval(refreshAutomation, 30000);
  $("#btn-sidebar").addEventListener("click", toggleSidebar);
  // Initial claude auth state + periodic refresh every 60 s
  refreshClaudeAuth();
  setInterval(refreshClaudeAuth, 60000);
  $("#btn-new-proj").addEventListener("click", openNewProj);
  $("#btn-create-proj").addEventListener("click", saveProj);
  // Source-wizard tabs
  $$(".source-tab").forEach(t =>
    t.addEventListener("click", () => selectSourceTab(t.dataset.source))
  );
  // On path change — refetch candidates (if local mode is active)
  $("#p-path").addEventListener("change", () => {
    if (activeSourceTab === "local") loadPlanCandidates();
  });

  // Delegated click handler for [data-action="..."] — works for
  // dynamically inserted buttons (inline in src-candidates__empty)
  // and across pane re-renders.
  document.body.addEventListener("click", (e) => {
    const target = e.target.closest("[data-action]");
    if (!target) return;
    const action = target.dataset.action;
    console.log("[kanban] action:", action);   // diagnostic
    if (action === "pick-folder") {
      e.preventDefault();
      pickFolder();
    } else if (action === "refresh-candidates") {
      e.preventDefault();
      loadPlanCandidates();
    }
  });

  // Project name → auto-slug
  $("#p-name").addEventListener("input", autoFillProjId);

  // Color palette
  $$(".swatch").forEach(s => s.addEventListener("click", () => {
    $$(".swatch").forEach(x => x.classList.remove("is-active"));
    s.classList.add("is-active");
  }));

  // Archive section toggle
  $("#btn-archive-toggle").addEventListener("click", () => {
    const box = $("#proj-archive");
    const list = $("#proj-archive-list");
    const open = !box.classList.contains("is-open");
    box.classList.toggle("is-open", open);
    list.hidden = !open;
    localStorage.setItem(LS.ARCHIVE_OPEN, open ? "1" : "0");
  });

  // Search
  $("#search").addEventListener("input", onSearchInput);
  $("#btn-search-clear").addEventListener("click", clearSearch);

  // Filter chips
  $$("#filters .filter-chip").forEach(b => {
    b.addEventListener("click", () => toggleFilter(b.dataset.filter));
  });

  // Keyboard
  document.addEventListener("keydown", (e) => {
    // skip if typing in input/textarea
    const tag = (e.target.tagName || "").toLowerCase();
    const inField = tag === "input" || tag === "textarea" || tag === "select";
    if (e.key === "Escape") {
      // In a dialog's text field, the first Esc only leaves the field, so a
      // stray Esc while typing doesn't close the dialog and drop the edit.
      if (inField && e.target.closest(".modal")) {
        e.target.blur();
        return;
      }
      closeModal();
      closeNewModal();
      closeNewProj();
      closeSettings();
      closeAgentsPanel();
      closeStats();
      if (state.search) clearSearch();
      return;
    }
    if (inField) return;
    if (e.key === "/" || e.key === "?") {
      e.preventDefault();
      $("#search").focus();
    } else if (e.key === "n") {
      e.preventDefault();
      openNewModal();
    } else if (e.key === "t") {
      toggleTheme();
    } else if (e.key === "p") {
      toggleProfile();
    } else if (e.key === "\\") {
      toggleSidebar();
    } else if (e.key === "r") {
      loadBoard();
    }
  });

  // Middle-click panning: hold the wheel on the board and drag left/right.
  // Does not conflict with SortableJS drag-drop (which reacts to left-click).
  initMiddleClickPan();

  // Browser back/forward
  window.addEventListener("popstate", () => {
    const next = parseRoute();
    if (next) {
      state.projectId = next;
      loadBoard();
      renderSidebar();
    }
  });

  // Initial load: projects first, then select + board
  await loadProjects();
  const linkedTask = parseTaskRoute();
  let linked = null;
  if (linkedTask) {
    try {
      linked = await api("GET", `/api/tasks/${encodeURIComponent(linkedTask)}?history_limit=0`);
      state.projectId = linked.project_id;
      if (linked.archived_at) state.showArchived = true;
    } catch {
      toast(`Card ${linkedTask} not found`, "err");
    }
  }
  if (!state.projectId && state.projects.length > 0) {
    // URL without /p/X — priority:
    // 1) last opened from localStorage (if it still exists and isn't archived)
    // 2) first active project
    const last = localStorage.getItem(LS.LAST_PROJECT);
    const lastP = last && state.projects.find(p => p.id === last && !p.archived);
    const first = lastP || state.projects.find(p => !p.archived) || state.projects[0];
    state.projectId = first.id;
    navigateTo(state.projectId, { replace: true });
  }
  if (state.projectId) {
    await loadBoard();
    renderSidebar();
  }
  if (linked) await openTaskModal(linked.id);

  // Fast polling: only a fallback while the live socket is down.
  loadAgents();
  setInterval(() => { if (!liveConnected) { loadBoard(); loadProjects(); loadAgents(); } }, 10000);
  connectLive();

  // Safety net while connected: time-based state (stale workers, age chips),
  // links added without a history row, same-column reorders, half-open sockets.
  setInterval(() => { if (liveConnected) scheduleBoardReload(); }, LIVE_SAFETY_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") scheduleBoardReload();
  });
  window.addEventListener("online", scheduleBoardReload);
});
