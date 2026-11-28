/* Render Queue interface. Talks to the app through window.pywebview.api, or /api/... when tested in a browser. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (id, cls = "") => `<svg class="ic ${cls}"><use href="#i-${id}"/></svg>`;

let bridge = null;
function api(name, ...args) {
  if (bridge) return bridge[name](...args);
  return fetch("/api/" + name, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(args) })
    .then((r) => r.json());
}

const S = { jobs: [], sel: null, seq: 0, detail: null, detailSig: "", thumbs: {}, consoleOpen: false, modal: null,
            selftestDone: false, lastState: null };

/* ---------------------------------------------------------------- polling */
async function poll() {
  try {
    const st = await api("state", S.seq);
    apply(st);
  } catch (e) { /* the app may be closing */ }
  setTimeout(poll, S.jobs.some((j) => j.kind === "live") || (S.lastState && S.lastState.status.running) ? 400 : 700);
}

function apply(st) {
  S.lastState = st;
  S.jobs = st.jobs;
  $("#credit").textContent = st.credit;
  renderNotices(st.notices);
  renderList(st.jobs);
  renderStatus(st.status);
  if (st.toast) showToast(st.toast.text);
  if (st.console.length) appendConsole(st.console);
  S.seq = st.seq;
  $("#t-shutdown").checked = st.settings.shutdown_when_done;
  $("#t-awake").checked = st.settings.keep_awake;
  if (st.shutdown_in !== null && st.shutdown_in !== undefined) showShutdown(st.shutdown_in);
  else if (S.modal === "shutdown") closeModal();
  if (st.close_requested && S.modal !== "close") showClose();
  if (S.sel && !st.jobs.find((j) => j.id === S.sel)) select(null);
  if (S.sel) refreshDetailIfChanged();
  if (st.selftest && !S.selftestDone) { S.selftestDone = true; api("selftest_ok"); }
}

/* ---------------------------------------------------------------- notices, toast */
function renderNotices(list) {
  const box = $("#notices");
  const sig = JSON.stringify(list);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = list.map((n) => `
    <div class="notice ${n.kind}">
      <span class="dot"></span><div class="txt">${esc(n.text)}</div>
      ${n.action ? `<button class="btn ${n.kind === "accent" ? "accent" : ""} sm" data-call="${esc(n.action.call)}">${esc(n.action.label)}</button>` : ""}
      <button class="btn icon ghost sm" data-dismiss="${esc(n.id)}" title="Dismiss">${icon("x")}</button>
    </div>`).join("");
}
$("#notices").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.dismiss) api("dismiss", b.dataset.dismiss).then(poll1);
  if (b.dataset.call === "open_settings") openSettings();
  else if (b.dataset.call) api(b.dataset.call).then(poll1);
});

let toastTimer = null;
function showToast(text) {
  const t = $("#toast");
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 4500);
}
async function poll1() { try { apply(await api("state", S.seq)); } catch (e) {} }

/* ---------------------------------------------------------------- the queue */
function cardHTML(j) {
  const thumb = S.thumbs[j.id] && S.thumbs[j.id].ver === j.thumb_ver && S.thumbs[j.id].url
    ? `<img src="${S.thumbs[j.id].url}" alt="">` : esc(j.name.replace(/\.blend$/i, "").slice(0, 2).toUpperCase());
  const showBar = j.kind === "live" || (j.done > 0 && j.total > 0);
  const tags = [];
  if (j.frames) tags.push(`<span class="tag">Frames ${esc(j.frames)}</span>`);
  if (j.blender) tags.push(`<span class="tag">Blender ${esc(j.blender)}</span>`);
  return `
    <div class="grip" title="Drag to reorder">${icon("grip")}</div>
    <div class="thumb">${thumb}</div>
    <div class="info">
      <div class="name">${esc(j.name)}</div>
      <div class="sub">${esc(j.sub || j.folder)}</div>
      <div class="tags">${tags.join("")}</div>
    </div>
    <div class="right">
      <span class="pill ${j.kind}">${esc(j.status)}</span>
      <span class="time ${j.time === "Timing" ? "timing" : ""}">${esc(j.time === "Timing" ? "Timing a test frame" : j.time)}</span>
      ${showBar ? `<span class="count">${j.done} of ${j.total} frames</span>` : ""}
    </div>
    <button class="btn icon ghost sm more" data-menu="${j.id}" title="More">${icon("dots")}</button>
    ${showBar ? `<div class="progress"><i style="width:${(j.frac * 100).toFixed(1)}%"></i></div>` : ""}`;
}

