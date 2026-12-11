/* Render Queue interface. Talks to the app through window.pywebview.api, or /api/... when tested in a browser (?dev). */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (id) => `<svg class="ic"><use href="#i-${id}"/></svg>`;

let bridge = null;
function api(name, ...args) {
  if (bridge) return bridge[name](...args);
  return fetch("/api/" + name, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(args) }).then((r) => r.json());
}

/* ------------------------------------------------------------ sounds: tiny tones made on the spot, no files */
const Sound = (() => {
  let ctx = null;
  const on = () => !S.last || S.last.settings.sounds !== false;
  function ac() {
    if (!ctx) { const C = window.AudioContext || window.webkitAudioContext; if (!C) return null; ctx = new C(); }
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }
  // one soft note: frequency, start offset, length, wave, loudness, optional slide to another frequency
  function note(c, f, at, len, type = "sine", vol = 0.05, to = null) {
    const t = c.currentTime + at, o = c.createOscillator(), g = c.createGain();
    o.type = type; o.frequency.setValueAtTime(f, t);
    if (to) o.frequency.exponentialRampToValueAtTime(to, t + len);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol, t + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t + len);
    o.connect(g).connect(c.destination); o.start(t); o.stop(t + len + 0.02);
  }
  const play = {
    render: (c) => { note(c, 523.25, 0, 0.14, "triangle", 0.06); note(c, 783.99, 0.08, 0.22, "triangle", 0.06); },
    stop: (c) => { note(c, 659.25, 0, 0.12, "triangle", 0.05); note(c, 440, 0.08, 0.2, "triangle", 0.05); },
    remove: (c) => note(c, 320, 0, 0.11, "sine", 0.07, 150),
    undo: (c) => note(c, 300, 0, 0.12, "sine", 0.06, 620),
    add: (c) => note(c, 880, 0, 0.09, "sine", 0.035),
    done: (c) => { note(c, 987.77, 0, 0.18, "sine", 0.04); note(c, 1318.5, 0.06, 0.3, "sine", 0.025); },
    finished: (c) => { [523.25, 659.25, 783.99, 1046.5].forEach((f, i) => note(c, f, i * 0.11, 0.5, "triangle", 0.05)); },
    failed: (c) => { note(c, 392, 0, 0.16, "triangle", 0.06); note(c, 311.13, 0.14, 0.32, "triangle", 0.06); },
  };
  return { play(name) { if (!on()) return; const c = ac(); if (c && play[name]) try { play[name](c); } catch (_) {} } };
})();

const S = { jobs: [], sel: null, seq: 0, detail: null, detailSig: "", thumbs: {}, filter: "all", itab: "settings",
            modal: null, selftestDone: false, last: null, logTimer: null, kinds: null, seen: null };

/* ------------------------------------------------------------ polling */
async function poll() {
  try { apply(await api("state", S.seq)); } catch (e) { /* closing */ }
  setTimeout(poll, S.last && (S.last.status.running || S.last.timing.length) ? 400 : 800);
}
async function poll1() { try { apply(await api("state", S.seq)); } catch (e) {} }

function listen(st) {
  const kinds = {};
  st.jobs.forEach((j) => (kinds[j.id] = j.kind));
  if (S.kinds) {
    const wasRunning = S.last && S.last.status.running;
    let done = 0, failed = 0, added = 0;
    for (const id in kinds) {
      if (!(id in S.kinds)) { added++; S.scrollTo = id; }
      else if (S.kinds[id] === "live" && kinds[id] === "done") done++;
      else if (S.kinds[id] !== "bad" && kinds[id] === "bad" && st.status.running) failed++;
    }
    if (failed) Sound.play("failed");
    else if (wasRunning && !st.status.running && done && !st.jobs.some((j) => j.kind === "bad")) Sound.play("finished");
    else if (done) Sound.play("done");
    else if (added && !S.quietAdd) Sound.play("add");
  }
  S.quietAdd = false;
  S.kinds = kinds;
}

function apply(st) {
  listen(st);
  S.last = st;
  S.jobs = st.jobs;
  renderNotices(st.notices);
  renderTitle(st);
  renderSchedule(st.schedule);
  renderTabs(st.jobs);
  renderList(st.jobs, st.timing);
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

/* ------------------------------------------------------------ notices, toast */
function renderNotices(list) {
  const box = $("#notices");
  const sig = JSON.stringify(list);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = list.map((n) => `
    <div class="notice ${n.kind}"><span class="mark-line"></span><div class="txt">${esc(n.text)}</div>
      ${n.action ? `<button class="btn sm ${n.kind === "accent" ? "primary" : ""}" data-call="${esc(n.action.call)}">${esc(n.action.label)}</button>` : ""}
      <button class="btn ghost sm icon" data-dismiss="${esc(n.id)}" title="Dismiss" aria-label="Dismiss">${icon("x")}</button></div>`).join("");
}
$("#notices").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.dismiss) api("dismiss", b.dataset.dismiss).then(poll1);
  else if (b.dataset.call === "open_settings") openSettings();
  else if (b.dataset.call) api(b.dataset.call).then(poll1);
});
let toastTimer = null;
function showToast(text, action) {
  const t = $("#toast");
  t.hidden = true; void t.offsetWidth;   // restart the entrance
  t.innerHTML = `<span>${esc(text)}</span>${action ? `<button class="btn" id="toast-act">${esc(action.label)}</button>` : ""}`;
  t.hidden = false;
  if (action) $("#toast-act").onclick = () => { t.hidden = true; action.run(); };
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), action ? 7000 : 4500);
}

