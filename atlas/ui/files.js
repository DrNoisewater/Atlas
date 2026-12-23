// Backups, Same files and Organize. Uses the helpers in app.js.

// ================================================================== backups
let backupTab = "todo";
async function backUp(opt = {}) { jobStarted(await api("backup/run", opt), "Backing up…"); }

async function chooseHome(body) {
  const r = await api("backup/settings", body);
  if (r.other_pc) {
    return confirmChoice(`This backup was made by ${r.other_pc}`, "If this PC replaces that one, or you renamed your PC, carry on with the same backup. If both PCs are in use, keep them apart so their files never mix.",
      [["Carry on with it", () => chooseHome({ ...body, other_pc: "continue" })], ["Keep this PC separate", () => chooseHome({ ...body, other_pc: "separate" })]]);
  }
  if (!r.ok) return toast(r.error);
  await refreshState();
  toast(r.imported ? `Found an existing backup with ${n(r.imported)} files` : "Backup drive chosen");
  backupTab = r.imported ? "restore" : "todo";
  renderBackups();
}

function confirmChoice(title, text, choices) {
  $("#modal-body").innerHTML = `<h2 style="margin-top:0">${esc(title)}</h2><p class="muted">${esc(text)}</p>
    <div class="row"><button class="ghost" id="m-cancel">Cancel</button>${choices.map(([label], i) => `<button data-c="${i}">${esc(label)}</button>`).join("")}</div>`;
  $("#modal").showModal();
  $("#m-cancel").onclick = () => $("#modal").close();
  $$("[data-c]", $("#modal-body")).forEach((b) => (b.onclick = () => { $("#modal").close(); choices[b.dataset.c][1](); }));
}

function homePicker(b, change) {
  return `<h1>${change ? "Change the backup drive" : "Pick one place for your backup"}</h1>
    <p class="muted">Choose a drive or server share. Atlas copies everything that matters there from all your other drives. Files that are already on it, even under another name or in another folder, aren't copied again.</p>
    <table style="margin-top:18px"><thead><tr><th>Drive</th><th class="r">Free</th><th></th></tr></thead><tbody>
    ${b.candidates.map((c, i) => `<tr><td><strong>${esc(c.name)}</strong> ${i === 0 && c.good ? `<span class="chip tapechip">Best choice</span>` : ""}${c.id === b.home ? `<span class="chip">In use now</span>` : ""}
      <div class="path">${esc(c.path)}</div>${c.note ? `<div class="faint" style="font-size:13px">Watch out: ${esc(c.note)}</div>` : ""}</td>
      <td class="r num">${c.online ? bytes(c.free) : "–"}</td><td class="r"><button class="${i === 0 && c.good && !change ? "primary" : ""}" data-home="${esc(c.id)}" ${c.online ? "" : "disabled"}>Use this</button></td></tr>`).join("")}</tbody></table>
    <form class="inline" id="home-path"><label for="hp">Somewhere else</label><input id="hp" placeholder="\\\\server\\share or E:\\Backups"><button>Use this folder</button>${change ? `<button type="button" class="ghost" id="hp-cancel">Cancel</button>` : ""}</form>`;
}
function bindPicker(el) {
  $$("[data-home]", el).forEach((x) => (x.onclick = () => chooseHome({ home: x.dataset.home })));
  $("#home-path").onsubmit = (e) => { e.preventDefault(); if ($("#hp").value.trim()) chooseHome({ path: $("#hp").value }); };
  if ($("#hp-cancel")) $("#hp-cancel").onclick = () => renderBackups();
}

