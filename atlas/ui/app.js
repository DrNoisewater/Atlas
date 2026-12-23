// Atlas UI — plain JS, no build step.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, body) {
  const opt = { headers: { "X-Atlas-Token": window.ATLAS_TOKEN } };
  if (body !== undefined) { opt.method = "POST"; opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch("/api/" + path, opt);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

function bytes(b) {
  if (!b) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (b >= 1000 && i < u.length - 1) { b /= 1000; i++; }
  return (b >= 100 || i === 0 ? b.toFixed(0) : b.toFixed(1)) + " " + u[i];
}
const many = (x, thing) => n(x) + " " + (Number(x) === 1 ? thing : thing.endsWith("y") ? thing.slice(0, -1) + "ies" : thing + "s");
const n = (x) => Number(x || 0).toLocaleString();
function ago(ts) {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "just now";
  if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " days ago";
}
const date = (ts) => new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2600); }

let STATE = null;
// Anything a click started that went wrong says so, instead of doing nothing.
window.addEventListener("unhandledrejection", (e) => { if (e.reason && e.reason.message && !/fetch/i.test(e.reason.message)) toast(e.reason.message); });

// ------------------------------------------------------------------ routing
const views = { overview: renderOverview, search: renderSearchIdle, coverage: () => renderBackups(), matches: () => renderMatches(), organize: () => renderOrganize(), cleanup: renderCleanup, plan: renderPlan, settings: renderSettings };
function go() {
  const v = (location.hash.slice(1) || "overview").split("?")[0];
  $$(".view").forEach((el) => el.classList.toggle("on", el.id === "view-" + v));
  $$(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.view === v));
  if (v !== "search" || !$("#q").value.trim()) (views[v] || renderOverview)();
}
window.addEventListener("hashchange", go);