/* ------------------------------------------------------------ title row: the one question, when will it be done */
function renderTitle(st) {
  const s = st.status, sch = st.schedule, jobs = st.jobs;
  const bad = jobs.filter((j) => j.kind === "bad");
  const cur = jobs.find((j) => j.kind === "live");
  let html;
  if (!jobs.length) html = st.has_blender ? "Add .blend files and they render one after another, in this order." : esc(s.text);
  else if (s.running && cur) html = `Rendering <b>${esc(cur.name)}</b>${cur.device ? " on " + esc(cur.device) : ""}, <b class="num">${cur.done}</b> of <b class="num">${cur.total}</b> frames.`;
  else {
    const left = jobs.filter((j) => j.enabled && j.kind !== "done").length;
    html = `<b class="num">${jobs.length}</b> project${jobs.length === 1 ? "" : "s"}, <b class="num">${left}</b> to render.`;
    if (st.timing.length) html += ` Timing test frames, ${st.timing.length} to go.`;
    else if (sch.total) html += ` The whole queue takes ${esc(aboutTxt(sch.total))}.`;
  }
  if (bad.length) html += ` <span class="neg">${bad.length === 1 ? esc(bad[0].name) + " needs attention" : bad.length + " projects need attention"}.</span>`;
  const f = $("#finding");
  if (f.dataset.html !== html) { f.innerHTML = html; f.dataset.html = html; }
  const k = $("#kpi");
  if (sch.total) {
    k.hidden = false;
    $("#kpi-label").textContent = s.running ? "Done around" : "Start now, done around";
    $("#kpi-num").textContent = sch.ends;
  } else k.hidden = true;
  const b = $("#btn-render");
  if (b.dataset.running !== String(s.running)) {
    b.dataset.running = String(s.running);
    b.className = "btn " + (s.running ? "stop" : "primary");
    b.innerHTML = s.running ? `${icon("stop")}<span>Stop</span>` : `${icon("play")}<span>Render all</span>`;
  }
}
function dur(secs) {
  if (secs == null) return "";
  secs = Math.max(1, Math.round(secs));
  if (secs < 60) return secs + "s";
  if (secs < 600) { const m = Math.floor(secs / 60), r = secs % 60; return r ? `${m}m ${String(r).padStart(2, "0")}s` : m + "m"; }
  const m = Math.round(secs / 60);
  return m < 60 ? m + "m" : Math.floor(m / 60) + "h " + String(m % 60).padStart(2, "0") + "m";
}
function aboutTxt(secs) { return "about " + dur(secs); }

/* ------------------------------------------------------------ tonight's order */
function renderSchedule(sch) {
  const strip = $("#strip"), ticks = $("#ticks");
  const sig = JSON.stringify(sch) + S.sel + strip.clientWidth;
  if (strip.dataset.sig === sig) return;
  strip.dataset.sig = sig;
  const known = sch.segs.filter((g) => g.secs != null);
  if (!sch.segs.length) {
    strip.innerHTML = `<span class="nothing">Nothing left to render.</span>`;
    ticks.innerHTML = "";
    return;
  }
  const total = known.reduce((a, g) => a + g.secs, 0) || 1;
  strip.innerHTML = sch.segs.map((g) => {
    if (g.secs == null) return `<div class="seg unknown" data-id="${g.id}" title="${esc(g.name)}: not timed yet"></div>`;
    const grow = Math.max(g.secs / total, 0.04);
    return `<div class="seg${g.live ? " live" : ""}${S.sel === g.id ? " sel" : ""}" data-id="${g.id}" style="flex:${grow} 1 0" title="${esc(g.name)}: ${esc(dur(g.secs))}, ends ${esc(g.ends)}">
      ${g.live ? `<span class="fill" style="width:${(g.frac * 100).toFixed(1)}%"></span>` : ""}
      <span class="lbl">${esc(g.name.replace(/\.blend$/i, ""))}</span><span class="dur">${esc(dur(g.secs))}</span></div>`;
  }).join("");
  // clock times under the boundaries, measured from the drawn segments so they line up exactly
  requestAnimationFrame(() => {
    const box = strip.getBoundingClientRect();
    const out = [`<span class="first">${sch.running ? "Now" : "Start"}</span>`];
    const segs = [...strip.querySelectorAll(".seg:not(.unknown)")];
    let lastX = 0;
    segs.forEach((el, i) => {
      const g = known[i];
      const x = el.getBoundingClientRect().right - box.left;
      if (i === segs.length - 1) out.push(`<span class="last">${esc(g.ends)}</span>`);
      else if (g.ends !== sch.ends && x - lastX > 70 && box.width - x > 90) { out.push(`<span style="left:${x}px">${esc(g.ends)}</span>`); lastX = x; }
    });
    ticks.innerHTML = out.join("");
  });
}
$("#strip").addEventListener("click", (e) => { const s = e.target.closest(".seg"); if (s) select(s.dataset.id); });
window.addEventListener("resize", () => { if (S.last) renderSchedule(S.last.schedule); });

/* ------------------------------------------------------------ tabs and the table */
const inFilter = (j, f) => f === "all" || (f === "todo" && j.enabled && !["done", "bad"].includes(j.kind)) ||
  (f === "done" && j.kind === "done") || (f === "failed" && j.kind === "bad");
function renderTabs(jobs) {
  for (const f of ["all", "todo", "done", "failed"]) $("#c-" + f).textContent = jobs.filter((j) => inFilter(j, f)).length;
}
$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-f]");
  if (!b) return;
  S.filter = b.dataset.f;
  document.querySelectorAll("#tabs button").forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", x === b); });
  renderList(S.jobs, S.last ? S.last.timing : []);
});