function renderList(jobs) {
  const list = $("#list");
  $("#empty").hidden = jobs.length > 0;
  list.hidden = jobs.length === 0;
  const left = jobs.filter((j) => j.enabled && j.kind !== "done").length;
  $("#queue-sub").textContent = jobs.length ? `${jobs.length} project${jobs.length === 1 ? "" : "s"}, ${left} to render` : "";
  const seen = new Set();
  jobs.forEach((j, i) => {
    seen.add(j.id);
    let el = list.querySelector(`[data-id="${j.id}"]`);
    if (!el) {
      el = document.createElement("div");
      el.className = "card"; el.dataset.id = j.id; el.draggable = true;
      el.addEventListener("click", (e) => { if (!e.target.closest("[data-menu]")) select(j.id); });
      el.addEventListener("contextmenu", (e) => { e.preventDefault(); select(j.id); openMenu(j.id, e.clientX, e.clientY); });
      wireDrag(el);
    }
    const sig = JSON.stringify(j) + (S.thumbs[j.id] ? S.thumbs[j.id].ver : "");
    if (el.dataset.sig !== sig) { el.innerHTML = cardHTML(j); el.dataset.sig = sig; }
    el.className = `card k-${j.kind}${j.enabled ? "" : " off"}${S.sel === j.id ? " sel" : ""}`;
    if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null);
    if (j.thumb_ver && (!S.thumbs[j.id] || S.thumbs[j.id].ver !== j.thumb_ver) && !(S.thumbs[j.id] || {}).loading) loadThumb(j.id, j.thumb_ver);
  });
  [...list.children].forEach((el) => { if (!seen.has(el.dataset.id)) el.remove(); });
  $(".main").classList.toggle("no-detail", !S.sel);
}

async function loadThumb(id, ver) {
  S.thumbs[id] = { ver: (S.thumbs[id] || {}).ver, url: (S.thumbs[id] || {}).url, loading: true };
  const url = await api("thumb", id);
  S.thumbs[id] = { ver, url, loading: false };
  const el = $(`#list [data-id="${id}"]`);
  if (el) el.dataset.sig = "";
  if (S.sel === id) { const p = $("#d-preview"); if (p && url) p.innerHTML = `<img src="${url}" alt="">`; }
}

$("#list").addEventListener("click", (e) => {
  const b = e.target.closest("[data-menu]");
  if (b) { e.stopPropagation(); select(b.dataset.menu); const r = b.getBoundingClientRect(); openMenu(b.dataset.menu, r.right - 220, r.bottom + 4); }
});

/* drag to reorder */
let dragId = null;
function wireDrag(el) {
  el.addEventListener("dragstart", (e) => {
    dragId = el.dataset.id; el.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
    try { e.dataTransfer.setData("text/plain", dragId); } catch (_) {}
  });
  el.addEventListener("dragend", () => { dragId = null; clearDropMarks(); el.classList.remove("dragging"); });
  el.addEventListener("dragover", (e) => {
    if (!dragId) return;
    e.preventDefault();
    const r = el.getBoundingClientRect();
    clearDropMarks();
    el.classList.add(e.clientY < r.top + r.height / 2 ? "drop-above" : "drop-below");
  });
  el.addEventListener("drop", (e) => {
    if (!dragId) return;
    e.preventDefault(); e.stopPropagation();
    const below = el.classList.contains("drop-below");
    const ids = S.jobs.map((j) => j.id).filter((x) => x !== dragId);
    let idx = ids.indexOf(el.dataset.id) + (below ? 1 : 0);
    const moving = dragId;
    clearDropMarks();
    api("move", moving, idx).then(poll1);
  });
}
function clearDropMarks() { document.querySelectorAll(".drop-above,.drop-below").forEach((x) => x.classList.remove("drop-above", "drop-below")); }