// ------------------------------------------------------------------ job polling
let lastJobRunning = false;
async function pollJob() {
  try {
    const j = await api("job");
    const box = $("#job");
    box.hidden = !j.running;
    if (j.running) {
      const titles = { compare: "Comparing with the backup", verify: "Checking backup copies", restore: "Restoring", organize: "Moving files", clean: "Moving to Atlas Trash", purge: "Emptying trash", junk: "Measuring rebuildable folders", scan: "Scanning", "quick-hash": "Matching files", "full-hash": "Confirming matches", match: "Matching", vocab: "Indexing words", copy: "Copying" };
      $("#job-title").textContent = titles[j.stage] || (j.kind === "copy" ? "Copying" : "Scanning");
      $("#job-msg").textContent = j.msg || "";
      const bar = $(".job-bar");
      bar.classList.toggle("indeterminate", !j.total);
      $("#job-fill").style.width = j.total ? (100 * j.done / j.total).toFixed(1) + "%" : "";
    }
    if (lastJobRunning && !j.running) {
      if (j.error) toast(j.error === "Cancelled" ? "Stopped" : "Problem: " + j.error);
      else if (j.result && j.result.message) toast(j.result.message);
      else if (j.result && j.result.backup) toast(j.result.backup.message);
      else if (j.kind === "verify" && j.result) toast(j.result.damaged.length + j.result.missing.length ? `Found ${many(j.result.damaged.length + j.result.missing.length, "damaged or missing copy")}. Run a backup to replace what's still on your drives` : `${many(j.result.checked, "backup copy")} read back fine`);
      else if (["copy", "combine"].includes(j.kind) && j.result) toast(`Copied ${many(j.result.copied, "file")}${j.result.failed ? `, ${j.result.failed} failed` : ""}`);
      else if (j.kind === "clean" && j.result) toast(`Moved ${many(j.result.moved, "item")} (${bytes(j.result.bytes)}) to Atlas Trash${j.result.refused ? `. Kept ${n(j.result.refused)} that weren't safe to remove` : ""}`);
      else if (j.kind === "purge" && j.result) toast(`Freed ${bytes(j.result.freed)}`);
      else toast("Scan finished");
      await refreshState(); go();
    }
    lastJobRunning = j.running;
  } catch (e) { /* server closing */ }
  setTimeout(pollJob, lastJobRunning ? 500 : 2000);
}
$("#job-cancel").onclick = () => api("cancel", {});

async function refreshState() {
  STATE = await api("state");
  $("#scan-foot").innerHTML = `<span>Scanned ${ago(STATE.last_scan)}</span><button class="small" id="scan-now">Scan now</button>`;
  $("#scan-now").onclick = startScan;
  try {
    const [s, b] = await Promise.all([api("summary"), api("backup")]);
    const left = b.home && b.pending ? b.pending.files : s.risk_items;
    $("#nav-risk").textContent = left ? (left > 999 ? Math.round(left / 1000) + "k" : left) : "";
  } catch {}
}
async function startScan() {
  if (!STATE.locations.length) { location.hash = "settings"; return; }
  jobStarted(await api("scan", {}));
}

function jobStarted(r, msg) {
  if (!r.ok) { toast(r.error || "Atlas is already working on something. Try again when it's done"); return false; }
  if (msg) toast(msg);
  lastJobRunning = true;
  return true;
}

// ------------------------------------------------------------------ overview
async function renderOverview() {
  const el = $("#view-overview");
  if (!STATE.locations.length) {
    el.innerHTML = `<div class="empty"><h2>Add your drives to get started</h2>
      <p>Atlas indexes every drive you add, finds files that only live in one place, and helps you put a second copy somewhere safe — even when folders are organized differently on each drive.</p>
      <p><button class="primary" onclick="location.hash='settings'">Add drives</button></p></div>`;
    return;
  }
  if (!STATE.last_scan) {
    el.innerHTML = `<div class="empty"><h2>Ready for the first scan</h2><p>The first pass reads every file name on every drive, then matches identical files by content. Later scans only look at what changed.</p><p><button class="primary" id="first-scan">Scan all drives</button></p></div>`;
    $("#first-scan").onclick = startScan; return;
  }
  const [s, recs, b] = await Promise.all([api("summary"), api("recs"), api("backup")]);
  const ready = b.home && !b.problem;
  const safe = b.home ? ready && b.pending.files === 0 : s.risk_items === 0;
  const head = b.home
    ? b.problem ? `${esc(b.name)} isn't ready to back up to.` : safe ? `Everything you protect is on ${esc(b.name)}.` : `${n(b.pending.files)} file${b.pending.files === 1 ? "" : "s"} not on ${esc(b.name)} yet.`
    : safe
    ? `Everything you protect is on ${s.copies_required} or more drives.`
    : `${n(s.risk_items)} important file${s.risk_items === 1 ? "" : "s"} live on only one drive.`;
  const bays = STATE.locations.map((l) => bay(l, s.per_location[l.id] || {}, recs.disks)).join("");
  const rows = s.categories.map((c) => `<div class="ledger-row"><strong>${esc(c.label)}</strong>
      ${mini(c.safe, c.items)}<span class="num muted" style="text-align:right">${n(c.safe)} of ${n(c.items)} safe</span></div>`).join("");
  el.innerHTML = `
    <div class="hero">
      <div><h1><span class="led ${safe ? "safe" : "risk"}"></span><span>${head}</span></h1>
        <p class="sub">${b.home ? `${b.problem ? esc(b.problem) + ". " : ""}Last backup ${ago(b.last_ok)}. ` : ""}${bytes(s.risk_bytes)} needs a second copy. ${bytes(s.safe_bytes)} is already on two drives. ${n(s.files)} files indexed in ${STATE.locations.length} locations.</p>
      </div>
      <div>${ready ? `<button class="primary" id="ov-backup">Back up now</button>` : `<button class="primary" onclick="location.hash='coverage'">${b.home ? "Open Backups" : "Choose a backup drive"}</button>`}</div>
    </div>
    <div class="rack">${bays}</div>
    <div class="legend"><span><i style="background:var(--led-safe)"></i>On ${s.copies_required}+ drives</span><span><i style="background:var(--led-risk)"></i>Only copy</span><span><i style="background:var(--seg-used)"></i>Other files</span><span><i style="background:var(--seg-off)"></i>Free</span></div>
    <h2>What you protect</h2><div class="ledger">${rows || `<div class="ledger-row muted">Nothing protected yet. Check your rules under Drives &amp; rules.</div>`}</div>
    <h2>Recommended next</h2><ul class="recs">${recs.recs.slice(0, 4).map(recItem).join("")}</ul>`;
  bindRecs(el);
  if ($("#ov-backup")) $("#ov-backup").onclick = () => backUp();
}

function mini(safe, total) {
  const N = 32, sOn = total ? Math.round((N * safe) / total) : N;
  return `<div class="mini" aria-hidden="true">${Array.from({ length: N }, (_, i) => `<i class="${i < sOn ? "s" : "r"}"></i>`).join("")}</div>`;
}

// Segmented LED meter: each segment is 1/48 of the disk. Protected data always shows at least one lit segment.
function segments(total, safe, risk, used) {
  const N = 48, seg = (x) => (x > 0 ? Math.max(1, Math.round((N * x) / (total || 1))) : 0);
  const sN = seg(safe), rN = seg(risk), uN = Math.max(0, Math.min(N - sN - rN, Math.round((N * used) / (total || 1)) - sN - rN));
  return Array.from({ length: N }, (_, i) => `<i class="${i < sN ? "s" : i < sN + rN ? "r" : i < sN + rN + uN ? "u" : ""}"></i>`).join("");
}

function bay(l, pl, disks) {
  const u = l.usage || {};
  const disk = (disks || []).find((d) => (d.letters || []).some((x) => l.path.toUpperCase().startsWith(x.toUpperCase())));
  const warn = disk && disk.warnings && disk.warnings.length ? `<div class="warnline">${esc(disk.warnings[0])}</div>` : "";
  const led = !u.online ? "" : pl.risk_files ? "risk" : l.scan ? "safe" : "";
  return `<div class="bay ${u.online ? "" : "off"}">
    <span class="led ${led}" title="${led === "risk" ? "Holds files with no other copy" : led === "safe" ? "Nothing unique here" : "Offline or not scanned"}"></span>
    <div><span class="tape">${esc(l.name)}</span><span class="stamp">${esc(l.role)}</span><span class="where">${esc(l.path)}</span>${warn}</div>
    <div class="meter-wrap"><div class="meter" title="${bytes(pl.safe)} safe, ${bytes(pl.risk)} only here, ${bytes(u.free)} free">${segments(u.total, pl.safe || 0, pl.risk || 0, u.used || 0)}</div>
      <div class="meter-label"><span>${u.online ? `${bytes(u.used)} of ${bytes(u.total)}` : "Offline, showing last scan"}</span><span>${u.online ? bytes(u.free) + " free" : ""}</span></div></div>
    <div class="readout">${pl.risk_files ? `<b class="num risk">${n(pl.risk_files)}</b><span>only here</span>`
      : `<b class="num safe">${l.scan ? "OK" : "–"}</b><span>${l.scan ? "nothing unique" : "not scanned"}</span>`}</div>
  </div>`;
}

function recItem(r) {
  const label = { coverage: "Review", duplicates: "Clean up", search: "Show files", settings: "Open settings", kopia: "See script", matches: "Same files" }[r.action];
  return `<li><span class="led ${r.severity}"></span><div><h3>${esc(r.title)}</h3><p>${esc(r.detail)}</p></div>
    <div>${label ? `<button class="small" data-act="${r.action}" data-kind="${r.kind}">${label}</button>` : ""}</div></li>`;
}
function bindRecs(el) {
  $$("[data-act]", el).forEach((b) => (b.onclick = () => {
    const a = b.dataset.act;
    if (a === "kopia") { location.hash = "plan"; setTimeout(() => $("#kopia")?.scrollIntoView({ behavior: "smooth" }), 300); }
    else if (a === "search") { const steam = STATE.locations.find((l) => l.role === "games"); runSearch(b.dataset.kind === "scatter" ? "code" : `documents on ${steam ? steam.name.split(/[\s:]/)[0] : "steam"}`); }
    else if (a === "duplicates") location.hash = "cleanup";
    else location.hash = a;
  }));
}

// ------------------------------------------------------------------ search
const q = $("#q");
let searchSeq = 0, searchTimer = null, selIdx = 0, lastResults = [];
function renderSearchIdle() {
  $("#view-search").innerHTML = `<div class="empty"><h2>Search every drive at once</h2>
    <p>Typos are fine — “stagehnd” finds Stagehand, “stage hand” too. You can talk to it with Undertone: “photos from 2024 on the server”, “big videos”, “code not backed up”, “resume dot pdf”.</p>
    <p class="faint">Enter opens the top result · Ctrl+Enter shows it in its folder · ↑ ↓ to move · Esc clears</p></div>`;
}
async function runSearch(text) {
  if (text !== undefined) q.value = text;
  const value = q.value.trim();
  if (!value) { if (location.hash === "#search") renderSearchIdle(); return; }
  if (location.hash !== "#search") { history.replaceState(null, "", "#search"); go(); }
  const seq = ++searchSeq;
  const res = await api("search?q=" + encodeURIComponent(value));
  if (seq !== searchSeq) return;
  lastResults = res.results; selIdx = 0;
  const qq = res.query, chips = [];
  Object.entries(res.fixes).forEach(([a, b]) => chips.push(`<span class="chip fix">${esc(a)} → ${esc(b)}</span>`));
  if (qq.kind) chips.push(`<span class="chip">${esc(qq.kind)}</span>`);
  qq.exts.forEach((e) => chips.push(`<span class="chip">.${esc(e)}</span>`));
  if (qq.loc) chips.push(`<span class="chip">on ${esc(STATE.locations.find((l) => l.id === qq.loc)?.name)}</span>`);
  if (qq.year) chips.push(`<span class="chip">${qq.year}</span>`);
  if (qq.after && !qq.year) chips.push(`<span class="chip">since ${date(qq.after)}</span>`);
  if (qq.min_size) chips.push(`<span class="chip">large</span>`);
  if (qq.coverage) chips.push(`<span class="chip">${{ risk: "only one copy", safe: "backed up", dupes: "duplicates" }[qq.coverage]}</span>`);
  const words = [...qq.terms, ...Object.values(res.fixes)].filter((w) => w.length > 1);
  const rx = words.length ? new RegExp("(" + [...new Set(words)].sort((x, y) => y.length - x.length).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "ig") : null;
  const hl = (s) => (rx ? String(s ?? "").split(rx).map((part, i) => (i % 2 ? `<mark>${esc(part)}</mark>` : esc(part))).join("") : esc(s));
  $("#view-search").innerHTML = `
    <div class="understood"><span>${n(res.total)} matches in ${res.ms} ms</span>${chips.join("")}</div>
    ${res.results.length ? `<ul class="results">${res.results.map((r, i) => `
      <li data-i="${i}" class="${i === 0 ? "sel" : ""}">
        <span class="ico ${r.category}">${esc((r.ext || "—").slice(0, 4))}</span>
        <div><div class="name">${hl(r.name)}</div><div class="path">${esc(r.location)} › ${hl(r.dir || "")}</div></div>
        <div class="meta"><span class="copies" title="${r.also_on.length ? "Also on " + esc(r.also_on.join(", ")) : "No other copy found"}"><span class="led ${r.copies >= STATE.rules.copies_required ? "safe" : "risk"}"></span>${r.copies} drive${r.copies === 1 ? "" : "s"}</span><br>${bytes(r.size)} · ${date(r.mtime)}</div>
        <div class="acts"><button class="small" data-open="${i}">Open</button><button class="small ghost" data-reveal="${i}">Show in folder</button></div>
      </li>`).join("")}</ul>`
      : `<div class="empty"><h2>No matches</h2><p>Nothing on your drives matches “${esc(value)}”. Try fewer words, or rescan if the file is new.</p></div>`}`;
  $$("[data-open]").forEach((b) => (b.onclick = () => openFile(lastResults[b.dataset.open], false)));
  $$("[data-reveal]").forEach((b) => (b.onclick = () => openFile(lastResults[b.dataset.reveal], true)));
  $$(".results li").forEach((li) => (li.ondblclick = () => openFile(lastResults[li.dataset.i], false)));
}
async function openFile(r, reveal) {
  if (!r) return;
  const res = await api("open", { path: r.path, reveal });
  if (!res.ok) toast(res.error);
}
// 'input' fires for typing, paste, and text injected by dictation tools like Undertone.
q.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => runSearch(), 140); });
$("#search-form").addEventListener("submit", (e) => { e.preventDefault(); });
q.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { q.value = ""; renderSearchIdle(); return; }
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    selIdx = Math.max(0, Math.min(lastResults.length - 1, selIdx + (e.key === "ArrowDown" ? 1 : -1)));
    $$(".results li").forEach((li, i) => li.classList.toggle("sel", i === selIdx));
    $$(".results li")[selIdx]?.scrollIntoView({ block: "nearest" });
  }
  if (e.key === "Enter") { e.preventDefault(); clearTimeout(searchTimer); runSearch().then(() => openFile(lastResults[selIdx], e.ctrlKey)); }
});
document.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); q.focus(); q.select(); } });
// When the window comes forward, put the cursor in search so Undertone's text lands there.
window.addEventListener("focus", () => { if (!document.querySelector("dialog[open]") && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) q.focus(); });