function rowHTML(j, timing) {
  const t = S.thumbs[j.id];
  const thumb = t && t.ver === j.thumb_ver && t.url ? `<img src="${t.url}" alt="">` : esc(j.name.replace(/\.blend$/i, "").slice(0, 2).toUpperCase());
  const time = timing.includes(j.id) ? `<span class="timing">timing</span>` : esc(j.time);
  const showBar = j.kind === "live" || (j.done > 0 && j.total > 0);
  const frames = j.frames ? `<span class="num">${esc(j.frames.replace(" to ", "–"))}</span>` : `<span class="u">–</span>`;
  return `
    <div class="proj"><span class="grip" title="Drag to change the order">${icon("grip")}</span>
      <div class="thumb">${thumb}</div>
      <div class="pname"><div class="n">${esc(j.name)}</div><div class="s">${esc(j.sub || j.folder)}</div></div></div>
    <div class="cell-r num c-bl">${esc(j.blender || "–")}</div>
    <div class="cell-r c-fr">${frames}</div>
    <div class="cell-r num c-time">${time || `<span class="u">–</span>`}</div>
    <div class="c-prog">${showBar ? `<div class="prog"><span class="cell-r num">${j.done}<span class="u"> / ${j.total}</span></span><span class="bar"><i style="width:${(j.frac * 100).toFixed(1)}%"></i></span></div>` : `<div class="cell-r"><span class="u">–</span></div>`}</div>
    <div class="st c-st">${esc(j.status)}</div>
    <div class="row-acts">
      <button class="btn ghost sm icon del-btn" data-del="${j.id}" ${j.can_edit ? "" : "disabled"} title="Remove from queue" aria-label="Remove ${esc(j.name)} from the queue">${icon("trash")}</button>
      <button class="btn ghost sm icon more-btn" data-menu="${j.id}" title="More" aria-label="More for ${esc(j.name)}">${icon("dots")}</button>
    </div>`;
}

function renderList(jobs, timing) {
  const list = $("#list");
  const shown = jobs.filter((j) => inFilter(j, S.filter));
  $("#empty").hidden = jobs.length > 0;
  $(".thead").hidden = jobs.length === 0;
  $("#tabs").hidden = jobs.length === 0;
  $("#sched").style.display = jobs.length ? "" : "none";
  $("#none").hidden = !(jobs.length && !shown.length);
  const seen = new Set();
  shown.forEach((j, i) => {
    seen.add(j.id);
    let el = list.querySelector(`[data-id="${j.id}"]`);
    if (!el) {
      el = document.createElement("div");
      el.dataset.id = j.id; el.draggable = true; el.tabIndex = 0; el.setAttribute("role", "row");
      el.addEventListener("click", (e) => { if (!e.target.closest("[data-menu],[data-del]")) select(j.id); });
      el.addEventListener("keydown", (e) => { if (e.target === el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(j.id); } });
      el.addEventListener("contextmenu", (e) => { e.preventDefault(); select(j.id); openMenu(j.id, e.clientX, e.clientY); });
      wireDrag(el);
      if (S.seen) el.classList.add("arrive");
    }
    const sig = JSON.stringify(j) + timing.includes(j.id) + (S.thumbs[j.id] ? S.thumbs[j.id].ver + !!S.thumbs[j.id].url : "");
    if (el.dataset.sig !== sig) { el.innerHTML = rowHTML(j, timing); el.dataset.sig = sig; }
    if (el.classList.contains("leaving")) return;
    el.className = `row k-${j.kind}${j.enabled ? "" : " off"}${S.sel === j.id ? " sel" : ""}${el.classList.contains("arrive") ? " arrive" : ""}`;
    if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null);
    if (j.thumb_ver && (!S.thumbs[j.id] || S.thumbs[j.id].ver !== j.thumb_ver) && !(S.thumbs[j.id] || {}).loading) loadThumb(j.id, j.thumb_ver);
  });
  [...list.children].forEach((el) => { if (!seen.has(el.dataset.id) && !el.classList.contains("leaving")) el.remove(); });
  S.seen = true;
  if (S.scrollTo) {
    if (!shown.some((j) => j.id === S.scrollTo) && S.filter !== "all") $('#tabs button[data-f="all"]').click();
    const el = list.querySelector(`[data-id="${S.scrollTo}"]`);
    if (el) el.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    S.scrollTo = null;
  }
  updateMore();
}
function updateMore() {
  const list = $("#list"), b = $("#more-below");
  const bottom = list.getBoundingClientRect().bottom - 8;
  const below = [...list.children].filter((el) => !el.classList.contains("leaving") && el.getBoundingClientRect().top > bottom - 20).length;
  $("#table-wrap").classList.toggle("has-more", below > 0);
  b.hidden = below === 0;
  if (below) b.textContent = `${below} more below`;
}
$("#list").addEventListener("scroll", updateMore, { passive: true });
window.addEventListener("resize", updateMore);
$("#more-below").onclick = () => { const l = $("#list"); l.scrollBy({ top: l.clientHeight - 60, behavior: "smooth" }); };
document.addEventListener("animationend", (e) => {
  if (e.target.classList.contains("arrive")) e.target.classList.remove("arrive");
  if (e.target.classList.contains("leaving")) e.target.remove();
});

/* one click removes; the message that follows can put it back */
async function doRemove(id) {
  const j = S.jobs.find((x) => x.id === id);
  if (!j || !j.can_edit) return;
  const el = $(`#list [data-id="${id}"]`);
  if (el) { el.classList.add("leaving"); if (matchMedia("(prefers-reduced-motion: reduce)").matches) setTimeout(() => el.remove(), 0); }
  Sound.play("remove");
  if (S.sel === id) select(null);
  const ok = await api("remove", id);
  if (!ok) { if (el) el.classList.remove("leaving"); return; }
  await poll1();
  const seg = S.last && S.last.schedule.segs.find((g) => g.id === id);
  showToast(`Removed ${seg ? seg.name : j.name}.`, { label: "Undo", run: async () => {
    const back = await api("undo_remove");
    if (back) { S.quietAdd = true; Sound.play("undo"); await poll1(); select(back); }
  } });
}