/* files dragged in from the desktop: the app receives the paths itself; this only shows where to drop */
let dragDepth = 0;
document.addEventListener("dragenter", (e) => { if (!dragId && e.dataTransfer && [...e.dataTransfer.types].includes("Files")) { dragDepth++; document.body.classList.add("dragover"); } });
document.addEventListener("dragleave", () => { if (dragDepth > 0 && --dragDepth === 0) document.body.classList.remove("dragover"); });
document.addEventListener("dragover", (e) => { if (!dragId) e.preventDefault(); });
document.addEventListener("drop", (e) => { e.preventDefault(); dragDepth = 0; document.body.classList.remove("dragover"); setTimeout(poll1, 400); setTimeout(poll1, 1200); });

/* ---------------------------------------------------------------- menu */
function openMenu(id, x, y) {
  const j = S.jobs.find((k) => k.id === id);
  if (!j) return;
  const busy = !j.can_edit;
  const idx = S.jobs.indexOf(j);
  const m = $("#menu");
  m.innerHTML = `
    <button data-a="up" ${idx === 0 ? "disabled" : ""}>Move up</button>
    <button data-a="down" ${idx === S.jobs.length - 1 ? "disabled" : ""}>Move down</button>
    <hr>
    <button data-a="duplicate">Duplicate, to render another scene or camera</button>
    <button data-a="toggle" ${busy ? "disabled" : ""}>${j.enabled ? "Turn off" : "Turn on"}</button>
    <button data-a="reset" ${busy ? "disabled" : ""}>Render again from scratch</button>
    <button data-a="reread" ${busy ? "disabled" : ""}>Read the file again</button>
    <hr>
    <button data-a="output">Open output folder</button>
    <button data-a="log">View log</button>
    <button data-a="file">Show the .blend file</button>
    <hr>
    <button data-a="remove" class="danger" ${busy ? "disabled" : ""}>Remove from queue</button>`;
  m.hidden = false;
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(x, innerWidth - w - 8)) + "px";
  m.style.top = Math.max(8, Math.min(y, innerHeight - h - 8)) + "px";
  m.onclick = async (e) => {
    const b = e.target.closest("button[data-a]");
    if (!b) return;
    closeMenu();
    const a = b.dataset.a;
    if (a === "up") await api("move", id, idx - 1);
    if (a === "down") await api("move", id, idx + 1);
    if (a === "duplicate") { const nid = await api("duplicate", id); if (nid) select(nid); }
    if (a === "toggle") await api("toggle", id);
    if (a === "reset") await api("reset", id);
    if (a === "reread") await api("reread", id);
    if (a === "output") await api("open_output", id);
    if (a === "log") openLog(id);
    if (a === "file") await api("show_file", id);
    if (a === "remove") { await api("remove", id); if (S.sel === id) select(null); }
    poll1();
  };
}
function closeMenu() { $("#menu").hidden = true; }
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#menu")) closeMenu(); });

/* ---------------------------------------------------------------- detail panel */
async function select(id) {
  S.sel = id;
  document.querySelectorAll("#list .card").forEach((el) => el.classList.toggle("sel", el.dataset.id === id));
  $(".main").classList.toggle("no-detail", !id);
  $("#detail").hidden = !id;
  if (!id) { S.detail = null; return; }
  const d = await api("detail", id);
  if (S.sel !== id) return;
  buildDetail(d);
  $("#detail-scroll").scrollTop = 0;
}

function opts(list, value) {
  return list.map((o) => `<option value="${esc(o.value)}" ${String(o.value) === String(value ?? "") ? "selected" : ""}>${esc(o.label)}</option>`).join("");
}