// ------------------------------------------------------------------ coverage
// Shown under the drive picker until one drive is chosen as the backup.
async function renderCoverage(el) {
  el.innerHTML = `<p class="muted">Finding files with only one copy…</p>`;
  const { groups, targets } = await api("risk");
  if (!groups.length) {
    el.innerHTML = `<div class="empty"><h2>Everything you protect has a second copy</h2><p>Atlas checks again after every scan. To protect more, add folders or file types under Drives &amp; rules.</p></div>`; return;
  }
  const catLabel = { code: "Code", photos: "Photos", documents: "Work", creative: "Creative", other: "Other", video: "Video", audio: "Audio" };
  el.innerHTML = `
    <h2>Or copy folders one at a time</h2>
    <p class="muted">These folders hold files that exist on just one drive. Matching is by content, so a photo already sitting in a differently named folder on the server is counted as backed up. Pick what to copy. Nothing happens until you approve the plan, and copying never overwrites or removes anything.</p>
    <table style="margin-top:18px"><thead><tr><th style="width:36px"><input type="checkbox" id="all" aria-label="Select all"></th><th>Folder</th><th>Drive</th><th>Kind</th><th class="r">Files</th><th class="r">Size</th><th></th></tr></thead>
    <tbody>${groups.map((g, i) => `<tr class="group" data-i="${i}"><td><input type="checkbox" class="pick" value="${esc(g.id)}" data-bytes="${g.bytes}"></td>
      <td><strong>${esc(g.folder)}</strong></td><td class="muted">${esc(g.location)}</td><td><span class="chip">${catLabel[g.top_category] || g.top_category}</span></td>
      <td class="r num">${n(g.files)}</td><td class="r num">${bytes(g.bytes)}</td><td class="r"><button class="expander" data-x="${i}" aria-label="Show files">▾</button></td></tr>`).join("")}</tbody></table>
    <div class="actionbar"><span class="grow" id="picked">Nothing selected</span>
      <label class="muted">Copy to <select id="target"><option value="">Best backup drive (most space)</option>${targets.map((t) => `<option value="${t.id}" ${t.online ? "" : "disabled"}>${esc(t.name)} — ${bytes(t.free)} free${t.online ? "" : " (offline)"}</option>`).join("")}</select></label>
      <button class="primary" id="review" disabled>Review copy plan</button></div>`;
  const update = () => {
    const p = $$(".pick:checked"); const b = p.reduce((a, x) => a + Number(x.dataset.bytes), 0);
    $("#picked").textContent = p.length ? `${p.length} folder${p.length > 1 ? "s" : ""} selected · ${bytes(b)}` : "Nothing selected";
    $("#review").disabled = !p.length;
  };
  $$(".pick").forEach((c) => (c.onchange = update));
  $("#all").onchange = (e) => { $$(".pick").forEach((c) => (c.checked = e.target.checked)); update(); };
  $$("[data-x]").forEach((b) => (b.onclick = async () => {
    const tr = b.closest("tr"); const next = tr.nextElementSibling;
    if (next && next.classList.contains("files")) { next.remove(); b.textContent = "▾"; return; }
    const files = await api("risk/files?id=" + encodeURIComponent(groups[b.dataset.x].id));
    b.textContent = "▴";
    tr.insertAdjacentHTML("afterend", `<tr class="files"><td colspan="7"><div class="filelist">${files.map((f) => `<div><span>${esc(f.rel)}</span><span class="num">${bytes(f.size)}</span></div>`).join("")}</div></td></tr>`);
  }));
  $("#review").onclick = reviewPlan;
}