async function loadThumb(id, ver) {
  S.thumbs[id] = Object.assign({}, S.thumbs[id], { loading: true });
  const url = await api("thumb", id);
  S.thumbs[id] = { ver, url, loading: false };
  if (S.sel === id && url) { const p = $("#i-preview"); if (p) p.innerHTML = `<img src="${url}" alt="Test frame">`; }
  if (S.last) renderList(S.jobs, S.last.timing);
}

$("#list").addEventListener("click", (e) => {
  const d = e.target.closest("[data-del]");
  if (d) { e.stopPropagation(); doRemove(d.dataset.del); return; }
  const b = e.target.closest("[data-menu]");
  if (!b) return;
  e.stopPropagation(); select(b.dataset.menu);
  const r = b.getBoundingClientRect();
  openMenu(b.dataset.menu, r.right - 260, r.bottom + 4);
});

/* drag to change the order */
let dragId = null;
function wireDrag(el) {
  el.addEventListener("dragstart", (e) => { dragId = el.dataset.id; el.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; try { e.dataTransfer.setData("text/plain", dragId); } catch (_) {} });
  el.addEventListener("dragend", () => { dragId = null; clearDrop(); el.classList.remove("dragging"); });
  el.addEventListener("dragover", (e) => {
    if (!dragId) return;
    e.preventDefault();
    const r = el.getBoundingClientRect();
    clearDrop();
    el.classList.add(e.clientY < r.top + r.height / 2 ? "drop-above" : "drop-below");
  });
  el.addEventListener("drop", (e) => {
    if (!dragId) return;
    e.preventDefault(); e.stopPropagation();
    const below = el.classList.contains("drop-below");
    const ids = S.jobs.map((j) => j.id).filter((x) => x !== dragId);
    const idx = ids.indexOf(el.dataset.id) + (below ? 1 : 0);
    const moving = dragId; clearDrop();
    api("move", moving, idx).then(poll1);
  });
}
function clearDrop() { document.querySelectorAll(".drop-above,.drop-below").forEach((x) => x.classList.remove("drop-above", "drop-below")); }

/* files from the desktop: the app receives their paths; this only shows where they will land */
let depth = 0;
document.addEventListener("dragenter", (e) => { if (!dragId && e.dataTransfer && [...e.dataTransfer.types].includes("Files")) { depth++; document.body.classList.add("dragover"); } });
document.addEventListener("dragleave", () => { if (depth > 0 && --depth === 0) document.body.classList.remove("dragover"); });
document.addEventListener("dragover", (e) => { if (!dragId) e.preventDefault(); });
document.addEventListener("drop", (e) => { e.preventDefault(); depth = 0; document.body.classList.remove("dragover"); setTimeout(poll1, 400); setTimeout(poll1, 1200); });

/* ------------------------------------------------------------ the row menu */
function openMenu(id, x, y) {
  const j = S.jobs.find((k) => k.id === id);
  if (!j) return;
  const busy = !j.can_edit, idx = S.jobs.indexOf(j);
  const m = $("#menu");
  m.innerHTML = `
    <button role="menuitem" data-a="up" ${idx === 0 ? "disabled" : ""}>Move up</button>
    <button role="menuitem" data-a="down" ${idx === S.jobs.length - 1 ? "disabled" : ""}>Move down</button>
    <hr>
    <button role="menuitem" data-a="duplicate">Duplicate, to render another scene or camera</button>
    <button role="menuitem" data-a="toggle" ${busy ? "disabled" : ""}>${j.enabled ? "Turn off" : "Turn on"}</button>
    <button role="menuitem" data-a="time" ${busy ? "disabled" : ""}>Time again</button>
    <button role="menuitem" data-a="reset" ${busy ? "disabled" : ""}>Render again from scratch</button>
    <button role="menuitem" data-a="reread" ${busy ? "disabled" : ""}>Read the file again</button>
    <hr>
    <button role="menuitem" data-a="output">Open output folder</button>
    <button role="menuitem" data-a="log">View log</button>
    <button role="menuitem" data-a="file">Show the .blend file</button>
    <hr>
    <button role="menuitem" data-a="remove" class="danger" ${busy ? "disabled" : ""}>Remove from queue</button>`;
  m.hidden = false;
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(x, innerWidth - w - 8)) + "px";
  m.style.top = Math.max(8, Math.min(y, innerHeight - h - 8)) + "px";
  const first = m.querySelector("button:not([disabled])"); if (first) first.focus();
  m.onclick = async (e) => {
    const b = e.target.closest("button[data-a]");
    if (!b) return;
    closeMenu();
    const a = b.dataset.a;
    if (a === "up") await api("move", id, idx - 1);
    if (a === "down") await api("move", id, idx + 1);
    if (a === "duplicate") { const nid = await api("duplicate", id); if (nid) select(nid); }
    if (a === "toggle") await api("toggle", id);
    if (a === "time") await api("time_again", id);
    if (a === "reset") await api("reset", id);
    if (a === "reread") await api("reread", id);
    if (a === "output") await api("open_output", id);
    if (a === "log") select(id, "log");
    if (a === "file") await api("show_file", id);
    if (a === "remove") return doRemove(id);
    poll1();
  };
}
function closeMenu() { $("#menu").hidden = true; }
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#menu")) closeMenu(); });