async function renderBackups() {
  const el = $("#view-coverage");
  if (!STATE.locations.length) { el.innerHTML = `<div class="empty"><h2>Add your drives first</h2><p><button class="primary" onclick="location.hash='settings'">Add drives</button></p></div>`; return; }
  const b = await api("backup");
  if (!b.home) {
    el.innerHTML = homePicker(b) + `<div id="by-hand"></div>`;
    bindPicker(el);
    if (STATE.last_scan) renderCoverage($("#by-hand"));
    return;
  }
  const p = b.pending || { files: 0, bytes: 0, changed: 0 }, last = b.last, bad = last && last.status !== "ok";
  const head = b.problem ? `${esc(b.name)} isn't ready` : p.files ? `${n(p.files)} file${p.files === 1 ? "" : "s"} not on ${esc(b.name)} yet` : `Everything is on ${esc(b.name)}`;
  const tabs = [["todo", "To back up", p.files ? bytes(p.bytes) : "Nothing"], ["restore", "Get files back", n((b.done || {}).files)], ["versions", "Older versions", n((b.versions || {}).files)], ["health", "Health & history", b.last_check ? ago(b.last_check.ts) : "Not checked"]];
  el.innerHTML = `
    <div class="hero"><div><h1><span class="led ${b.problem || p.files ? "risk" : "safe"}"></span><span>${head}</span></h1>
      <p class="sub">${b.problem ? esc(b.problem) + "." : `${n(b.done.files)} files (${bytes(b.done.bytes)}) are backed up${p.changed ? `, ${n(p.changed)} changed since` : ""}. Last backup ${ago(b.last_ok)}.`} <button class="linkish" id="change-home">Change drive</button></p></div>
      <div><button class="primary" id="run" ${b.problem ? "disabled" : ""}>Back up now</button></div></div>
    ${bad ? `<div class="notice"><div><strong>${{ paused: "Backup paused", failed: "The last backup didn't finish", partial: "Some files weren't copied", stopped: "Backup stopped" }[last.status] || ""}</strong><p>${esc(last.message)}.</p>
      ${last.status === "partial" ? `<details><summary>Which ones</summary><div class="filelist">${(b.history.find((h) => h.id === last.id)?.detail.errors || []).map((x) => `<div><span>${esc(x.src)}</span><span>${esc(x.error)}</span></div>`).join("")}</div></details>` : ""}</div>
      ${last.status === "paused" ? `<button class="small" id="force">I checked, back up anyway</button>` : ""}</div>` : ""}
    ${(b.same_disk || []).length ? `<div class="notice"><div><strong>Not covered</strong><p>${esc(b.same_disk.join(", "))} sits on the same physical disk as the backup, so files there aren't protected by it.</p></div></div>` : ""}
    <div class="toggles autorow"><label><input type="checkbox" id="auto" ${b.auto ? "checked" : ""}>Back up after every scan</label>
      <label><input type="checkbox" id="daily" ${b.schedule ? "checked" : ""} ${b.platform === "win32" ? "" : "disabled"}>Every day, even when Atlas is closed</label>
      <input type="time" id="at" value="${esc(b.schedule || "02:00")}" aria-label="Time of the daily backup" ${b.platform === "win32" ? "" : "disabled"}></div>
    <div class="keys four" role="tablist">${tabs.map(([k, label, v]) => `<button role="tab" class="key ${k === backupTab ? "on" : ""}" data-bt="${k}"><span>${label}</span><b class="num">${v}</b></button>`).join("")}</div>
    <div id="bk-body"></div>`;
  $("#run").onclick = () => backUp();
  if ($("#force")) $("#force").onclick = () => backUp({ force: true });
  $("#change-home").onclick = () => { el.innerHTML = homePicker(b, true); bindPicker(el); };
  const setting = async (body, msg) => { const r = await api("backup/settings", body); toast(r.ok ? msg : r.error); renderBackups(); };
  $("#auto").onchange = (e) => setting({ auto: e.target.checked }, e.target.checked ? "Atlas backs up after every scan" : "Automatic backup is off");
  $("#daily").onchange = (e) => setting({ schedule: e.target.checked ? $("#at").value : "" }, e.target.checked ? `Daily backup at ${$("#at").value}` : "Daily backup is off");
  $("#at").onchange = () => { if ($("#daily").checked) setting({ schedule: $("#at").value }, `Daily backup at ${$("#at").value}`); };
  $$("[data-bt]", el).forEach((x) => (x.onclick = () => { backupTab = x.dataset.bt; renderBackups(); }));
  ({ todo: bkTodo, restore: bkRestore, versions: bkVersions, health: bkHealth })[backupTab]($("#bk-body"), b);
}

function bkTodo(body, b) {
  const g = b.groups;
  if (!g.length) { body.innerHTML = `<div class="empty"><h2>Nothing waiting</h2><p>Every protected file has a verified copy on ${esc(b.name)}. New and changed files show up here after a scan.</p></div>`; return; }
  body.innerHTML = `<p class="muted">“Back up now” takes all of this. Tick folders to do only those first. Changed files replace the backed-up one, and the earlier version is kept under Older versions.</p>
    <table><thead><tr><th style="width:36px"></th><th>Folder</th><th>From</th><th class="r">New</th><th class="r">Changed</th><th class="r">Size</th><th></th></tr></thead><tbody>
    ${g.map((x, i) => `<tr class="group"><td><input type="checkbox" class="bk" value="${i}" aria-label="Select"></td><td><strong>${esc(x.folder)}</strong></td><td class="muted">${esc(x.location)}</td>
      <td class="r num">${n(x.files - x.changed)}</td><td class="r num">${n(x.changed)}</td><td class="r num">${bytes(x.bytes)}</td><td class="r"><button class="expander" data-bx="${i}" aria-label="Show files">▾</button></td></tr>`).join("")}</tbody></table>
    <div class="actionbar"><span class="grow" id="bk-n">Nothing ticked</span><button id="bk-go" disabled>Back up ticked folders</button></div>`;
  const picks = () => $$(".bk:checked", body).map((c) => g[c.value]);
  $$(".bk", body).forEach((c) => (c.onchange = () => { const p = picks(); $("#bk-n").textContent = p.length ? `${p.length} folder${p.length > 1 ? "s" : ""} · ${bytes(p.reduce((a, x) => a + x.bytes, 0))}` : "Nothing ticked"; $("#bk-go").disabled = !p.length; }));
  $("#bk-go").onclick = () => backUp({ groups: picks().map((x) => x.id), scan: false });
  expanders(body, "bx", 7, (i) => g[i].sample.map((f) => fileLine(f.rel + (f.changed ? "  (changed)" : ""), f.size)).join("") + (g[i].files > g[i].sample.length ? `<div>and ${n(g[i].files - g[i].sample.length)} more</div>` : ""));
}

const fileLine = (text, size, sub) => `<div><span>${esc(text)}${sub ? `<br><span class="faint">${esc(sub)}</span>` : ""}</span><span class="num">${size == null ? "" : bytes(size)}</span></div>`;
function expanders(root, key, cols, html) {
  $$(`[data-${key}]`, root).forEach((b) => (b.onclick = () => {
    const tr = b.closest("tr"), nx = tr.nextElementSibling;
    if (nx && nx.classList.contains("files")) { nx.remove(); b.textContent = "▾"; return; }
    b.textContent = "▴";
    tr.insertAdjacentHTML("afterend", `<tr class="files"><td colspan="${cols}"><div class="filelist">${html(b.dataset[key])}</div></td></tr>`);
  }));
}
const restoreDefault = () => { const l = STATE.locations.find((x) => x.role === "primary") || STATE.locations[0]; const s = l.path.includes("\\") ? "\\" : "/"; return l.path.replace(/[\\/]+$/, "") + s + "Restored from Atlas"; };

async function bkRestore(body) {
  body.innerHTML = `<p class="muted">Find a folder or file, tick it, and Atlas copies it out of the backup into a new folder. Your current files are never touched. Files you deleted from your drives are still here.</p>
    <form class="inline" id="rs-f"><label for="rs-q">Find</label><input id="rs-q" placeholder="stagehand, or taxes 2024"><button>Search the backup</button></form><div id="rs-list"></div>
    <div class="actionbar"><label class="muted grow" style="display:flex;gap:10px;align-items:center">Restore to <input id="rs-to" class="wide" value="${esc(restoreDefault())}"></label>
      <label class="muted"><input type="checkbox" id="rs-del" checked> Include deleted files</label><button class="primary" id="rs-go" disabled>Restore</button></div>`;
  let list = [], find = "";
  const load = async () => {
    find = $("#rs-q").value.trim();
    list = await api("backup/restorable?q=" + encodeURIComponent(find));
    $("#rs-list").innerHTML = list.length ? `<table><thead><tr><th style="width:36px"></th><th>Folder</th><th>Came from</th><th class="r">Files</th><th class="r">Deleted</th><th class="r">Size</th><th>Newest</th></tr></thead><tbody>
      ${list.slice(0, 400).map((g, i) => `<tr><td><input type="checkbox" class="rs" value="${i}" aria-label="Select"></td><td><strong>${esc(g.folder || "(top level)")}</strong></td><td class="muted">${esc(g.label)}</td><td class="r num">${n(g.files)}</td><td class="r num">${g.gone ? n(g.gone) : ""}</td><td class="r num">${bytes(g.bytes)}</td><td class="muted">${date(g.newest)}</td></tr>`).join("")}</tbody></table>`
      : `<p class="muted">${find ? "Nothing in the backup matches that." : "Nothing has been backed up yet."}</p>`;
    $$(".rs").forEach((c) => (c.onchange = () => { $("#rs-go").disabled = !$$(".rs:checked").length; }));
    $("#rs-go").disabled = true;
  };
  $("#rs-f").onsubmit = (e) => { e.preventDefault(); load(); };
  $("#rs-go").onclick = async () => {
    const picks = $$(".rs:checked").map((c) => ({ label: list[c.value].label, folder: list[c.value].folder }));
    jobStarted(await api("backup/restore", { picks, dest: $("#rs-to").value, deleted: $("#rs-del").checked, q: find }), "Restoring…");
  };
  await load();
}

async function bkVersions(body, b) {
  const v = b.versions || { files: 0, bytes: 0 };
  body.innerHTML = `<p class="muted">When a backed-up file changes, the earlier one is kept here. ${n(v.files)} version${v.files === 1 ? "" : "s"}, ${bytes(v.bytes)}.</p>
    <form class="inline" id="vs-f"><label for="vs-q">Find</label><input id="vs-q" placeholder="part of a file name"><button>Search</button><span class="grow"></span>
      <label for="vs-d">Older than</label><select id="vs-d">${[30, 90, 180, 365].map((d) => `<option value="${d}" ${d === 90 ? "selected" : ""}>${d} days</option>`).join("")}</select><button type="button" id="vs-clear" ${v.files ? "" : "disabled"}>Delete old versions</button></form><div id="vs-list"></div>`;
  const load = async () => {
    const rows = await api("backup/versions?q=" + encodeURIComponent($("#vs-q").value));
    $("#vs-list").innerHTML = rows.length ? `<table><thead><tr><th>File</th><th>Replaced</th><th class="r">Size</th><th></th></tr></thead><tbody>${rows.map((r) => `<tr><td class="path" style="color:var(--ink)">${esc(r.rel)}</td><td class="muted">${new Date(r.ts * 1000).toLocaleString()}</td><td class="r num">${bytes(r.size)}</td><td class="r"><button class="small" data-v="${r.id}">Get this version</button></td></tr>`).join("")}</tbody></table>` : `<p class="muted">No older versions${$("#vs-q").value ? " match that" : " yet"}.</p>`;
    $$("[data-v]").forEach((x) => (x.onclick = async () => { const r = await api("backup/version", { id: Number(x.dataset.v), dest: restoreDefault() }); toast("Saved to " + r.path); }));
  };
  $("#vs-f").onsubmit = (e) => { e.preventDefault(); load(); };
  $("#vs-clear").onclick = () => confirmBox(`Delete versions older than ${$("#vs-d").value} days?`, "This frees space on the backup drive. The current backup of every file stays. Deleted versions can't be brought back.", "Delete old versions",
    async () => { const r = await api("backup/clear-versions", { days: Number($("#vs-d").value) }); toast(`Deleted ${many(r.count, "version")}, freed ${bytes(r.freed)}`); renderBackups(); });
  await load();
}

function bkHealth(body, b) {
  const c = b.last_check;
  body.innerHTML = `<h2 style="margin-top:0">Is the backup readable?</h2>
    <p class="muted">Drives can lose data without saying so. After every backup Atlas re-reads some copies, longest unchecked first. A full check reads all ${bytes((b.done || {}).bytes)}, which can take hours on a big backup. You can stop it and it carries on from there next time.</p>
    <p>${c ? `<span class="led ${c.status === "ok" ? "safe" : "risk"}"></span> ${esc(c.message)} (${ago(c.ts)})` : "No full check yet."}</p><p><button id="vf" ${b.problem ? "disabled" : ""}>Check every copy now</button></p>
    <h2>History</h2>${b.history.length ? `<table><tbody>${b.history.map((h) => `<tr><td style="width:14px"><span class="led ${h.status === "ok" ? "safe" : "risk"}"></span></td><td class="muted" style="white-space:nowrap">${new Date(h.ts * 1000).toLocaleString()}</td><td>${esc(h.message)}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">Nothing yet.</p>`}`;
  $("#vf").onclick = async () => jobStarted(await api("backup/verify", {}), "Checking the backup…");
}

// ================================================================== same files in different places
async function renderMatches() {
  const el = $("#view-matches");
  el.innerHTML = `<p class="muted">Comparing folders across your drives…</p>`;
  const { sets, home } = await api("matches");
  if (!sets.length) { el.innerHTML = `<div class="empty"><h2>No matching folders</h2><p>When two folders hold the same files, even with different names or layouts, they show up here after a scan.</p></div>`; return; }
  el.innerHTML = `<h1>The same files in different places</h1>
    <p class="muted">Found by comparing contents, so names and folder layouts don't matter. Choose which one to keep as the main copy, bring anything unique over to it, then clear out the rest. ${home ? "" : "Choose a backup drive first, so there's always a second copy before anything goes."}</p>
    ${sets.map((s, i) => `<details class="set" ${i < 3 ? "open" : ""} data-s="${i}"><summary><strong>${esc(s.name)}</strong>${s.project ? ` <span class="chip">Code project</span>` : ""}<span class="muted">${s.members.length} places on ${s.drives} drive${s.drives > 1 ? "s" : ""}</span><span class="num">${bytes(s.extra_bytes)} besides the main copy</span></summary>
      ${s.newer_elsewhere ? `<p class="health-bad">The newest edits aren't in the suggested main copy. Compare before you choose.</p>` : ""}
      <table><thead><tr><th style="width:60px">Main</th><th>Folder</th><th class="r">Files</th><th class="r">Size</th><th>Last edit</th><th></th></tr></thead><tbody>
      ${s.members.map((m, k) => `<tr><td><input type="radio" name="main${i}" value="${k}" ${k === 0 ? "checked" : ""} aria-label="Main copy"></td><td><strong>${esc(m.folder)}</strong> ${m.latest ? `<span class="chip tapechip">Newest</span>` : ""}<div class="path">${esc(m.location)} › ${esc(m.path)}</div></td>
        <td class="r num">${n(m.files)}</td><td class="r num">${bytes(m.bytes)}</td><td class="muted">${date(m.newest)}</td><td class="r"><button class="small" data-cmp="${k}">Compare with main</button></td></tr>`).join("")}</tbody></table>
      <p class="acts-row"><button data-join>1. Bring unique files to the main copy</button><button data-retire>2. Move the other copies to Atlas Trash</button></p></details>`).join("")}`;
  $$(".set", el).forEach((d) => {
    const s = sets[d.dataset.s], main = () => s.members[$("input[type=radio]:checked", d).value], others = () => s.members.filter((m) => m !== main());
    $$("[data-cmp]", d).forEach((x) => (x.onclick = () => { const o = s.members[x.dataset.cmp]; if (o === main()) return toast("That's the main copy. Pick another row"); compareBox(main(), o); }));
    $("[data-join]", d).onclick = async () => {
      const p = await api("matches/plan", { main: main(), others: others() });
      if (!p.count) return toast("The main copy already has everything the others have");
      confirmBox(`Copy ${many(p.count, "file")} (${bytes(p.bytes)}) to the main copy's drive?`, s.project
        ? "Your working project isn't changed. Files that differ go into a folder next to it called “… - other versions”, so you can pick what you want from them."
        : "Missing files are added to the main folder. A different file with the same name gets a (2) after it. Nothing is overwritten or removed.", "Copy them",
        async () => jobStarted(await api("matches/combine", { main: main(), others: others() }), "Copying…"),
        `<details><summary class="muted">Show files</summary><div class="filelist">${p.sample.map((f) => fileLine(f.src, f.size, "→ " + f.dst)).join("")}</div></details>`, false);
    };
    $("[data-retire]", d).onclick = () => confirmBox(`Move ${others().length === 1 ? "the other copy" : `the other ${others().length} copies`} to Atlas Trash?`,
      "Each file goes only if an identical copy is confirmed elsewhere and important files stay on enough drives. Anything unique stays where it is. You can put it all back from Clean up › Trash.", "Move to Atlas Trash",
      async () => jobStarted(await api("matches/retire", { main: main(), others: others() }), "Checking and moving…"),
      `<div class="filelist">${others().map((m) => fileLine(m.path, m.bytes)).join("")}</div>`, false);
  });
}

async function compareBox(main, other) {
  const c = await api("matches/compare", { main, other });
  const list = (title, rows, total, line) => total ? `<details ${total < 30 ? "open" : ""}><summary><strong>${n(total)}</strong> ${title}</summary><div class="filelist">${rows.map(line).join("")}</div></details>` : "";
  $("#modal-body").innerHTML = `<h2 style="margin-top:0">${esc(other.folder)} compared with ${esc(main.folder)}</h2>
    <p>${many(c.same, "file")} (${bytes(c.same_bytes)}) identical${c.moved ? `, ${n(c.moved)} of them under another name or folder` : ""}.</p>
    ${list("only in this copy", c.only_other, c.only_other_n, (f) => fileLine(f.rel, f.size, "edited " + date(f.mtime)))}
    ${list(`with the same name but different contents${c.differ_newer ? ` (${n(c.differ_newer)} newer here)` : ""}`, c.differ, c.differ_n, (f) => fileLine(f.rel, f.size, `here ${date(f.mtime)}, main ${date(f.main_mtime)} · ${f.newer === "other" ? "this copy is newer" : "main is newer"}`))}
    ${list("only in the main copy", c.only_main, c.only_main_n, (f) => fileLine(f.rel, f.size))}
    ${!c.only_other_n && !c.differ_n ? `<p>This copy has nothing the main copy doesn't have.</p>` : ""}
    <div class="row"><button class="primary" id="m-cancel">Close</button></div>`;
  $("#modal").showModal();
  $("#m-cancel").onclick = () => $("#modal").close();
}

// ================================================================== organize
let orgTab = "tidy";
const ORG_TABS = [["tidy", "Tidy up", "Sort files into folders"], ["names", "File names", "Check and fix"], ["guide", "Where things go", "Folders & rules"], ["undo", "Undo", "Put moves back"]];
async function renderOrganize() {
  const el = $("#view-organize");
  if (!STATE.locations.length || !STATE.last_scan) { el.innerHTML = `<div class="empty"><h2>Scan your drives first</h2><p>Atlas needs to know what's there before it can suggest where it should go.</p></div>`; return; }
  el.innerHTML = `<div class="keys four" role="tablist">${ORG_TABS.map(([k, a, b]) => `<button role="tab" class="key ${k === orgTab ? "on" : ""}" data-ot="${k}"><b>${a}</b><span>${b}</span></button>`).join("")}</div><div id="org-body"></div>`;
  $$("[data-ot]", el).forEach((x) => (x.onclick = () => { orgTab = x.dataset.ot; renderOrganize(); }));
  await ({ tidy: orgTidy, names: orgNames, guide: orgGuide, undo: orgUndo })[orgTab]($("#org-body"));
}
const driveOptions = (sel) => STATE.locations.filter((l) => l.usage.online).map((l) => `<option value="${esc(l.id)}" ${l.id === sel ? "selected" : ""}>${esc(l.name)}</option>`).join("");
const orgForm = { src: null, from: "", dst: null, to: "", rename: true };

async function orgTidy(body) {
  const first = (STATE.locations.find((l) => l.role === "primary" && l.usage.online) || STATE.locations[0]).id;
  orgForm.src ||= first; orgForm.dst ||= first;
  body.innerHTML = `<h1>Give loose files a proper home</h1>
    <p class="muted">Pick a messy folder and where your tidy folders should be. Atlas suggests a place for each file from what it is, when a photo was taken and what a document is called. Nothing moves until you approve, and every move can be undone.</p>
    <form id="org-f" class="orgform"><label>Tidy up <select id="o-src">${driveOptions(orgForm.src)}</select></label><label>Folder <input id="o-from" list="o-list" value="${esc(orgForm.from)}" placeholder="whole drive, or Users\\you\\Downloads"></label>
      <label>Into <select id="o-dst">${driveOptions(orgForm.dst)}</select></label><label>Folder <input id="o-to" value="${esc(orgForm.to)}" placeholder="top of the drive"></label>
      <label class="check"><input type="checkbox" id="o-ren" ${orgForm.rename ? "checked" : ""}> Also clean up document names</label><button class="primary">Suggest a layout</button><datalist id="o-list"></datalist></form><div id="org-plan"></div>`;
  const fill = async () => { const f = await api("organize/folders?loc=" + encodeURIComponent($("#o-src").value)); $("#o-list").innerHTML = f.map((x) => `<option value="${esc(x)}">`).join(""); };
  fill(); $("#o-src").onchange = fill;
  $("#org-f").onsubmit = async (e) => {
    e.preventDefault();
    Object.assign(orgForm, { src: $("#o-src").value, from: $("#o-from").value.trim(), dst: $("#o-dst").value, to: $("#o-to").value.trim(), rename: $("#o-ren").checked });
    $("#org-plan").innerHTML = `<p class="muted">Looking at dates and names…</p>`;
    try { showPlan(await api("organize/plan", { src: { loc: orgForm.src, folder: orgForm.from }, dest: { loc: orgForm.dst, folder: orgForm.to }, rename: orgForm.rename })); }
    catch (err) { $("#org-plan").innerHTML = `<p class="health-bad">${esc(err.message)}</p>`; }
  };
}

function showPlan(p) {
  const box = $("#org-plan"), g = p.groups;
  if (!g.length) { box.innerHTML = `<div class="empty"><h2>Already tidy</h2><p>Nothing here needs moving.${p.left ? ` ${n(p.left)} files of other kinds were left alone.` : ""}</p></div>`; return; }
  box.innerHTML = `<p class="muted">${many(p.files, "file")} with a better place.${p.left ? ` ${n(p.left)} of other kinds stay where they are.` : ""} Code projects and creative work start unticked: moving them can break shortcuts, virtual environments and links to other files.${p.same_drive ? "" : " Files going to another drive are copied and checked first, and the originals wait in Atlas Trash."}</p>
    <table><thead><tr><th style="width:36px"><input type="checkbox" id="o-all" aria-label="Select all"></th><th>From</th><th>To</th><th class="r">Files</th><th class="r">Size</th><th></th></tr></thead><tbody>
    ${g.map((x, i) => `<tr class="group"><td><input type="checkbox" class="og" value="${i}" ${x.on ? "checked" : ""} aria-label="Select"></td><td class="path" style="color:var(--ink)">${esc(x.from)}</td><td><strong>${esc(x.to)}</strong>${x.project ? ` <span class="chip">Whole project</span>` : ""}${x.renamed ? ` <span class="chip">${n(x.renamed)} renamed</span>` : ""}</td>
      <td class="r num">${n(x.files)}</td><td class="r num">${bytes(x.bytes)}</td><td class="r"><button class="expander" data-ox="${i}" aria-label="Show files">▾</button></td></tr>`).join("")}</tbody></table>
    <div class="actionbar"><span class="grow" id="o-n"></span><button class="primary" id="o-go">Move them</button></div>`;
  const picks = () => $$(".og:checked", box).map((c) => g[c.value]);
  const upd = () => { const k = picks(); $("#o-n").textContent = k.length ? `${many(k.reduce((a, x) => a + x.files, 0), "file")} · ${bytes(k.reduce((a, x) => a + x.bytes, 0))}` : "Nothing ticked"; $("#o-go").disabled = !k.length; };
  $$(".og", box).forEach((c) => (c.onchange = upd)); upd();
  $("#o-all").onchange = (e) => { $$(".og", box).forEach((c) => (c.checked = e.target.checked)); upd(); };
  expanders(box, "ox", 6, (i) => g[i].items.slice(0, 300).map((f) => fileLine(f.src, f.size, "→ " + f.dst)).join(""));
  $("#o-go").onclick = () => { const k = picks(); confirmBox(`Move ${many(k.reduce((a, x) => a + x.files, 0), "file")}?`, "Close programs that have these files open first. You can put everything back from the Undo tab.", "Move them",
    async () => { if (jobStarted(await api("organize/apply", { src: p.src, dst: p.dst, items: k.flatMap((x) => x.items) }), "Moving…")) orgTab = "undo"; }, "", false); };
}

async function orgNames(body) {
  body.innerHTML = `<h1>Names that still make sense in five years</h1>
    <form class="inline" id="nm-f" onsubmit="return false"><label for="nm">Try a name</label><input id="nm" class="wide" placeholder="invoice FINAL v2 (1).pdf"></form><div id="nm-out"></div>
    <h2>Your files that could use a better name</h2><div id="nm-list"><p class="muted">Looking…</p></div>`;
  let t;
  $("#nm").oninput = () => { clearTimeout(t); t = setTimeout(async () => {
    const v = $("#nm").value.trim(); if (!v) { $("#nm-out").innerHTML = ""; return; }
    const r = await api("names/check?name=" + encodeURIComponent(v));
    $("#nm-out").innerHTML = r.ok ? `<p><span class="led safe"></span> Good name.</p>` : `<ul>${r.issues.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>${r.better ? `<p>Better: <strong>${esc(r.better)}</strong></p>` : ""}`;
  }, 200); };
  const rows = await api("names");
  $("#nm-list").innerHTML = rows.length ? `<table><thead><tr><th style="width:36px"></th><th>Now</th><th>Suggested</th><th>Why</th></tr></thead><tbody>${rows.map((r, i) => `<tr><td>${r.better ? `<input type="checkbox" class="nm" value="${i}" aria-label="Select">` : ""}</td><td><strong>${esc(r.name)}</strong><div class="path">${esc(r.path)}</div></td><td>${r.better ? esc(r.better) : `<span class="faint">Needs your words</span>`}</td><td class="muted">${r.issues.map(esc).join("<br>")}</td></tr>`).join("")}</tbody></table>
    <div class="actionbar"><span class="grow">Renames can be undone from the Undo tab</span><button class="primary" id="nm-go" disabled>Rename ticked files</button></div>` : `<p class="muted">Your documents are well named.</p>`;
  $$(".nm").forEach((c) => (c.onchange = () => ($("#nm-go").disabled = !$$(".nm:checked").length)));
  if ($("#nm-go")) $("#nm-go").onclick = async () => jobStarted(await api("organize/apply", { items: $$(".nm:checked").map((c) => rows[c.value]).map((r) => ({ id: r.id, loc: r.loc, src: r.src, dst: r.dst })) }), "Renaming…");
}

const GUIDE = [
  ["Storing", [
    ["One home for each thing", "Keep the version you work on in one place. Copies are the backup's job, so there's never a question of which one is right."],
    ["Three copies, two drives, one elsewhere", "Your working copy, the backup drive, and one outside the house: GitHub for code, a cloud backup or a drive at a relative's for photos."],
    ["The backup drive only holds copies", "If the only version of something is on the backup drive, it isn't backed up. Atlas points these out."],
    ["Sort by what it is, then by when", "Documents › Finance › 2025. Two or three levels is enough. Deeper folders are where files get lost."],
    ["Keep 15% of every drive free", "Drives slow down and wear faster when full, and backups need room for changes."],
    ["Try a restore twice a year", "Open Backups › Get files back and restore one folder. A backup you've never tested is a guess."],
  ]],
  ["Naming", [
    ["Date first, year-month-day", "2025-04-15 Federal tax return.pdf. Sorting by name then sorts by date, and nobody mixes up day and month."],
    ["Then who or what, then the kind of document", "2025-07-24 Acme invoice.pdf. You should know what it is without opening it."],
    ["Number versions v01, v02, v03", "“Final” never is. Two digits keep v10 after v09."],
    ["Leave camera and phone photos as they are", "Name the folder instead: 2024-07 Vacation. The original names keep them in order."],
    ["Skip special characters", "Letters, numbers, spaces, dashes and underscores work on every system and server."],
    ["Keep names under about 60 characters", "Long names inside deep folders run into Windows' path limit."],
  ]],
];
async function orgGuide(body) {
  const folders = await api("organize/starter");
  const first = (STATE.locations.find((l) => l.role === "primary" && l.usage.online) || STATE.locations[0]).id;
  body.innerHTML = `<h1>Where things go</h1>
    <table style="margin-top:14px"><tbody>${Object.entries(folders).map(([k, v]) => `<tr><td style="width:140px"><strong>${esc(k)}</strong></td><td class="muted">${esc(v)}</td></tr>`).join("")}</tbody></table>
    <form class="inline" id="gd-f"><label for="gd-l">Create these folders on</label><select id="gd-l">${driveOptions(first)}</select><input id="gd-p" placeholder="top of the drive, or a folder"><button>Create folders</button></form>
    <div class="two-col">${GUIDE.map(([t, items]) => `<div><h2>${t}</h2><ul class="recs">${items.map(([a, b]) => `<li class="plain"><div><h3>${esc(a)}</h3><p>${esc(b)}</p></div></li>`).join("")}</ul></div>`).join("")}</div>`;
  $("#gd-f").onsubmit = async (e) => { e.preventDefault(); const r = await api("organize/folders", { loc: $("#gd-l").value, folder: $("#gd-p").value.trim() }); toast(r.made.length ? `Created ${r.made.length} folders in ${r.path}` : "They're all there already"); };
}

async function orgUndo(body) {
  const b = await api("organize/history");
  body.innerHTML = b.length ? `<p class="muted">Everything Organize moved or renamed. Putting back never overwrites: if something new is in the old place, that file stays where it is now.</p>${b.map((x) => `<h2 style="display:flex;justify-content:space-between;align-items:center"><span>${new Date(x.ts * 1000).toLocaleString()}</span><span><span class="num muted" style="font-size:14px">${n(x.n)} · ${bytes(x.bytes)}</span> <button class="small" data-undo="${esc(x.batch)}">Put back</button></span></h2>
    <div class="filelist boxed">${x.items.map((i) => fileLine(i.from, i.size, "→ " + i.to)).join("")}</div>`).join("")}` : `<div class="empty"><h2>Nothing to undo</h2><p>Moves and renames you approve show up here.</p></div>`;
  $$("[data-undo]", body).forEach((x) => (x.onclick = async () => jobStarted(await api("organize/undo", { batch: x.dataset.undo }), "Putting files back…")));
}