async function reviewPlan() {
  const groups = $$(".pick:checked").map((c) => c.value), target = $("#target").value || null;
  const p = await api("plan", { groups, target });
  const body = $("#modal-body");
  const where = Object.entries(p.by_target).map(([k, v]) => `<li><strong>${esc(k)}</strong> — ${bytes(v)}</li>`).join("");
  body.innerHTML = `<h2 style="margin-top:0">Copy ${many(p.count, "file")} (${bytes(p.bytes)})</h2>
    <p class="muted">Each file is copied into <code>${esc(STATE.backup_folder_name)}\\&lt;drive name&gt;\\…</code> keeping its original folders, then read back and checked against the original. Existing files are never overwritten.</p>
    <ul>${where}</ul>
    ${p.problems.length ? `<p class="health-bad">${p.problems.map(esc).join("<br>")}</p>` : ""}
    ${p.skipped.length ? `<p class="health-bad">${p.skipped.length} folder(s) skipped: ${esc(p.skipped[0].reason)}</p>` : ""}
    <details><summary class="muted">First ${Math.min(200, p.count)} copies</summary><div class="filelist">${p.sample.map((i) => `<div><span>${esc(i.src)}<br><span class="faint">→ ${esc(i.dst)}</span></span><span class="num">${bytes(i.size)}</span></div>`).join("")}</div></details>
    <div class="row"><button class="ghost" id="m-cancel">Cancel</button><button class="primary" id="m-go" ${p.count && !p.problems.length ? "" : "disabled"}>Approve and copy</button></div>`;
  $("#modal").showModal();
  $("#m-cancel").onclick = () => $("#modal").close();
  $("#m-go").onclick = async () => {
    const r = await api("copy", { groups, target });
    $("#modal").close();
    if (r.problems) toast(r.problems[0]); else jobStarted(r, `Copying ${many(r.count, "file")}…`);
  };
}

// ------------------------------------------------------------------ clean up
let cleanSection = "dupes";
const CLEAN_SECTIONS = [
  ["dupes", "Duplicates"], ["junk", "Rebuildable & temp"], ["downloads", "Old downloads"],
  ["empty", "Empty folders"], ["big", "Big & old"], ["trash", "Trash"],
];
const picked = new Map(); // id -> {size, onlyCopy}

async function renderCleanup() {
  const el = $("#view-cleanup");
  const sum = await api("cleanup/summary");
  const total = sum.dupes.bytes + sum.junk.bytes + sum.downloads.bytes;
  const val = { dupes: sum.dupes, junk: sum.junk, downloads: sum.downloads, empty: sum.empty, big: null, trash: sum.trash };
  el.innerHTML = `
    <div class="hero"><div><h1><span>${bytes(total)} can go without losing anything.</span></h1>
      <p class="sub">Duplicates beyond what your backups need, folders tools can rebuild, and installers you've already used. Removed items go to Atlas Trash on the same drive, so you can put them back until you empty it.</p></div></div>
    <div class="keys" role="tablist">${CLEAN_SECTIONS.map(([k, label]) => `
      <button role="tab" class="key ${k === cleanSection ? "on" : ""}" data-sec="${k}">
        <span>${label}</span><b class="num">${val[k] ? (k === "empty" ? n(val[k].count) : bytes(val[k].bytes)) : "Review"}</b></button>`).join("")}</div>
    <div id="clean-body"><p class="muted">Loading…</p></div>
    <div class="actionbar" id="clean-bar" hidden><span class="grow" id="clean-picked"></span>
      <button class="primary" id="clean-go">Move to Atlas Trash</button></div>`;
  $$(".key", el).forEach((b) => (b.onclick = () => { cleanSection = b.dataset.sec; renderCleanup(); }));
  picked.clear();
  await ({ dupes: cleanDupes, junk: cleanJunk, downloads: cleanDownloads, empty: cleanEmpty, big: cleanBig, trash: cleanTrash })[cleanSection]($("#clean-body"), sum);
  updatePicked();
  $("#clean-go").onclick = reviewRemoval;
}