function buildDetail(d) {
  S.detail = d; S.detailSig = detailSig(d);
  const v = d.values, f = d.file || {};
  const dis = d.can_edit ? "" : "disabled";
  const num = (k, label) => `<label class="mini"><span>${label}</span><input class="field num" data-k="${k}" inputmode="numeric" value="${esc(v[k] || "")}" placeholder="${esc(f[k] ?? "")}" ${dis}></label>`;
  const sw = (k, title, sub) => `<label class="opt"><span class="switch"><input type="checkbox" data-k="${k}" ${v[k] ? "checked" : ""} ${dis}><i></i></span><span>${title}<small>${sub}</small></span></label>`;
  const msgKind = d.status === "Failed" ? "bad" : ["Stopped", "Interrupted", "Skipped"].includes(d.status) ? "warn" : "";
  const thumb = S.thumbs[d.id] && S.thumbs[d.id].url;
  $("#detail-scroll").innerHTML = `
    <button class="btn icon ghost sm d-close" id="d-close" title="Close">${icon("x")}</button>
    <div class="d-preview" id="d-preview">${thumb ? `<img src="${thumb}" alt="">` : "Press Check to see a preview<br>from the test frame"}</div>
    <div class="d-title">${esc(d.name)}</div>
    <div class="d-path">${esc(d.path)}${d.saved_in ? `<br>Saved in Blender ${esc(d.saved_in)}` : ""}</div>
    <div class="d-est" id="d-est">${esc(d.estimate)}</div>
    <div id="d-msg">${d.message ? `<div class="d-msg ${msgKind}">${esc(d.message)}</div>` : ""}</div>
    <div class="d-actions">
      <button class="btn sm" data-act="output">${icon("folder")}<span>Open output</span></button>
      <button class="btn sm" data-act="log">${icon("log")}<span>View log</span></button>
      <button class="btn sm" data-act="reset" ${["Done", "Failed", "Stopped", "Skipped"].includes(d.status) && d.can_edit ? "" : "disabled"}>${icon("redo")}<span>Render again</span></button>
    </div>

    <div class="sec" data-sec="checks"><div class="sec-h">${icon("chev")}Before rendering</div>
      <div class="sec-b"><div class="issues" id="d-issues">${issuesHTML(d)}</div></div></div>

    <div class="sec" data-sec="blender"><div class="sec-h">${icon("chev")}Blender</div><div class="sec-b">
      <div class="row"><label>Version</label><select data-k="blender" ${dis}>${opts(d.blenders, v.blender)}</select></div>
      ${d.blender_note ? `<div class="hint warn">${esc(d.blender_note)}</div>` : ""}
    </div></div>

    <div class="sec" data-sec="scene"><div class="sec-h">${icon("chev")}Scene</div><div class="sec-b">
      <div class="row"><label>Scene</label><select data-k="scene" ${dis}>${opts(d.scenes, v.scene)}</select></div>
      <div class="row"><label>Camera</label><select data-k="camera" ${dis}>${opts(d.cameras, v.camera)}</select></div>
    </div></div>

    <div class="sec" data-sec="frames"><div class="sec-h">${icon("chev")}Frames and size</div><div class="sec-b">
      <div class="trio">${num("frame_start", "Start")}${num("frame_end", "End")}${num("frame_step", "Step")}</div>
      <div class="trio" style="margin-top:8px">${num("res_x", "Width")}${num("res_y", "Height")}${num("res_pct", "Scale %")}</div>
      <div class="hint full" style="margin-top:8px">Grey numbers come from the file. Type to change them.</div>
    </div></div>

    <div class="sec" data-sec="render"><div class="sec-h">${icon("chev")}Render</div><div class="sec-b">
      <div class="row"><label>Engine</label><select data-k="engine" ${dis}>${opts(d.engines, v.engine)}</select></div>
      <div class="row"><label>Samples</label><input class="field num" data-k="samples" inputmode="numeric" value="${esc(v.samples || "")}" placeholder="${esc(f.samples ?? "")}" ${dis}></div>
    </div></div>

    <div class="sec" data-sec="output"><div class="sec-h">${icon("chev")}Output</div><div class="sec-b">
      <div class="row"><label>Folder</label><div class="with-btn"><input class="field" data-k="output_dir" value="${esc(v.output_dir || "")}" placeholder="From the file" ${dis}><button class="btn sm" data-act="browse" ${dis} title="Choose a folder">${icon("folder")}</button></div></div>
      <div class="row"><label>File name</label><input class="field" data-k="output_name" value="${esc(v.output_name || "")}" placeholder="From the file" ${dis}></div>
      <div class="row"><label>Existing frames</label><select data-k="existing" ${dis}>${opts(d.existings, v.existing || "replace")}</select></div>
      <div class="hint full" id="d-out">${outHint(d)}</div>
    </div></div>

    <div class="sec" data-sec="options"><div class="sec-h">${icon("chev")}Safety</div><div class="sec-b">
      ${sw("safe_video", "Frames first for video files", "Renders frames, then makes the video, so a crash never ruins it.")}
      ${sw("redirect_file_outputs", "Compositor files to this folder", "File Output nodes save next to this render instead of their own folder.")}
      ${sw("allow_scripts", "Allow scripts and drivers", "Needed for most rigs. Turn off only for files you don't trust.")}
    </div></div>`;
  $("#d-close").onclick = () => select(null);
}