/* ------------------------------------------------------------ the inspector */
async function select(id, tab) {
  S.sel = id;
  if (tab) S.itab = tab;
  document.querySelectorAll("#list .row").forEach((el) => el.classList.toggle("sel", el.dataset.id === id));
  document.querySelectorAll("#strip .seg").forEach((el) => el.classList.toggle("sel", el.dataset.id === id));
  $("#app").classList.toggle("no-insp", !id);
  $("#detail").hidden = !id;
  stopLog();
  if (!id) { S.detail = null; if (S.last) renderSchedule(S.last.schedule); return; }
  const d = await api("detail", id);
  if (S.sel !== id || !d) return;
  buildDetail(d);
  $("#detail-scroll").scrollTop = 0;
  if (S.last) renderSchedule(S.last.schedule);
}

function opts(list, value) {
  return list.map((o) => `<option value="${esc(o.value)}" ${String(o.value) === String(value ?? "") ? "selected" : ""}>${esc(o.label)}</option>`).join("");
}
function facts(d) {
  const j = S.jobs.find((x) => x.id === d.id) || {};
  const t = (S.last && S.last.timing.includes(d.id)) ? "timing" : (j.time || "–");
  return `<div><span>Time</span><b>${esc(t)}</b></div><div><span>Frames</span><b>${esc((j.frames || "–").replace(" to ", "–"))}</b></div><div><span>Blender</span><b>${esc(j.blender || "–")}</b></div>`;
}
function issueCount(d) {
  const b = d.issues.filter((i) => i.level === "block").length, w = d.issues.filter((i) => i.level === "warn").length;
  if (b) return `<b class="neg num">${b}</b>`;
  if (w) return `<b class="warn num">${w}</b>`;
  return "";
}
const msgKind = (st) => (st === "Failed" ? "bad" : ["Stopped", "Interrupted", "Skipped"].includes(st) ? "warn" : "");

function buildDetail(d) {
  S.detail = d; S.detailSig = detailSig(d);
  const v = d.values, f = d.file || {}, dis = d.can_edit ? "" : "disabled";
  const t = S.thumbs[d.id] && S.thumbs[d.id].url;
  const mk = msgKind(d.status);
  $("#detail-scroll").innerHTML = `
    <button class="btn ghost sm icon i-close" id="i-close" title="Close" aria-label="Close">${icon("x")}</button>
    <div class="i-preview" id="i-preview">${t ? `<img src="${t}" alt="Test frame">` : "The test frame shows here once it's timed."}</div>
    <div class="i-name">${esc(d.name)}</div>
    <div class="i-path">${esc(d.path)}${d.saved_in ? `<br>Saved in Blender ${esc(d.saved_in)}` : ""}</div>
    <div class="i-facts" id="i-facts">${facts(d)}</div>
    <p class="i-est" id="i-est">${esc(d.estimate)}</p>
    <div id="i-msg">${d.message ? `<div class="i-msg ${mk}">${esc(d.message)}</div>` : ""}</div>
    <div class="i-actions">
      <button class="btn sm" data-act="output">${icon("folder")}<span>Open output</span></button>
      <button class="btn sm" data-act="reset" ${["Done", "Failed", "Stopped", "Skipped", "Interrupted"].includes(d.status) && d.can_edit ? "" : "disabled"}>${icon("redo")}<span>Render again</span></button>
    </div>
    <div class="itabs" role="tablist">
      <button role="tab" data-t="settings" class="${S.itab === "settings" ? "on" : ""}">Settings</button>
      <button role="tab" data-t="checks" class="${S.itab === "checks" ? "on" : ""}" id="t-checks">Checks ${issueCount(d)}</button>
      <button role="tab" data-t="log" class="${S.itab === "log" ? "on" : ""}">Log</button>
    </div>
    <div data-pane="settings" ${S.itab === "settings" ? "" : "hidden"}>
      <div class="grp"><h3>Blender and scene</h3>
        <div class="f"><label for="f-bl">Blender</label><select id="f-bl" data-k="blender" ${dis}>${opts(d.blenders, v.blender)}</select></div>
        ${d.blender_note ? `<div class="hint warn">${esc(d.blender_note)}</div>` : ""}
        <div class="f"><label for="f-sc">Scene</label><select id="f-sc" data-k="scene" ${dis}>${opts(d.scenes, v.scene)}</select></div>
        <div class="f"><label for="f-cam">Camera</label><select id="f-cam" data-k="camera" ${dis}>${opts(d.cameras, v.camera)}</select></div>
        <div class="f"><label for="f-eng">Engine</label><select id="f-eng" data-k="engine" ${dis}>${opts(d.engines, v.engine)}</select></div>
        <div class="f"><label for="f-smp">Samples</label><input id="f-smp" class="field n" data-k="samples" inputmode="numeric" value="${esc(v.samples || "")}" placeholder="${esc(f.samples ?? "")}" ${dis}></div>
      </div>
      <div class="grp"><h3>Frames and size</h3>
        <div class="trio">${numF("frame_start", "Start", v, f, dis)}${numF("frame_end", "End", v, f, dis)}${numF("frame_step", "Step", v, f, dis)}</div>
        <div class="trio">${numF("res_x", "Width", v, f, dis)}${numF("res_y", "Height", v, f, dis)}${numF("res_pct", "Scale %", v, f, dis)}</div>
        <div class="hint">Grey numbers come from the file. Type one to change it for this render only.</div>
      </div>
      <div class="grp"><h3>Output</h3>
        <div class="f"><label for="f-dir">Folder</label><div class="with-btn"><input id="f-dir" class="field" data-k="output_dir" value="${esc(v.output_dir || "")}" placeholder="From the file" ${dis}><button class="btn sm icon" data-act="browse" ${dis} title="Choose a folder" aria-label="Choose a folder">${icon("folder")}</button></div></div>
        <div class="f"><label for="f-name">File name</label><input id="f-name" class="field" data-k="output_name" value="${esc(v.output_name || "")}" placeholder="From the file" ${dis}></div>
        <div class="f"><label for="f-ex">Old frames</label><select id="f-ex" data-k="existing" ${dis}>${opts(d.existings, v.existing || "replace")}</select></div>
        <div class="hint" id="i-out">${outHint(d)}</div>
      </div>
      <div class="grp"><h3>Safety</h3>
        ${sw("safe_video", "Frames first for video files", "Renders frames, then makes the video, so a crash never ruins it.", v, dis)}
        ${sw("redirect_file_outputs", "Compositor files to this folder", "File Output nodes save next to this render instead of their own folder.", v, dis)}
        ${sw("allow_scripts", "Allow scripts and drivers", "Needed for most rigs. Turn off only for files you don't trust.", v, dis)}
      </div>
    </div>
    <div data-pane="checks" ${S.itab === "checks" ? "" : "hidden"}><div class="issues" id="i-issues">${issuesHTML(d)}</div></div>
    <div data-pane="log" ${S.itab === "log" ? "" : "hidden"}><div id="i-log"></div></div>`;
  $("#i-close").onclick = () => select(null);
  if (S.itab === "log") startLog();
}
const numF = (k, label, v, f, dis) => `<label><span>${label}</span><input class="field n" data-k="${k}" inputmode="numeric" value="${esc(v[k] || "")}" placeholder="${esc(f[k] ?? "")}" ${dis} aria-label="${label}"></label>`;
const sw = (k, title, sub, v, dis) => `<label class="opt"><span class="toggle"><input type="checkbox" data-k="${k}" ${v[k] ? "checked" : ""} ${dis}><i></i></span><span>${title}<small>${sub}</small></span></label>`;
function outHint(d) {
  if (!d.output) return "";
  return `Saves to ${esc(d.output)}${d.is_movie ? `<br>The file saves a video (${esc(d.movie_format)}).` : ""}`;
}
function issuesHTML(d) {
  if (d.reading) return `<div class="issue">Reading the file.</div>`;
  if (!d.issues.length) return `<div class="issue ok">Nothing to fix. Ready to render.</div>`;
  return d.issues.map((i) => `<div class="issue ${i.level}"><span>${esc(i.text)}</span></div>`).join("");
}
function detailSig(d) { return JSON.stringify([d.estimate, d.status, d.message, d.issues, d.can_edit, d.file, d.output, d.reading, d.blenders, d.scenes, d.cameras, d.thumb_ver]); }
function patchDetail(d) {
  S.detail = d; S.detailSig = detailSig(d);
  $("#i-est").textContent = d.estimate;
  $("#i-issues").innerHTML = issuesHTML(d);
  $("#i-out").innerHTML = outHint(d);
  $("#t-checks").innerHTML = "Checks " + issueCount(d);
  const mk = msgKind(d.status);
  $("#i-msg").innerHTML = d.message ? `<div class="i-msg ${mk}">${esc(d.message)}</div>` : "";
}