function updatePicked() {
  const bar = $("#clean-bar"); if (!bar) return;
  let size = 0; picked.forEach((v) => (size += v.size || 0));
  bar.hidden = cleanSection === "trash";
  $("#clean-picked").textContent = picked.size ? `${n(picked.size)} item${picked.size > 1 ? "s" : ""} selected · ${bytes(size)}` : "Select what to remove";
  $("#clean-go").disabled = !picked.size;
}
function bindPicks(root) {
  $$("input.pk", root).forEach((c) => (c.onchange = () => {
    const ids = c.dataset.ids ? c.dataset.ids.split(",") : [c.value];
    const sizes = c.dataset.sizes ? c.dataset.sizes.split(",").map(Number) : [Number(c.dataset.size || 0)];
    ids.forEach((id, i) => (c.checked ? picked.set(id, { size: sizes[i] ?? 0, onlyCopy: c.dataset.only === "1" }) : picked.delete(id)));
    updatePicked();
  }));
  $$("input.pk-all", root).forEach((a) => (a.onchange = () => {
    $$(`input.pk[data-g="${a.dataset.g}"]`, root).forEach((c) => { c.checked = a.checked; c.onchange(); });
  }));
}
const pickBox = (id, size, g, only) => `<input type="checkbox" class="pk" value="${esc(id)}" data-size="${size || 0}" data-g="${g}" data-only="${only ? 1 : 0}" aria-label="Select">`;

async function cleanDupes(body) {
  const groups = await api("cleanup/dupes");
  if (!groups.length) { body.innerHTML = `<div class="empty"><h2>No extra copies</h2><p>Every duplicate is either a backup you need or part of a code project.</p></div>`; return; }
  body.innerHTML = `<p class="muted">Atlas keeps the best copy on each drive (your working drive first, then backups) and only suggests removing repeats on the same drive, or copies past ${STATE.rules.max_copies || 3} drives. Files inside code projects are never suggested. Before anything moves, Atlas re-reads a kept copy to confirm it's identical.</p>
    <table><thead><tr><th style="width:36px"><input type="checkbox" class="pk-all" data-g="d" aria-label="Select all"></th><th>Folder</th><th>Drive</th><th>Why</th><th class="r">Files</th><th class="r">Size</th><th></th></tr></thead><tbody>
    ${groups.map((g, i) => `<tr class="group"><td><input type="checkbox" class="pk" data-g="d" data-ids="${g.ids.join(",")}" data-sizes="${g.items.map((x) => x.size).join(",")}" aria-label="Select"></td>
      <td><strong>${esc(g.folder)}</strong>${g.whole_folder ? ` <span class="chip tapechip">Whole folder is a copy</span>` : ""}</td><td class="muted">${esc(g.location)}</td>
      <td class="muted">${esc(g.reason)}</td><td class="r num">${n(g.files)}</td><td class="r num">${bytes(g.bytes)}</td>
      <td class="r"><button class="expander" data-dx="${i}" aria-label="Show files">▾</button></td></tr>`).join("")}</tbody></table>`;
  $$("[data-dx]", body).forEach((b) => (b.onclick = () => {
    const tr = b.closest("tr"), nx = tr.nextElementSibling;
    if (nx && nx.classList.contains("files")) { nx.remove(); b.textContent = "▾"; return; }
    b.textContent = "▴";
    tr.insertAdjacentHTML("afterend", `<tr class="files"><td colspan="7"><div class="filelist">${groups[b.dataset.dx].items.map((x) => `<div><span>${esc(x.rel)}<br><span class="faint">Keeping: ${esc(x.kept.join("  ·  "))}</span></span><span class="num">${bytes(x.size)}</span></div>`).join("")}</div></td></tr>`);
  }));
  bindPicks(body);
}

async function cleanJunk(body) {
  const groups = await api("cleanup/junk");
  if (!groups.length) { body.innerHTML = `<div class="empty"><h2>Nothing to rebuild</h2><p>No node_modules, build output, caches or old temp files found.</p></div>`; return; }
  body.innerHTML = groups.map((g, gi) => `
    <h2 style="display:flex;justify-content:space-between;align-items:baseline"><label style="display:flex;gap:10px;align-items:center"><input type="checkbox" class="pk-all" data-g="j${gi}">${esc(g.kind)}</label><span class="num muted">${n(g.count)} · ${bytes(g.bytes)}</span></h2>
    <p class="muted" style="margin-top:-6px">${esc(g.note)}</p>
    <table><tbody>${g.items.map((it) => `<tr><td style="width:36px">${pickBox(it.id, it.size, "j" + gi)}</td>
      <td><span class="path" style="color:var(--ink)">${esc(it.path)}</span></td><td class="muted">${esc(it.location)}</td>
      <td class="r num muted">${it.files > 1 ? n(it.files) + " files" : ""}</td><td class="r num">${bytes(it.size)}</td></tr>`).join("")}</tbody></table>`).join("");
  bindPicks(body);
}

async function cleanDownloads(body) {
  const items = await api("cleanup/downloads");
  if (!items.length) { body.innerHTML = `<div class="empty"><h2>Downloads are tidy</h2><p>No installers or archives older than 30 days.</p></div>`; return; }
  body.innerHTML = `<p class="muted">Installers and archives in Downloads folders that are more than 30 days old. Archives you've already unpacked next to them are marked.</p>
    <table><thead><tr><th style="width:36px"><input type="checkbox" class="pk-all" data-g="dl" aria-label="Select all"></th><th>File</th><th>Kind</th><th>Downloaded</th><th class="r">Size</th></tr></thead><tbody>
    ${items.map((it) => `<tr><td>${pickBox(it.id, it.size, "dl")}</td><td><strong>${esc(it.name)}</strong><div class="path">${esc(it.path)}</div></td>
      <td>${esc(it.kind)}${it.extracted ? ` <span class="chip tapechip">Already unpacked</span>` : ""}</td><td class="muted">${date(it.mtime)}</td><td class="r num">${bytes(it.size)}</td></tr>`).join("")}</tbody></table>`;
  bindPicks(body);
}