function outHint(d) {
  if (!d.output) return "";
  let t = `Saves to ${esc(d.output)}`;
  if (d.is_movie) t += `<br>The file saves a video (${esc(d.movie_format)}).`;
  return t;
}
function issuesHTML(d) {
  if (d.reading) return `<div class="issue"><span class="dot"></span>Reading the file...</div>`;
  if (!d.issues.length) return `<div class="issue ok"><span class="dot"></span>No problems found.</div>`;
  return d.issues.map((i) => `<div class="issue ${i.level}"><span class="dot"></span><span>${esc(i.text)}</span></div>`).join("");
}
function detailSig(d) { return JSON.stringify([d.estimate, d.status, d.message, d.issues, d.can_edit, d.file, d.output, d.reading, d.blenders, d.scenes, d.cameras, d.thumb_ver]); }

let detailBusy = false;
async function refreshDetailIfChanged() {
  if (detailBusy || !S.sel) return;
  detailBusy = true;
  try {
    const d = await api("detail", S.sel);
    if (!d || d.id !== S.sel) return;
    const sig = detailSig(d);
    if (sig === S.detailSig) return;
    const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest("#detail");
    const structural = !S.detail || JSON.stringify([d.blenders, d.scenes, d.cameras, d.can_edit, d.file]) !==
                       JSON.stringify([S.detail.blenders, S.detail.scenes, S.detail.cameras, S.detail.can_edit, S.detail.file]);
    if (structural && !focused) { const top = $("#detail-scroll").scrollTop; buildDetail(d); $("#detail-scroll").scrollTop = top; return; }
    S.detail = d; S.detailSig = sig;
    $("#d-est").textContent = d.estimate;
    $("#d-issues").innerHTML = issuesHTML(d);
    $("#d-out").innerHTML = outHint(d);
    const mk = d.status === "Failed" ? "bad" : ["Stopped", "Interrupted", "Skipped"].includes(d.status) ? "warn" : "";
    $("#d-msg").innerHTML = d.message ? `<div class="d-msg ${mk}">${esc(d.message)}</div>` : "";
  } finally { detailBusy = false; }
}

const pending = {};
let sendTimer = null;
function queueChange(k, v, now) {
  pending[k] = v;
  clearTimeout(sendTimer);
  sendTimer = setTimeout(flushChanges, now ? 0 : 350);
}
async function flushChanges() {
  if (!S.sel || !Object.keys(pending).length) return;
  const changes = Object.assign({}, pending);
  for (const k in pending) delete pending[k];
  const d = await api("update_job", S.sel, changes);
  if (!d) return;
  const rebuild = "scene" in changes || "blender" in changes;
  if (rebuild) { const top = $("#detail-scroll").scrollTop; buildDetail(d); $("#detail-scroll").scrollTop = top; }
  else { S.detail = d; S.detailSig = detailSig(d); $("#d-est").textContent = d.estimate; $("#d-issues").innerHTML = issuesHTML(d); $("#d-out").innerHTML = outHint(d); }
  poll1();
}
$("#detail").addEventListener("input", (e) => {
  const el = e.target.closest("[data-k]");
  if (!el || el.type === "checkbox" || el.tagName === "SELECT") return;
  if (el.classList.contains("num")) el.value = el.value.replace(/[^0-9]/g, "");
  queueChange(el.dataset.k, el.value);
});
$("#detail").addEventListener("change", (e) => {
  const el = e.target.closest("[data-k]");
  if (!el) return;
  queueChange(el.dataset.k, el.type === "checkbox" ? el.checked : el.value, true);
});
$("#detail").addEventListener("click", async (e) => {
  const h = e.target.closest(".sec-h");
  if (h) { h.parentElement.classList.toggle("closed"); return; }
  const b = e.target.closest("[data-act]");
  if (!b || !S.sel) return;
  const a = b.dataset.act;
  if (a === "output") api("open_output", S.sel);
  if (a === "log") openLog(S.sel);
  if (a === "reset") { await api("reset", S.sel); poll1(); select(S.sel); }
  if (a === "browse") { const d = await api("pick_output", S.sel); if (d) buildDetail(d); }
});