let detailBusy = false;
async function refreshDetailIfChanged() {
  if (detailBusy || !S.sel) return;
  detailBusy = true;
  try {
    const d = await api("detail", S.sel);
    if (!d || d.id !== S.sel || !$("#i-facts")) return;
    $("#i-facts").innerHTML = facts(d);
    if (detailSig(d) === S.detailSig) return;
    const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest("#detail");
    const structural = !S.detail || JSON.stringify([d.blenders, d.scenes, d.cameras, d.can_edit, d.file]) !== JSON.stringify([S.detail.blenders, S.detail.scenes, S.detail.cameras, S.detail.can_edit, S.detail.file]);
    if (structural && !focused) { const top = $("#detail-scroll").scrollTop; buildDetail(d); $("#detail-scroll").scrollTop = top; return; }
    patchDetail(d);
  } finally { detailBusy = false; }
}

/* the log, inside the inspector, following along while it renders */
async function loadLog() {
  if (!S.sel || S.itab !== "log") return;
  const r = await api("read_log", S.sel, 300);
  const box = $("#i-log");
  if (!box || !r) return;
  const pre = box.querySelector("pre");
  const atBottom = !pre || pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
  box.innerHTML = `${r.head ? `<div class="logwhy">${esc(r.head)}</div>` : ""}<pre class="ilog">${esc(r.text)}</pre>
    ${r.path ? `<div class="i-actions"><button class="btn sm" data-act="copylog">Copy</button><button class="btn sm" data-act="openlog">Open file</button></div>` : ""}`;
  const p2 = box.querySelector("pre");
  if (atBottom) p2.scrollTop = p2.scrollHeight;
}
function startLog() { stopLog(); loadLog(); S.logTimer = setInterval(() => { const j = S.jobs.find((x) => x.id === S.sel); if (j && j.kind === "live") loadLog(); }, 2000); }
function stopLog() { if (S.logTimer) clearInterval(S.logTimer); S.logTimer = null; }