async function cleanEmpty(body) {
  const items = await api("cleanup/empty");
  if (!items.length) { body.innerHTML = `<div class="empty"><h2>No empty folders</h2></div>`; return; }
  body.innerHTML = `<p class="muted">Folders with nothing in them, outside code projects.</p>
    <table><thead><tr><th style="width:36px"><input type="checkbox" class="pk-all" data-g="e" aria-label="Select all"></th><th>Folder</th><th>Drive</th></tr></thead><tbody>
    ${items.map((it) => `<tr><td>${pickBox(it.id, 0, "e")}</td><td class="path" style="color:var(--ink)">${esc(it.path)}</td><td class="muted">${esc(it.location)}</td></tr>`).join("")}</tbody></table>`;
  bindPicks(body);
}

async function cleanBig(body) {
  const d = await api("cleanup/big");
  const maxF = d.folders[0]?.size || 1;
  const fileTable = (rows, g) => rows.length ? `<table><thead><tr><th style="width:36px"><input type="checkbox" class="pk-all" data-g="${g}" aria-label="Select all"></th><th>File</th><th>Copies</th><th>Modified</th><th class="r">Size</th><th></th></tr></thead><tbody>
    ${rows.map((r, i) => `<tr><td>${pickBox(r.id, r.size, g, r.only_copy)}</td><td><strong>${esc(r.name)}</strong><div class="path">${esc(r.location)} › ${esc(r.path)}</div></td>
      <td><span class="copies"><span class="led ${r.copies >= STATE.rules.copies_required ? "safe" : r.protected ? "risk" : ""}"></span>${r.copies} drive${r.copies > 1 ? "s" : ""}</span>${r.only_copy ? `<div class="health-bad" style="font-size:12px">Only copy</div>` : ""}</td>
      <td class="muted">${date(r.mtime)}</td><td class="r num">${bytes(r.size)}</td><td class="r"><button class="small ghost" data-rv="${esc(r.path)}">Show</button></td></tr>`).join("")}</tbody></table>` : `<p class="muted">None.</p>`;
  body.innerHTML = `
    <h2>Biggest folders</h2>
    <div class="ledger">${d.folders.slice(0, 15).map((f) => `<div class="ledger-row"><span class="path" style="color:var(--ink);font-size:13.5px">${esc(f.path)}<br><span class="faint">${esc(f.location)}</span></span>
      <div class="mini">${Array.from({ length: 32 }, (_, i) => `<i class="${i < Math.max(1, Math.round((32 * f.size) / maxF)) ? "u" : ""}"></i>`).join("")}</div><span class="num" style="text-align:right">${bytes(f.size)}</span></div>`).join("")}</div>
    <h2>Biggest files</h2>${fileTable(d.biggest, "bg")}
    <h2>Not changed in over 2 years</h2>${fileTable(d.old, "old")}`;
  $$("[data-rv]", body).forEach((b) => (b.onclick = () => api("open", { path: b.dataset.rv, reveal: true }).then((r) => !r.ok && toast(r.error))));
  bindPicks(body);
}