/* ---------------------------------------------------------------- status bar, console */
function renderStatus(st) {
  $("#status-text").textContent = st.text;
  $("#status-eta").textContent = st.eta;
  $("#status-finish").textContent = st.finish;
  $("#meter").hidden = !st.running;
  $("#meter-fill").style.width = (st.frac * 100).toFixed(1) + "%";
  const b = $("#btn-render");
  const running = st.running;
  if (b.dataset.running !== String(running)) {
    b.dataset.running = String(running);
    b.className = "btn " + (running ? "danger" : "accent");
    b.innerHTML = running ? `${icon("stop")}<span>Stop</span>` : `${icon("play")}<span>Render all</span>`;
  }
  $("#btn-check").disabled = running;
}
function appendConsole(lines) {
  const pre = $("#console-text");
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
  const frag = document.createDocumentFragment();
  for (const l of lines) {
    const s = document.createElement("span");
    if (/\berror\b/i.test(l)) s.className = "err"; else if (/\bwarning\b/i.test(l)) s.className = "wrn";
    s.textContent = l + "\n"; frag.appendChild(s);
  }
  pre.appendChild(frag);
  while (pre.childNodes.length > 1500) pre.removeChild(pre.firstChild);
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}
$("#btn-console").onclick = () => { S.consoleOpen = !S.consoleOpen; $("#console").hidden = !S.consoleOpen; if (S.consoleOpen) { const p = $("#console-text"); p.scrollTop = p.scrollHeight; } };
$("#console-close").onclick = () => { S.consoleOpen = false; $("#console").hidden = true; };
$("#t-shutdown").onchange = (e) => api("set_toggle", "shutdown_when_done", e.target.checked);
$("#t-awake").onchange = (e) => api("set_toggle", "keep_awake", e.target.checked);

/* ---------------------------------------------------------------- header actions */
$("#btn-add").onclick = $("#btn-add-empty").onclick = async () => {
  const ids = await api("pick_files");
  await poll1();
  if (ids && ids.length) select(ids[0]);
};
$("#btn-check").onclick = async () => { await api("check_all"); poll1(); };
$("#btn-settings").onclick = () => openSettings();
$("#btn-render").onclick = async () => {
  if (S.lastState && S.lastState.status.running) { await api("stop"); poll1(); return; }
  const r = await api("render_all", false);
  if (r && r.confirm) showConfirm(r.confirm);
  poll1();
};

/* ---------------------------------------------------------------- modals */
function openModal(kind, html, wide) {
  S.modal = kind;
  const m = $("#modal");
  m.className = "modal" + (wide ? " wide" : "");
  m.innerHTML = html; m.hidden = false; $("#scrim").hidden = false;
  const first = m.querySelector("[data-primary]") || m.querySelector("button");
  if (first) first.focus();
}
function closeModal() { S.modal = null; $("#modal").hidden = true; $("#scrim").hidden = true; }
$("#scrim").onclick = () => { if (S.modal && S.modal !== "close" && S.modal !== "shutdown") closeModal(); };
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("#menu").hidden) return closeMenu();
    if (S.modal && S.modal !== "close" && S.modal !== "shutdown") return closeModal();
    if (S.sel && innerWidth <= 1080) return select(null);
  }
  const typing = e.target.closest && e.target.closest("input, select, textarea");
  if (!typing && !S.modal && S.sel && (e.key === "Delete")) {
    const j = S.jobs.find((x) => x.id === S.sel);
    if (j && j.can_edit) api("remove", S.sel).then(() => { select(null); poll1(); });
  }
});