const pending = {};
let sendTimer = null;
function queueChange(k, v, now) { pending[k] = v; clearTimeout(sendTimer); sendTimer = setTimeout(flushChanges, now ? 0 : 350); }
async function flushChanges() {
  if (!S.sel || !Object.keys(pending).length) return;
  const changes = Object.assign({}, pending);
  for (const k in pending) delete pending[k];
  const d = await api("update_job", S.sel, changes);
  if (!d) return;
  if ("scene" in changes || "blender" in changes) { const top = $("#detail-scroll").scrollTop; buildDetail(d); $("#detail-scroll").scrollTop = top; }
  else patchDetail(d);
  poll1();
}
$("#detail").addEventListener("input", (e) => {
  const el = e.target.closest("[data-k]");
  if (!el || el.type === "checkbox" || el.tagName === "SELECT") return;
  if (el.classList.contains("n")) el.value = el.value.replace(/[^0-9]/g, "");
  queueChange(el.dataset.k, el.value);
});
$("#detail").addEventListener("change", (e) => {
  const el = e.target.closest("[data-k]");
  if (el) queueChange(el.dataset.k, el.type === "checkbox" ? el.checked : el.value, true);
});
$("#detail").addEventListener("click", async (e) => {
  const tb = e.target.closest(".itabs button[data-t]");
  if (tb) {
    S.itab = tb.dataset.t;
    document.querySelectorAll(".itabs button").forEach((x) => x.classList.toggle("on", x === tb));
    document.querySelectorAll("[data-pane]").forEach((p) => (p.hidden = p.dataset.pane !== S.itab));
    if (S.itab === "log") startLog(); else stopLog();
    return;
  }
  const b = e.target.closest("[data-act]");
  if (!b || !S.sel) return;
  const a = b.dataset.act;
  if (a === "output") api("open_output", S.sel);
  if (a === "reset") { await api("reset", S.sel); poll1(); select(S.sel); }
  if (a === "browse") { const d = await api("pick_output", S.sel); if (d) buildDetail(d); }
  if (a === "openlog") api("open_log_file", S.sel);
  if (a === "copylog") {
    const pre = $("#i-log pre"); const t = pre ? pre.textContent : "";
    (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(() => showToast("Log copied.")).catch(() => {
      const s = getSelection(), r = document.createRange(); r.selectNodeContents(pre); s.removeAllRanges(); s.addRange(r);
    });
  }
});

/* ------------------------------------------------------------ rail, output, buttons */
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
function setOutput(open) {
  $("#console").hidden = !open;
  $("#nav-output").classList.toggle("on", open);
  if (open) { const p = $("#console-text"); p.scrollTop = p.scrollHeight; }
}
$("#nav-output").onclick = () => setOutput($("#console").hidden);
$("#console-close").onclick = () => setOutput(false);
$("#nav-queue").onclick = () => { setOutput(false); select(null); };
$("#nav-logs").onclick = () => api("open_logs_folder");
$("#nav-settings").onclick = () => openSettings();
$("#t-shutdown").onchange = (e) => api("set_toggle", "shutdown_when_done", e.target.checked);
$("#t-awake").onchange = (e) => api("set_toggle", "keep_awake", e.target.checked);
$("#btn-add").onclick = $("#btn-add-empty").onclick = async () => { const ids = await api("pick_files"); await poll1(); if (ids && ids.length) select(ids[0]); };
async function refreshAll() {
  const b = $("#btn-refresh");
  b.classList.remove("spin"); void b.offsetWidth; b.classList.add("spin");
  await api("refresh_all"); poll1();
}
$("#btn-refresh").onclick = refreshAll;
$("#btn-render").onclick = async () => {
  if (S.last && S.last.status.running) { Sound.play("stop"); await api("stop"); poll1(); return; }
  const r = await api("render_all", false);
  if (r && r.confirm) showConfirm(r.confirm);
  else if (r && r.ok) launched();
  poll1();
};

function launched() {
  Sound.play("render");
  const b = $("#btn-render");
  b.classList.remove("launch"); void b.offsetWidth; b.classList.add("launch");
  setTimeout(() => b.classList.remove("launch"), 600);
}

/* ------------------------------------------------------------ dialogs */
function openModal(kind, html) {
  S.modal = kind;
  const m = $("#modal");
  m.innerHTML = html; m.hidden = false; $("#scrim").hidden = false;
  const first = m.querySelector("[data-primary]") || m.querySelector("button");
  if (first) first.focus();
}
function closeModal() { S.modal = null; $("#modal").hidden = true; $("#scrim").hidden = true; $("#nav-settings").classList.remove("on"); }
$("#scrim").onclick = () => { if (S.modal && !["close", "shutdown"].includes(S.modal)) closeModal(); };
document.addEventListener("keydown", (e) => {
  if (e.key === "F5" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r")) { e.preventDefault(); if (!S.modal) refreshAll(); return; }
  if (e.key === "Escape") {
    if (!$("#menu").hidden) return closeMenu();
    if (S.modal && !["close", "shutdown"].includes(S.modal)) return closeModal();
    if (S.sel) return select(null);
  }
  const typing = e.target.closest && e.target.closest("input, select, textarea");
  if (!typing && !S.modal && S.sel && e.key === "Delete") {
    const j = S.jobs.find((x) => x.id === S.sel);
    if (j && j.can_edit) doRemove(S.sel);
  }
});

function showConfirm(c) {
  const grp = (items, cls) => items.map((it) => `<div class="m-proj"><div>${esc(it.name)}</div>${it.items.map((t) => `<div class="issue ${cls}"><span>${esc(t)}</span></div>`).join("")}</div>`).join("");
  openModal("confirm", `
    <div class="m-head"><h2>Before you render</h2><p>${c.blocked.length ? "These can't render until they're fixed, so they'll be skipped." : "Worth a look before you leave it running."}</p></div>
    <div class="m-body">${grp(c.blocked, "block")}${grp(c.warned, "warn")}</div>
    <div class="m-foot"><button class="btn" data-x="back">Go back and fix</button>
      ${c.ready ? `<button class="btn primary" data-primary data-x="go">Render ${c.ready} project${c.ready === 1 ? "" : "s"}</button>` : ""}</div>`);
  $("#modal").onclick = async (e) => {
    const b = e.target.closest("[data-x]");
    if (!b) return;
    closeModal();
    if (b.dataset.x === "go") { await api("render_all", true); launched(); poll1(); }
  };
}
function showShutdown(secs) {
  if (S.modal === "shutdown") { $("#cd").textContent = secs; return; }
  openModal("shutdown", `
    <div class="m-head"><h2>Shutting down</h2><p>The queue is finished. Cancel if you're still using the computer.</p></div>
    <div class="m-body"><div class="countdown num" id="cd">${secs}</div></div>
    <div class="m-foot"><button class="btn primary" data-primary data-x="cancel">Cancel shutdown</button></div>`);
  $("#modal").onclick = async (e) => { if (e.target.closest("[data-x]")) { await api("cancel_shutdown"); closeModal(); } };
}
function showClose() {
  openModal("close", `
    <div class="m-head"><h2>Stop rendering and close?</h2><p>Closing stops the current render. Next time, Render all continues from the last finished frame.</p></div>
    <div class="m-foot"><button class="btn" data-primary data-x="keep">Keep rendering</button><button class="btn stop" data-x="stop">Stop and close</button></div>`);
  $("#modal").onclick = async (e) => {
    const b = e.target.closest("[data-x]");
    if (!b) return;
    closeModal();
    await api("close_answer", b.dataset.x === "stop");
  };
}

async function openSettings() {
  const s = await api("settings");
  const bl = s.blenders.map((b) => `<div class="bl-row"><b class="num">${esc(b.version)}</b><span title="${esc(b.path)}">${esc(b.path)}${b.manual ? " (added by you)" : ""}</span>
      <button class="btn ghost sm icon" data-rm="${esc(b.path)}" title="Remove" aria-label="Remove Blender ${esc(b.version)}">${icon("x")}</button></div>`).join("") ||
      `<div class="bl-row"><b>–</b><span>Blender wasn't found. Add it with the button below.</span><span></span></div>`;
  openModal("settings", `
    <div class="m-head"><h2>Settings</h2></div>
    <div class="m-body">
      <div class="set-sec"><h3>Blender on this computer</h3>
        <p class="set-note">Each project renders with the Blender it was saved in. If that one isn't here, the closest newer version is used.</p>
        ${bl}
        <div class="set-btns"><button class="btn sm" data-x="addbl">${icon("plus")}<span>Add Blender</span></button><button class="btn sm" data-x="rescan">Search again</button></div>
      </div>
      <div class="set-sec"><h3>Timing</h3>
        <label class="opt"><span class="toggle"><input type="checkbox" id="s-auto" ${s.auto_time ? "checked" : ""}><i></i></span><span>Time a test frame by itself<small>Runs after a project is added, or after a change that affects speed. Turn off for scenes so heavy that one frame takes many minutes.</small></span></label>
      </div>
      <div class="set-sec"><h3>Sounds</h3>
        <label class="opt"><span class="toggle"><input type="checkbox" id="s-snd" ${s.sounds ? "checked" : ""}><i></i></span><span>Play small sounds<small>When a render starts or stops, a project is removed, one finishes, or something fails.</small></span></label>
      </div>
      <div class="set-sec"><h3>When something goes wrong</h3>
        <div class="set-row"><label for="s-retries">Retries after a crash</label><input class="field n" id="s-retries" value="${s.retries}"></div>
        <div class="set-row"><label for="s-freeze">Minutes of silence before Blender counts as stuck</label><input class="field n" id="s-freeze" value="${s.freeze_minutes}"></div>
        <div class="set-row"><label for="s-edited">If a file is saved again after Render all</label><select id="s-edited">
          <option value="latest" ${s.edited_files === "latest" ? "selected" : ""}>Render the latest save</option>
          <option value="skip" ${s.edited_files === "skip" ? "selected" : ""}>Skip it and flag it</option></select></div>
      </div>
      ${s.is_windows ? `<div class="set-sec"><h3>Overnight renders</h3><p class="set-note">The app keeps the computer awake, but no app can block a forced Windows Update restart. Pause updates before a long queue. If a restart still happens, open Render Queue and press Render all to continue from the last finished frame.</p>
        <button class="btn sm" data-x="winupd">Open Windows Update settings</button></div>` : ""}
      <div class="set-sec"><h3>Updates</h3>
        <label class="opt"><span class="toggle"><input type="checkbox" id="s-upd" ${s.check_updates ? "checked" : ""}><i></i></span><span>Check for updates when the app opens</span></label>
        <div class="set-btns"><button class="btn sm" data-x="chk">Check now</button></div>
      </div>
      <div class="set-foot">Render Queue <span class="num">${esc(s.version)}</span>, ${esc(s.credit)}, ${esc(s.system)}</div>
    </div>
    <div class="m-foot"><button class="btn sm" data-x="logs">Open logs folder</button><span class="spacer"></span><button class="btn primary" data-primary data-x="done">Done</button></div>`);
  $("#nav-settings").classList.add("on");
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
      await api("save_settings", { retries: $("#s-retries").value, freeze_minutes: $("#s-freeze").value, edited_files: $("#s-edited").value,
                                   check_updates: $("#s-upd").checked, auto_time: $("#s-auto").checked, sounds: $("#s-snd").checked });
      closeModal(); poll1();
    }
  };
}

/* ------------------------------------------------------------ start */
function start() { $("#app").classList.add("no-insp"); $("#detail").hidden = true; poll(); }
if (new URLSearchParams(location.search).has("dev")) start();
else if (window.pywebview && window.pywebview.api && window.pywebview.api.state) { bridge = window.pywebview.api; start(); }
else window.addEventListener("pywebviewready", () => { bridge = window.pywebview.api; start(); }, { once: true });