async function cleanTrash(body, sum) {
  const batches = await api("cleanup/trash");
  const rb = sum.recycle;
  body.innerHTML = `
    <p class="muted">Removed items wait here, hidden on the same drive they came from. They still use space until you empty the trash.</p>
    <div class="actionbar" style="position:static"><span class="grow">Atlas Trash: ${n(sum.trash.count)} item${sum.trash.count === 1 ? "" : "s"} · ${bytes(sum.trash.bytes)}</span>
      ${rb.available ? `<span class="muted">Windows Recycle Bin: ${bytes(rb.bytes)}</span><button id="rb-empty" ${rb.items ? "" : "disabled"}>Empty Recycle Bin</button>` : ""}
      <button class="primary danger" id="trash-empty" ${sum.trash.count ? "" : "disabled"}>Empty Atlas Trash</button></div>
    ${batches.length ? batches.map((b) => `<h2 style="display:flex;justify-content:space-between;align-items:center">
        <span>Removed ${new Date(b.ts * 1000).toLocaleString()}</span>
        <span style="display:flex;gap:8px;align-items:center"><span class="num muted" style="font-size:14px">${n(b.n)} · ${bytes(b.bytes)}</span>
        <button class="small" data-restore="${esc(b.batch)}">Put back</button><button class="small ghost" data-purge="${esc(b.batch)}">Delete permanently</button></span></h2>
      <div class="filelist" style="max-height:180px;background:var(--face-hi);border:1px solid var(--groove);padding:8px 12px">${b.items.map((i) => `<div><span>${esc(i.orig)}</span><span class="num">${bytes(i.size)}</span></div>`).join("")}</div>`).join("")
      : `<div class="empty"><h2>Trash is empty</h2></div>`}`;
  $$("[data-restore]", body).forEach((b) => (b.onclick = async () => {
    const r = await api("cleanup/restore", { batch: b.dataset.restore });
    toast(`Put back ${many(r.restored, "item")}${r.problems.length ? `, ${r.problems.length} couldn't be` : ""}. Rescan to update search.`); renderCleanup();
  }));
  $$("[data-purge]", body).forEach((b) => (b.onclick = () => confirmBox("Delete these permanently?", "They can't be put back after this.", "Delete permanently",
    async () => { jobStarted(await api("cleanup/purge", { batch: b.dataset.purge })); })));
  $("#trash-empty").onclick = () => confirmBox(`Empty Atlas Trash (${bytes(sum.trash.bytes)})?`, "Everything in it is deleted permanently from every drive.", "Empty Atlas Trash",
    async () => { jobStarted(await api("cleanup/purge", { all: true })); });
  if ($("#rb-empty")) $("#rb-empty").onclick = () => confirmBox(`Empty the Windows Recycle Bin (${bytes(rb.bytes)})?`, "This is Windows' own Recycle Bin, for all drives.", "Empty Recycle Bin",
    async () => { const r = await api("cleanup/recycle", {}); toast(r.ok ? "Recycle Bin emptied" : "Windows didn't empty the Recycle Bin"); renderCleanup(); });
}

function confirmBox(title, text, action, fn, extra = "", danger = true) {
  $("#modal-body").innerHTML = `<h2 style="margin-top:0">${esc(title)}</h2><p class="muted">${esc(text)}</p>${extra}
    <div class="row"><button class="ghost" id="m-cancel">Cancel</button><button class="primary ${danger ? "danger" : ""}" id="m-go">${esc(action)}</button></div>`;
  $("#modal").showModal();
  $("#m-cancel").onclick = () => $("#modal").close();
  $("#m-go").onclick = async () => { const ack = $("#m-ack"); if (ack && !ack.checked) { ack.focus(); return; } $("#modal").close(); await fn(); };
}

function reviewRemoval() {
  let size = 0, only = 0; picked.forEach((v) => { size += v.size || 0; if (v.onlyCopy) only++; });
  const ids = [...picked.keys()];
  const extra = only ? `<label class="ack"><input type="checkbox" id="m-ack"> ${n(only)} of these ${only === 1 ? "is" : "are"} the only copy of an important file. Remove anyway.</label>` : "";
  confirmBox(`Move ${n(ids.length)} item${ids.length === 1 ? "" : "s"} (${bytes(size)}) to Atlas Trash?`,
    "They move into a hidden .atlas-trash folder on the same drive. Nothing is deleted until you empty the trash, and you can put them back from Trash. Anything that turns out not to be safe, like a duplicate whose other copy changed, is skipped.",
    "Move to Atlas Trash",
    async () => { const r = await api("cleanup/remove", { ids, allow_only_copy: !!only, duplicates: cleanSection === "dupes" }); jobStarted(r, `Removing ${many(r.count, "item")}…`); }, extra, false);
}

// ------------------------------------------------------------------ storage plan
async function renderPlan() {
  const el = $("#view-plan");
  const [recs, k] = await Promise.all([api("recs"), api("kopia")]);
  el.innerHTML = `<h1>Storage plan</h1>
    <p class="muted">Built from what's actually on your drives, following 3-2-1: three copies, on two different drives, one of them outside the house.</p>
    <h2>Recommendations</h2><ul class="recs">${recs.recs.map(recItem).join("")}</ul>
    <h2>One job per drive</h2>
    <table><thead><tr><th>Drive</th><th>Role</th><th>Its job</th></tr></thead><tbody>${recs.layout.map((l) => `<tr><td><strong>${esc(l.name)}</strong><div class="path">${esc(l.path)}</div></td><td><span class="chip">${esc(l.role)}</span></td><td class="muted">${esc(l.job)}</td></tr>`).join("")}</tbody></table>
    ${recs.disks.length ? `<h2>Disk health</h2><table><thead><tr><th>Disk</th><th>Type</th><th>Health</th><th class="r">Temp</th><th class="r">Wear</th><th class="r">Hours on</th></tr></thead><tbody>${recs.disks.map((d) => `<tr><td><strong>${esc(d.name)}</strong> <span class="faint">${esc((d.letters || []).join(" "))}</span></td><td class="muted">${esc(d.media)} ${esc(d.bus)}</td><td class="${d.warnings.length ? "health-bad" : ""}">${esc(d.warnings[0] || d.health)}</td><td class="r num">${d.temperature ?? "–"}${d.temperature ? "°" : ""}</td><td class="r num">${d.wear ?? "–"}${d.wear != null ? "%" : ""}</td><td class="r num">${d.power_on_hours ? n(d.power_on_hours) : "–"}</td></tr>`).join("")}</tbody></table><p class="faint">Temperature, wear and hours need Atlas to run as administrator on some PCs. The server's own disks report to Proxmox, not here.</p>` : ""}
    <h2 id="kopia">Versioned backups with Kopia</h2>
    <p class="muted">Copies protect against a dead drive. Snapshots also protect against deleting or overwriting something by mistake, and against ransomware. This script sets up Kopia for the folders that hold your protected files. Read it before running it.</p>
    <pre class="code">${esc(k.script)}</pre><button id="copy-kopia">Copy script</button>`;
  bindRecs(el);
  $("#copy-kopia").onclick = () => navigator.clipboard.writeText(k.script).then(() => toast("Script copied"));
}

// ------------------------------------------------------------------ settings
async function renderSettings() {
  const el = $("#view-settings");
  const drives = await api("drives").catch(() => []);
  const s = STATE, r = s.rules;
  const roleOpts = (sel) => s.roles.map((x) => `<option ${x === sel ? "selected" : ""}>${x}</option>`).join("");
  const row = (l) => `<tr class="loc-row" data-id="${esc(l.id || "")}">
      <td><input class="f-name" value="${esc(l.name)}" aria-label="Name"></td><td><input class="f-path" value="${esc(l.path)}" aria-label="Path"></td>
      <td><select class="f-role" aria-label="Role">${roleOpts(l.role)}</select></td>
      <td><input class="f-device" value="${esc(l.device || "")}" placeholder="${esc(l.device_key || "auto")}" aria-label="Physical disk"></td>
      <td><input type="checkbox" class="f-on" ${l.enabled !== false ? "checked" : ""} aria-label="Enabled"></td>
      <td><button class="small ghost f-del" aria-label="Remove">Remove</button></td></tr>`;
  const known = new Set(s.locations.map((l) => l.path.toUpperCase()));
  const sugg = drives.filter((d) => !known.has(d.path.toUpperCase()));
  const cats = [["code", "Code"], ["photos", "Photos & home video"], ["documents", "Documents & work"], ["creative", "Creative projects"], ["audio", "Audio"], ["video", "All video"], ["archives", "Archives"]];
  el.innerHTML = `<h1>Drives &amp; rules</h1>
    <h2>Locations</h2>
    <p class="muted">Add each drive or share once. A network share works as <code>\\\\server\\share</code> or a mapped letter. If two locations sit on the same physical disk, give them the same disk label — copies on one disk only count once.</p>
    <table><thead><tr><th>Name</th><th>Path</th><th>Role</th><th>Physical disk</th><th>On</th><th></th></tr></thead><tbody id="locs">${s.locations.map(row).join("")}</tbody></table>
    <p style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">${sugg.map((d) => `<button class="small" data-add="${esc(d.path)}" data-label="${esc(d.label)}" data-net="${d.network ? 1 : 0}">+ ${esc(d.path)} ${esc(d.label)} <span class="faint">${bytes(d.usage.total)}</span></button>`).join("")}<button class="small" id="add-blank">+ Add a path</button></p>
    <p class="role-key">Roles: primary = where you work · backup = where copies go · games = Steam (its game files are skipped) · scratch = downloads and temp, never protected.</p>
    <h2>What counts as important</h2>
    <p class="muted">Files of these kinds must exist on ${r.copies_required} different drives.</p>
    <div class="toggles">${cats.map(([k, lab]) => `<label><input type="checkbox" class="f-cat" value="${k}" ${r.protect_categories.includes(k) ? "checked" : ""}>${lab}</label>`).join("")}</div>
    <div class="two-col" style="margin-top:20px">
      <div class="field"><label for="inc">Always protect these folders (one per line)</label><textarea id="inc" placeholder="C:\\Users\\you\\Music\\My recordings">${esc(r.include_folders.join("\n"))}</textarea></div>
      <div class="field"><label for="exc">Never protect these folders (still searchable)</label><textarea id="exc" placeholder="\\\\server\\share\\Media">${esc(r.exclude_folders.join("\n"))}</textarea></div>
    </div>
    <div class="field" style="max-width:260px"><label for="need">Copies required</label><select id="need">${[2, 3].map((x) => `<option ${x === r.copies_required ? "selected" : ""}>${x}</option>`).join("")}</select></div>
    <div class="field"><label for="skip">Folders never indexed (one per line)</label><textarea id="skip">${esc(r.skip_dirs.join("\n"))}</textarea></div>
    <div class="actionbar"><span class="grow muted">Changing rules updates protection instantly. New drives need a scan.</span><button id="save" class="primary">Save</button><button id="save-scan">Save and scan</button></div>`;
  const tbody = $("#locs");
  const bindDel = () => $$(".f-del").forEach((b) => (b.onclick = () => b.closest("tr").remove()));
  bindDel();
  $$("[data-add]").forEach((b) => (b.onclick = () => {
    const label = b.dataset.label || "", p = b.dataset.add;
    tbody.insertAdjacentHTML("beforeend", row({ name: `${p.slice(0, 2)} ${label}`.trim(), path: p, role: b.dataset.net === "1" ? "backup" : "primary" }));
    b.remove(); bindDel();
  }));
  $("#add-blank").onclick = () => { tbody.insertAdjacentHTML("beforeend", row({ name: "", path: "", role: "primary" })); bindDel(); };
  const lines = (id) => $(id).value.split("\n").map((x) => x.trim()).filter(Boolean);
  const save = async (scan) => {
    const locations = $$("#locs tr").map((tr) => ({ id: tr.dataset.id || null, name: $(".f-name", tr).value.trim(), path: $(".f-path", tr).value.trim(), role: $(".f-role", tr).value, device: $(".f-device", tr).value.trim(), enabled: $(".f-on", tr).checked }));
    const res = await api("config", { locations, rules: { protect_categories: $$(".f-cat:checked").map((c) => c.value), include_folders: lines("#inc"), exclude_folders: lines("#exc"), skip_dirs: lines("#skip"), copies_required: Number($("#need").value) } });
    if (!res.ok) return toast(res.error);
    await refreshState();
    toast("Saved");
    if (scan) startScan(); else renderSettings();
  };
  $("#save").onclick = () => save(false);
  $("#save-scan").onclick = () => save(true);
}

// ------------------------------------------------------------------ updates
let updateDismissed = null, updateFailed = false;   // failed: you asked for a check and it didn't work
function showUpdate(u) {
  if (!u.error || u.available) updateFailed = false;
  $("#ver").textContent = "v" + u.current + (u.busy ? " · updating…" : "");
  const box = $("#update");
  box.hidden = !updateFailed && (!u.available || updateDismissed === u.latest);
  if (box.hidden) return;
  $("#update-led").className = "led " + (u.error ? "risk" : "safe");
  $("#update-title").textContent = updateFailed ? "Couldn't check for updates" : `Atlas ${u.latest} is available`;
  $("#update-msg").textContent = updateFailed ? `${u.error}. You can still download it with your browser. Details: ${u.detail}` : u.busy ? `${u.stage}…` : u.error ? `Problem: ${u.error}` :
    u.can_install ? `You have ${u.current}. Atlas will close, update and reopen.` : `You have ${u.current}.`;
  $("#update-notes").href = u.url || "#";
  $("#update-notes").textContent = updateFailed || (u.error && !u.busy) ? "Download from GitHub" : "What's new";
  $("#update-go").hidden = updateFailed || !u.can_install;
  $("#update-go").disabled = !!u.busy;
}
async function pollUpdate() { try { showUpdate(await api("update")); } catch (e) { /* offline is fine */ } }
$("#ver").onclick = async () => {
  $("#ver").textContent = "Checking…";
  const u = await api("update/check", {});
  updateDismissed = null; updateFailed = !!u.error && !u.available; showUpdate(u);
  if (!u.available && !u.error) toast(`Atlas ${u.current} is the latest version`);
};
$("#update-later").onclick = async () => { updateFailed = false; updateDismissed = (await api("update")).latest; $("#update").hidden = true; };
$("#update-go").onclick = async () => {
  const r = await api("update/install", {});
  if (!r.ok) return toast(r.error);
  const t = setInterval(async () => { try { showUpdate(await api("update")); } catch (e) { clearInterval(t); } }, 1000);
};

// ------------------------------------------------------------------ boot
(async function boot() {
  await refreshState();
  go();
  pollJob();
  pollUpdate(); setTimeout(pollUpdate, 20000); setInterval(pollUpdate, 30 * 60 * 1000);
  q.focus();
})();