function showConfirm(c) {
  const grp = (title, items, cls) => items.length ? `<div class="m-group"><h3>${title}</h3>${items.map((it) => `
      <div style="margin-bottom:10px"><div style="font-weight:600;margin-bottom:4px">${esc(it.name)}</div>
      <ul class="m-list ${cls}">${it.items.map((t) => `<li><span class="dot"></span><span>${esc(t)}</span></li>`).join("")}</ul></div>`).join("")}</div>` : "";
  openModal("confirm", `
    <div class="m-head"><h2>Before you render</h2><p>${c.blocked.length ? "Some projects can't render until they're fixed, so they'll be skipped." : "Worth a look before you leave it running."}</p></div>
    <div class="m-body">${grp("Will be skipped", c.blocked, "bad")}${grp("Worth checking", c.warned, "warn")}</div>
    <div class="m-foot">
      <button class="btn" data-x="back">Go back and fix</button>
      ${c.ready ? `<button class="btn accent" data-primary data-x="go">Render ${c.ready} project${c.ready === 1 ? "" : "s"}</button>` : ""}
    </div>`);
  $("#modal").onclick = async (e) => {
    const b = e.target.closest("[data-x]");
    if (!b) return;
    closeModal();
    if (b.dataset.x === "go") { await api("render_all", true); poll1(); }
  };
}

async function openLog(id) {
  const r = await api("read_log", id);
  openModal("log", `
    <div class="m-head"><h2>${esc(r.title)}</h2><p>${r.path ? esc(r.path) : ""}</p></div>
    <div class="m-body">${r.head ? `<div class="logwhy">${esc(r.head)}</div>` : ""}<pre class="logbox" id="logbox">${esc(r.text)}</pre></div>
    <div class="m-foot">
      <button class="btn" data-x="copy">Copy</button>
      ${r.path ? `<button class="btn" data-x="open">Open file</button>` : ""}
      <button class="btn accent" data-primary data-x="close">Close</button>
    </div>`, true);
  const lb = $("#logbox"); lb.scrollTop = lb.scrollHeight;
  $("#modal").onclick = (e) => {
    const b = e.target.closest("[data-x]");
    if (!b) return;
    if (b.dataset.x === "close") closeModal();
    if (b.dataset.x === "open") api("open_log_file", id);
    if (b.dataset.x === "copy") {
      const t = (r.head ? r.head + "\n\n" : "") + r.text;
      (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(() => showToast("Log copied.")).catch(() => {
        const sel = getSelection(); const rg = document.createRange(); rg.selectNodeContents(lb); sel.removeAllRanges(); sel.addRange(rg);
      });
    }
  };
}

function showShutdown(secs) {
  if (S.modal === "shutdown") { $("#cd").textContent = secs; return; }
  openModal("shutdown", `
    <div class="m-head"><h2>Shutting down</h2><p>The queue is finished. Cancel if you're still using the computer.</p></div>
    <div class="m-body"><div class="countdown" id="cd">${secs}</div><div style="text-align:center;color:var(--muted)">seconds</div></div>
    <div class="m-foot"><button class="btn accent" data-primary data-x="cancel">Cancel shutdown</button></div>`);
  $("#modal").onclick = async (e) => { if (e.target.closest("[data-x]")) { await api("cancel_shutdown"); closeModal(); } };
}

function showClose() {
  openModal("close", `
    <div class="m-head"><h2>Stop rendering and close?</h2><p>Closing stops the current render. Next time, Render all continues from the last finished frame.</p></div>
    <div class="m-foot"><button class="btn" data-primary data-x="keep">Keep rendering</button><button class="btn danger" data-x="stop">Stop and close</button></div>`);
  $("#modal").onclick = async (e) => {
    const b = e.target.closest("[data-x]");
    if (!b) return;
    closeModal();
    await api("close_answer", b.dataset.x === "stop");
  };
}

async function openSettings() {
  const s = await api("settings");
  const bl = s.blenders.map((b) => `<div class="bl"><b>${esc(b.version)}</b><span title="${esc(b.path)}">${esc(b.path)}${b.manual ? " (added by you)" : ""}</span>
      <button class="btn icon ghost sm" data-rm="${esc(b.path)}" title="Remove">${icon("x")}</button></div>`).join("") ||
      `<div class="bl"><b>None</b><span>Blender wasn't found. Add it with the button below.</span><span></span></div>`;
  openModal("settings", `
    <div class="m-head"><h2>Settings</h2></div>
    <div class="m-body">
      <div class="set-sec"><h3>Blender on this computer</h3>
        <p style="margin:0 0 10px;color:var(--muted)">Each project renders with the Blender it was saved in. If that one isn't here, the closest newer version is used.</p>
        <div class="bl-list">${bl}</div>
        <div style="display:flex;gap:8px"><button class="btn sm" data-x="addbl">${icon("plus")}<span>Add Blender</span></button><button class="btn sm" data-x="rescan">Search again</button></div>
      </div>
      <div class="set-sec"><h3>When something goes wrong</h3>
        <div class="set-row"><span>Retries after a crash</span><input class="field num" id="s-retries" value="${s.retries}"></div>
        <div class="set-row"><span>Treat Blender as stuck after this many silent minutes</span><input class="field num" id="s-freeze" value="${s.freeze_minutes}"></div>
        <div class="set-row"><span>If a file is saved again after Render all</span><select id="s-edited">
          <option value="latest" ${s.edited_files === "latest" ? "selected" : ""}>Render the latest save</option>
          <option value="skip" ${s.edited_files === "skip" ? "selected" : ""}>Skip it and flag it</option></select></div>
      </div>
      ${s.is_windows ? `<div class="set-sec"><h3>Overnight renders</h3><p style="margin:0 0 10px;color:var(--text-2)">The app keeps the computer awake, but no app can block a forced Windows Update restart. Pause updates before a long queue. If a restart still happens, open Render Queue and press Render all to continue from the last finished frame.</p>
        <button class="btn sm" data-x="winupd">Open Windows Update settings</button></div>` : ""}
      <div class="set-sec"><h3>Updates</h3>
        <label class="opt"><span class="switch"><input type="checkbox" id="s-upd" ${s.check_updates ? "checked" : ""}><i></i></span><span>Check for updates when the app opens</span></label>
        <button class="btn sm" data-x="chk">Check now</button>
      </div>
      <div style="color:var(--muted);font-size:12px">Render Queue ${esc(s.version)}  ·  ${esc(s.credit)}  ·  ${esc(s.system)}</div>
    </div>
    <div class="m-foot"><button class="btn sm" data-x="logs">Open logs folder</button><span style="flex:1"></span><button class="btn accent" data-primary data-x="done">Done</button></div>`);
  $("#modal").onclick = async (e) => {
    const b = e.target.closest("[data-x],[data-rm]");
    if (!b) return;
    if (b.dataset.rm) { await api("remove_blender", b.dataset.rm); return openSettings(); }
    const x = b.dataset.x;
    if (x === "addbl") { await api("add_blender"); return openSettings(); }
    if (x === "rescan") { await api("rescan_blenders"); return openSettings(); }
    if (x === "winupd") api("open_windows_update");
    if (x === "chk") api("check_updates");
    if (x === "logs") api("open_logs_folder");
    if (x === "done") {
      await api("save_settings", { retries: $("#s-retries").value, freeze_minutes: $("#s-freeze").value,
                                   edited_files: $("#s-edited").value, check_updates: $("#s-upd").checked });
      closeModal(); poll1();
    }
  };
}

/* ---------------------------------------------------------------- start */
function start() { poll(); }
if (new URLSearchParams(location.search).has("dev")) start();          /* testing in a browser */
else if (window.pywebview && window.pywebview.api && window.pywebview.api.state) { bridge = window.pywebview.api; start(); }
else window.addEventListener("pywebviewready", () => { bridge = window.pywebview.api; start(); }, { once: true });
