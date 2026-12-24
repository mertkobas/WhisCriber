// WhisCriber review UI. Plain JavaScript, no build step.
// Talks only to the local API (/api/...). Every change is saved immediately.

// ---------------------------------------------------------------- API
const TOKEN = (() => {
  const u = new URL(location.href);
  const t = u.searchParams.get("t");
  if (t) {
    sessionStorage.setItem("wt", t);
    history.replaceState(null, "", u.pathname + u.hash);
  }
  return t || sessionStorage.getItem("wt");
})();

async function api(path, body) {
  const opts = { headers: { "X-Token": TOKEN } };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch("/api" + path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `${r.status} ${r.statusText}`);
  return data;
}

// What this computer's user switched on or off. Kept by the app, because the window forgets
// everything (also its localStorage) when it closes.
const PREFS = await api("/prefs").catch(() => ({}));
const pref = (k, dflt) => PREFS[k] ?? dflt;
function setPref(k, v) { PREFS[k] = v; api("/prefs", { [k]: v }).catch(() => {}); }
const IS_MAC = /^Mac/.test(navigator.platform);

// ---------------------------------------------------------------- helpers
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const view = $("#view");

function fmt(t, decimals = 1) {
  if (t == null || isNaN(t)) return "–";
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s.toFixed(decimals).padStart(decimals ? 3 + decimals : 2, "0")}`;
}
// "5:48.546" (or "1:05:48.546"), also accepts plain seconds ("348.546") -> seconds; NaN if invalid
function parseTime(v) {
  const parts = String(v).trim().replace(",", ".").split(":");
  if (!parts.length || parts.length > 3 || parts.some((x) => !/^\d+(\.\d*)?$/.test(x))) return NaN;
  return parts.reduce((acc, x) => acc * 60 + parseFloat(x), 0);
}
const TIME_HINT = "minutes:seconds.milliseconds, e.g. 5:48.546";
function fmtDur(t) {
  const m = Math.floor(t / 60), s = Math.round(t % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

// Nothing may fail silently: a button that breaks says so.
window.addEventListener("unhandledrejection", (e) => toast(`Something went wrong: ${e.reason?.message || e.reason}`, true));
window.addEventListener("error", (e) => { if (e.message && !/ResizeObserver/.test(e.message)) toast(`Something went wrong: ${e.message}`, true); });

let toastTimer;
function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  el.hidden = false;
  // as a popover it lies above open dialogs too (otherwise a message would hide behind them)
  try { el.popover = "manual"; if (el.matches(":popover-open")) el.hidePopover(); el.showPopover(); } catch {}
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { try { el.hidePopover(); } catch {} el.hidden = true; }, isErr ? 6000 : 2500);
}

function setSave(state, msg) {
  const el = $("#save-status");
  el.className = "save-status" + (state === "err" ? " err" : "");
  el.textContent = msg ?? { saving: "Saving…", ok: `All changes saved · ${new Date().toLocaleTimeString()}`, err: "Not saved" }[state];
}

// Small modal: ask(title, text, {input, value, okLabel}) -> string | true | null
function ask(title, text = "", { input = false, value = "", okLabel = "OK", danger = false } = {}) {
  const dlg = $("#dlg");
  $("#dlg-title").textContent = title;
  $("#dlg-text").textContent = text;
  const inp = $("#dlg-input");
  inp.hidden = !input;
  inp.value = value;
  const ok = $("#dlg-ok");
  ok.textContent = okLabel;
  ok.className = danger ? "primary danger" : "primary";
  // Resolve directly from OK / Enter / Cancel / Esc (not from the dialog's "close" event,
  // which can be delivered late).
  return new Promise((resolve) => {
    const form = $("form", dlg);
    const finish = (isOk) => {
      form.onsubmit = null;
      dlg.oncancel = null;
      $("#dlg-cancel").onclick = null;
      const result = isOk ? (input ? inp.value.trim() || null : true) : null;
      if (dlg.open) dlg.close();
      resolve(result);
    };
    form.onsubmit = (e) => { e.preventDefault(); finish(!e.submitter || e.submitter.value === "ok"); };
    $("#dlg-cancel").onclick = (e) => { e.preventDefault(); finish(false); };
    dlg.oncancel = (e) => { e.preventDefault(); finish(false); };
    dlg.showModal();
    if (input) inp.select();
  });
}

const COLORS = ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00", "#56B4E9", "#8C6D31", "#7f7f7f", "#5b3fa0", "#1b9e77"];

// ---------------------------------------------------------------- app state
const S = {
  state: null,       // /api/state
  project: null,     // /api/project
  part: null,        // /api/p/<id>
  selected: null,    // segment id
  editing: null,     // segment id being edited
  follow: true,
  loop: false,
  stopAt: null,      // pause playback at this time (speaker samples)
  view: "all",       // "all" | "questions" (only question-and-answer stretches)
  ranges: [],        // time ranges shown in the "questions" view
};

// ---------------------------------------------------------------- routing
window.addEventListener("hashchange", route);

function showLoading(label) {
  view.innerHTML = `<div class="loading"><div class="spinner"></div><div>${esc(label)}</div></div>`;
}

async function route() {
  closeMenu();
  stopJobPolling();
  const h = location.hash.replace(/^#/, "") || "/";
  const slow = setTimeout(() => showLoading(h.startsWith("/p/") ? "Opening the recording…" : "Loading…"), 300);
  try {
    S.state = await api("/state");
    if (S.state.open_note) toast(S.state.open_note);
    renderReviewer();
    if (!S.state.reviewer) await askReviewer(true);
    if (h === "/setup") return await renderSetup();
    renderOthers(S.state.others);
    if (!S.setupChecked) {  // first start: show the setup page until the essentials are installed
      S.setupChecked = true;
      // A computer that is only used for reviewing needs no engine and no models: never send it to Setup.
      if (S.state.role !== "review") {
        try {
          const st = await api("/setup");
          if (!st.ready) {
            if (!S.state.role) return renderRoleChoice();
            location.hash = "#/setup";
            return;
          }
        } catch {}
      }
    }
    if (h === "/new") return await renderNew();
    if (h === "/questions" && S.state.project) return await renderQuestions();
    if (!S.state.project) return renderStart();
    const m = h.match(/^\/p\/(.+)$/);
    if (m) return await renderParticipant(decodeURIComponent(m[1]));
    return await renderHome();
  } catch (e) {
    view.innerHTML = `<div class="card narrow"><h1>Something went wrong</h1><p>${esc(e.message)}</p><p><a href="#/">Back to project</a></p></div>`;
  } finally {
    clearTimeout(slow);
  }
}

function crumbs(parts) {
  $("#crumbs").innerHTML = parts.map(([label, href]) => (href ? `<a href="${href}">${esc(label)}</a>` : `<span>${esc(label)}</span>`)).join("<span>›</span>");
}

// ---------------------------------------------------------------- how this computer is used
function renderRoleChoice() {
  crumbs([]);
  view.innerHTML = `
    <div class="start">
      <h1>Welcome to WhisCriber</h1>
      <p class="muted">What will you do on this computer? You can change this later under ⚙ Setup.</p>
      <div class="pcards" style="margin-top:18px">
        <div class="pcard role" data-role="review" tabindex="0" role="button">
          <strong>I only review</strong>
          <div class="muted">Open projects that were transcribed on another computer: watch the recordings, correct the transcripts, code answers, export.</div>
          <div class="muted"><strong>Nothing to download.</strong> Works on any computer.</div>
        </div>
        <div class="pcard role" data-role="transcribe" tabindex="0" role="button">
          <strong>I transcribe recordings here</strong>
          <div class="muted">Turn videos into transcripts on this computer, and review them.</div>
          <div class="muted">Needs a one-time download of about 8 GB. An NVIDIA graphics card or a Mac with an Apple chip is strongly recommended.</div>
        </div>
      </div>
    </div>`;
  $$(".pcard.role").forEach((c) => (c.onclick = async () => {
    try { await api("/role", { role: c.dataset.role }); } catch (e) { return toast(e.message, true); }
    S.state.role = c.dataset.role;
    if (c.dataset.role === "transcribe") location.hash = "#/setup";
    else if (location.hash.replace(/^#/, "") in { "": 1, "/": 1 }) route();
    else location.hash = "#/";
  }));
}

// ---------------------------------------------------------------- someone else has the project open
function renderOthers(list) {
  const el = $("#others");
  if (!el) return;
  el.hidden = !(list && list.length);
  if (el.hidden) return;
  const names = list.map((o) => `${o.who || "someone"} on ${o.computer}`).join(", ");
  el.textContent = `⚠ Also open: ${names}`;
  el.onclick = () => ask("This project is open somewhere else too",
    `${names} ${list.length > 1 ? "have" : "has"} this project open right now. You can both work, but not on the same recording: ` +
    "whoever saves a recording last overwrites the other person's changes to it. Agree who does which recordings.");
}
setInterval(async () => {
  if (!S.state?.project) return;
  try { renderOthers((await api("/ping", {})).others); } catch {}
}, 60000);

// ---------------------------------------------------------------- reviewer
function renderReviewer() {
  const b = $("#reviewer-btn");
  b.textContent = S.state.reviewer ? `Reviewer: ${S.state.reviewer}` : "Set reviewer name";
}
async function askReviewer(required = false) {
  let name;
  do {
    name = await ask("Who is reviewing?", "Your name or initials are saved with every change, so edits can be traced (e.g. for inter-rater reliability).",
      { input: true, value: S.state.reviewer || "" });
  } while (required && !name);
  if (name) {
    await api("/reviewer", { name });
    S.state.reviewer = name;
    renderReviewer();
  }
}
$("#reviewer-btn").onclick = () => askReviewer(false);

const LOGO = `<svg class="logo" viewBox="0 0 256 256" aria-hidden="true"><rect x="8" y="8" width="240" height="240" rx="56" fill="#2458c6"/><rect x="52" y="93" width="20" height="70" rx="10" fill="#fff"/><rect x="86" y="63" width="20" height="130" rx="10" fill="#fff"/><rect x="120" y="43" width="20" height="170" rx="10" fill="#fff"/><rect x="154" y="73" width="20" height="110" rx="10" fill="#fff"/><rect x="188" y="98" width="20" height="60" rx="10" fill="#fff"/></svg>`;

// ---------------------------------------------------------------- native pickers (desktop window only)
// The server says whether this page is in the app's own window. (The window's functions arrive a
// moment after the page, so asking for them at start-up would leave the buttons out.)
const canBrowse = () => !!(S.state?.window || window.pywebview?.api);
async function nativeCall(name, ...args) {
  for (let i = 0; i < 50 && !window.pywebview?.api?.[name]; i++) await new Promise((r) => setTimeout(r, 100));
  const fn = window.pywebview?.api?.[name];
  if (!fn) { toast("The window to choose a file could not be opened. Please type or paste the location instead.", true); return null; }
  try { return await fn(...args); }
  catch (e) { toast(`The window to choose a file could not be opened (${e.message || e}). Please type or paste the location instead.`, true); return null; }
}
const pickFolder = () => nativeCall("pick_folder");
const pickFile = (kind) => nativeCall("pick_file", kind);

// Generic modal with custom HTML. Returns the dialog element.
function modal(html) {
  const dlg = $("#modal");
  $("#modal-body").innerHTML = html;
  dlg.onclose = null;
  if (!dlg.open) dlg.showModal();
  return dlg;
}
function busyButton(btn, label) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = label;
  return () => { btn.disabled = false; btn.textContent = old; };
}

// ---------------------------------------------------------------- start view
function renderStart() {
  crumbs([]);
  const R = S.state.recent;
  const when = (iso) => { const d = iso ? new Date(iso) : null; return d && !isNaN(d) ? d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : ""; };
  const card = (p) => {
    const n = p.recordings;
    const pct = n ? Math.round(100 * (p.reviewed ?? 0) / n) : 0;
    const counts = n == null ? "Open it to see its progress" : n === 0 ? "No recordings yet"
      : `${n} recording${n === 1 ? "" : "s"} · ${p.transcribed ?? 0} transcribed · ${p.reviewed ?? 0} reviewed`;
    return `<div class="pcard" data-path="${esc(p.path)}" tabindex="0" role="button" title="Open ${esc(p.name)}">
      <button class="pcard-x" data-remove="${esc(p.path)}" title="Take this project off the list. The project itself is not deleted.">×</button>
      <strong>${esc(p.name)}</strong>
      <div class="muted pcard-counts">${esc(counts)}</div>
      ${n ? `<div class="pcard-prog"><div class="bar"><div style="width:${pct}%"></div></div><span class="muted">${pct}% reviewed</span></div>` : ""}
      <div class="muted pcard-path">${esc(p.path)}</div>
      ${p.opened ? `<div class="muted pcard-when">Last opened ${esc(when(p.opened))}</div>` : ""}
    </div>`;
  };
  const review = S.state.role === "review";
  view.innerHTML = `
    <div class="start">
      <header class="hero">${LOGO}
        <div><h1>WhisCriber</h1>
          <p>Transcribe research recordings, find the answers or words you study, check them next to the video, and export the results. Nothing leaves this computer.</p></div>
      </header>
      ${S.state.open_error ? `<p class="start-err">${esc(S.state.open_error)}</p>` : ""}
      <div class="start-grid">
        <section>
          <h3>Start</h3>
          <button id="new" class="bigbtn${review ? "" : " primary"}"><strong>New project</strong><small>For a new set of recordings</small></button>
          ${canBrowse() ? `<button id="browse" class="bigbtn${review ? " primary" : ""}"><strong>Open project…</strong><small>Choose a project's .whiscriber file</small></button>` : ""}
          <details class="start-path" ${canBrowse() ? "" : "open"}><summary class="muted">Open a project by typing its location</summary>
            <div class="row"><input id="path" placeholder="${IS_MAC ? "/Users/me/ResearchProjects/MyStudy" : "C:\\ResearchProjects\\MyStudy"}"><button id="open">Open</button></div>
            <p class="muted" style="font-size:13px">The project folder, or the <code>.whiscriber</code> file inside it.</p></details>
          <h3>How it works</h3>
          <ol class="howto">
            <li><strong>Add recordings</strong> to a project and transcribe them in one batch.</li>
            <li><strong>Say what you look for</strong>: your questions and expected answers, or target words.</li>
            <li><strong>Review</strong> next to the video: correct, code and time what was said.</li>
            <li><strong>Export</strong> tables and transcripts for R, Excel, ELAN or Praat.</li>
          </ol>
          <p class="start-links"><button class="linkish" id="st-keys">Keyboard shortcuts</button> · <button class="linkish" id="st-guide">User guide</button> · <a href="#/setup">Setup</a></p>
        </section>
        <section>
          <h3>Recent projects</h3>
          ${R.length ? `<div class="pcards">${R.map(card).join("")}</div>`
            : `<div class="start-empty"><strong>No projects yet</strong>
                <span class="muted">${review ? "Open the .whiscriber file of a project that was transcribed on another computer." : "A project holds the transcripts, your corrections and the results for one set of recordings. The recordings themselves stay where they are."}</span></div>`}
        </section>
      </div>
      <footer class="start-foot muted">Version ${esc(S.state.version || "")} · ${review ? "This computer: reviewing only" : "This computer: transcribing and reviewing"} · Everything runs locally</footer>
    </div>`;
  $("#new").onclick = () => (location.hash = "#/new");
  $("#st-keys").onclick = () => $("#help").showModal();
  $("#st-guide").onclick = () => api("/open-app", { what: "guide" }).catch((e) => toast(e.message, true));
  $("#open").onclick = () => {
    if (!$("#path").value.trim()) { $("#path").focus(); return toast("Type or paste where the project is, then click Open.", true); }
    openProject($("#path").value);
  };
  $("#path").onkeydown = (e) => e.key === "Enter" && openProject($("#path").value);
  if (canBrowse()) $("#browse").onclick = openProjectDialog;
  $$(".pcard").forEach((c) => {
    c.onclick = (e) => { if (!e.target.closest(".pcard-x")) openProject(c.dataset.path); };
    c.onkeydown = (e) => { if (e.key === "Enter" && e.target === c) openProject(c.dataset.path); };
  });
  $$(".pcard-x").forEach((b) => (b.onclick = async () => {
    try { S.state.recent = (await api("/recent/remove", { path: b.dataset.remove })).recent; renderStart(); }
    catch (e) { toast(e.message, true); }
  }));
}

async function openProject(path) {
  if (!path) return;
  showLoading("Opening the project… (a project with many recordings takes a few seconds)");
  try {
    const r = await api("/open", { path });
    if (r.note) toast(r.note);
    if (location.hash.replace(/^#/, "") in { "": 1, "/": 1 }) route();
    else location.hash = "#/";
  } catch (e) { toast(e.message, true); route(); }  // back to the page the address names
}
async function openProjectDialog() {
  if (!canBrowse()) return closeProject();  // in a browser: the opening page has the box to type the location
  const p = await pickFile("project");
  if (p) openProject(p);
}
// Back to the opening page. Everything is saved all the time, so nothing is lost.
async function closeProject() {
  if (S.state?.project) {
    try { await api("/close", {}); } catch (e) { return toast(e.message, true); }
  }
  teardownPlayer();
  S.part = null; S.project = null;
  if (location.hash.replace(/^#/, "") in { "": 1, "/": 1 }) route();
  else location.hash = "#/";
}

// ---------------------------------------------------------------- first-run setup
let setupTimer = null;
const SETUP_WANT = {};  // what is ticked or unfolded on the Setup page, while the window is open
const OK = `<span class="badge ok">✓ ready</span>`;
const MISSING = (t = "not installed") => `<span class="badge bad">${t}</span>`;

async function renderSetup() {
  teardownPlayer();
  clearTimeout(setupTimer);
  crumbs([["Setup", null]]);
  const st = await api("/setup");
  const E = st.engine, M = st.models, O = st.ollama, H = st.hf, busy = st.task.running;
  const SK = st.speakers_skipped && !M.diarization.present;  // skipped, and not installed anyway
  const mac = st.platform === "darwin";
  const gpu = mac ? (E.recommended === "mlx" ? "Apple chip (Whisper runs on its GPU)" : "Macs transcribe on the processor")
    : E.gpu?.name ? `${esc(E.gpu.name)} (${Math.round(E.gpu.memory_mb / 1024)} GB)` : "no NVIDIA graphics card found";
  const VARIANT = { cuda: "NVIDIA GPU (CUDA 12.8)", mlx: "Apple chip GPU (MLX)", cpu: "CPU" };
  const upgrade = E.installed && E.recommended === "mlx" && E.variant !== "mlx";  // installed before Apple GPU support
  const dis = busy ? "disabled" : "";
  const CREDIT = `Model: <a href="https://huggingface.co/${esc(H.repo)}" target="_blank">pyannote community-1</a> (CC-BY-4.0), please credit it in publications.`;
  // One button for everything that is missing (Macs that can transcribe); the single steps stay available below it.
  const one = st.one_click;
  const essentials = E.installed && !upgrade && st.ffmpeg.path && M.whisper.present && M.align.present;
  const complete = essentials && M.diarization.present && O.has_model;
  const wantSpk = SETUP_WANT.speakers ?? !st.speakers_skipped, wantAns = SETUP_WANT.answers ?? false;
  const gb = (essentials ? 0 : (E.installed && !upgrade ? 0 : 3) + (M.whisper.present && M.align.present ? 0 : 5))
    + (wantAns && !O.has_model ? 10 : 0);
  const option = (id, on, have, title, text) => `<label class="inline"><input type="checkbox" id="${id}" ${have || on ? "checked" : ""} ${have ? "disabled" : dis}>
    <span><strong>${title}</strong>${have ? ` ${OK}` : ""}<br><span class="muted">${text}</span></span></label>`;
  const oneClick = !one ? "" : `<div class="panel setup-card" id="setup-one"><div class="row" style="justify-content:space-between"><h2>Install WhisCriber's components</h2>${essentials ? OK : MISSING()}</div>
        <p class="muted">${essentials ? "Transcribing works on this Mac." : "The transcription engine, the speech models and ffmpeg. No account or other app is needed, and you can leave this running."}</p>
        ${option("one-spk", wantSpk, M.diarization.present, "Label who is speaking", `Optional, about 34 MB. ${CREDIT}`)}
        ${option("one-ans", wantAns, O.has_model, "Find answers with a language model", `Optional, about 10 GB (Ollama and ${esc(O.model)}). Without it, answers are suggested by a simple rule. Can be added later.`)}
        ${complete ? "" : `<div class="btns"><button id="one-install" class="${essentials ? "" : "primary"}" ${dis}>${essentials ? "Install the selected extras" : "Install"}${gb ? ` (about ${gb} GB)` : ""}</button></div>`}</div>
      <div id="setup-task"></div>`;
  view.innerHTML = `
    <div class="home" style="max-width:900px">
      <div class="home-head"><h1>Setup</h1><span class="muted">Everything runs on this computer. Downloads happen once; afterwards WhisCriber works offline.</span></div>
      <div class="notice">${S.state.role === "review"
        ? `This computer is set up for <strong>reviewing only</strong>: nothing on this page is needed. Install the steps below only if you also want to transcribe recordings here.`
        : `<span>Only reviewing projects that were transcribed on another computer? Then you need nothing on this page.</span> <button id="role-review">I only review on this computer</button>`}</div>

      ${oneClick}
      ${one ? `<details id="setup-steps" ${SETUP_WANT.steps ? "open" : ""}><summary class="muted">Install or repair the parts one by one</summary>` : ""}
      <div class="panel setup-card"><div class="row" style="justify-content:space-between"><h2>1 · Transcription engine</h2>${E.installed ? OK : MISSING()}</div>
        <p class="muted">PyTorch + WhisperX. Graphics card: <strong>${gpu}</strong>.
          ${E.installed ? `Installed: <strong>${VARIANT[E.variant] || "CPU"}</strong>.${upgrade ? " Install again to let Whisper use the Apple chip's GPU (faster)." : ""}` :
            E.recommended === "cuda" ? "Recommended: the NVIDIA GPU version (much faster)." :
            E.recommended === "mlx" ? "Whisper will run on the Apple chip's GPU (MLX); word timing and speaker separation on the processor." :
            "The CPU version will be used (slower: a 10-minute recording may take 10+ minutes; the model large-v3-turbo is faster)."}
          About 3 GB to download.${E.possible === false ? ` <strong>This Mac cannot transcribe</strong> (that needs an Apple chip and macOS 14 or newer), but it can review projects that were transcribed on another computer.` : ""}</p>
        <div class="btns">
          <button data-step="engine" data-variant="${E.recommended}" class="${E.installed && !upgrade ? "" : "primary"}" ${dis || (E.possible === false ? "disabled" : "")}>${E.installed ? "Reinstall" : "Install"} (${{ cuda: "NVIDIA GPU", mlx: "Apple GPU" }[E.recommended] || "CPU"})</button>
          ${E.recommended === "cuda" ? `<button data-step="engine" data-variant="cpu" ${dis}>Install CPU version instead</button>` : ""}</div></div>

      <div class="panel setup-card"><div class="row" style="justify-content:space-between"><h2>2 · ffmpeg (reads video and audio)</h2>${st.ffmpeg.path ? OK : MISSING()}</div>
        <p class="muted">${st.ffmpeg.path ? `Found: <code>${esc(st.ffmpeg.path)}</code>` : st.platform === "win32" ? "Installed with Windows' own package manager (winget)." : "A copy just for WhisCriber, about 40 MB."}</p>
        ${!st.ffmpeg.path ? `<div class="btns"><button data-step="ffmpeg" class="primary" ${dis}>Install ffmpeg</button></div>` : ""}</div>

      <div class="panel setup-card"><div class="row" style="justify-content:space-between"><h2>3 · Speaker separation (optional)</h2>${M.diarization.present ? OK : SK ? `<span class="badge">skipped</span>` : MISSING()}</div>
        <p class="muted">Only needed if you want to know <em>who</em> is speaking (speaker labels and roles). Transcripts, timings, finding answers and
          target words work the same without it, and speakers can be added to finished transcripts later. About 34 MB. ${CREDIT}</p>
        ${M.diarization.present ? "" : `<div class="btns"><button data-step="speakers" ${dis}>Download speaker model</button>
          ${SK ? "" : `<button id="spk-skip" title="Transcribe without speaker labels. You can set this up later.">Skip this step: I don't need speakers</button>`}</div>
        <details><summary class="muted">If this download does not work: use a Hugging Face account</summary>
          <p class="muted">${H.user ? `Signed in as <strong>${esc(H.user)}</strong>.` : ""} The model then comes from its official page.</p>
          <ol class="muted" style="margin:0 0 8px 18px;padding:0">
            <li>Create a free account at <a href="https://huggingface.co/join" target="_blank">huggingface.co/join</a>.</li>
            <li>Open <a href="https://huggingface.co/${esc(H.repo)}" target="_blank">${esc(H.repo)}</a>, log in and accept the conditions.</li>
            <li>Create a <em>Read</em> token at <a href="https://huggingface.co/settings/tokens" target="_blank">huggingface.co/settings/tokens</a>, paste it here, then click Download speaker model again:</li></ol>
          <div class="row"><input id="hf-token" type="password" placeholder="hf_…" autocomplete="off"><button id="hf-save">Save token</button></div>
          ${H.token && !H.access ? `<p class="muted" style="color:var(--warn)">The token works, but this account has no access to the model yet: accept its conditions (step 2), then click Check again.</p>` : ""}</details>`}</div>

      <div class="panel setup-card"><div class="row" style="justify-content:space-between"><h2>4 · Speech models</h2>${M.whisper.present && M.align.present && (M.diarization.present || SK) ? OK : MISSING("not downloaded")}</div>
        <p class="muted">Whisper (${esc(M.whisper.repo.split("/")[1])}) ${M.whisper.present ? "✓" : "✗"} · word timing ${M.align.present ? "✓" : "✗"} · speaker separation ${M.diarization.present ? "✓" : SK ? "skipped" : "✗"}. About 5 GB.</p>
        <div class="btns"><button data-step="models" class="${E.installed && !(M.whisper.present && M.align.present) ? "primary" : ""}" ${dis || (E.installed ? "" : "disabled")}
          title="${E.installed ? "" : "Install the transcription engine first (step 1)"}">Download models</button></div></div>

      <div class="panel setup-card"><div class="row" style="justify-content:space-between"><h2>5 · Finding answers (optional)</h2>${O.has_model ? OK : O.installed ? MISSING("model missing") : MISSING("Ollama not installed")}</div>
        <p class="muted">Uses the free Ollama app and the ${esc(O.model)} model (about 9.6 GB). Without it, answers are suggested by a simple rule.
          ${O.installed ? (O.running ? `Ollama ${esc(O.version || "")} is running.` : "WhisCriber starts Ollama when it is needed.") : O.can_install ? "First install Ollama: a copy just for WhisCriber, about 195 MB." : `Install it from <a href="https://ollama.com/download" target="_blank">ollama.com/download</a>, then click Check again.`}</p>
        ${!O.installed && O.can_install ? `<div class="btns"><button data-step="ollama" ${dis}>Install Ollama</button></div>` : ""}
        ${O.installed && !O.has_model ? `<div class="btns"><button data-step="ollama_model" ${dis}>Download ${esc(O.model)}</button></div>` : ""}</div>

      ${one ? "</details>" : `<div id="setup-task"></div>`}
      <div class="actions" style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
        <button id="setup-check">Check again</button>
        <button id="setup-done" class="${st.ready ? "primary" : ""}">${st.ready ? "Continue to WhisCriber" : "Skip for now"}</button></div>
    </div>`;
  $$("[data-step]").forEach((b) => (b.onclick = async () => {
    try { await api("/setup/run", { step: b.dataset.step, variant: b.dataset.variant }); renderSetup(); }
    catch (e) { toast(e.message, true); }
  }));
  const skip = (v) => async () => { try { await api("/setup/speakers", { skip: v }); renderSetup(); } catch (e) { toast(e.message, true); } };
  if ($("#spk-skip")) $("#spk-skip").onclick = skip(true);
  if (one) {
    $("#setup-steps").ontoggle = (e) => { SETUP_WANT.steps = e.target.open; };
    $("#one-spk").onchange = (e) => { SETUP_WANT.speakers = e.target.checked; renderSetup(); };
    $("#one-ans").onchange = (e) => { SETUP_WANT.answers = e.target.checked; renderSetup(); };
    if ($("#one-install")) $("#one-install").onclick = async () => {
      if (essentials && !(wantSpk && !M.diarization.present) && !(wantAns && !O.has_model)) return toast("Tick what you want to add first.");
      try { await api("/setup/run", { step: "all", speakers: wantSpk || M.diarization.present, answers: wantAns }); renderSetup(); }
      catch (e) { toast(e.message, true); }
    };
  }
  if ($("#hf-save")) $("#hf-save").onclick = async () => {
    try { const r = await api("/setup/hf-token", { token: $("#hf-token").value }); toast(r.access ? "Token saved - access to the speaker model confirmed" : "Token saved"); renderSetup(); }
    catch (e) { toast(e.message, true); }
  };
  $("#setup-check").onclick = async () => { await renderSetup(); toast("Checked again."); };
  if ($("#role-review")) $("#role-review").onclick = async () => {
    try { await api("/role", { role: "review" }); S.state.role = "review"; location.hash = "#/"; } catch (e) { toast(e.message, true); }
  };
  $("#setup-done").onclick = () => { location.hash = "#/"; };
  renderSetupTask(st.task);
}

function renderSetupTask(T) {
  const box = $("#setup-task");
  if (!box || !T || !T.name) return;
  const label = { engine: "Installing the transcription engine", ffmpeg: "Installing ffmpeg", models: "Downloading speech models",
                  all: "Installing", speakers: "Downloading the speaker model", ollama: "Installing Ollama",
                  ollama_model: "Downloading the answer-finding model" }[T.name] || T.name;
  const pct = T.progress == null ? null : Math.round(100 * T.progress);
  box.innerHTML = `<div class="job">
      <div class="row"><strong>${esc(T.running ? (T.step ? `${T.step.n} of ${T.step.of} · ${T.step.label}…` : label + "…") : T.error ? `${label}: failed` : `${label}: done`)}</strong>
        <span class="muted">${pct == null ? (T.running ? "working…" : "") : pct + "%"}</span></div>
      <div class="bar ${pct == null && T.running ? "indeterminate" : ""}"><div style="width:${pct == null ? (T.running ? 30 : 100) : pct}%"></div></div>
      <div class="muted" style="font-size:12px">${esc(T.error || T.detail || "")}</div>
      <details ${T.error ? "open" : ""}><summary class="muted">Details</summary><pre>${esc(T.lines.join("\n"))}</pre></details></div>`;
  const pre = $("pre", box);
  if (pre) pre.scrollTop = pre.scrollHeight;
  if (T.running) {
    setupTimer = setTimeout(async () => {
      if (!location.hash.startsWith("#/setup")) return;
      try {
        const t = await api("/setup/task");
        if (!t.running) return renderSetup();
        renderSetupTask(t);
      } catch {}
    }, 1500);
  }
}

// ---------------------------------------------------------------- new project
async function renderNew() {
  teardownPlayer();
  crumbs([["New project", null]]);
  const O = await api("/options");
  view.innerHTML = `
    <div class="card narrow form">
      <h1>New project</h1>
      <p class="muted">A project holds the transcripts, your corrections and the results for one set of recordings.
        The recordings themselves stay where they are.</p>
      <label>Project name <input id="np-name" placeholder="e.g. Intuitive errors 2025"></label>
      <label>Save in
        <div class="row"><input id="np-parent" value="${esc(O.default_parent)}">${canBrowse() ? `<button id="np-browse">Browse…</button>` : ""}</div>
        <span class="hint muted" id="np-path"></span>
        <span class="hint muted">Not inside OneDrive, Dropbox or another cloud folder: participant data must stay on this computer.</span>
      </label>
      <div class="form-row2">
        <label>Spoken language
          <select id="np-lang">${O.languages.map(([c, n]) => `<option value="${c}">${esc(n)}</option>`).join("")}</select>
          <span class="hint muted">All recordings in a project are transcribed in this language.</span></label>
        <label>Transcription model
          <select id="np-model">${O.models.map(([c, n]) => `<option value="${c}">${esc(n)}</option>`).join("")}</select></label>
      </div>
      <label class="inline"><input type="checkbox" id="np-spk" ${O.speakers_default ? "checked" : ""}>
        <span>Separate speakers (labels for who is speaking). Optional: needs the speaker step of Setup, and can be added later.</span></label>
      <div class="actions"><button id="np-cancel">Cancel</button><button id="np-create" class="primary">Create project</button></div>
    </div>`;
  const showPath = () => {
    const n = $("#np-name").value.trim(), p = $("#np-parent").value.trim().replace(/[\\/]+$/, "");
    $("#np-path").textContent = n && p ? `Project folder: ${p}${p.includes("/") ? "/" : "\\"}${n.replace(/[<>:"/\\|?*]/g, "_")}` : "";
  };
  $("#np-name").oninput = showPath;
  $("#np-parent").oninput = showPath;
  $("#np-name").focus();
  if (canBrowse()) $("#np-browse").onclick = async () => { const p = await pickFolder(); if (p) { $("#np-parent").value = p; showPath(); } };
  $("#np-cancel").onclick = () => history.back();
  $("#np-create").onclick = async () => {
    const done = busyButton($("#np-create"), "Creating…");
    try {
      await api("/create", { name: $("#np-name").value, parent: $("#np-parent").value,
                             language: $("#np-lang").value, model: $("#np-model").value, diarize: $("#np-spk").checked });
      location.hash = "#/";
    } catch (e) { toast(e.message, true); done(); }
  };
}

// ---------------------------------------------------------------- project home
const REVIEW_LABEL = { not_started: ["Not started", ""], in_progress: ["In progress", "warn"], done: ["Reviewed", "ok"] };

const STAGE_LABEL = { proxy: "Preparing playback copies", asr: "Transcribing speech", align: "Timing every word",
                      diarize: "Separating speakers", finalize: "Saving transcripts", flag: "Finding answers",
                      share: "Making the copy for the second reviewer" };
const STAGE_ORDER = ["proxy", "asr", "align", "diarize", "finalize"];
let jobTimer = null;
function stopJobPolling() { clearTimeout(jobTimer); jobTimer = null; }

async function renderHome() {
  teardownPlayer();
  S.project = await api("/project");
  const P = S.project;
  crumbs([[P.name, null]]);
  const n = P.participants.length;
  const waiting = P.participants.filter((r) => r.transcribed !== "done").length;
  const failed = P.participants.filter((r) => r.transcribed === "failed").length;
  const nTranscribed = P.participants.filter((r) => r.transcribed === "done").length;
  const totSugg = P.participants.reduce((a, r) => a + (r.suggested || 0), 0);
  const noSpk = P.participants.filter((r) => r.transcribed === "done" && !r.has_speakers).length;
  const lost = P.participants.filter((r) => !r.source_found).length;
  const totCoded = P.participants.reduce((a, r) => a + (r.coded || 0), 0);
  const T = P.settings;
  const langName = (T.language || "").toUpperCase();
  if (P.review_copy) return renderReviewCopy(P);
  view.innerHTML = `
    <div class="home">
      <div class="home-head">
        <h1>${esc(P.name)}</h1>
        <span class="muted root" title="${esc(P.root)}">${esc(P.root)}</span>
        <div class="spacer"></div>
        <button id="reliab" ${nTranscribed ? "" : "disabled"} title="Agreement between coders, or between a coder and the automatic coding (Cohen's kappa)">Reliability…</button>
        <button id="share" title="Give a copy to an independent second reviewer, add their finished work, or share your questions and codes">Share…</button>
        <button id="export" class="${waiting < n ? "primary" : ""}" ${waiting < n ? "" : "disabled"} title="Answer tables (CSV, Excel), transcripts and ELAN files">⭳ Export results…</button>
        <button id="switch">Open another project…</button>
      </div>
      <div class="steps">
        <div class="step ${n ? "done" : ""}"><div class="head"><div class="num">1</div><div><strong>Recordings</strong>
          <div class="muted">${n ? `${n} imported` : "None yet"}</div></div></div>
          <div class="btns"><button id="st-add" ${n ? "" : 'class="primary"'}>Add recordings…</button></div></div>
        <div class="step ${P.metadata.file ? "done" : ""}"><div class="head"><div class="num">2</div><div><strong>Metadata</strong> <span class="muted">(optional)</span>
          <div class="muted">${P.metadata.file ? `Imported${P.metadata.id_column ? ` · names from “${esc(P.metadata.id_column)}”` : ""}` : "Participant IDs, conditions… from a CSV"}</div></div></div>
          <div class="btns"><button id="st-meta" ${n ? "" : "disabled"}>Import CSV…</button></div></div>
        <div class="step ${P.questions.length || P.targets.length || P.codes.length ? "done" : ""}"><div class="head"><div class="num">3</div><div><strong>Questions or target words</strong>
          <div class="muted">${[P.questions.length ? `${P.questions.length} questions` : "", P.targets.length ? `${P.targets.length} target words` : "", P.codes.length ? `${P.codes.length} custom codes` : ""].filter(Boolean).join(" · ") || "What to look for in the recordings"}</div></div></div>
          <div class="btns"><button id="st-q" class="${P.questions.length ? "" : "primary"}" title="Questions, their correct and intuitive answers, and scoring">${P.questions.length ? "Questions & answers…" : "Add questions…"}
              ${P.questions.length && P.questions.some((q) => !Object.values(q.expected || {}).some((v) => v.length)) ? `<span title="Some questions have no expected answers yet">⚠</span>` : ""}</button>
            <button id="st-tw" title="Words or phrases you want every occurrence of, with their times">Target words…</button>
            <button id="st-codes" title="Your own codes to put on lines or words by hand, e.g. Prompted, Off-task">Custom codes…</button></div></div>
        <div class="step ${n && !waiting ? "done" : ""}"><div class="head"><div class="num">4</div><div><strong>Transcribe</strong>
          <div class="muted">${!n ? "Add recordings first" : waiting ? `${waiting} waiting` : "All transcribed"} · ${esc(langName)} · ${esc(T.model)}</div></div></div>
          <div class="btns">
            <button id="st-tx" class="${waiting ? "primary" : ""}" ${waiting && !P.job_running ? "" : "disabled"} title="${!n ? "Add recordings first (step 1)" : P.job_running ? "Already running" : waiting ? "Transcribe all waiting recordings" : "All recordings are transcribed already"}">${P.job_running ? "Running…" : "Start"}</button>
            ${failed ? `<button id="st-retry" ${P.job_running ? "disabled" : ""}>Retry failed</button>` : ""}
            <button id="st-set">Settings…</button>
            ${noSpk ? `<button id="st-spk" ${P.job_running ? "disabled" : ""} title="${noSpk} transcribed recording(s) have no speaker labels. This adds them without transcribing again: text, times and coded answers stay as they are.">Add speakers…</button>` : ""}</div></div>
        <div class="step ${nTranscribed && totSugg === 0 && totCoded > 0 ? "done" : ""}"><div class="head"><div class="num">5</div><div><strong>Find answers</strong>
          <div class="muted">${totSugg || totCoded ? `${totSugg} automatic to check · ${totCoded} manual` : "Suggests every answer for you to check (runs on this computer)"}</div></div></div>
          <div class="btns"><button id="st-find" class="${nTranscribed && P.questions.length && !totSugg && !totCoded ? "primary" : ""}"
            ${nTranscribed && P.questions.length && !P.job_running ? "" : "disabled"}
            title="${P.questions.length ? "Answers you coded manually are never changed" : "Add the questions first (step 3)"}">Find answers</button></div></div>
      </div>
      <div id="job"></div>
      ${lost ? `<div class="notice"><span><strong>${lost} recording${lost === 1 ? " is" : "s are"} not where the project remembers ${lost === 1 ? "it" : "them"}</strong>
        (moved, or the project comes from another computer). Reviewing works without the recordings. Transcribing, “listen again” and adding speakers need them.</span>
        <button id="relink">Locate recordings…</button></div>` : ""}
      <div id="parts-table"></div>
    </div>`;
  renderPartsTable(P);
  $("#switch").onclick = closeProject;
  $("#export").onclick = dlgExport;
  $("#reliab").onclick = dlgReliability;
  $("#share").onclick = () => dlgShare();
  $("#st-add").onclick = dlgAddRecordings;
  $("#st-meta").onclick = dlgMetadata;
  $("#st-q").onclick = () => { S.returnTo = "#/"; location.hash = "#/questions"; };
  $("#st-set").onclick = dlgSettings;
  $("#st-tw").onclick = () => dlgTargets(renderHome);
  $("#st-codes").onclick = () => dlgCodes(renderHome);
  if ($("#relink")) $("#relink").onclick = dlgRelink;
  $("#st-tx").onclick = () => startTranscription(false);
  if ($("#st-retry")) $("#st-retry").onclick = () => startTranscription(true);
  if ($("#st-spk")) $("#st-spk").onclick = async () => {
    if (!await ask("Add speakers", `Listen to ${noSpk} recording(s) once more to find out who is speaking, and label the existing lines. Nothing is transcribed again: text, times, corrections and coded answers stay exactly as they are.`, { okLabel: "Add speakers" })) return;
    try { await api("/add-speakers", {}); toast("Adding speakers. You can keep working meanwhile."); renderHome(); }
    catch (e) { toast(e.message, true); }
  };
  $("#st-find").onclick = async () => {
    try {
      await api("/find-answers", {});
      toast("Finding answers. You can keep working meanwhile.");
      renderHome();
    } catch (e) { toast(e.message, true); }
  };
  pollJob(true);
}

// The project page of a second reviewer's copy: only what a reviewer needs.
function renderReviewCopy(P) {
  const rc = P.review_copy, n = P.participants.length, done = P.participants.filter((r) => r.review_status === "done").length;
  const start = { auto: "You start from the automatic transcript. Nobody has corrected it yet, so listen carefully.",
                  corrected: "The transcripts were already corrected. Your task is to code the answers.",
                  none: "The transcripts are empty: type what is said (Insert adds a line)." }[rc.transcript] || "";
  view.innerHTML = `
    <div class="home">
      <div class="home-head"><h1>${esc(rc.of)}</h1><span class="muted root" title="${esc(P.root)}">${esc(P.root)}</span><div class="spacer"></div>
        <button id="export" title="Your own tables and transcripts">⭳ Export results…</button>
        <button id="switch">Open another project…</button></div>
      <div class="review-copy">
        <div><strong>Independent review by ${esc(rc.reviewer)}</strong>
          <p>${esc(start)} You do not see the other reviewer's corrections or answers, and they do not see yours.</p>
          <p class="muted">Open each recording below, correct it, code the answers, and set <em>Review</em> to <em>Reviewed</em>.</p>
          ${n ? `<div class="pcard-prog"><div class="bar"><div style="width:${Math.round(100 * done / n)}%"></div></div><span class="muted">${done} of ${n} reviewed</span></div>` : ""}</div>
        <button id="sendback" class="primary">Send my work back…</button>
      </div>
      <div id="job"></div>
      <div id="parts-table"></div>
    </div>`;
  renderPartsTable(P);
  $("#switch").onclick = closeProject;
  $("#export").onclick = dlgExport;
  $("#sendback").onclick = dlgSendBack;
  pollJob(true);
}

function renderPartsTable(P) {
  const box = $("#parts-table");
  if (!box) return;
  if (!P.participants.length) {
    box.innerHTML = `<div class="empty card">No recordings yet. Use <strong>Add recordings…</strong> to choose the folder with your videos or audio files.</div>`;
    return;
  }
  const rows = P.participants.map((r) => {
    const tr = { done: ["Transcribed", "ok"], failed: ["Failed", "bad"], running: ["Interrupted", "warn"], pending: ["Waiting", ""] }[r.transcribed];
    const rv = r.review_status ? REVIEW_LABEL[r.review_status] : null;
    const ready = r.transcribed === "done";
    return `<tr data-id="${esc(r.id)}" class="${ready ? "" : "disabled"}">
      <td><strong>${esc(r.display_name)}</strong></td>
      <td class="muted">${esc(r.file_name)}</td>
      <td>${fmtDur(r.duration_s)}</td>
      <td><span class="badge ${tr[1]}">${tr[0]}</span>${ready ? "" : ` <button class="linkish" data-hand="${esc(r.id)}" title="Transcribe this recording yourself: start with an empty transcript and type the lines">type by hand</button>`}</td>
      <td>${ready ? `${r.speakers} <span class="muted">(${r.roles_assigned} with role)</span>` : "–"}</td>
      <td>${ready && r.questions ? `<span class="badge ${r.coded >= r.questions ? "ok" : r.coded ? "warn" : ""}" title="coded manually (checked by a person)">✓ ${r.coded} / ${r.questions}</span>
        ${r.suggested ? `<span class="badge sugg" title="automatic suggestions still to check">${r.suggested} to check</span>` : ""}` : `<span class="muted">–</span>`}</td>
      <td>${rv ? `<span class="badge ${rv[1]}">${rv[0]}</span>` : "–"}</td>
    </tr>`;
  }).join("");
  const nDone = P.participants.filter((r) => r.review_status === "done").length;
  box.innerHTML = `<table class="parts">
      <thead><tr><th>Participant</th><th>File</th><th>Length</th><th>Transcription</th><th>Speakers</th><th>Answers coded</th><th>Review</th></tr></thead>
      <tbody>${rows}</tbody></table>
    <p class="muted" style="margin-top:10px">${nDone} of ${P.participants.length} reviewed. Click a transcribed recording to review it.</p>`;
  $$("tbody tr", box).forEach((tr) => {
    if (!tr.classList.contains("disabled")) tr.onclick = () => (location.hash = `#/p/${encodeURIComponent(tr.dataset.id)}`);
  });
  $$("[data-hand]", box).forEach((b) => (b.onclick = async () => {
    if (P.job_running) return toast("Wait until the running job has finished.", true);
    if (!await ask("Transcribe by hand", "Start this recording with an empty transcript and type the lines yourself (press Insert where someone speaks). You can still transcribe it automatically later; what you typed is kept.", { okLabel: "Start" })) return;
    try { await api(`/p/${encodeURIComponent(b.dataset.hand)}/start-empty`, {}); location.hash = `#/p/${encodeURIComponent(b.dataset.hand)}`; }
    catch (e) { toast(e.message, true); }
  }));
}

// ---------------------------------------------------------------- transcription job
async function startTranscription(retryFailed) {
  try {
    await api("/transcribe", { retry_failed: retryFailed });
    toast("Transcription started. You can keep reviewing finished recordings meanwhile.");
    renderHome();
  } catch (e) { toast(e.message, true); }
}

let lastJobRunning = false;
async function pollJob(first = false) {
  stopJobPolling();
  let J;
  try { J = await api("/job"); } catch { return; }
  const box = $("#job");
  if (!box) return;
  if (!J.running && !J.finished) { box.innerHTML = ""; return; }
  const p = J.progress || {};
  const si = Math.max(0, STAGE_ORDER.indexOf(p.stage));
  const isFlag = J.kind === "flag", isSpk = J.kind === "speakers", isShare = J.kind === "share";
  const frac = !J.running ? 1 : isFlag || isSpk || isShare ? (p.total ? p.done / p.total : 0)
    : Math.min(1, (si + (p.total ? p.done / p.total : 0)) / STAGE_ORDER.length);
  const S_ = J.summary || {};
  const status = J.running
    ? (J.cancelling ? "Stopping after the current file…" : `${STAGE_LABEL[p.stage] || "Starting"}${p.total ? ` (${Math.min(p.done + 1, p.total)} of ${p.total})` : ""}`)
    : J.error ? (isShare ? `The copy could not be made: ${J.error}` : `Stopped with an error: ${J.error}`)
    : isShare ? (S_.cancelled ? "Stopped. No copy was made."
      : `The copy for the second reviewer is ready: ${S_.recordings} recording${S_.recordings === 1 ? "" : "s"}${Object.keys(S_.failed || {}).length ? `, ${Object.keys(S_.failed).length} left out (see Details)` : ""}. ${S_.path}`)
    : S_.cancelled ? "Stopped. Start again to continue where it stopped."
    : isFlag ? `Answers found: ${S_.suggested ?? 0} automatic suggestion(s) to check${S_.kept_human ? `, ${S_.kept_human} manually coded answer(s) kept` : ""}.`
      + (S_.llm ? "" : ` Only the simple rule was used (${S_.llm_problem}).`)
    : isSpk ? `Speakers added to ${S_.done?.length ?? 0} recording(s), ${Object.keys(S_.failed || {}).length} failed.`
    : `Finished: ${S_.done?.length ?? 0} transcribed, ${Object.keys(S_.failed || {}).length} failed.`;
  const open = $("#job details")?.open;
  box.innerHTML = `<div class="job">
      <div class="row"><strong>${esc(status)}</strong>
        ${J.running ? `<button id="job-stop" ${J.cancelling ? "disabled" : ""} title="Finishes the current file first, so nothing is lost">Stop after this file</button>`
                    : `<span class="row">${isShare && S_.path ? `<button id="job-open">Open folder</button>` : ""}<button id="job-hide">Hide</button></span>`}</div>
      <div class="bar"><div style="width:${Math.round(frac * 100)}%"></div></div>
      <details ${open ? "open" : ""}><summary class="muted">Details</summary><pre>${esc(J.lines.join("\n"))}</pre></details>
    </div>`;
  if ($("#job-stop")) $("#job-stop").onclick = async () => { await api("/job/cancel", {}); pollJob(); };
  if ($("#job-open")) $("#job-open").onclick = () => api("/reveal", { path: S_.path }).catch((e) => toast(e.message, true));
  if ($("#job-hide")) $("#job-hide").onclick = () => (box.innerHTML = "");
  const pre = $("#job pre");
  if (pre) pre.scrollTop = pre.scrollHeight;
  // refresh the table while running, and the whole page once when it finishes
  if (J.running) {
    if (!first) { try { S.project = await api("/project"); renderPartsTable(S.project); } catch {} }
    jobTimer = setTimeout(pollJob, 2000);
  } else if (lastJobRunning) {
    lastJobRunning = false;
    toast(status, !!J.error);
    return renderHome();
  }
  lastJobRunning = J.running;
}

// ---------------------------------------------------------------- questions table (Excel-style)
// Parse what Excel/Sheets put on the clipboard: tab-separated, quoted cells may hold new lines.
function parseTSV(text) {
  const rows = [[]];
  let cell = "", q = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (q) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') q = false;
      else cell += ch;
    } else if (ch === '"' && cell === "") q = true;
    else if (ch === "\t") { rows[rows.length - 1].push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      rows[rows.length - 1].push(cell); cell = ""; rows.push([]);
    } else cell += ch;
  }
  rows[rows.length - 1].push(cell);
  return rows.filter((r) => r.some((c) => c.trim()));
}

// The table is built from a small model (answer columns + rows); adding, removing or moving a
// column reads the cells back into the model first, then draws the table again.
async function renderQuestions() {
  teardownPlayer();
  const P = await api("/protocol");
  const proj = S.project || await api("/project");
  crumbs([[proj.name, "#/"], ["Questions & answers", null]]);
  const sc = P.scoring;
  const M = {
    cats: sc.categories.map((c) => ({ ...c })),
    showW: sc.show_wordings !== false,
    rows: P.questions.length ? P.questions.map((q) => ({ ...q })) : [{}],
  };
  const list = (v) => (Array.isArray(v) ? v.join("\n") : v || "");
  const pts = (v) => (v == null ? "" : v);
  const newId = () => "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 5);
  // columns in screen order (used when pasting a block of cells)
  const colKeys = () => ["label", "text", ...M.cats.map((c) => "cat:" + c.id), ...(M.showW ? ["variants"] : [])];

  view.innerHTML = `
    <div class="home" style="max-width:1280px">
      <div class="home-head"><h1>Questions & answers</h1>
        <span class="muted">One row per question, in the order they are asked. Row number = the key you press when coding (Q1 = 1 … Q10 = 0).</span></div>
      <p class="muted" style="margin-top:0;max-width:900px">The answer columns are yours: rename them, give each its points, add more (e.g. <em>Half correct</em>) or remove them.
        Write the answers that belong in each column, separated by <code>;</code> or new lines. A child's answer is put in the column whose answers it contains, otherwise in <em>${esc(sc.other_label)}</em>.
        Tip: copy rows from Excel and paste them into a cell with <kbd>Ctrl</kbd>+<kbd>V</kbd>; the columns are filled from that cell onwards.</p>
      <div class="qgrid-wrap"><table class="qgrid"><thead></thead><tbody></tbody></table></div>
      <div class="row" style="margin:8px 0 18px;flex-wrap:wrap">
        <button id="qg-add">+ Add question</button>
        <button id="qg-addcol" title="Another answer category, e.g. Half correct">+ Answer column</button>
        <button id="qg-wordings"></button>
        ${canBrowse() ? `<button id="qg-import" title="Excel (.xlsx), CSV or text file">Import from file…</button>` : `<input id="qg-path" placeholder="${IS_MAC ? "/Users/me/questions.xlsx" : "C:\\…\\questions.xlsx"}" style="max-width:320px"><button id="qg-import2">Import file</button>`}
        <button id="qg-suggest" title="Fill empty answer cells from your protocol file or the local model">Suggest missing answers</button>
      </div>
      <div class="panel" style="max-width:760px">
        <h3>Scoring</h3>
        <p class="muted" style="margin:0 0 8px">Each answer column has its points in its header. Here: answers that fit no column, and questions without an answer.
          Leave a field empty for "no score". The points give the score columns and totals in the export.</p>
        <div class="score-grid">
          <label>Name for answers that fit no column <input id="sc-other-label" value="${esc(sc.other_label)}" style="width:120px"></label>
          <label>Points ${`<input type="number" step="any" id="sc-other" value="${pts(sc.other)}" placeholder="empty">`}</label>
          <label>No answer <input type="number" step="any" id="sc-no_answer" value="${pts(sc.no_answer)}" placeholder="empty"></label>
          <label>Not asked <input type="number" step="any" id="sc-not_asked" value="${pts(sc.not_asked)}" placeholder="empty"></label></div>
      </div>
      <div class="actions" style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
        <button id="qg-cancel">Back without saving</button><button id="qg-save" class="primary">Save</button></div>
    </div>`;
  const thead = $(".qgrid thead"), tbody = $(".qgrid tbody");

  const rowHTML = (q, i) => `<tr data-id="${esc(q.id || "")}" data-variants="${esc(JSON.stringify(q.variants || []))}">
      <td class="qnum">Q${i + 1}</td>
      <td><textarea data-k="label" rows="2" class="short" placeholder="optional, e.g. Race">${esc(q.label || "")}</textarea></td>
      <td><textarea data-k="text" rows="2" class="wide" placeholder="as it is asked">${esc(q.text || "")}</textarea></td>
      ${M.cats.map((c) => `<td><textarea data-k="cat:${esc(c.id)}" rows="2" placeholder="answers for ${esc(c.label || "this column")}">${esc(list((q.expected || {})[c.id]))}</textarea></td>`).join("")}
      ${M.showW ? `<td><textarea data-k="variants" rows="2" placeholder="other ways the question is phrased, one per line">${esc(list(q.variants))}</textarea></td>` : ""}
      <td class="rowtools"><button data-a="up" title="Move up">↑</button><button data-a="down" title="Move down">↓</button><button data-a="del" title="Remove this question" class="danger">✕</button></td></tr>`;
  const headHTML = () => `<tr><th>#</th><th title="A short name for the row, shown next to Q1, Q2 … (optional)">Name</th><th>Question</th>
      ${M.cats.map((c, k) => `<th class="catcol" data-cat="${esc(c.id)}">
        <input class="cat-label" value="${esc(c.label)}" placeholder="column name" title="Column name (answer category)">
        <span class="cat-tools"><label title="Points for an answer in this column (empty = no score)"><input class="cat-score" type="number" step="any" value="${pts(c.score)}" placeholder="–"> pt</label>
          <button data-c="left" title="Move column left" ${k ? "" : "disabled"}>←</button><button data-c="right" title="Move column right" ${k < M.cats.length - 1 ? "" : "disabled"}>→</button><button data-c="del" class="danger" title="Remove this column">✕</button></span></th>`).join("")}
      ${M.showW ? `<th>Other wordings <span class="muted">(optional)</span></th>` : ""}<th></th></tr>`;

  // read the cells back into the model
  const read = () => {
    $$("th.catcol", thead).forEach((th, k) => {
      M.cats[k].label = $(".cat-label", th).value.trim();
      M.cats[k].score = $(".cat-score", th).value;
    });
    M.rows = $$("tr", tbody).map((tr) => {
      const get = (k) => $(`[data-k="${CSS.escape(k)}"]`, tr)?.value ?? "";
      return {
        id: tr.dataset.id || null, label: get("label"), text: get("text"),
        variants: M.showW ? get("variants") : JSON.parse(tr.dataset.variants || "[]"),
        expected: Object.fromEntries(M.cats.map((c) => [c.id, get("cat:" + c.id)])),
      };
    });
  };
  const draw = () => {
    thead.innerHTML = headHTML();
    tbody.innerHTML = M.rows.map(rowHTML).join("");
    $("#qg-wordings").textContent = M.showW ? "Hide “Other wordings”" : "+ Other wordings column";
  };
  const renumber = () => $$("tr", tbody).forEach((tr, i) => ($(".qnum", tr).textContent = `Q${i + 1}`));
  const addRow = (q = {}) => { tbody.insertAdjacentHTML("beforeend", rowHTML(q, tbody.rows.length)); return tbody.lastElementChild; };
  draw();

  thead.addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-c]");
    if (!b) return;
    read();
    const k = M.cats.findIndex((c) => c.id === b.closest("th").dataset.cat);
    if (b.dataset.c === "left" && k > 0) [M.cats[k - 1], M.cats[k]] = [M.cats[k], M.cats[k - 1]];
    if (b.dataset.c === "right" && k < M.cats.length - 1) [M.cats[k + 1], M.cats[k]] = [M.cats[k], M.cats[k + 1]];
    if (b.dataset.c === "del") {
      if (M.cats.length === 1) return toast("Keep at least one answer column.", true);
      const c = M.cats[k];
      const used = M.rows.some((r) => String(r.expected[c.id] || "").trim());
      if (used && !(await ask(`Remove the column “${c.label}”?`, "Its answers are removed from every question. Answers already coded in this category become uncategorised (the automatic suggestion is used again).", { okLabel: "Remove", danger: true }))) return;
      M.cats.splice(k, 1);
    }
    draw();
  });
  $("#qg-addcol").onclick = () => {
    read();
    M.cats.push({ id: newId(), label: "", score: "" });
    draw();
    $$(".cat-label", thead).slice(-1)[0].focus();
  };
  $("#qg-wordings").onclick = () => { read(); M.showW = !M.showW; draw(); };

  tbody.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-a]");
    if (!b) return;
    const tr = b.closest("tr");
    if (b.dataset.a === "up" && tr.previousElementSibling) tr.parentNode.insertBefore(tr, tr.previousElementSibling);
    if (b.dataset.a === "down" && tr.nextElementSibling) tr.parentNode.insertBefore(tr.nextElementSibling, tr);
    if (b.dataset.a === "del") tr.remove();
    if (!tbody.rows.length) addRow();
    renumber();
  });
  const fill = (rows, startTr, startCol) => {  // put a pasted block into the grid
    const keys = colKeys();
    let tr = startTr;
    for (const r of rows) {
      if (!tr) tr = addRow();
      r.forEach((val, j) => {
        const k = keys[startCol + j];
        const el = k && $(`[data-k="${CSS.escape(k)}"]`, tr);
        if (el) el.value = k === "text" ? val.replace(/^\s*(?:Q\s*)?\d+\s*[.):]\s*/i, "").trim() : val.trim();
      });
      tr = tr.nextElementSibling;
    }
    renumber();
  };
  tbody.addEventListener("paste", (e) => {
    const ta = e.target.closest("textarea");
    const text = e.clipboardData.getData("text/plain");
    if (!ta || !(text.includes("\t") || (text.trim().includes("\n") && ta.dataset.k === "text"))) return;  // normal paste
    e.preventDefault();
    const rows = parseTSV(text);
    fill(rows, ta.closest("tr"), colKeys().indexOf(ta.dataset.k));
    toast(`Pasted ${rows.length} row(s). Check them, then Save.`);
  });
  $("#qg-add").onclick = () => { $('[data-k="text"]', addRow()).focus(); renumber(); };

  const importFrom = async (path) => {
    if (!path) return;
    try {
      read();
      await api("/protocol", { scoring: scoringPayload() });  // the file's headers are matched to these column names
      const r = await api("/protocol/import", { path });
      M.rows = r.rows.length ? r.rows : [{}];
      draw();
      toast(`Imported ${r.rows.length} question(s). Columns are matched by their names (${M.cats.map((c) => c.label).join(", ")}). Check them, then Save.`);
    } catch (e) { toast(e.message, true); }
  };
  if ($("#qg-import")) $("#qg-import").onclick = async () => importFrom(await pickFile("questions"));
  if ($("#qg-import2")) $("#qg-import2").onclick = () => importFrom($("#qg-path").value);
  $("#qg-suggest").onclick = async () => {
    const done = busyButton($("#qg-suggest"), "Suggesting…");
    try {
      read();
      await saveRows(false);  // suggestions work on the saved questions and columns
      const r = await api("/expected/suggest", {});
      for (const tr of $$("tr", tbody)) {
        const s = r.suggestions[tr.dataset.id];
        if (!s) continue;
        for (const c of M.cats) {
          const ta = $(`[data-k="${CSS.escape("cat:" + c.id)}"]`, tr);
          if (ta && !ta.value.trim() && s.expected[c.id]?.length) ta.value = s.expected[c.id].join("\n");
        }
      }
      toast("Suggestions filled into empty cells. Please check them, then Save.");
    } catch (e) { toast(e.message, true); }
    done();
  };

  const scoringPayload = () => {
    if (M.cats.some((c) => !c.label)) throw new Error("Give every answer column a name.");
    return {
      categories: M.cats.map((c) => ({ id: c.id, label: c.label, score: c.score })),
      other_label: $("#sc-other-label").value, other: $("#sc-other").value,
      no_answer: $("#sc-no_answer").value, not_asked: $("#sc-not_asked").value, show_wordings: M.showW,
    };
  };
  const saveRows = async (leave) => {
    read();
    const r = await api("/protocol", { rows: M.rows, scoring: scoringPayload() });
    // new rows now have ids
    $$("tr", tbody).forEach((tr, i) => { if (r.questions[i] && tr.querySelector('[data-k="text"]').value.trim()) tr.dataset.id = r.questions[i].id; });
    if (leave) {
      toast(`Saved ${r.questions.length} question(s)${r.recategorized ? `; ${r.recategorized} answer categories updated` : ""}.`);
      location.hash = S.returnTo || "#/";
      S.returnTo = null;
    }
  };
  $("#qg-save").onclick = async () => { try { await saveRows(true); } catch (e) { toast(e.message, true); } };
  $("#qg-cancel").onclick = () => { location.hash = S.returnTo || "#/"; S.returnTo = null; };
}

// ---------------------------------------------------------------- reliability
async function dlgReliability() {
  const { sources } = await api("/reliability/sources");
  const opts = (sel) => sources.map((s) => `<option value="${esc(s.id)}" ${s.id === sel ? "selected" : ""}>${esc(s.label)}</option>`).join("");
  const second = (sources.find((s) => s.id.startsWith("review:")) || sources.find((s) => s.id.startsWith("coder:")))?.id || "auto";
  const dlg = modal(`<div class="form" style="min-width:640px">
    <h2>Reliability</h2>
    <p class="muted">Compares two codings of the same recordings, pair by pair (child × question), on the answer <strong>category</strong>
      and the answer's <strong>location</strong>. For a second person with their own uncorrected transcript, use <button class="linkish" id="rl-share" style="font:inherit">Share…</button>
      To code a second time here, on your corrected transcript: open a recording and set <em>Coding → Independent (blind)</em>.</p>
    <div class="form-row2">
      <label>Coding A <select id="rl-a">${opts("main")}</select></label>
      <label>Coding B <select id="rl-b">${opts(second)}</select></label>
    </div>
    <div id="rl-out"></div>
    <details id="rl-onsets" style="margin-top:10px"><summary><strong>Onsets</strong> <span class="muted">how far the automatic onsets were from the ones set by hand</span></summary>
      <div id="rl-onsets-out" class="muted" style="margin-top:6px">Loading…</div></details>
    <div class="actions"><button id="rl-open" hidden>Open folder</button><button id="rl-save" disabled>Save report</button>
      <button id="rl-close">Close</button><button id="rl-go" class="primary">Compare</button></div></div>`);
  let last = null, folder = null;
  $("#rl-onsets").ontoggle = async (e) => {
    if (!e.target.open) return;
    try {
      const r = await api("/onset-report");
      $("#rl-onsets-out").innerHTML = !r.n ? esc(r.text) : `
        <table class="preview"><tr><th>Lines set by hand</th><th>Moved earlier</th><th>Median difference</th><th>Within 50 ms</th><th>Within 100 ms</th><th>Within 250 ms</th></tr>
          <tr><td>${r.n}</td><td>${r.earlier_pct}%</td><td>${r.median_signed_ms > 0 ? "+" : ""}${r.median_signed_ms} ms</td><td>${r.within_50_pct}%</td><td>${r.within_100_pct}%</td><td>${r.within_250_pct}%</td></tr></table>
        <h3 style="margin-top:8px">For your methods section</h3><p style="user-select:text;color:var(--text)">${esc(r.text)}</p>`;
    } catch (err) { $("#rl-onsets-out").textContent = err.message; }
  };
  $("#rl-close").onclick = () => dlg.close();
  $("#rl-share").onclick = () => dlgShare();
  $("#rl-open").onclick = async () => { try { await api("/reveal", { path: folder }); } catch (e) { toast(e.message, true); } };
  const run = async (save) => {
    try {
      const r = await api("/reliability", { a: $("#rl-a").value, b: $("#rl-b").value, save });
      last = r;
      $("#rl-out").innerHTML = reliabilityHTML(r);
      $("#rl-save").disabled = !r.units;
      if (r.saved_to) { folder = r.saved_to; $("#rl-open").hidden = false; toast(`Saved to ${r.saved_to}`); }
    } catch (e) { toast(e.message, true); }
  };
  $("#rl-go").onclick = () => run(false);
  $("#rl-save").onclick = () => run(true);
}

function reliabilityHTML(r) {
  const t = r.transcripts;
  const words = !t ? "" : `<div class="panel" style="margin:10px 0"><h3>Transcripts</h3>${!t.recordings ? `<p class="muted" style="margin:4px 0 0">No recording has been reviewed by both yet.</p>` : `
    <div class="kappa-big">${t.agree_pct}% same words</div>
    <div class="muted">${t.recordings} recording${t.recordings === 1 ? "" : "s"} reviewed by both · ${t.words} words. Words that neither reviewer changed count as the same.</div>
    <p style="margin:6px 0 0">Changed in the automatic transcript: A ${t.a_corrected_pct ?? "–"}% · B ${t.b_corrected_pct ?? "–"}% of its words</p>`}</div>`;
  if (!r.units) return `<p class="muted">No child × question pair has been coded in both codings yet.</p>${words}`;
  const k = (x) => (x == null ? "–" : x.toFixed(2));
  const c = r.category, l = r.location, labels = c.confusion.labels;
  const conf = `<table class="mini"><tr><th>A ↓ / B →</th>${labels.map((x) => `<th>${esc(x)}</th>`).join("")}</tr>
    ${labels.map((x) => `<tr><th>${esc(x)}</th>${labels.map((y) => `<td class="${x === y ? "diag" : ""}">${c.confusion.matrix[x][y]}</td>`).join("")}</tr>`).join("")}</table>`;
  return `
    <p><strong>${r.units}</strong> pairs coded in both${r.only_a || r.only_b ? ` <span class="muted">(only in A: ${r.only_a}, only in B: ${r.only_b})</span>` : ""}.</p>
    <div class="rel-grid">
      <div class="panel"><h3>Answer category</h3>
        <div class="kappa-big">κ = ${esc(c.kappa_2dp)}</div>
        <div class="muted">${esc(c.interpretation)} · agreement ${c.po != null ? (100 * c.po).toFixed(1) : "–"}% · n = ${c.n}${c.uncategorised ? ` · ${c.uncategorised} without a category left out` : ""}</div>
        ${conf}</div>
      <div class="panel"><h3>Answer location</h3>
        <div class="kappa-big">κ = ${esc(l.kappa_2dp)}</div>
        <div class="muted">${esc(l.interpretation)} (which line holds the answer)</div>
        <p style="margin:6px 0 0">Same answer (overlapping in time): <strong>${l.same_location} of ${l.both_answered}</strong>${l.pct_same_location != null ? ` (${l.pct_same_location}%)` : ""}<br>
          Onset difference: mean ${l.onset_diff_mean_abs_s ?? "–"} s · median ${l.onset_diff_median_abs_s ?? "–"} s · max ${l.onset_diff_max_abs_s ?? "–"} s</p></div>
    </div>
    ${words}
    <h3>Per question (category)</h3>
    <table class="mini"><tr><th>Q</th><th>n</th><th>agreement</th><th>κ</th></tr>
      ${r.per_question.map((q) => `<tr><th title="${esc(q.question)}">Q${q.number}</th><td>${q.n}</td><td>${q.pct_agree ?? "–"}%</td><td>${k(q.kappa)}</td></tr>`).join("")}</table>
    <h3 style="margin-top:12px">For your methods section</h3>
    <p style="user-select:text">${esc(r.methods_text)}</p>`;
}

// ---------------------------------------------------------------- sharing with a second reviewer
// Owner: give a copy away, add the reviewer's finished work, or share only the coding scheme.
async function dlgShare(tab = "give") {
  const I = await api("/share");
  const rows = I.recordings;
  const picker = (id, kind) => canBrowse() ? `<button id="${id}" data-kind="${kind}">Browse…</button>` : "";
  const dlg = modal(`<div class="form">
    <h2>Share</h2>
    <div class="tabs" role="tablist">
      <button data-tab="give" role="tab">Give to a second reviewer</button>
      <button data-tab="add" role="tab">Add a reviewer's work</button>
      <button data-tab="scheme" role="tab">Questions and codes only</button>
    </div>

    <section data-pane="give">
      <p class="muted">Makes a separate copy for a second reviewer. It has the recordings to watch, your questions and expected answers, target words
        and codes. It has <strong>none of your corrections or coded answers</strong>, so the reviewer works independently. Your project is not changed.</p>
      <label>Reviewer's name or initials <input id="sh-name" placeholder="e.g. RA2" autocomplete="off" autofocus></label>
      <label>The reviewer starts from
        <select id="sh-start">
          <option value="auto">The automatic transcript, without your corrections (recommended)</option>
          <option value="corrected">Your corrected transcript (only the answers are coded independently)</option>
          <option value="none">No transcript (types everything themselves)</option>
        </select></label>
      <fieldset class="sh-recs"><legend>Recordings <span class="muted" id="sh-count"></span></legend>
        <div class="row" style="flex-wrap:wrap">
          <button data-pick="all">All</button>
          <button data-pick="done" ${rows.some((r) => r.done) ? "" : "disabled"} title="Recordings you marked as Reviewed">Reviewed by me (${rows.filter((r) => r.done).length})</button>
          <span class="sh-random"><button data-pick="random">Random</button><input id="sh-pct" type="number" min="1" max="100" value="20" aria-label="Percent"><span>% of</span>
            <select id="sh-of" aria-label="Random sample of"><option value="all">all</option>${rows.some((r) => r.done) ? `<option value="done">reviewed by me</option>` : ""}</select></span>
          <button data-pick="none">None</button>
        </div>
        <details><summary class="muted">Choose by hand</summary>
          <div class="sh-list">${rows.map((r) => `<label class="inline"><input type="checkbox" value="${esc(r.id)}"> <span>${esc(r.name)}${r.done ? ` <span class="badge ok">Reviewed</span>` : ""}</span></label>`).join("")}</div></details>
      </fieldset>
      <label>Save the copy in <div class="row"><input id="sh-parent" value="${esc(I.parent)}">${picker("sh-browse", "folder")}</div>
        <span class="hint muted" id="sh-path"></span></label>
      <label class="inline"><input type="checkbox" id="sh-zip"> <span>As one .zip file (easier to carry; the reviewer unpacks it first)</span></label>
      ${I.has_metadata ? `<label class="inline"><input type="checkbox" id="sh-meta"> <span>Include the metadata file. Leave this off if it shows the condition: the reviewer should not know it.</span></label>` : ""}
      <p class="notice"><span>The copy contains the <strong>video and sound</strong>. Give it only to people your ethics approval allows, for example on a USB stick or your lab's own drive.</span></p>
      <div class="actions"><button data-close>Close</button><button id="sh-go" class="primary">Make the copy</button></div>
    </section>

    <section data-pane="add" hidden>
      <p class="muted">When the reviewer has finished, they click <strong>Send my work back</strong> in their copy and give you one small <code>.wreview</code> file. Add it here.
        It is kept apart: your own transcripts and answers are not changed. Then compare under <em>Reliability</em>.</p>
      <label>The reviewer's file <div class="row"><input id="sh-file" placeholder="… - reviewed by RA2.wreview">${picker("sh-file-browse", "review")}<button id="sh-check">Check</button></div></label>
      <div id="sh-found"></div>
      ${I.reviews.length ? `<h3>Added so far</h3><table class="mini sh-added"><tr><th>Reviewer</th><th>Recordings</th><th>Added</th></tr>
        ${I.reviews.map((r) => `<tr><td>${esc(r.reviewer)}</td><td>${r.recordings ?? "–"}</td><td>${esc(String(r.added || "").slice(0, 10))}</td></tr>`).join("")}</table>` : ""}
      <div class="actions"><button data-close>Close</button>${I.reviews.length ? `<button id="sh-rel">Open Reliability…</button>` : ""}<button id="sh-add" class="primary" disabled>Add this work</button></div>
    </section>

    <section data-pane="scheme" hidden>
      <p class="muted">Only your questions, expected answers, scoring, target words and custom codes: no recordings and no participant data. Useful for another study or another lab.</p>
      <h3>Give yours away</h3>
      <div class="row"><button id="sc-save">Save to a file</button><button id="sc-open" hidden>Open folder</button><span id="sc-out" class="muted"></span></div>
      <h3 style="margin-top:16px">Use another project's</h3>
      <label>A <code>.wscheme</code> file, or another project's <code>.whiscriber</code> file <div class="row"><input id="sc-path">${picker("sc-browse", "scheme")}</div></label>
      <div class="actions"><button data-close>Close</button><button id="sc-load" class="primary">Load into this project</button></div>
    </section></div>`);

  const show = (t) => {
    $$("[data-tab]", dlg).forEach((b) => { b.classList.toggle("on", b.dataset.tab === t); b.setAttribute("aria-selected", b.dataset.tab === t); });
    $$("[data-pane]", dlg).forEach((p) => (p.hidden = p.dataset.pane !== t));
  };
  $$("[data-tab]", dlg).forEach((b) => (b.onclick = () => show(b.dataset.tab)));
  $$("[data-close]", dlg).forEach((b) => (b.onclick = () => dlg.close()));
  show(tab);

  // --- give
  const boxes = $$(".sh-list input", dlg);
  const byId = Object.fromEntries(rows.map((r) => [r.id, r]));
  const usable = (r) => r.bytes > 0 && ($("#sh-start").value !== "auto" || r.automatic);
  const count = () => {
    const on = boxes.filter((b) => b.checked).map((b) => byId[b.value]);
    const gb = on.reduce((a, r) => a + r.bytes, 0) / 2 ** 30;
    $("#sh-count").textContent = `${on.length} of ${rows.length} chosen${on.length ? `, about ${gb >= 1 ? gb.toFixed(1) + " GB" : Math.max(1, Math.round(gb * 1024)) + " MB"}` : ""}`;
    const name = $("#sh-name").value.trim(), parent = $("#sh-parent").value.trim();
    const sep = parent.includes("\\") ? "\\" : "/";
    $("#sh-path").textContent = name && parent ? `The copy: ${parent.replace(/[\\/]+$/, "")}${sep}${`${S.state.project.name} - ${name}`.replace(/[<>:"/\\|?*]/g, "_")}` : "";
    $("#sh-go").textContent = on.length ? `Make the copy (${on.length} recording${on.length === 1 ? "" : "s"})` : "Make the copy";
  };
  const tick = (ids) => { boxes.forEach((b) => (b.checked = ids.has(b.value))); count(); };
  const refreshUsable = () => { boxes.forEach((b) => { b.disabled = !usable(byId[b.value]); if (b.disabled) b.checked = false; b.closest("label").title = b.disabled ? "This recording has no automatic transcript or no playback copy." : ""; }); count(); };
  $$("[data-pick]", dlg).forEach((b) => (b.onclick = () => {
    const pool = (k) => rows.filter((r) => usable(r) && (k !== "done" || r.done)).map((r) => r.id);
    const k = b.dataset.pick;
    if (k === "none") return tick(new Set());
    if (k !== "random") return tick(new Set(pool(k)));
    const from = pool($("#sh-of").value);
    for (let i = from.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [from[i], from[j]] = [from[j], from[i]]; }
    const pct = Math.min(100, Math.max(1, +$("#sh-pct").value || 20));
    tick(new Set(from.slice(0, Math.max(1, Math.ceil(from.length * pct / 100)))));
  }));
  boxes.forEach((b) => (b.onchange = count));
  $("#sh-start").onchange = refreshUsable;
  $("#sh-name").oninput = $("#sh-parent").oninput = count;
  refreshUsable();
  if ($("#sh-browse")) $("#sh-browse").onclick = async () => { const p = await pickFolder(); if (p) { $("#sh-parent").value = p; count(); } };
  $("#sh-go").onclick = async () => {
    const done = busyButton($("#sh-go"), "Starting…");
    try {
      await api("/share/copy", { reviewer: $("#sh-name").value, parent: $("#sh-parent").value, transcript: $("#sh-start").value,
                                 ids: boxes.filter((b) => b.checked).map((b) => b.value), zip: $("#sh-zip").checked, metadata: !!$("#sh-meta")?.checked });
      dlg.close();
      toast("Making the copy. You can keep working meanwhile.");
      onProjectPage() ? renderHome() : (location.hash = "#/");
    } catch (e) { toast(e.message, true); done(); count(); }
  };

  // --- add
  const check = async () => {
    $("#sh-found").innerHTML = "";
    $("#sh-add").disabled = true;
    try {
      const r = await api("/share/check", { path: $("#sh-file").value });
      $("#sh-found").innerHTML = `
        <label>Reviewer <input id="sh-who" value="${esc(r.reviewer)}"></label>
        <p><strong>${r.recordings}</strong> recording${r.recordings === 1 ? "" : "s"} of this project · ${r.started} started, ${r.done} marked Reviewed · ${r.answers} coded answer${r.answers === 1 ? "" : "s"}</p>
        ${r.missing.length ? `<p class="muted">Not in this project, left out (${r.missing.length}): ${esc(r.missing.slice(0, 8).join(", "))}${r.missing.length > 8 ? " …" : ""}</p>` : ""}
        ${r.questions_differ.length ? `<p style="color:var(--warn)">The questions are not the same as in your project (${esc(r.questions_differ.join(", "))}). Agreement on those means little.</p>` : ""}
        ${r.replaces ? `<p class="muted">Work by ${esc(r.reviewer)} was added before. This replaces it; the earlier one is kept in the project folder (reviews, _replaced).</p>` : ""}`;
      $("#sh-add").disabled = !r.recordings;
    } catch (e) { toast(e.message, true); }
  };
  $("#sh-check").onclick = check;
  if ($("#sh-file-browse")) $("#sh-file-browse").onclick = async () => { const p = await pickFile("review"); if (p) { $("#sh-file").value = p; check(); } };
  $("#sh-add").onclick = async () => {
    try {
      const r = await api("/share/add", { path: $("#sh-file").value, reviewer: $("#sh-who").value });
      toast(`Added the work of ${r.reviewer}: ${r.recordings} recording${r.recordings === 1 ? "" : "s"}.`);
      dlg.close();
      dlgReliability();
    } catch (e) { toast(e.message, true); }
  };
  if ($("#sh-rel")) $("#sh-rel").onclick = () => { dlg.close(); dlgReliability(); };

  // --- scheme
  let schemeFolder = null;
  $("#sc-save").onclick = async () => {
    try { const r = await api("/scheme/save", {}); schemeFolder = r.folder; $("#sc-out").textContent = `Saved: ${r.path}`; $("#sc-open").hidden = false; }
    catch (e) { toast(e.message, true); }
  };
  $("#sc-open").onclick = () => api("/reveal", { path: schemeFolder }).catch((e) => toast(e.message, true));
  if ($("#sc-browse")) $("#sc-browse").onclick = async () => { const p = await pickFile("scheme"); if (p) $("#sc-path").value = p; };
  $("#sc-load").onclick = async () => {
    const path = $("#sc-path").value;
    if (!path.trim()) return toast("Choose the file first.", true);
    try {
      const r = await api("/scheme/load", { path, check: true });
      if (!await ask("Load this coding scheme?", `From “${r.project}”: ${r.questions} questions, ${r.targets} target words, ${r.codes} custom codes. They replace the ones of this project.`, { okLabel: "Load" })) return;
      await api("/scheme/load", { path });
      toast("Coding scheme loaded.");
      dlg.close();
      S.project = null;
      onProjectPage() ? renderHome() : route();
    } catch (e) { toast(e.message, true); }
  };
}

// Second reviewer, in their copy: save the finished work as one small file.
async function dlgSendBack() {
  const rc = S.project.review_copy;
  const list = S.project.participants;
  const done = list.filter((r) => r.review_status === "done").length;
  const dlg = modal(`<div class="form">
    <h2>Send my work back</h2>
    <p class="muted">Saves your corrected transcripts and coded answers as one small file, without any video. Give that file to the person you got this copy from.</p>
    <p><strong>${done} of ${list.length}</strong> recordings are marked Reviewed.${done < list.length ? " You can send what you have now and send again later; the newest file counts." : ""}</p>
    <label>Your name or initials <input id="sb-name" value="${esc(rc.reviewer)}"></label>
    <pre id="sb-out" hidden></pre>
    <div class="actions"><button id="sb-open" hidden>Open folder</button><button id="sb-close">Close</button><button id="sb-go" class="primary">Save the file</button></div></div>`);
  let folder = null;
  $("#sb-close").onclick = () => dlg.close();
  $("#sb-open").onclick = () => api("/reveal", { path: folder }).catch((e) => toast(e.message, true));
  $("#sb-go").onclick = async () => {
    try {
      const r = await api("/share/send", { reviewer: $("#sb-name").value });
      folder = r.folder;
      $("#sb-out").hidden = false;
      $("#sb-out").textContent = `Saved:\n${r.path}\n\n${r.recordings} recording(s), ${r.done} marked Reviewed, ${r.answers} coded answer(s).`;
      $("#sb-open").hidden = false;
    } catch (e) { toast(e.message, true); }
  };
}

// ---------------------------------------------------------------- the whole project as one file
async function dlgPackage() {
  const I = await api("/package");
  const size = (b) => (b >= 2 ** 30 ? `${(b / 2 ** 30).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 2 ** 20))} MB`);
  const dlg = modal(`<div class="form">
    <h2>Save as one file</h2>
    <p class="muted">Puts the whole project into one <code>.whiscriber</code> file that you can copy to another computer, for example your Mac:
      every transcript, your corrections, the review progress, the coded answers and codes, and the history of every change.
      On the other computer, open the file with <strong>Open project…</strong>. WhisCriber unpacks it into a folder next to it and finds the videos there.</p>
    <label>Save in <div class="row"><input id="pk-folder" value="${esc(I.parent)}">${canBrowse() ? `<button id="pk-browse">Browse…</button>` : ""}</div></label>
    <label class="inline"><input type="radio" name="pk-c" value="0" checked> <span><strong>Without videos</strong> (${size(I.size)}). On the other computer, keep the videos next to the file or tell WhisCriber where they are.</span></label>
    <label class="inline"><input type="radio" name="pk-c" value="1"> <span><strong>With playback copies of the videos</strong> (${size(I.size_copies)}). Reviewing then works without the original videos.</span></label>
    <p class="notice"><span>The file contains what the participants said${I.size_copies > I.size ? ", and with copies also their videos" : ""}. Carry it the way your ethics approval allows, for example on a USB stick, not by email.</span></p>
    <pre id="pk-out" hidden></pre>
    <div class="actions"><button id="pk-open" hidden>Open folder</button><button id="pk-close">Close</button><button id="pk-go" class="primary">Save</button></div></div>`);
  let folder = null;
  if ($("#pk-browse")) $("#pk-browse").onclick = async () => { const p = await pickFolder(); if (p) $("#pk-folder").value = p; };
  $("#pk-close").onclick = () => dlg.close();
  $("#pk-open").onclick = () => api("/reveal", { path: folder }).catch((e) => toast(e.message, true));
  $("#pk-go").onclick = async () => {
    const done = busyButton($("#pk-go"), "Saving…");
    try {
      const r = await api("/package", { folder: $("#pk-folder").value, copies: $("[name=pk-c]:checked", dlg).value === "1" });
      folder = r.folder;
      $("#pk-out").hidden = false;
      $("#pk-out").textContent = `Saved (${size(r.bytes)}):\n${r.path}\n\nYou keep working in this project as before. Save again to make a newer file.`;
      $("#pk-open").hidden = false;
    } catch (e) { toast(e.message, true); }
    done();
  };
}

// ---------------------------------------------------------------- export
async function dlgExport() {
  const dlg = modal(`<div class="form">
    <h2>Export results</h2>
    <p class="muted">Tick what you need. Everything goes into a new dated folder inside the project (earlier exports are kept). Your choice is remembered.</p>
    <h3>Tables for the whole project</h3>
    <label class="inline"><input type="checkbox" data-ex="answers"> <span><strong>Answers</strong>: answers_wide.csv (one row per participant), answers_long.csv (one row per participant × question, handy for R) and answers.xlsx, with answer, category, score, onset, offset, latency, coder</span></label>
    <label class="inline"><input type="checkbox" data-ex="qa_words"> <span><strong>Words of the questions and answers</strong>: words.csv, each word with its own onset, offset and duration</span></label>
    <label class="inline"><input type="checkbox" data-ex="all_words"> <span><strong>Every word of every transcript</strong>: transcript_words.csv, with onset, offset, speaker, and whether the word belongs to an answer or is a target word</span></label>
    ${S.project.codes.length ? `<label class="inline"><input type="checkbox" data-ex="codes"> <span><strong>Custom codes</strong>: codes.csv (one row per coded line or words, with onset, offset and text) and code_counts.csv (how often and how many seconds per recording)</span></label>` : ""}
    ${S.project.targets.length ? `<label class="inline"><input type="checkbox" data-ex="targets"> <span><strong>Target words</strong>: target_words.csv (one row per occurrence) and target_counts.csv (how often per recording)</span></label>` : ""}
    <h3>One transcript file per recording</h3>
    <div class="ex-formats">${[["txt", "Text (.txt)", "Readable transcript with times and speakers"], ["csv", "Table (.csv)", "One row per transcript line"],
        ["json", "JSON (.json)", "Lines, words with times, answers and target words, for your own scripts"],
        ["srt", "Subtitles (.srt)", ""], ["vtt", "Subtitles (.vtt)", ""], ["eaf", "ELAN (.eaf)", "Tiers per speaker and an Answers tier"],
        ["textgrid", "Praat (.TextGrid)", "Tiers per speaker, every word, answers and target words"]]
      .map(([v, l, tip]) => `<label class="inline" title="${esc(tip)}"><input type="checkbox" data-fmt="${v}"> ${l}</label>`).join("")}</div>
    <h3>Leave out</h3>
    <label class="inline"><input type="checkbox" data-ex="only_reviewed"> <span>Recordings not marked <em>Reviewed</em> yet</span></label>
    <label class="inline"><input type="checkbox" data-ex="checked_only"> <span>Automatic answers nobody has checked (they count as not coded)</span></label>
    <pre id="ex-out" hidden></pre>
    <div class="actions"><button id="ex-open" hidden>Open folder</button><button id="ex-close">Close</button><button id="ex-go" class="primary">Export</button></div></div>`);
  let folder = null;
  // the last choice on this computer; the first time, the files WhisCriber has always written
  let saved = { answers: true, qa_words: false, all_words: false, targets: true, codes: true, only_reviewed: false, checked_only: false,
                formats: ["txt", "csv", "srt", "vtt", "eaf"] };
  try { saved = { ...saved, ...JSON.parse(pref("exportOptions", "{}")) }; } catch {}
  $$("[data-ex]", dlg).forEach((c) => (c.checked = !!saved[c.dataset.ex]));
  $$("[data-fmt]", dlg).forEach((c) => (c.checked = saved.formats.includes(c.dataset.fmt)));
  const chosen = () => ({ ...Object.fromEntries($$("[data-ex]", dlg).map((c) => [c.dataset.ex, c.checked])),
                          formats: $$("[data-fmt]", dlg).filter((c) => c.checked).map((c) => c.dataset.fmt) });
  $("#ex-close").onclick = () => dlg.close();
  $("#ex-open").onclick = async () => { try { await api("/reveal", { path: folder }); } catch (e) { toast(e.message, true); } };
  $("#ex-go").onclick = async () => {
    const done = busyButton($("#ex-go"), "Exporting…");
    try {
      const options = chosen();
      setPref("exportOptions", JSON.stringify(options));
      const r = await api("/export", { options });
      folder = r.folder;
      const nTr = r.files.filter((f) => f.includes("\\") || f.includes("/")).length;
      $("#ex-out").hidden = false;
      $("#ex-out").textContent = `Saved to:\n${r.folder}\n\n${r.participants} recording(s) exported.` +
        (r.skipped.length ? `\nNot transcribed yet (skipped): ${r.skipped.join(", ")}` : "") +
        (r.not_reviewed.length ? `\nNot marked Reviewed (left out): ${r.not_reviewed.length}` : "") +
        `\n\n${r.files.filter((f) => !f.includes("\\") && !f.includes("/")).join("\n")}` + (nTr ? `\ntranscripts\\ (${nTr} files)` : "");
      $("#ex-out").scrollIntoView({ block: "nearest" });
      $("#ex-open").hidden = false;
      $("#ex-go").textContent = "Export again";
      $("#ex-go").disabled = false;
    } catch (e) { toast(e.message, true); done(); }
  };
}

// ---------------------------------------------------------------- setup dialogs
function dlgAddRecordings() {
  const dlg = modal(`<div class="form">
    <h2>Add recordings</h2>
    <p class="muted">Choose the folder with the video or audio files. The files are not copied or changed; the project remembers where they are. Files already in the project are skipped.</p>
    <label>Folder <div class="row"><input id="ar-folder" placeholder="${IS_MAC ? "/Users/me/ResearchData" : "C:\\ResearchData"}">${canBrowse() ? `<button id="ar-browse">Browse…</button>` : ""}</div></label>
    <label class="inline"><input type="checkbox" id="ar-rec"> Also look in subfolders</label>
    <pre id="ar-out" hidden></pre>
    <div class="actions"><button id="ar-close">Close</button><button id="ar-go" class="primary">Add</button></div></div>`);
  if (canBrowse()) $("#ar-browse").onclick = async () => { const p = await pickFolder(); if (p) $("#ar-folder").value = p; };
  $("#ar-close").onclick = () => { dlg.close(); renderHome(); };
  $("#ar-go").onclick = async () => {
    const done = busyButton($("#ar-go"), "Reading files…");
    try {
      const r = await api("/import", { folder: $("#ar-folder").value, recursive: $("#ar-rec").checked });
      $("#ar-out").hidden = false;
      $("#ar-out").textContent = r.lines.join("\n");
    } catch (e) { toast(e.message, true); }
    done();
  };
}

function dlgRelink() {
  const dlg = modal(`<div class="form">
    <h2>Locate recordings</h2>
    <p class="muted">Choose the folder where the recordings are now. WhisCriber looks for files with the same name and size and remembers the new place. Nothing is copied or changed.</p>
    <label>Folder <div class="row"><input id="rl-folder" placeholder="${IS_MAC ? "/Volumes/Videos" : "D:\\Videos"}">${canBrowse() ? `<button id="rl-browse">Browse…</button>` : ""}</div></label>
    <label class="inline"><input type="checkbox" id="rl-rec" checked> Also look in subfolders</label>
    <pre id="rl-out" hidden></pre>
    <div class="actions"><button id="rl-close">Close</button><button id="rl-go" class="primary">Look for the recordings</button></div></div>`);
  if (canBrowse()) $("#rl-browse").onclick = async () => { const p = await pickFolder(); if (p) $("#rl-folder").value = p; };
  $("#rl-close").onclick = () => { dlg.close(); renderHome(); };
  $("#rl-go").onclick = async () => {
    const done = busyButton($("#rl-go"), "Looking…");
    try {
      const r = await api("/relink", { folder: $("#rl-folder").value, recursive: $("#rl-rec").checked });
      $("#rl-out").hidden = false;
      $("#rl-out").textContent = [`Found: ${r.relinked.length} recording(s).`,
        r.not_found.length ? `Not in this folder (${r.not_found.length}): ${r.not_found.join(", ")}` : "",
        r.different_file.length ? `Same name but a different file (${r.different_file.length}), left as it was: ${r.different_file.join(", ")}` : "",
      ].filter(Boolean).join("\n");
    } catch (e) { toast(e.message, true); }
    done();
  };
}

function dlgMetadata() {
  const dlg = modal(`<div class="form">
    <h2>Import metadata</h2>
    <p class="muted">A CSV file (e.g. saved from Excel) with one row per recording. One column must contain the full file name of the recording, including the extension (e.g. <code>P01_session1.mp4</code>). All other columns are kept for the export.</p>
    <label>CSV file <div class="row"><input id="md-path" placeholder="${IS_MAC ? "/Users/me/metadata.csv" : "C:\\ResearchData\\metadata.csv"}">${canBrowse() ? `<button id="md-browse">Browse…</button>` : ""}<button id="md-read">Read columns</button></div></label>
    <div id="md-cols"></div>
    <pre id="md-out" hidden></pre>
    <div class="actions"><button id="md-close">Close</button><button id="md-go" class="primary" disabled>Import</button></div></div>`);
  const read = async () => {
    try {
      const c = await api("/metadata/columns", { path: $("#md-path").value });
      const opts = (sel) => c.columns.map((x) => `<option ${x === sel ? "selected" : ""}>${esc(x)}</option>`).join("");
      $("#md-cols").innerHTML = `
        <p class="muted">${c.rows} rows. First rows:</p>
        <table class="preview"><tr>${c.columns.map((x) => `<th>${esc(x)}</th>`).join("")}</tr>
          ${c.preview.map((r) => `<tr>${c.columns.map((x) => `<td>${esc(r[x])}</td>`).join("")}</tr>`).join("")}</table>
        <div class="form-row2">
          <label>Column with the file name <select id="md-file">${opts(c.guess_filename)}</select></label>
          <label>Column to show as participant name <span class="muted">(optional)</span>
            <select id="md-id"><option value="">— use file name —</option>${opts(c.guess_id)}</select></label>
        </div>`;
      $("#md-go").disabled = false;
    } catch (e) { toast(e.message, true); }
  };
  if (canBrowse()) $("#md-browse").onclick = async () => { const p = await pickFile("csv"); if (p) { $("#md-path").value = p; read(); } };
  $("#md-read").onclick = read;
  $("#md-close").onclick = () => { dlg.close(); renderHome(); };
  $("#md-go").onclick = async () => {
    try {
      const r = await api("/metadata", { path: $("#md-path").value, filename_column: $("#md-file").value, id_column: $("#md-id").value });
      $("#md-out").hidden = false;
      $("#md-out").textContent = r.lines.join("\n");
    } catch (e) { toast(e.message, true); }
  };
}

async function dlgQuestions(onSaved = renderHome) {
  const Q = await api("/questions");
  const dlg = modal(`<div class="form">
    <h2>Standardized questions</h2>
    <p class="muted">One question per line, in the order they are asked. Line 1 is Q1 (key 1), line 2 is Q2 (key 2)… line 10 is key 0.
      Optional other wordings the experimenter may use go after a <code>|</code>, e.g. <code>What do cows drink? | what does a cow drink</code><br>
      Rewording or reordering keeps answers you already coded attached to their question.</p>
    <textarea id="q-text" spellcheck="true" placeholder="If you're running a race and you pass the person in second place, what place are you in?">${esc(Q.text)}</textarea>
    <div class="actions">${canBrowse() ? `<button id="q-file" style="margin-right:auto">Load from file…</button>` : ""}
      <button id="q-cancel">Cancel</button><button id="q-save" class="primary">Save</button></div></div>`);
  if (canBrowse()) $("#q-file").onclick = async () => {
    const p = await pickFile("questions");
    if (!p) return;
    try { const r = await api("/questions", { path: p }); $("#q-text").value = r.text; toast(`Loaded ${r.questions.length} questions`); }
    catch (e) { toast(e.message, true); }
  };
  $("#q-cancel").onclick = () => dlg.close();
  $("#q-save").onclick = async () => {
    try {
      const r = await api("/questions", { text: $("#q-text").value });
      toast(`Saved ${r.questions.length} questions`);
      dlg.close();
      onSaved();
    } catch (e) { toast(e.message, true); }
  };
}

// Custom codes: the researcher's own coding scheme, put on lines or words by hand.
// A table, one row per code: key, colour, name, explanation, how often it is used.
async function dlgCodes(onClose) {
  const C = await api("/codes?counts=true");
  let rows = C.codes.map((c) => ({ ...c }));
  let counts = C.counts;
  const dlg = modal(`<div class="form">
    <h2>Custom codes</h2>
    <p class="muted">Your own codes for anything you want to mark in the recordings. In a recording, select a line (or highlight some of
      its words), press <kbd>K</kbd> and the code's key. The export gets one row per coded place, with its start, end and text.</p>
    <table class="codes-grid">
      <thead><tr><th title="Press K, then this number, in a recording">Key</th><th></th><th>Code</th>
        <th>Explanation for your coders <span class="muted">(optional)</span></th>
        <th title="How many times it is used in the main coding of this project">Used</th><th></th></tr></thead>
      <tbody id="cd-rows"></tbody>
    </table>
    <div class="row" style="margin-top:8px"><button id="cd-add">+ Add code</button>
      <span class="muted" style="font-size:12px">You can paste a column (or two columns: code and explanation) from Excel into a Code cell.</span></div>
    <div class="actions"><button id="cd-close">Close</button><button id="cd-save" class="primary">Save</button></div></div>`);
  let dirty = false;
  const read = () => {  // what is typed in the table right now
    rows = $$("#cd-rows tr").map((tr) => ({ id: tr.dataset.id || null, label: $(".cd-name", tr).value, description: $(".cd-desc", tr).value }));
  };
  const draw = (focusRow = null) => {
    if (!rows.length) rows = [{ id: null, label: "", description: "" }];
    $("#cd-rows").innerHTML = rows.map((c, i) => `<tr data-id="${esc(c.id || "")}">
      <td class="cd-key">${i < 9 ? `<kbd>K</kbd> <kbd>${i + 1}</kbd>` : `<span class="muted" title="From the 10th code on: choose it in the K menu with the mouse">menu</span>`}</td>
      <td><span class="swatch" style="background:${COLORS[i % COLORS.length]}"></span></td>
      <td><input class="cd-name" value="${esc(c.label)}" placeholder="e.g. Prompted" spellcheck="true"></td>
      <td><input class="cd-desc" value="${esc(c.description)}" placeholder="e.g. the question was repeated or rephrased" spellcheck="true"></td>
      <td class="cd-used">${c.id ? counts[c.id] ?? 0 : `<span class="muted">new</span>`}</td>
      <td class="cd-btns"><button data-up="${i}" title="Move up (changes its key)" ${i ? "" : "disabled"}>↑</button><button data-down="${i}" title="Move down (changes its key)" ${i < rows.length - 1 ? "" : "disabled"}>↓</button><button data-del="${i}" class="danger" title="Remove this code">×</button></td>
    </tr>`).join("");
    if (focusRow != null) $$("#cd-rows .cd-name")[focusRow]?.focus();
    $$("#cd-rows input").forEach((el) => (el.oninput = () => (dirty = true)));
    $$("#cd-rows .cd-name").forEach((el, i) => {
      el.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); read(); if (i === rows.length - 1) rows.push({ id: null, label: "", description: "" }); draw(i + 1); } };
      el.onpaste = (e) => {  // several lines from Excel: one code per line, explanation in the second column
        const text = (e.clipboardData || window.clipboardData).getData("text");
        if (!/[\n\t]/.test(text.trim())) return;
        e.preventDefault();
        read();
        const pasted = text.split(/\r?\n/).map((l) => l.split("\t")).filter((c) => c[0]?.trim())
          .map((c) => ({ id: null, label: c[0].trim(), description: (c[1] || "").trim() }));
        if (!pasted.length) return;
        const cur = rows[i];
        rows.splice(i, cur.label.trim() ? 0 : 1, ...(cur.label.trim() ? [] : [{ ...pasted.shift(), id: cur.id }]), ...pasted);
        dirty = true;
        draw(i);
      };
    });
    const move = (i, d) => { read(); [rows[i], rows[i + d]] = [rows[i + d], rows[i]]; dirty = true; draw(i + d); };
    $$("[data-up]").forEach((b) => (b.onclick = () => move(+b.dataset.up, -1)));
    $$("[data-down]").forEach((b) => (b.onclick = () => move(+b.dataset.down, 1)));
    $$("[data-del]").forEach((b) => (b.onclick = async () => {
      read();
      const c = rows[+b.dataset.del], used = c.id ? counts[c.id] ?? 0 : 0;
      if (used && !await askInside(`“${c.label}” is used ${used} time${used === 1 ? "" : "s"}. If you remove it, those places stay coded and stay in the export, but the code can no longer be chosen. Remove it?`)) return;
      rows.splice(+b.dataset.del, 1);
      dirty = true;
      draw();
    }));
  };
  // a yes/no question inside this dialog (the general question box would close it)
  const askInside = (text) => new Promise((resolve) => {
    const bar = document.createElement("div");
    bar.className = "notice";
    bar.innerHTML = `<span>${esc(text)}</span><span class="row"><button data-a="1" class="danger">Remove</button><button data-a="0">Keep</button></span>`;
    $(".codes-grid").after(bar);
    $$("button", bar).forEach((x) => (x.onclick = () => { bar.remove(); resolve(x.dataset.a === "1"); }));
  });
  draw();
  $("#cd-add").onclick = () => { read(); rows.push({ id: null, label: "", description: "" }); draw(rows.length - 1); };
  const save = async () => {
    read();
    try {
      const R = await api("/codes", { rows });
      rows = R.codes.map((c) => ({ ...c }));
      counts = R.counts;
      dirty = false;
      draw();
      toast(`Saved ${R.codes.length} code${R.codes.length === 1 ? "" : "s"}`);
      return true;
    } catch (e) { toast(e.message, true); return false; }
  };
  $("#cd-save").onclick = save;
  $("#cd-close").onclick = async () => {
    if (dirty && !await save()) return;  // closing keeps what was typed (as everywhere else in the app)
    dlg.close();
    onClose?.();
  };
}

// Target words: every occurrence of these words or phrases is found in the transcripts.
// A table, one row per category: its name, the words that belong to it, and how often they were found.
async function dlgTargets(onClose) {
  let T = await api("/targets?counts=true");
  let rows = T.rows.map((r) => ({ category: r.category, words: r.words }));
  const dlg = modal(`<div class="form">
    <h2>Target words</h2>
    <p class="muted">The words or phrases you want to find, grouped in your own categories. WhisCriber finds every time they are said, with the
      start and end of the word. In a recording, the view <em>Target words only</em> shows just those places; the export counts them per word and per category.</p>
    <table class="codes-grid tw-grid">
      <thead><tr><th>Category <span class="muted">(optional)</span></th><th>Words to look for <span class="muted">(separated by commas)</span></th>
        <th title="How many times the words of this row were found in the transcribed recordings">Found</th><th></th></tr></thead>
      <tbody id="tw-rows"></tbody>
    </table>
    <div class="row" style="margin-top:8px"><button id="tw-add">+ Add category</button>
      <span class="muted" style="font-size:12px">You can paste two columns from Excel (category, words) into a Category cell.</span></div>
    <ul class="muted" style="font-size:12.5px;margin:10px 0 0">
      <li>A star means any ending: <code>walk*</code> finds walk, walks, walked, walking.</li>
      <li>Spellings that count as one word go together with a <code>|</code>: <code>because | cause | 'cause</code>.</li>
      <li>Phrases work too (<code>I don't know</code>). Capital letters and punctuation do not matter; only whole words are found.</li>
    </ul>
    <p id="tw-total" class="muted" style="margin:8px 0 0"></p>
    <div class="actions"><button id="tw-close">Close</button><button id="tw-save" class="primary">Save and search</button></div></div>`);
  let dirty = false;
  const read = () => { rows = $$("#tw-rows tr").map((tr) => ({ category: $(".tw-cat", tr).value, words: $(".tw-words", tr).value })); };
  const fit = (ta) => { ta.style.height = "auto"; ta.style.height = Math.min(140, ta.scrollHeight + 2) + "px"; };
  const draw = (focusRow = null) => {
    if (!rows.length) rows = [{ category: "", words: "" }];
    const per = T.counts?.per_target || {};
    const saved = Object.fromEntries(T.rows.map((r) => [r.category.toLowerCase(), r]));
    $("#tw-rows").innerHTML = rows.map((r, i) => {
      const s = saved[r.category.trim().toLowerCase()];
      const same = s && s.words === r.words;  // counts belong to what is saved, not to what is being typed
      const words = same ? s.ids.map((id) => T.targets.find((t) => t.id === id)).filter(Boolean) : [];
      const total = words.reduce((a, t) => a + (per[t.id] || 0), 0);
      return `<tr>
        <td><input class="tw-cat" value="${esc(r.category)}" placeholder="e.g. Mental state words" spellcheck="true"></td>
        <td><textarea class="tw-words" rows="1" spellcheck="false" placeholder="e.g. think, know, believe*, I don't know">${esc(r.words)}</textarea>
          ${same && words.length ? `<div class="tw-found muted">${words.map((t) => `<span class="${per[t.id] ? "" : "zero"}">${esc(t.text)} <strong>${per[t.id] || 0}</strong></span>`).join("")}</div>` : ""}</td>
        <td class="cd-used">${same && words.length ? total : `<span class="muted" title="Save and search to count">–</span>`}</td>
        <td class="cd-btns"><button data-up="${i}" title="Move up" ${i ? "" : "disabled"}>↑</button><button data-down="${i}" title="Move down" ${i < rows.length - 1 ? "" : "disabled"}>↓</button><button data-del="${i}" class="danger" title="Remove this row">×</button></td>
      </tr>`;
    }).join("");
    const c = T.counts;
    $("#tw-total").textContent = !T.targets.length ? "" : !c.recordings ? "No recordings are transcribed yet. The search runs as soon as they are."
      : `${c.hits} occurrence${c.hits === 1 ? "" : "s"} in ${c.recordings_with_hits} of ${c.recordings} transcribed recording${c.recordings === 1 ? "" : "s"}.`;
    $$("#tw-rows textarea").forEach((ta) => { fit(ta); ta.oninput = () => { dirty = true; fit(ta); }; });
    $$("#tw-rows .tw-cat").forEach((el, i) => {
      el.oninput = () => (dirty = true);
      el.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); $$("#tw-rows .tw-words")[i].focus(); } };
      el.onpaste = (e) => {  // rows from Excel: category in the first column, its words in the second
        const text = (e.clipboardData || window.clipboardData).getData("text");
        if (!/[\n\t]/.test(text.trim())) return;
        e.preventDefault();
        read();
        const pasted = text.split(/\r?\n/).map((l) => l.split("\t")).filter((c) => c.some((x) => x.trim()))
          .map((c) => ({ category: (c[0] || "").trim(), words: c.slice(1).filter((x) => x.trim()).join(", ") }));
        if (!pasted.length) return;
        const empty = !rows[i].category.trim() && !rows[i].words.trim();
        rows.splice(i, empty ? 1 : 0, ...pasted);
        dirty = true;
        draw(i);
      };
    });
    const move = (i, d) => { read(); [rows[i], rows[i + d]] = [rows[i + d], rows[i]]; dirty = true; draw(i + d); };
    $$("#tw-rows [data-up]").forEach((b) => (b.onclick = () => move(+b.dataset.up, -1)));
    $$("#tw-rows [data-down]").forEach((b) => (b.onclick = () => move(+b.dataset.down, 1)));
    $$("#tw-rows [data-del]").forEach((b) => (b.onclick = () => { read(); rows.splice(+b.dataset.del, 1); dirty = true; draw(); }));
    if (focusRow != null) $$("#tw-rows .tw-cat")[focusRow]?.focus();
  };
  draw();
  $("#tw-add").onclick = () => { read(); rows.push({ category: "", words: "" }); draw(rows.length - 1); };
  const save = async () => {
    read();
    const done = busyButton($("#tw-save"), "Searching…");
    try {
      T = await api("/targets", { rows });
      rows = T.rows.map((r) => ({ category: r.category, words: r.words }));
      dirty = false;
      draw();
      toast(`Saved ${T.targets.length} target word${T.targets.length === 1 ? "" : "s"}`);
      return true;
    } catch (e) { toast(e.message, true); return false; } finally { done(); }
  };
  $("#tw-save").onclick = save;
  $("#tw-close").onclick = async () => {
    if (dirty && !await save()) return;  // closing keeps what was typed
    dlg.close();
    onClose?.();
  };
}

async function dlgSettings() {
  const O = await api("/options");
  const T = S.project.settings;
  const dlg = modal(`<div class="form">
    <h2>Transcription settings</h2>
    <p class="muted">Changes apply to recordings transcribed from now on. Finished transcripts keep the settings they were made with (recorded in each file for your methods section).</p>
    <div class="form-row2">
      <label>Spoken language <select id="s-lang">${O.languages.map(([c, n]) => `<option value="${c}" ${c === T.language ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <label>Model <select id="s-model">${O.models.map(([c, n]) => `<option value="${c}" ${c === T.model ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <label>Fewest speakers in a recording <input id="s-min" type="number" min="1" max="10" value="${T.min_speakers ?? ""}" placeholder="automatic"></label>
      <label>Most speakers in a recording <input id="s-max" type="number" min="1" max="10" value="${T.max_speakers ?? ""}" placeholder="automatic"></label>
    </div>
    <p class="muted">Leave the speaker numbers empty to let the speaker separation decide. Setting them helps if it often finds too many or too few voices.</p>
    <label class="inline"><input type="checkbox" id="s-spk" ${T.diarize ? "checked" : ""}>
      <span>Separate speakers when transcribing (labels for who is speaking). Optional; without it transcription is a little faster, and speakers can be added later.</span></label>
    <label>Model for finding answers (step 5)
      <select id="s-llm">${(() => {
        const cur = S.project.flagging?.llm_model || "gemma4:e4b";
        const names = [...new Set([cur, ...(O.llm_models || [])])];
        return names.map((n) => `<option ${n === cur ? "selected" : ""}>${esc(n)}</option>`).join("");
      })()}</select>
      <span class="hint muted">Local models downloaded in Ollama. Recommended: gemma4:e4b. Pilot test, 63 answers:
        gemma4:e4b 62 right · nemotron-3.5-bolt:e4b 61 · nemotron-3-nano:4b 58.</span></label>
    <label class="inline"><input type="checkbox" id="s-think" ${S.project.flagging?.llm_think ? "checked" : ""}>
      Think before answering (slower, more thorough). Pilot: gemma4:e4b got 63 of 63, but took about 8× longer.</label>
    <div class="actions"><button id="s-cancel">Cancel</button><button id="s-save" class="primary">Save</button></div></div>`);
  $("#s-cancel").onclick = () => dlg.close();
  $("#s-save").onclick = async () => {
    try {
      await api("/settings", { language: $("#s-lang").value, model: $("#s-model").value,
                               min_speakers: $("#s-min").value, max_speakers: $("#s-max").value, diarize: $("#s-spk").checked,
                               llm_model: $("#s-llm").value, llm_think: $("#s-think").checked });
      dlg.close();
      renderHome();
    } catch (e) { toast(e.message, true); }
  };
}

// ---------------------------------------------------------------- participant view
let video = null;
let rafId = null;
let curSegIdx = -1;
let curWordEl = null;
let lastUserScroll = 0;

function segs() { return S.part.transcript.segments; }
function segById(id) { return segs().find((s) => s.id === id); }
function segIndex(id) { return segs().findIndex((s) => s.id === id); }

function activeSpeakers() {
  return Object.entries(S.part.speakers).filter(([, v]) => !v.merged_into).map(([k]) => k).sort();
}
function speakerColor(name) {
  if (!name) return "#999";
  const all = Object.keys(S.part.speakers).sort();
  return COLORS[all.indexOf(name) % COLORS.length];
}
function speakerLabel(name) {
  if (!name) return "No speaker";
  const info = S.part.speakers[name];
  return info && info.role ? info.role : name.replace("SPEAKER_", "Speaker ");
}

function teardownPlayer() {
  if (rafId) cancelAnimationFrame(rafId);
  rafId = null;
  video = null;
}

// S.coding: null = main coding; a coder name = that coder's independent (blind) set.
function partUrl(pid) {
  return `/p/${encodeURIComponent(pid)}` + (S.coding ? `?coding=${encodeURIComponent(S.coding)}` : "");
}

async function renderParticipant(pid) {
  teardownPlayer();
  sndReset(pid);
  if (!S.project) S.project = await api("/project");
  S.part = await api(partUrl(pid));
  S.ranges = viewRanges();
  S.selected = segs()[0]?.id ?? null;
  S.editing = null;
  const P = S.part;
  const name = P.display_name || pid;
  crumbs([[S.project.name, "#/"], [name, null]]);
  const metaChips = Object.entries(P.metadata).filter(([, v]) => v && v !== P.source.file_name)
    .map(([k, v]) => `<span title="${esc(k)}">${esc(v)}</span>`).join("");

  view.innerHTML = `
    <div class="pview">
      <section class="pleft">
        <div class="video-wrap" ${SHOW.video ? "" : "hidden"}>
          ${P.has_proxy ? `<video id="video" preload="auto" src="/api/p/${encodeURIComponent(pid)}/media?t=${encodeURIComponent(TOKEN)}"></video>`
                        : `<div class="empty">No playback copy for this file. Run <code>whiscriber transcribe</code> again to create it.</div>`}
        </div>
        <div class="controls">
          <button id="play" title="Play / pause (Space)">▶ Play</button>
          <button id="back3" title="Back 3 seconds (J)">⟲ 3 s</button>
          <span class="clock" id="clock">0:00.0 / ${fmt(P.source.duration_s, 0)}</span>
          <label title="Q = slower, W = normal, E = faster">Speed
            <select id="rate">${[0.5, 0.75, 1, 1.25, 1.5].map((r) => `<option value="${r}" ${r === 1 ? "selected" : ""}>${r}×</option>`).join("")}</select></label>
          <label title="Keep the playing segment in view"><input type="checkbox" id="follow" checked> Follow</label>
          <label title="Repeat the selected segment (R)"><input type="checkbox" id="loop"> Loop segment</label>
        </div>
        <canvas id="timeline" ${SHOW.timeline ? "" : "hidden"} title="Timeline of the whole recording. Click to jump."></canvas>
        <div class="snd-bar">
          <span title="Hide what you don't need. The sound keeps playing when the video is hidden.">Show
            <label><input type="checkbox" id="show-video" ${SHOW.video ? "checked" : ""}> Video</label>
            <label><input type="checkbox" id="show-timeline" ${SHOW.timeline ? "checked" : ""}> Timeline</label></span>
          <span class="sep"></span>
          <label title="A zoomed view of the sound around the playhead, to see exactly where speech starts">Sound
            <select id="snd-mode">${[["off", "off"], ["wave", "waveform"], ["spec", "spectrogram"]].map(([v, l]) => `<option value="${v}" ${SND.mode === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <span id="snd-opts" ${SND.mode === "off" ? "hidden" : ""}>
            <label>Zoom <select id="snd-zoom">${[2, 4, 8].map((z) => `<option value="${z}" ${SND.zoom === z ? "selected" : ""}>${z} s</option>`).join("")}</select></label>
            <label title="Play the sound at each frame when stepping with ← / →"><input type="checkbox" id="snd-scrub" ${SND.scrub ? "checked" : ""}> Hear frames (← →)</label>
          </span>
        </div>
        <canvas id="sound" ${SND.mode === "off" ? "hidden" : ""} title="Sound around the playhead (white line). Green / red = start / end of the selected line. Click to jump."></canvas>
        <div class="panel">
          <div class="row" style="justify-content:space-between"><h3 style="margin:0">Answers <span id="ans-summary" class="muted" style="text-transform:none;letter-spacing:0"></span></h3>
            <div class="row">
              <button id="next-check" title="Jump to the next answer to check (N)">Next to check ▸</button>
              <button id="edit-q" title="Add, remove or reword the questions (codes stay attached)">Edit questions…</button></div></div>
          <p class="muted" style="margin:4px 0 6px;font-size:12px">Select the line with the answer and press the question's number, or <strong>highlight just the answer words</strong> with the mouse and press the number. <strong>Shift + number</strong> does the same for where the question is asked (several lines are fine).
            Yellow = automatic suggestion (press the number or ✓ Accept to confirm it), green = coded manually.</p>
          <label class="muted" style="font-size:12px;display:flex;gap:4px;align-items:center;margin-bottom:4px"><input type="checkbox" id="review-first" ${S.reviewFirst ? "checked" : ""}> Show answers that need checking first</label>
          <div id="ans-list"></div>
        </div>
        ${P.codes.length ? `<div class="panel">
          <div class="row" style="justify-content:space-between"><h3 style="margin:0">Custom codes <span id="cd-summary" class="muted" style="text-transform:none;letter-spacing:0"></span></h3>
            <button id="edit-codes" title="Change the list of codes">Edit list…</button></div>
          <p class="muted" style="margin:4px 0 6px;font-size:12px">Select a line (or highlight words), press <kbd>K</kbd> and the code's number. Click a code on a line to take it off.</p>
          <div id="cd-list"></div>
        </div>` : ""}
        ${P.targets.length ? `<div class="panel">
          <div class="row" style="justify-content:space-between"><h3 style="margin:0">Target words <span id="tw-summary" class="muted" style="text-transform:none;letter-spacing:0"></span></h3>
            <button id="edit-tw" title="Change the list of target words">Edit list…</button></div>
          <p class="muted" style="margin:4px 0 6px;font-size:12px">Every place a target word is said (outlined in the transcript). Click one to jump there.
            Wrongly heard? Correct the line's text (Enter) and the list follows. <kbd>C</kbd> marks the line as checked.</p>
          <div id="tw-list"></div>
        </div>` : ""}
        ${P.show_speakers ? `<div class="panel">
          <h3>Speakers</h3>
          <p class="muted" style="margin:0 0 6px;font-size:12px">Give each detected voice a role. If one person was split into two labels, merge them. To change one line's speaker, click its speaker label.</p>
          <div id="spk-list"></div>
          <button id="add-spk" style="margin-top:8px">+ New speaker label</button>
        </div>` : ""}
      </section>
      <section class="pright ${P.show_speakers ? "" : "nospk"}">
        <div class="tbar">
          <button id="prev-rec" title="Previous recording in the project list">◂</button>
          <h2 id="p-name">${esc(name)}</h2>
          <button id="next-rec" class="primary" title="Next recording that is not marked “Done” yet (in the order of the project list)">Next recording ▸</button>
          <button id="edit-id" title="Set the participant ID for this recording (overrides the metadata file)">✎ ID</button>
          <div class="meta-chips">${metaChips}</div>
          <div class="spacer"></div>
          <label class="muted" title="Questions only: hide everything except the questions and answers; playback skips the parts in between">View
            <select id="view-sel">
              <option value="all" ${S.view === "all" ? "selected" : ""}>Whole recording</option>
              <option value="questions" ${S.view === "questions" ? "selected" : ""}>Questions only</option>
              ${P.targets.length ? `<option value="targets" ${S.view === "targets" ? "selected" : ""}>Target words only</option>` : ""}
              ${P.codes.length ? `<option value="codes" ${S.view === "codes" ? "selected" : ""}>Coded lines only</option>` : ""}
              <option value="check" ${S.view === "check" ? "selected" : ""} title="Answers whose sound starts before their onset (all lines with a ◂ marker if no answers are coded)">Onsets to check</option>
            </select></label>
          <label class="muted" title="Show who is speaking (speaker labels and roles). Optional."><input type="checkbox" id="spk-toggle" ${P.show_speakers ? "checked" : ""}> Speakers</label>
          <label class="muted" ${S.project.review_copy ? "hidden" : ""} title="Main coding, or your own independent coding for reliability (other codes hidden)">Coding
            <select id="coding-sel">
              <option value="" ${!S.coding ? "selected" : ""}>Main</option>
              <option value="me" ${S.coding ? "selected" : ""}>Independent: ${esc(S.state.reviewer)} (blind)</option>
            </select></label>
          <label class="muted">Review
            <select id="review">${Object.entries(REVIEW_LABEL).map(([k, [l]]) => `<option value="${k}" ${P.transcript.review_status === k ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <button id="check-chip" class="check-chip" hidden title="Lines whose sound starts before their start (◂ marker). Click, or press U, to go to the next one."></button>
          <button id="add-line" title="Add a new line at the video position and type what is said (Insert)">+ Line</button>
          <button id="missing" title="Speech without a line in the transcript? Listen again with Whisper or type the line yourself (I)">+ Missing speech…</button>
          <button id="undo" title="Undo last change (Ctrl+Z)">↶ Undo</button>
          <button id="help-btn" title="Keyboard shortcuts">⌨ Shortcuts</button>
        </div>
        ${S.coding ? `<div class="blind-banner">Independent (blind) coding as <strong>${esc(S.coding)}</strong>: the main coding and automatic suggestions are hidden,
          and your codes are saved separately for the reliability check. Switch “Coding” back to <em>Main</em> when done.</div>` : ""}
        <div id="segments" class="segments" tabindex="-1"></div>
      </section>
    </div>`;

  video = $("#video");
  renderAnswers();
  renderTargets();
  renderSpeakers();
  renderSegments();
  bindParticipantControls();
  if (video) {
    const playLabel = (text) => { const b = $("#play"); if (b) b.textContent = text; };  // gone after leaving the recording
    video.addEventListener("play", () => playLabel("❚❚ Pause"));
    video.addEventListener("pause", () => playLabel("▶ Play"));
    // Backup for the animation loop, which browsers stop when the window is hidden/minimised.
    video.addEventListener("timeupdate", onTick);
    video.addEventListener("seeked", onTick);
  }
  const tick = () => {
    onTick();
    rafId = requestAnimationFrame(tick);
  };
  rafId = requestAnimationFrame(tick);
  setSave(null, "");
  if ((S.view === "targets" && !P.targets.length) || (S.view === "codes" && !P.codes.length)) S.view = "all";
  if (S.view !== "all") setView(S.view);  // keep the chosen view when moving between recordings
}

// Previous recording, or the next one still to review (not marked "Done"), in the project list order.
function gotoRecording(dir) {
  const list = (S.project?.participants || []).filter((r) => r.transcribed === "done");
  const i = list.findIndex((r) => r.id === S.part.id);
  let target = null;
  if (dir < 0) target = list[i - 1];
  else {
    for (let k = 1; k < list.length && !target; k++) {
      const r = list[(i + k) % list.length];
      if (r.review_status !== "done") target = r;
    }
  }
  if (!target) return toast(dir < 0 ? "This is the first recording." : "All other recordings are marked Done.");
  if (dir > 0 && list.indexOf(target) < i) toast("Back to the start of the list.");
  location.hash = `#/p/${encodeURIComponent(target.id)}`;
}

function bindParticipantControls() {
  $("#play").onclick = togglePlay;
  bindSoundControls();
  $("#back3").onclick = () => skip(-3);
  $("#rate").onchange = (e) => video && (video.playbackRate = +e.target.value);
  $("#follow").onchange = (e) => (S.follow = e.target.checked);
  $("#loop").onchange = (e) => (S.loop = e.target.checked);
  $("#undo").onclick = () => op("undo");
  $("#prev-rec").onclick = () => gotoRecording(-1);
  $("#next-rec").onclick = () => gotoRecording(1);
  $("#missing").onclick = () => dlgMissing();
  $("#add-line").onclick = newLine;
  $("#check-chip").onclick = nextOnsetToCheck;
  $("#help-btn").onclick = () => $("#help").showModal();
  $("#review").onchange = (e) => op("set_review_status", { status: e.target.value });
  if ($("#add-spk")) $("#add-spk").onclick = () => op("add_speaker");
  $("#spk-toggle").onchange = async (e) => {
    try { await api("/review-settings", { show_speakers: e.target.checked }); } catch (err) { return toast(err.message, true); }
    renderParticipant(S.part.id);
  };
  $("#view-sel").onchange = (e) => setView(e.target.value);
  $("#edit-q").onclick = () => { S.returnTo = location.hash; location.hash = "#/questions"; };
  $("#next-check").onclick = nextToReview;
  if ($("#edit-tw")) $("#edit-tw").onclick = () => dlgTargets(() => renderParticipant(S.part.id));
  if ($("#edit-codes")) $("#edit-codes").onclick = () => dlgCodes(() => renderParticipant(S.part.id));
  $("#coding-sel").onchange = (e) => {
    S.coding = e.target.value ? S.state.reviewer : null;
    renderParticipant(S.part.id);
  };
  $("#review-first").onchange = (e) => { S.reviewFirst = e.target.checked; renderAnswers(); };
  $("#edit-id").onclick = async () => {
    const v = await ask("Participant ID", `The ID for this recording (${S.part.source.file_name}). Leave empty to use the metadata file or the file name.`,
      { input: true, value: S.part.participant_id || "" });
    if (v === null) return;
    await op("set_participant_id", { value: v });
    $("#p-name").textContent = S.part.display_name;
    crumbs([[S.project.name, "#/"], [S.part.display_name, null]]);
  };
  $("#segments").addEventListener("wheel", () => (lastUserScroll = Date.now()), { passive: true });
  $("#segments").addEventListener("click", onSegmentsClick);
  $("#segments").addEventListener("dblclick", (e) => {
    const el = e.target.closest(".seg");
    if (el && !e.target.closest("button, textarea, input")) startEdit(el.dataset.id);
  });
  const tl = $("#timeline");
  tl.onclick = (e) => {
    const r = tl.getBoundingClientRect();
    const t = ((e.clientX - r.left) / r.width) * S.part.source.duration_s;
    seek(t);
    const i = findSegIndex(t);
    if (i >= 0) select(segs()[i].id, false);
  };
}

// ---------------------------------------------------------------- player
function togglePlay() {
  if (!video) return;
  S.stopAt = null;
  video.paused ? video.play() : video.pause();
}
function skip(d) { if (video) video.currentTime = Math.max(0, video.currentTime + d); }
// Step one video frame (pauses first). Audio-only files step 0.04 s.
function stepFrame(dir) {
  if (!video) return;
  if (!video.paused) video.pause();
  S.stopAt = null;
  const fps = S.part.source.video?.fps || 25;
  video.currentTime = Math.max(0, Math.min(video.duration || Infinity, video.currentTime + dir / fps));
  scrubAt(video.currentTime);
}
function seek(t) { if (video) video.currentTime = Math.max(0, t); }
function setRate(r) {
  if (!video) return;
  video.playbackRate = r;
  $("#rate").value = String(r);
  toast(`Speed ${r}×`);
}
function stepRate(dir) {
  const rates = [0.5, 0.75, 1, 1.25, 1.5];
  const i = rates.indexOf(video?.playbackRate ?? 1);
  setRate(rates[Math.min(rates.length - 1, Math.max(0, (i < 0 ? 2 : i) + dir))]);
}
function playRange(start, end) {
  if (!video) return;
  video.currentTime = start;
  S.stopAt = end;
  video.play();
}

function findSegIndex(t) {
  const a = segs();
  let lo = 0, hi = a.length - 1, best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (a[mid].start <= t) { best = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return best >= 0 && t <= a[best].end + 0.05 ? best : -1;
}

function onTick() {
  if (!video) return drawTimeline(0);
  const t = video.currentTime;
  if (S.stopAt != null && t >= S.stopAt) { video.pause(); S.stopAt = null; }
  // Questions only: skip the parts between question-and-answer stretches
  if (S.view !== "all" && S.ranges.length && !video.paused && S.stopAt == null && !S.loop && !inRanges(t, t)) {
    const next = S.ranges.find(([a]) => a > t);
    if (next) video.currentTime = next[0];
    else video.pause();
  }
  if (S.loop && !video.paused && S.selected) {
    const s = segById(S.selected);
    if (s && (t >= s.end || t < s.start - 0.5)) video.currentTime = s.start;
  }
  $("#clock").textContent = `${fmt(t, 2)} / ${fmt(S.part.source.duration_s, 0)}`;
  const i = findSegIndex(t);
  if (i !== curSegIdx) {
    // While playing, the selection follows the audio (not while typing or looping a segment).
    if (i >= 0 && !video.paused && !S.editing && !S.loop && segs()[i].id !== S.selected) {
      const old = S.selected;
      S.selected = segs()[i].id;
      refreshSeg(old);
      refreshSeg(S.selected);
    }
    $$(".seg.playing").forEach((el) => el.classList.remove("playing"));
    curSegIdx = i;
    if (i >= 0) {
      const el = $(`.seg[data-id="${segs()[i].id}"]`);
      if (el) {
        el.classList.add("playing");
        if (S.follow && !video.paused && !S.editing && Date.now() - lastUserScroll > 3000) el.scrollIntoView({ block: "center", behavior: "smooth" });
      }
    }
  }
  // current word
  let wEl = null;
  if (i >= 0) {
    const s = segs()[i];
    const k = s.words.findIndex((w) => w.start != null && w.start <= t && t < (w.end ?? w.start + 0.3));
    if (k >= 0) wEl = $(`.seg[data-id="${s.id}"] .w[data-k="${k}"]`);
  }
  if (wEl !== curWordEl) {
    curWordEl?.classList.remove("cur");
    wEl?.classList.add("cur");
    curWordEl = wEl;
  }
  drawTimeline(t);
  drawSound(t);
}

function drawTimeline(t) {
  const c = $("#timeline");
  if (!c || !S.part || c.hidden) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const dur = S.part.source.duration_s || 1;
  const lanes = S.part.show_speakers ? [...activeSpeakers(), null] : [null];
  const laneH = Math.max(4, Math.min(12, (h - 8) / lanes.length - 2));
  const x = (s) => (s / dur) * w;
  const styles = getComputedStyle(document.documentElement);
  if (S.view !== "all") {  // shade the stretches this view shows
    g.fillStyle = styles.getPropertyValue("--accent-soft");
    for (const [a, b] of S.ranges) g.fillRect(x(a), 0, Math.max(2, x(b) - x(a)), h);
  }
  g.fillStyle = styles.getPropertyValue("--accent");  // target words: ticks along the top
  for (const hit of S.part.target_hits || []) g.fillRect(x(hit.start), 0, Math.max(2, x(hit.end) - x(hit.start)), 3);
  segs().forEach((s) => {
    let li = S.part.show_speakers ? lanes.indexOf(s.speaker ?? null) : 0;
    if (li < 0) li = lanes.length - 1;
    g.fillStyle = S.part.show_speakers ? speakerColor(s.speaker) : styles.getPropertyValue("--muted");
    g.globalAlpha = s.id === S.selected ? 1 : 0.75;
    g.fillRect(x(s.start), 4 + li * (laneH + 2), Math.max(1.5, x(s.end) - x(s.start)), laneH);
    if (s.id === S.selected) {
      g.strokeStyle = styles.getPropertyValue("--text");
      g.lineWidth = 1.5;
      g.strokeRect(x(s.start) - 1, 3 + li * (laneH + 2), Math.max(3, x(s.end) - x(s.start)) + 2, laneH + 2);
    }
  });
  g.globalAlpha = 1;
  // answers: a strip along the bottom (green = confirmed, yellow = suggested)
  for (const a of Object.values(S.part.answers || {})) {
    if (a.outcome !== "answered" || a.start == null) continue;
    g.fillStyle = styles.getPropertyValue(a.status === "human_confirmed" ? "--ok" : "--warn");
    g.fillRect(x(a.start), h - 5, Math.max(3, x(a.end ?? a.start) - x(a.start)), 4);
  }
  g.fillStyle = styles.getPropertyValue("--bad");
  g.fillRect(x(t) - 1, 0, 2, h);
}

// ---------------------------------------------------------------- sound view
// A zoomed window around the playhead (waveform or spectrogram), like the audio track in a
// video editor, so the exact start of a sound can be seen; stepping frames plays that bit.
const SR = 16000, CHUNK = 8, FFT = 512, HOP = 128, MAX_HZ = 6000;
const SND = {
  mode: pref("snd-mode", "off"),
  zoom: 4, scrub: true, pid: null, chunks: new Map(), loading: new Set(), top: null, ctx: null, src: null, last: "",
  here: pref("snd-here", "0") === "1",  // decode in the window
};
const SHOW = { video: pref("show-video", "1") === "1", timeline: pref("show-timeline", "1") === "1" };
function sndReset(pid) {
  if (SND.pid === pid) return;
  SND.pid = pid; SND.chunks.clear(); SND.loading.clear(); SND.top = null; SND.last = "";
}

// The whole sound of the playback copy, decoded by the window itself (16 kHz mono). Used when the
// computer has no ffmpeg (a review-only computer): slower to start, then the same picture.
let sndWhole = null;  // { pid, promise -> Float32Array }
function sndDecodeHere(pid) {
  if (sndWhole?.pid === pid) return sndWhole.promise;
  const promise = (async () => {
    const r = await fetch(`/api/p/${encodeURIComponent(pid)}/media?t=${encodeURIComponent(TOKEN)}`);
    if (!r.ok) throw new Error("this recording has no playback copy");
    const ac = new AudioContext();
    let decoded;
    try { decoded = await ac.decodeAudioData(await r.arrayBuffer()); } finally { ac.close(); }
    const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * SR)), SR);
    const src = off.createBufferSource();
    src.buffer = decoded;
    src.connect(off.destination);
    src.start();
    return (await off.startRendering()).getChannelData(0);
  })();
  sndWhole = { pid, promise };
  promise.catch(() => { if (sndWhole?.promise === promise) sndWhole = null; });
  return promise;
}

async function sndLoad(k) {
  if (SND.chunks.has(k) || SND.loading.has(k) || k < 0 || k * CHUNK > S.part.source.duration_s) return;
  const pid = SND.pid;
  SND.loading.add(k);
  try {
    let pcm = null;
    if (!SND.here) {
      try {
        const r = await fetch(`/api/p/${encodeURIComponent(pid)}/pcm?start=${k * CHUNK}&end=${(k + 1) * CHUNK}`, { headers: { "X-Token": TOKEN } });
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
        pcm = Float32Array.from(new Int16Array(await r.arrayBuffer()), (v) => v / 32768);
      } catch {
        SND.here = true;  // no ffmpeg on this computer: decode in the window from now on
        toast("Preparing the sound view (a few seconds for a long recording)…");
      }
    }
    if (SND.here) pcm = (await sndDecodeHere(pid)).slice(k * CHUNK * SR, (k + 1) * CHUNK * SR);
    if (SND.pid !== pid) return;
    SND.chunks.set(k, { pcm, spec: spectrogram(pcm) });
    if (SND.chunks.size > 12) SND.chunks.delete(SND.chunks.keys().next().value);
    SND.last = "";
  } catch (e) {
    toast(`Sound view: ${e.message}`, true);
    SND.mode = "off";
    if ($("#snd-mode")) { $("#snd-mode").value = "off"; $("#sound").hidden = true; }
  } finally { SND.loading.delete(k); }
}

let fftTables = null;
function fftMag(re, im) {  // in-place radix-2 FFT of length FFT
  const n = re.length;
  if (!fftTables) {
    const rev = new Uint16Array(n), bits = Math.log2(n);
    for (let i = 0; i < n; i++) { let r = 0; for (let b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b); rev[i] = r; }
    const cos = new Float32Array(n / 2), sin = new Float32Array(n / 2);
    for (let i = 0; i < n / 2; i++) { cos[i] = Math.cos((2 * Math.PI * i) / n); sin[i] = -Math.sin((2 * Math.PI * i) / n); }
    const win = Float32Array.from({ length: n }, (_, i) => 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (n - 1)));
    fftTables = { rev, cos, sin, win };
  }
  const { rev, cos, sin } = fftTables;
  for (let i = 0; i < n; i++) { const j = rev[i]; if (j > i) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; } }
  for (let size = 2; size <= n; size *= 2) {
    const half = size / 2, step = n / size;
    for (let s = 0; s < n; s += size) {
      for (let k = 0; k < half; k++) {
        const c = cos[k * step], si = sin[k * step], a = s + k, b = a + half;
        const tr = re[b] * c - im[b] * si, ti = re[b] * si + im[b] * c;
        re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
      }
    }
  }
}

// Colours from quiet (dark) to loud (bright).
const SPEC_STOPS = [[12, 12, 30], [60, 20, 110], [170, 40, 110], [240, 120, 40], [252, 250, 160]];
function specColor(v) {
  const x = Math.max(0, Math.min(0.9999, v)) * (SPEC_STOPS.length - 1), i = Math.floor(x), f = x - i;
  const a = SPEC_STOPS[i], b = SPEC_STOPS[i + 1];
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
}

function spectrogram(pcm) {
  const frames = Math.max(1, Math.floor(pcm.length / HOP));
  const bins = Math.round((MAX_HZ / SR) * FFT);
  const db = new Float32Array(frames * bins);
  const re = new Float32Array(FFT), im = new Float32Array(FFT);
  if (!fftTables) fftMag(new Float32Array(FFT), new Float32Array(FFT));
  for (let f = 0; f < frames; f++) {
    const off = f * HOP - FFT / 2;  // frame centred on its time
    for (let i = 0; i < FFT; i++) { const s = pcm[off + i]; re[i] = (s === undefined ? 0 : s) * fftTables.win[i]; im[i] = 0; }
    fftMag(re, im);
    for (let b = 0; b < bins; b++) db[f * bins + b] = 10 * Math.log10(re[b] * re[b] + im[b] * im[b] + 1e-10);
  }
  if (SND.top == null) {  // brightness: set from the first piece loaded for this recording
    const sorted = Float32Array.from(db).sort();
    SND.top = sorted[Math.floor(sorted.length * 0.995)];
  }
  const range = 70, cv = document.createElement("canvas");
  cv.width = frames; cv.height = bins;
  const img = cv.getContext("2d").createImageData(frames, bins);
  for (let f = 0; f < frames; f++) {
    for (let b = 0; b < bins; b++) {
      const [r, g, bl] = specColor((db[f * bins + b] - (SND.top - range)) / range);
      const p = ((bins - 1 - b) * frames + f) * 4;  // low frequencies at the bottom
      img.data[p] = r; img.data[p + 1] = g; img.data[p + 2] = bl; img.data[p + 3] = 255;
    }
  }
  cv.getContext("2d").putImageData(img, 0, 0);
  return cv;
}

function drawSound(t) {
  const c = $("#sound");
  if (!c || SND.mode === "off" || !S.part) return;
  const w = c.clientWidth, h = c.clientHeight;
  const key = `${t.toFixed(3)}|${w}|${SND.mode}|${SND.zoom}|${S.selected}|${SND.chunks.size}|${S.part.transcript.segments.length}`;
  if (key === SND.last) return;
  SND.last = key;
  const dpr = window.devicePixelRatio || 1;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  const styles = getComputedStyle(document.documentElement);
  const css = (v) => styles.getPropertyValue(v).trim();
  const t0 = t - SND.zoom / 2, t1 = t + SND.zoom / 2;
  const X = (s) => ((s - t0) / SND.zoom) * w;
  const labelH = 14, top = labelH, H = h - labelH - 12;  // word labels above, time ticks below
  g.fillStyle = SND.mode === "spec" ? "#0c0c1e" : css("--panel");
  g.fillRect(0, 0, w, h);
  let missing = false;
  for (let k = Math.floor(Math.max(0, t0) / CHUNK); k * CHUNK < t1; k++) {
    const ch = SND.chunks.get(k);
    if (!ch) { missing = true; sndLoad(k); continue; }
    const a = Math.max(t0, k * CHUNK), b = Math.min(t1, (k + 1) * CHUNK);
    if (b <= a) continue;
    if (SND.mode === "spec") {
      const fps = SR / HOP;
      g.imageSmoothingEnabled = true;
      g.drawImage(ch.spec, (a - k * CHUNK) * fps, 0, (b - a) * fps, ch.spec.height, X(a), top, X(b) - X(a), H);
    } else {
      g.fillStyle = css("--accent");
      const mid = top + H / 2;
      for (let px = Math.floor(X(a)); px < X(b); px++) {
        const s0 = Math.floor((t0 + (px / w) * SND.zoom - k * CHUNK) * SR), s1 = Math.floor((t0 + ((px + 1) / w) * SND.zoom - k * CHUNK) * SR);
        let lo = 0, hi = 0;
        for (let i = Math.max(0, s0); i < Math.min(ch.pcm.length, Math.max(s1, s0 + 1)); i++) { const v = ch.pcm[i]; if (v < lo) lo = v; if (v > hi) hi = v; }
        g.fillRect(px, mid - hi * (H / 2), 1, Math.max(1, (hi - lo) * (H / 2)));
      }
    }
  }
  if (missing) { g.fillStyle = css("--muted"); g.font = "12px sans-serif"; g.fillText("Loading sound…", 8, top + 16); }
  // lines and words in view
  g.font = "11px sans-serif";
  g.textBaseline = "top";
  for (const s of segs()) {
    if (s.end < t0 || s.start > t1) continue;
    const sel = s.id === S.selected;
    for (const wd of s.words) {
      if (wd.start == null || wd.end < t0 || wd.start > t1) continue;
      g.fillStyle = sel ? css("--text") : css("--muted");
      g.fillText(wd.text, X(wd.start) + 2, 1);
      g.fillStyle = sel ? "rgba(122,162,247,0.55)" : "rgba(150,150,150,0.35)";
      g.fillRect(X(wd.start), top, 1, H);
    }
    if (sel) {  // selected line: start (onset) green, end (offset) red
      g.fillStyle = css("--ok"); g.fillRect(X(s.start) - 1, 0, 2, h - 12);
      g.fillStyle = css("--bad"); g.fillRect(X(s.end) - 1, 0, 2, h - 12);
    }
  }
  // time ticks below
  g.fillStyle = css("--muted");
  g.textBaseline = "alphabetic";
  const tick = SND.zoom <= 2 ? 0.25 : SND.zoom <= 4 ? 0.5 : 1;
  for (let s = Math.ceil(t0 / tick) * tick; s <= t1; s += tick) {
    if (s < 0) continue;
    g.fillRect(X(s), h - 12, 1, 4);
    g.fillText(fmt(s, 2), X(s) + 2, h - 1);
  }
  // playhead
  g.fillStyle = "#fff";
  g.fillRect(X(t) - 1, 0, 2, h - 12);
}

// Play a short piece of sound at time t (frame stepping): what you would hear at that frame.
function scrubAt(t) {
  if (SND.mode === "off" || !SND.scrub) return;
  const k = Math.floor(t / CHUNK), ch = SND.chunks.get(k);
  if (!ch) return sndLoad(k);
  try {
    SND.ctx = SND.ctx || new AudioContext({ sampleRate: SR });
    const len = Math.floor(0.12 * SR), i0 = Math.floor((t - k * CHUNK) * SR);
    const buf = SND.ctx.createBuffer(1, len, SR), out = buf.getChannelData(0);
    const fade = Math.floor(0.008 * SR);
    for (let i = 0; i < len; i++) {
      const v = ch.pcm[i0 + i] ?? 0;
      out[i] = v * Math.min(1, i / fade, (len - i) / fade);
    }
    if (SND.src) try { SND.src.stop(); } catch {}
    SND.src = SND.ctx.createBufferSource();
    SND.src.buffer = buf;
    SND.src.connect(SND.ctx.destination);
    SND.src.start();
  } catch {}
}

function bindSoundControls() {
  const c = $("#sound");
  const toggle = (what, el) => (e) => {
    SHOW[what] = e.target.checked;
    setPref(`show-${what}`, SHOW[what] ? "1" : "0");
    el.hidden = !SHOW[what];
  };
  $("#show-video").onchange = toggle("video", $(".video-wrap"));
  $("#show-timeline").onchange = toggle("timeline", $("#timeline"));
  $("#snd-mode").onchange = (e) => {
    SND.mode = e.target.value;
    setPref("snd-mode", SND.mode);
    c.hidden = SND.mode === "off";
    $("#snd-opts").hidden = SND.mode === "off";
    SND.last = "";
    drawSound(video?.currentTime || 0);
  };
  $("#snd-zoom").onchange = (e) => { SND.zoom = +e.target.value; SND.last = ""; };
  $("#snd-scrub").onchange = (e) => (SND.scrub = e.target.checked);
  c.onclick = (e) => {
    const r = c.getBoundingClientRect();
    const t = (video?.currentTime || 0) + ((e.clientX - r.left) / r.width - 0.5) * SND.zoom;
    seek(t);
    scrubAt(Math.max(0, t));
  };
}

// ---------------------------------------------------------------- transcript rendering
function segHTML(s) {
  const ix = answerIndex(), tix = targetIndex();
  const mine = tagIndex()[s.id] || [];  // custom codes on this line
  const chips = mine.map((t) => `<button class="tagchip" style="--c:${t.color}" data-act="untag" data-code="${esc(t.code)}"${t.i0 != null ? ` data-i0="${t.i0}" data-i1="${t.i1}"` : ""}
      title="${esc(`${t.label}${t.i0 != null ? `: “${t.text}”` : " (whole line)"}. Click to take it off.`)}">${esc(t.label)}</button>`).join("");
  const lineTag = mine.find((t) => t.i0 == null);
  const here = ix.bySeg[s.id] || [];  // answers touching this line
  const wordAns = (k) => here.find((h) => h.range && k >= h.range[0] && k <= h.range[1]);
  const words = s.words.length
    ? s.words.map((w, k) => {
        const h = wordAns(k);
        const qw = (ix.askedWords[s.id] || []).find((x) => k >= x.range[0] && k <= x.range[1]);
        const tw = (tix[s.id] || []).find((x) => k >= x.range[0] && k <= x.range[1]);
        const tg = mine.find((x) => x.i0 != null && k >= x.i0 && k <= x.i1);
        const low = w.score != null && w.score < LOW_SCORE && s.status !== "human_confirmed";
        const cls = `w${w.score == null ? " est" : ""}${low ? " lowc" : ""}${h ? (h.ok ? " ans-ok" : " ans-sugg") : ""}${qw ? " q-w" : ""}${tw ? " tw" : ""}${tg ? " tg" : ""}`;
        const title = tw && !h ? `Target word: ${tw.target}` : h ? `${h.label} ${h.ok ? "answer" : "suggested answer"}` : qw ? `${qw.label} question` : w.score == null ? "Timing estimated after editing" : low ? `The transcription was less sure here (confidence ${w.score.toFixed(2)}). Worth a listen.` : "";
        return `<span class="${cls}" data-k="${k}"${tg ? ` style="--c:${tg.color}"` : ""}${title || tg ? ` title="${esc(title || `Code: ${tg.label}`)}"` : ""}>${esc(w.text)}</span>`;
      }).join(" ")
    : esc(s.text);
  const statusIcon = s.status === "human_confirmed" ? `<span title="Checked by a person">✓</span>` : "";
  const whole = here.filter((h) => !h.range);
  const lineCls = whole.some((h) => h.ok) ? " coded" : whole.length ? " suggested" : "";
  const asked = (ix.asked[s.id] || []).map((x) => `<span class="asked${x.manual ? " manual" : ""}" title="${x.manual
    ? `Marked manually: ${x.label} is asked here.${x.key ? ` Shift+${x.key} on this line removes it.` : ""}`
    : `Found automatically: ${x.label} is asked here.${x.key ? ` Shift+${x.key} on this line accepts it; on another line it replaces it.` : ""}`}">${x.label} asked${x.manual ? " ✓" : "?"}</span>`).join("");
  const tags = here.map((h) => `<button class="qtag${h.ok ? "" : " sugg"}" data-act="code" data-q="${esc(h.qid)}"
      title="${esc(h.ok ? `Answer to ${h.label}: ${h.text}` : `Suggested answer to ${h.label} (confidence ${h.conf ?? "?"}). Press ${h.key} to accept.`)}">${esc(h.label)}${h.ok ? "" : "?"}</button>`).join("");
  const hint = !hasLead(s) ? onsetHint(s) : null;
  const fine = hint != null
    ? `<button class="lead fine" data-act="use-hint" title="The sound of this line starts ${Math.round((s.start - hint) * 1000)} ms before its start, at ${fmt(hint, 3)}. Listen (← → step frames), then press S to start the line there, or A to set your own start.">◂${Math.round((s.start - hint) * 1000)}ms</button>` : "";
  const lead = hasLead(s)
    ? `<button class="lead" data-act="use-lead" title="Sound (e.g. humming, 'mmm') starts ${(s.start - s.vocal_onset).toFixed(1)} s earlier, at ${fmt(s.vocal_onset, 2)}. Press S to start the segment there.">◂${(s.start - s.vocal_onset).toFixed(1)}</button>` : "";
  return `<div class="seg${s.id === S.selected ? " selected" : ""}${lineCls}${lineTag ? " tagged" : ""}${segVisible(s) ? "" : " hidden-seg"}" data-id="${s.id}"${lineTag ? ` style="--c:${lineTag.color}"` : ""}>
    <div class="seg-meta">
      <button class="time" data-act="seek" title="Jump to ${fmt(s.start)}">${fmt(s.start)}</button>${lead}${fine}
      <button class="spk${s.speaker ? "" : " none"}" data-act="spk" style="--c:${speakerColor(s.speaker)}" title="Change speaker">${esc(speakerLabel(s.speaker))}</button>
    </div>
    <div class="seg-text">${asked}${words}</div>
    <div class="seg-side">${tags}${chips}${statusIcon}</div>
    ${s.id === S.selected ? toolsHTML(s) : ""}
  </div>`;
}

// ---------------------------------------------------------------- "Questions only" view
// Time ranges from each question's start to its answer (a little margin around them).
// Needs the question positions found by "Find answers" (or coded answers).
function questionRanges() {
  const out = [];
  for (const a of Object.values(S.part.answers || {})) {
    // question not located automatically (coded by hand before "Find answers"): show the 10 s before the answer
    const start = a.question_start ?? (a.start == null ? null : a.start - 10);
    if (start == null) continue;
    const end = Math.max(a.end ?? 0, a.question_end ?? 0, start);
    out.push([Math.max(0, start - 1.5), end + 3]);
  }
  out.sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const r of out) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1] + 1) last[1] = Math.max(last[1], r[1]);
    else merged.push([...r]);
  }
  return merged;
}
// "Target words only" view: each occurrence with a few seconds around it.
function targetRanges() {
  return mergeRanges((S.part.target_hits || []).map((h) => [Math.max(0, h.start - 2), h.end + 2]));
}
function mergeRanges(out) {
  out.sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const r of out) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1] + 1) last[1] = Math.max(last[1], r[1]);
    else merged.push([...r]);
  }
  return merged;
}
function codeRanges() {
  return mergeRanges((S.part.tags || []).filter((t) => t.start != null).map((t) => [Math.max(0, t.start - 2), (t.end ?? t.start) + 2]));
}
function viewRanges() { return S.view === "targets" ? targetRanges() : S.view === "codes" ? codeRanges() : S.view === "check" ? checkRanges() : questionRanges(); }

// ---------------------------------------------------------------- custom codes
function codes() { return S.part.codes || []; }
function codeInfo(id) {
  const i = codes().findIndex((c) => c.id === id);
  return { label: i >= 0 ? codes()[i].label : id, color: COLORS[(i >= 0 ? i : 7) % COLORS.length], known: i >= 0 };
}
// Which codes are on which lines (rebuilt when the participant data changes).
let _tagIx = null, _tagIxFor = null;
function tagIndex() {
  if (_tagIxFor === S.part) return _tagIx;
  _tagIx = {};
  for (const t of S.part.tags || []) (_tagIx[t.seg] ||= []).push({ ...t, ...codeInfo(t.code) });
  _tagIxFor = S.part;
  return _tagIx;
}
let tagMenu = null;  // { segId, refs } while the code menu is open
function openTagMenu(segId) {
  closeMenu();
  if (!codes().length) return toast("This project has no custom codes yet. Add them with Edit → Custom codes…", true);
  const refs = selectedWordRefs();  // highlighted words (taken now: opening the menu may clear the highlight)
  if (S.selected !== segId) select(segId, false);
  const here = tagIndex()[segId] || [];
  menuEl = document.createElement("div");
  menuEl.className = "menu";
  menuEl.innerHTML = `<div class="muted" style="padding:4px 10px;font-size:12px">${refs.length ? "Code the highlighted words as" : "Code this line as"}</div>`
    + codes().map((c, i) => `<button data-code="${esc(c.id)}" title="${esc(c.description)}">${i < 9 ? `<kbd>${i + 1}</kbd>` : ""}
        <span class="swatch" style="background:${codeInfo(c.id).color}"></span><strong>${esc(c.label)}</strong>
        <span class="muted qtext">${esc(c.description)}</span>${!refs.length && here.some((t) => t.code === c.id && t.i0 == null) ? " ✓" : ""}</button>`).join("");
  placeMenu($(`.seg[data-id="${segId}"] [data-act="tag"]`) || $(`.seg[data-id="${segId}"]`));
  tagMenu = { segId, refs };
  $$("button[data-code]", menuEl).forEach((b) => (b.onclick = () => applyTag(b.dataset.code)));
}
function applyTag(code) {
  const m = tagMenu;
  closeMenu();
  if (!m) return;
  window.getSelection()?.removeAllRanges();
  return op("tag", m.refs.length ? { code, refs: m.refs } : { code, seg_id: m.segId });
}
function renderCodes() {
  const box = $("#cd-list");
  if (!box) return;
  const tags = (S.part.tags || []).slice().sort((a, b) => (a.start ?? 0) - (b.start ?? 0));
  const n = {};
  for (const t of tags) n[t.code] = (n[t.code] || 0) + 1;
  $("#cd-summary").textContent = codes().map((c) => `${c.label} ${n[c.id] || 0}`).join(" · ");
  box.innerHTML = tags.length ? tags.map((t, i) => {
    const c = codeInfo(t.code);
    return `<button class="cd-row" data-i="${i}" title="${esc(segById(t.seg)?.text || "")}">
      <span class="tw-t">${fmt(t.start, 3)}</span><span class="tagchip" style="--c:${c.color}">${esc(c.label)}</span>
      <span class="muted">${esc(t.text)}</span></button>`;
  }).join("") : `<p class="muted" style="margin:0">Nothing coded in this recording yet.</p>`;
  $$(".cd-row", box).forEach((b) => (b.onclick = () => {
    const t = tags[+b.dataset.i];
    seek(t.start ?? 0);
    if (segById(t.seg)) select(t.seg);
  }));
}
function inRanges(t0, t1) { return S.ranges.some(([a, b]) => t1 >= a && t0 <= b); }
function segVisible(s) { return S.view === "all" || !S.ranges.length || inRanges(s.start, s.end); }

// Which words of which lines are target words (rebuilt when the participant data changes).
let _twIx = null, _twIxFor = null;
function targetIndex() {
  if (_twIxFor === S.part) return _twIx;
  _twIx = {};
  for (const h of S.part.target_hits || []) for (const r of h.refs) (_twIx[r.seg] ||= []).push({ range: [r.i0, r.i1], target: h.category ? `${h.target} (${h.category})` : h.target });
  _twIxFor = S.part;
  return _twIx;
}

function setView(v) {
  S.view = v;
  S.ranges = viewRanges();
  if (v === "questions" && !S.ranges.length) {
    toast("Run “Find answers” (project page, step 5) or code some answers first; then this view shows only the questions and answers.", true);
  }
  if (v === "targets" && !S.ranges.length) toast("None of the target words occurs in this recording.", true);
  if (v === "codes" && !S.ranges.length) toast("Nothing is coded in this recording yet.", true);
  if (v === "check" && !S.ranges.length) toast("No onsets left to check in this recording.");
  renderSegments(false);
  drawTimeline(video?.currentTime || 0);
  if (v !== "all" && S.ranges.length && video) {
    const first = segs().find((s) => segVisible(s));
    seek(S.ranges[0][0]);
    if (first) select(first.id);
  }
}

// Which answers touch which lines (rebuilt when the participant data changes).
let _ansIx = null, _ansIxFor = null;
function answerIndex() {
  if (_ansIxFor === S.part) return _ansIx;
  const qs = questions();
  const bySeg = {}, asked = {}, askedWords = {};
  for (const [qid, a] of Object.entries(S.part.answers || {})) {
    const i = qs.findIndex((q) => q.id === qid);
    const label = i >= 0 ? qLabel(i) : qid;
    const base = { qid, i, label, key: i >= 0 ? qKey(i) : "", ok: a.status === "human_confirmed",
                   conf: a.confidence, text: a.text };
    if (a.outcome === "answered") {
      if (a.words && a.words.length) for (const w of a.words) (bySeg[w.seg] ||= []).push({ ...base, range: [w.i0, w.i1] });
      else for (const sid of a.segment_ids) (bySeg[sid] ||= []).push({ ...base, range: null });
    }
    const manual = a.question_source === "human";
    for (const sid of a.question_segment_ids || []) if (!(asked[sid] || []).some((x) => x.label === label)) (asked[sid] ||= []).push({ label, manual, key: i >= 0 ? qKey(i) : "" });
    for (const r of a.question_words || []) (askedWords[r.seg] ||= []).push({ label, range: [r.i0, r.i1] });
  }
  _ansIx = { bySeg, asked, askedWords };
  _ansIxFor = S.part;
  return _ansIx;
}

// Vocal-onset suggestions shorter than this are ordinary onset imprecision, not worth a marker.
const LEAD_MIN_S = 0.5;
function hasLead(s) { return s.vocal_onset != null && s.vocal_onset <= s.start - LEAD_MIN_S; }
// Words below this alignment confidence are underlined as "less sure" (a hint only).
const LOW_SCORE = 0.5;
// The sound of a line starts a little before its aligned start: an onset worth checking.
function onsetHint(s) { const h = S.part.onset_hints?.[s.id]; return h != null && h < s.start - 0.001 ? h : null; }
function onsetToCheck(s) { return hasLead(s) || onsetHint(s) != null; }
// What to check first: the onsets that end up in the data. With coded answers in the recording
// these are the lines where an answer starts; without any, every line with a marker.
function onsetQueue() {
  const starts = new Set();
  for (const a of Object.values(S.part.answers || {})) {
    if (a.outcome !== "answered") continue;
    const w = a.words?.[0];
    if (w ? w.i0 === 0 : a.segment_ids?.length) starts.add(w ? w.seg : a.segment_ids[0]);
  }
  const all = segs().filter(onsetToCheck);
  return { list: starts.size ? all.filter((s) => starts.has(s.id)) : all, answers: starts.size > 0, all: all.length };
}
function checkRanges() { return mergeRanges(onsetQueue().list.map((s) => [Math.max(0, s.start - 1.5), s.end + 0.5])); }
function nextOnsetToCheck() {
  const { list, answers, all } = onsetQueue();
  if (!list.length) return toast(answers && all ? "No answer onsets left to check. (Other lines still have ◂ markers.)" : "No onsets to check in this recording.");
  const cur = segById(S.selected);
  const n = list.find((s) => !cur || s.start > cur.start + 0.001) || list[0];
  select(n.id);
  seek(Math.max(0, (onsetHint(n) ?? n.vocal_onset ?? n.start) - 0.4));
  toast(`${list.length} ${answers ? "answer " : ""}onset${list.length === 1 ? "" : "s"} to check. S accepts the suggestion, A sets the start at the video position.`);
}
function useOnsetSuggestion(s) {
  if (s.vocal_onset != null && s.vocal_onset < s.start - 0.1) return op("use_vocal_onset", { seg_id: s.id });
  const h = onsetHint(s);
  if (h != null) return op("set_times", { seg_id: s.id, start: h });
  toast("The sound of this line starts where the line starts: nothing to suggest.");
}
function renderCheckChip() {
  const el = $("#check-chip");
  if (!el) return;
  const { list, answers } = onsetQueue();
  const n = list.length;
  el.hidden = !n;
  el.textContent = `${n} ${answers ? "answer " : ""}onset${n === 1 ? "" : "s"} to check`;
}

// ---------------------------------------------------------------- answer coding helpers
// Column number = position in the question list (1..9, 0 = 10th); the stable id (Q1, Q7...) is stored.
function questions() { return S.part.questions || []; }
function qKey(i) { return i < 9 ? String(i + 1) : i === 9 ? "0" : ""; }
function qLabel(i) { return `Q${i + 1}`; }
function codedQuestion(segId, qid = null) {
  const qs = questions();
  for (const [id, a] of Object.entries(S.part.answers || {})) {
    if ((qid === null || id === qid) && a.segment_ids.includes(segId)) {
      const i = qs.findIndex((q) => q.id === id);
      return i >= 0 ? { q: qs[i], i, key: qKey(i), label: qLabel(i), a } : { q: { text: `removed question ${id}` }, i: -1, key: "", label: id, a };
    }
  }
  return null;
}

// Words the user highlighted with the mouse in the transcript -> [{seg, i0, i1}]
function selectedWordRefs() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !$("#segments")?.contains(sel.anchorNode)) return [];
  const bySeg = {};
  for (const el of $$("#segments .w")) {
    if (!sel.containsNode(el, true)) continue;
    const sid = el.closest(".seg").dataset.id, k = +el.dataset.k;
    const r = (bySeg[sid] ||= { seg: sid, i0: k, i1: k });
    r.i0 = Math.min(r.i0, k); r.i1 = Math.max(r.i1, k);
  }
  return Object.values(bySeg);
}

// Review queue: not coded / not found first, then suggestions by rising confidence.
function reviewQueue() {
  const A = S.part.answers || {};
  return questions().map((q, i) => ({ q, i, a: A[q.id] }))
    .filter((x) => !x.a || x.a.status !== "human_confirmed")
    .sort((x, y) => (x.a ? (x.a.confidence ?? 0.5) : -1) - (y.a ? (y.a.confidence ?? 0.5) : -1) || x.i - y.i);
}

function jumpToAnswer(qid) {
  const a = (S.part.answers || {})[qid];
  if (!a) return false;
  const sid = a.segment_ids[0] || (a.question_segment_ids || []).slice(-1)[0];
  const t = a.start ?? a.question_end ?? a.question_start;
  if (t != null) seek(t);
  if (sid && segById(sid)) select(sid);
  return true;
}

function nextToReview() {
  const q = reviewQueue();
  if (!q.length) return toast("Nothing left to check. All answers are coded manually.");
  const cur = S._reviewing;
  const idx = q.findIndex((x) => x.q.id === cur);
  const next = q[(idx + 1) % q.length];
  S._reviewing = next.q.id;
  jumpToAnswer(next.q.id);
  const a = next.a;
  toast(`${qLabel(next.i)}: ${a ? (a.outcome === "answered" ? `suggested “${a.text}” (confidence ${a.confidence ?? "?"}). Press ${qKey(next.i)} to accept or code other words.` : `suggested: ${OUTCOME_LABEL[a.outcome]}.`) : "not coded yet."}`);
}

// ---------------------------------------------------------------- missing speech
// The stretch to work on: the gap between lines around the video position (editable in the dialog).
function missingRange() {
  const t = video?.currentTime ?? segById(S.selected)?.end ?? 0;
  const dur = S.part.source.duration_s;
  const a = segs();
  const prev = [...a].reverse().find((x) => x.start <= t);
  const next = a.find((x) => x.start > t);
  let from = prev && t > prev.end ? Math.max(prev.end, t - 8) : t;
  let to = Math.min(next ? next.start : dur, from + 12);
  if (to - from < 1.5) { from = Math.max(0, t - 1); to = Math.min(dur, t + 4); }
  return [Math.round(from * 1000) / 1000, Math.round(to * 1000) / 1000];
}

function dlgMissing(listenNow = false) {
  if (!S.part) return;
  if (video && !video.paused) video.pause();
  const [from, to] = missingRange();
  const spkOpts = S.part.show_speakers
    ? `<label>Speaker <select id="ms-spk"><option value="">(none)</option>${activeSpeakers()
        .map((k) => `<option value="${esc(k)}">${esc(speakerLabel(k))}</option>`).join("")}</select></label>` : "";
  const dlg = modal(`<div class="form">
    <h2>Missing speech</h2>
    <p class="muted" style="margin-top:0">Something was said here but has no line in the transcript (for example a quiet answer).
      Check the stretch, then let Whisper <strong>listen again</strong> to just this part, or <strong>type the line yourself</strong>.</p>
    <div class="row ms-range">
      <label>From <input class="time-in" id="ms-from" value="${fmt(from, 3)}" title="${TIME_HINT}"></label>
      <button id="ms-from-now" title="Set to the video position">⇤ now</button>
      <label>To <input class="time-in" id="ms-to" value="${fmt(to, 3)}" title="${TIME_HINT}"></label>
      <button id="ms-to-now" title="Set to the video position">now ⇥</button>
      <button id="ms-play">▶ Play this stretch</button>
    </div>
    <h3>Listen again</h3>
    <div class="row"><button id="ms-listen" class="primary">🎧 Listen again (Whisper)</button>
      <span class="muted" style="font-size:12px">Whisper hears the whole stretch, including quiet speech. Takes about 10–30 seconds.</span></div>
    <div id="ms-results"></div>
    <h3>Or type it yourself</h3>
    <div class="row"><input id="ms-text" placeholder="What was said, e.g.  First place." style="flex:1">${spkOpts}
      <button id="ms-add">Add line</button></div>
    <div class="actions"><button id="ms-close">Close</button></div></div>`);
  const range = () => {
    const r = [parseTime($("#ms-from").value), parseTime($("#ms-to").value)];
    if (r.some(isNaN)) { toast(`Write the times as ${TIME_HINT}`, true); throw new Error("bad time"); }
    return r;
  };
  const now = () => fmt(video?.currentTime ?? 0, 3);
  $("#ms-from-now").onclick = () => ($("#ms-from").value = now());
  $("#ms-to-now").onclick = () => ($("#ms-to").value = now());
  $("#ms-play").onclick = () => { const [a, b] = range(); playRange(a, b); };
  $("#ms-close").onclick = () => dlg.close();
  const add = async (items) => {
    dlg.close();
    await op("add_segments", { items });
    const first = segs().find((x) => Math.abs(x.start - items[0].start) < 0.01 && x.text === items[0].text.trim().replace(/\s+/g, " "));
    if (first) { select(first.id); seek(first.start); }
    toast(items.length === 1 ? "Line added. Code it with a number key if it is an answer." : `${items.length} lines added.`);
  };
  const addTyped = () => {
    const text = $("#ms-text").value.trim();
    if (!text) { $("#ms-text").focus(); return toast("Type what was said first.", true); }
    const [a, b] = range();
    add([{ start: a, end: b > a ? b : a + 1, text, speaker: $("#ms-spk")?.value || null }]);
  };
  $("#ms-add").onclick = addTyped;
  $("#ms-text").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); addTyped(); } };
  $("#ms-listen").onclick = async () => {
    const [a, b] = range();
    const box = $("#ms-results");
    const done = busyButton($("#ms-listen"), "Listening…");
    box.innerHTML = `<div class="loading small"><div class="spinner"></div><span>Listening to ${fmt(a)}–${fmt(b)}…</span></div>`;
    try {
      const r = await api(`/p/${encodeURIComponent(S.part.id)}/listen`, { start: a, end: b });
      if (!r.lines.length) {
        box.innerHTML = `<p class="muted">Whisper heard no speech here. If you can hear it, type it below.</p>`;
        $("#ms-text").focus();
        return;
      }
      box.innerHTML = `<p class="muted" style="margin:6px 0">Whisper heard (tick the lines to add; you can still edit them afterwards):</p>
        ${r.lines.map((l, i) => `<label class="ms-line${l.duplicate ? " dup" : ""}"><input type="checkbox" data-i="${i}" ${l.duplicate ? "" : "checked"}>
          <span class="muted">${fmt(l.start, 2)}</span> <span>${esc(l.text)}</span>${l.duplicate ? ` <span class="badge">already in the transcript</span>` : ""}</label>`).join("")}
        <div class="row" style="margin-top:6px"><button id="ms-add-heard" class="primary">Add ticked lines</button></div>`;
      $("#ms-add-heard").onclick = () => {
        const items = $$("input[data-i]", box).filter((c) => c.checked).map((c) => {
          const l = r.lines[+c.dataset.i];
          return { start: l.start, end: l.end, text: l.text, words: l.words, speaker: $("#ms-spk")?.value || null };
        });
        if (!items.length) return toast("Tick at least one line.", true);
        add(items);
      };
    } catch (e) {
      box.innerHTML = "";
      toast(e.message, true);
    } finally { done(); }
  };
  if (listenNow) $("#ms-listen").click();
  else $("#ms-text").focus();
}

function toolsHTML(s) {
  if (S.editing === s.id) {
    return `<div class="seg-tools">
      <button data-act="save" class="primary" title="Enter">Save</button>
      <button data-act="cancel" title="Esc">Cancel</button>
      <button data-act="split" title="${IS_MAC ? "⌥ S" : "Alt+S"}">Split at cursor</button>
      <span class="muted">Enter save · Esc cancel · Tab next · ${IS_MAC ? "⌥ Space" : "Ctrl+Space"} play</span>
    </div>`;
  }
  return `<div class="seg-tools">
    <button data-act="edit" title="Enter">Edit</button>
    <button data-act="confirm" title="C">✓ Correct</button>
    <button data-act="code" title="Mark as the answer to a question (number keys)">Answer to…</button>
    <button data-act="code-q" title="Mark that a question is asked on this line (Shift + number). A question can have several lines.">Question…</button>
    ${codes().length ? `<button data-act="tag" title="Put one of your custom codes on this line, or on the words you highlighted (K)">Code…</button>` : ""}
    ${hasLead(s) ? `<button data-act="use-lead" title="S">◂ Start at vocal sound</button>` : ""}
    <button data-act="play-seg" title="Play this segment">▶ Segment</button>
    <button data-act="merge" title="Z">Merge with next</button>
    <span class="sep"></span>
    <label>Start <input class="time-in" data-field="start" value="${fmt(s.start, 3)}" title="${TIME_HINT}"></label>
    <button data-act="start-here" title="A: set start (onset) to the video position">⇤ now</button>
    <label>End <input class="time-in" data-field="end" value="${fmt(s.end, 3)}" title="${TIME_HINT}"></label>
    <button data-act="end-here" title="D: set end (offset) to the video position">now ⇥</button>
    <span class="sep"></span>
    <button data-act="delete" class="danger" title="Delete">Delete</button>
  </div>`;
}

function renderSegments(keepScroll = true) {
  const box = $("#segments");
  const top = box.scrollTop;
  box.innerHTML = segs().length ? segs().map(segHTML).join("")
    : `<div class="empty">No lines yet. Play the recording, pause where someone starts to speak, and press <kbd>Insert</kbd> (or <strong>+ Line</strong>) to type what is said.</div>`;
  if (keepScroll) box.scrollTop = top;
  curSegIdx = -1;
  curWordEl = null;
  bindTimeInputs(box);
  if (S.editing) {
    const el = $(`.seg[data-id="${S.editing}"] .seg-text`);
    const s = segById(S.editing);
    if (el && s) {
      el.innerHTML = `<textarea spellcheck="true">${esc(s.text)}</textarea>`;
      const ta = $("textarea", el);
      ta.style.height = ta.scrollHeight + 4 + "px";
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }
  }
}

function bindTimeInputs(root) {
  $$(".seg-tools input[data-field]", root).forEach((inp) => {
    inp.onchange = () => {
      const v = parseTime(inp.value);
      if (isNaN(v)) return toast(`Write the time as ${TIME_HINT}`, true);
      op("set_times", { seg_id: S.selected, [inp.dataset.field]: v });
    };
    inp.onkeydown = (e) => { if (e.key === "Enter") inp.blur(); };
  });
}

// Re-draw a single segment (cheap; used when the selection follows playback).
function refreshSeg(id) {
  const el = id && $(`.seg[data-id="${id}"]`);
  const s = id && segById(id);
  if (!el || !s) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = segHTML(s);
  const fresh = tmp.firstElementChild;
  if (el.classList.contains("playing")) fresh.classList.add("playing");
  el.replaceWith(fresh);
  if (curWordEl && !document.contains(curWordEl)) curWordEl = null;
  bindTimeInputs(fresh);
}

function select(id, scroll = true) {
  if (S.editing && S.editing !== id) S.editing = null;
  S.selected = id;
  renderSegments();
  if (scroll) $(`.seg[data-id="${id}"]`)?.scrollIntoView({ block: "nearest" });
}

function onSegmentsClick(e) {
  const segEl = e.target.closest(".seg");
  if (!segEl) return;
  // the user is highlighting words (to code them with a number key): don't jump or re-draw
  if (!window.getSelection().isCollapsed && !e.target.closest("button")) return;
  if (e.target.closest('[data-act="tag"]') && !window.getSelection().isCollapsed) return openTagMenu(segEl.dataset.id);
  const id = segEl.dataset.id;
  const s = segById(id);
  const act = e.target.closest("[data-act]")?.dataset.act;
  const word = e.target.closest(".w");
  if (e.target.closest("textarea, input")) return;
  if (act === "spk") return openSpeakerMenu(e.target.closest("button"), id);
  if (act === "code") return openCodeMenu(e.target.closest("button"), id);
  if (act === "code-q") return openCodeMenu(e.target.closest("button"), id, true);
  if (act === "tag") return openTagMenu(id);
  if (act === "untag") {
    const b = e.target.closest("button");
    return op("tag", b.dataset.i0 != null ? { code: b.dataset.code, refs: [{ seg: id, i0: +b.dataset.i0, i1: +b.dataset.i1 }], remove: true }
                                           : { code: b.dataset.code, seg_id: id, remove: true });
  }
  if (act === "use-lead") return op("use_vocal_onset", { seg_id: id });
  if (act === "use-hint") return useOnsetSuggestion(s);
  if (act === "save") return saveEdit();
  if (act === "cancel") { S.editing = null; return renderSegments(); }
  if (act === "split") return splitAtCursor();
  if (act === "edit") return startEdit(id);
  if (act === "confirm") return op("confirm", { seg_id: id });
  if (act === "merge") return op("merge_with_next", { seg_id: id });
  if (act === "delete") return deleteSeg(id);
  if (act === "start-here") return op("set_times", { seg_id: id, start: video?.currentTime });
  if (act === "end-here") return op("set_times", { seg_id: id, end: video?.currentTime });
  if (act === "play-seg") return playRange(s.start, s.end);
  if (word) {
    const w = s.words[+word.dataset.k];
    seek(w?.start ?? s.start);
  } else if (act === "seek" || !e.target.closest("button")) {
    seek(s.start);
  }
  if (S.selected !== id) select(id, false);
}

// ---------------------------------------------------------------- editing
// A new line typed by hand, at the video position. Nothing is saved until it has text.
function newLine() {
  if (!S.part || S.editing) return;
  if ($("#new-line")) return $("#new-line textarea").focus();
  if (video && !video.paused) video.pause();
  const t = Math.round((video?.currentTime ?? segById(S.selected)?.end ?? 0) * 1000) / 1000;
  const next = segs().filter((s) => s.start > t + 0.05).sort((a, b) => a.start - b.start)[0];
  const prev = segs().filter((s) => s.start <= t).sort((a, b) => b.start - a.start)[0];
  const end = next ? Math.min(t + 2, Math.max(next.start, t + 0.3)) : t + 2;  // up to the next line, 2 s at most
  const html = `<div class="seg selected new-line" id="new-line">
    <div class="seg-meta"><span class="muted">new</span></div>
    <div class="seg-text"><textarea spellcheck="true" rows="2" placeholder="Type what is said here. Enter adds the line, Esc cancels."></textarea>
      <div class="seg-tools" style="grid-column:auto">
        <label>Start <input class="time-in" id="nl-start" value="${fmt(t, 3)}" title="${TIME_HINT}"></label>
        <label>End <input class="time-in" id="nl-end" value="${fmt(end, 3)}" title="${TIME_HINT}"></label>
        <button id="nl-play" title="Play from start to end">▶</button>
        <button id="nl-save" class="primary">Add line</button><button id="nl-cancel">Cancel</button>
        <span class="muted">You can adjust the times afterwards (A / D).</span></div></div>
  </div>`;
  const box = $("#segments");
  const anchor = prev && $(`.seg[data-id="${prev.id}"]`);
  if (anchor) anchor.insertAdjacentHTML("afterend", html);
  else { $(".empty", box)?.remove(); box.insertAdjacentHTML("afterbegin", html); }
  const el = $("#new-line"), ta = $("textarea", el);
  const times = () => {
    const r = [parseTime($("#nl-start").value), parseTime($("#nl-end").value)];
    if (r.some(isNaN)) { toast(`Write the times as ${TIME_HINT}`, true); return null; }
    return r;
  };
  const cancel = () => { el.remove(); if (!segs().length) renderSegments(); };
  const save = async () => {
    const text = ta.value.trim(), r = times();
    if (!r) return;
    if (!text) { ta.focus(); return toast("Type what is said first (or press Esc to cancel).", true); }
    const [a, b] = r;
    await op("add_segments", { items: [{ start: a, end: b > a ? b : a + 1, text, speaker: null }] });
    const made = segs().find((x) => Math.abs(x.start - a) < 0.01 && x.text === text.replace(/\s+/g, " "));
    if (made) select(made.id);
  };
  ta.onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); }
    else if (e.key === "Escape") { e.preventDefault(); cancel(); }
    else if (e.key === " " && e.ctrlKey) { e.preventDefault(); togglePlay(); }
  };
  $("#nl-save").onclick = save;
  $("#nl-cancel").onclick = cancel;
  $("#nl-play").onclick = () => { const r = times(); if (r) playRange(r[0], r[1]); };
  el.scrollIntoView({ block: "center" });
  ta.focus();
}

function startEdit(id) {
  S.selected = id;
  S.editing = id;
  renderSegments();
}

async function saveEdit(then) {
  const ta = $(".seg textarea");
  if (!ta || !S.editing) return;
  const id = S.editing, text = ta.value;
  S.editing = null;
  const s = segById(id);
  if (text.trim() === s.text.trim()) {
    renderSegments();
  } else {
    await op("edit_text", { seg_id: id, text });
  }
  if (then) then();
}

async function splitAtCursor() {
  const ta = $(".seg textarea");
  if (!ta) return;
  const id = S.editing, pos = ta.selectionStart, text = ta.value;
  S.editing = null;
  if (text.trim() !== segById(id).text.trim()) {
    toast("Save your text change first (Enter), then split.", true);
    S.editing = id;
    return;
  }
  await op("split", { seg_id: id, char_offset: pos });
}

async function deleteSeg(id) {
  const s = segById(id);
  const ok = await ask("Delete this segment?", `“${s.text}” will be removed from the edited transcript (the original stays in raw_transcript.json, and Undo brings it back).`, { okLabel: "Delete", danger: true });
  if (ok) {
    const i = segIndex(id);
    await op("delete", { seg_id: id });
    const next = segs()[Math.min(i, segs().length - 1)];
    if (next) select(next.id);
  }
}

let busy = false;
async function op(name, args = {}) {
  if (busy) return;
  busy = true;
  setSave("saving");
  try {
    const res = await api(`/p/${encodeURIComponent(S.part.id)}/op`, { op: name, coding: S.coding || null, ...args });
    S.part = res;
    const row = S.project?.participants?.find((r) => r.id === res.id);  // keep "Next recording" up to date
    if (row) row.review_status = res.transcript.review_status;
    S.ranges = viewRanges();
    if (name === "split" && S.selected) {
      // keep selection on the first half
    }
    if (!segById(S.selected)) S.selected = segs()[0]?.id ?? null;
    if (name === "undo") toast(res.result ? `Undone: ${res.result.replaceAll("_", " ")}` : "Nothing to undo");
    if (name === "code_question") {
      const i = questions().findIndex((q) => q.id === args.qid);
      const a = S.part.answers?.[args.qid];
      const n = (a?.question_segment_ids || []).length;
      toast(a?.question_source === "human" && n
        ? `${qLabel(i)} is asked on ${n} line${n > 1 ? "s" : ""}, from ${fmt(a.question_start, 3)} to ${fmt(a.question_end, 3)}.`
        : `${qLabel(i)}: location removed.`);
    }
    if (["code_answer", "code_words", "confirm_answer"].includes(name)) {
      const i = questions().findIndex((q) => q.id === args.qid);
      const a = (S.part.answers || {})[args.qid];
      toast(!a ? "Code removed"
        : name === "confirm_answer" || res.result && a.status === "human_confirmed"
          ? `${qLabel(i)} ✓ ${a.outcome === "answered" ? `“${a.text}”` : OUTCOME_LABEL[a.outcome]}` : `${qLabel(i)} updated`);
    }
    renderAnswers();
    renderTargets();
    renderSpeakers();
    renderSegments();
    $("#review").value = S.part.transcript.review_status;
    setSave("ok");
  } catch (e) {
    setSave("err");
    toast(e.message, true);
  } finally {
    busy = false;
  }
}

// ---------------------------------------------------------------- speakers
function renderSpeakers() {
  const box = $("#spk-list");
  if (!box) return;  // speakers switched off (View → Speakers)
  const active = activeSpeakers();
  const roles = S.part.roles;
  const rows = Object.keys(S.part.speakers).sort().map((name) => {
    const info = S.part.speakers[name];
    const color = speakerColor(name);
    if (info.merged_into) {
      return `<div class="spk-row merged" data-spk="${name}">
        <span class="swatch" style="background:${color}"></span><span class="num"></span>
        <span class="name">${name}</span>
        <div class="ctrls">merged into ${esc(speakerLabel(info.merged_into))} (${info.merged_into})</div></div>`;
    }
    const num = active.indexOf(name) + 1;
    const roleOpts = [`<option value="">— choose role —</option>`, ...roles.map((r) => `<option ${info.role === r ? "selected" : ""}>${esc(r)}</option>`),
      `<option value="__custom">Other role…</option>`].join("");
    const mergeOpts = [`<option value="">Merge into…</option>`, ...active.filter((a) => a !== name).map((a) => `<option value="${a}">${esc(speakerLabel(a))} (${a})</option>`)].join("");
    return `<div class="spk-row" data-spk="${name}">
      <span class="swatch" style="background:${color}"></span>
      <span class="num"></span>
      <span class="name">${name}</span>
      <div class="ctrls">
        <select data-act="role" title="Role">${roleOpts}</select>
        <button data-act="sample" ${info.sample ? "" : "disabled"} title="Play a short sample of this voice">▶ Sample</button>
        <select data-act="merge" title="This voice is the same person as…">${mergeOpts}</select>
      </div>
      <span class="stats">${info.segment_count} seg · ${fmtDur(info.speech_seconds)}</span>
    </div>`;
  }).join("");
  box.innerHTML = rows || `<p class="muted">No speakers detected.</p>`;
  $$(".spk-row", box).forEach((row) => {
    const name = row.dataset.spk;
    const role = $('[data-act="role"]', row);
    if (role) role.onchange = async () => {
      let v = role.value;
      if (v === "__custom") {
        v = await ask("New role", "Name of the role (added to this project's role list):", { input: true });
        if (!v) return renderSpeakers();
        await api("/roles", { role: v });
        S.part.roles.includes(v) || S.part.roles.push(v);
      }
      op("set_role", { speaker: name, role: v || null });
    };
    const sample = $('[data-act="sample"]', row);
    if (sample) sample.onclick = () => {
      const [a, b] = S.part.speakers[name].sample;
      playRange(a, b);
    };
    const merge = $('[data-act="merge"]', row);
    if (merge) merge.onchange = async () => {
      const target = merge.value;
      if (!target) return;
      const ok = await ask("Merge speakers?", `All segments of ${speakerLabel(name)} (${name}) will be relabelled as ${speakerLabel(target)} (${target}). Undo can reverse this.`, { okLabel: "Merge" });
      if (ok) op("merge_speakers", { source: name, target });
      else merge.value = "";
    };
  });
}

let menuEl = null;
function closeMenu() {
  menuEl?.remove(); menuEl = null; tagMenu = null;
  if (typeof openMenuName !== "undefined" && openMenuName) { openMenuName = null; $$("#menubar .open").forEach((b) => b.classList.remove("open")); }
}
document.addEventListener("mousedown", (e) => { if (menuEl && !menuEl.contains(e.target)) closeMenu(); });

function openSpeakerMenu(anchor, segId) {
  closeMenu();
  if (S.selected !== segId) select(segId, false);
  anchor = $(`.seg[data-id="${segId}"] .spk`) || anchor;
  const active = activeSpeakers();
  menuEl = document.createElement("div");
  menuEl.className = "menu";
  menuEl.innerHTML = active.map((a) => `<button data-spk="${a}"><span class="swatch" style="background:${speakerColor(a)}"></span>${esc(speakerLabel(a))} <span class="muted">${a}</span></button>`).join("")
    + `<button data-spk=""><span class="swatch" style="border:1px dashed var(--muted)"></span>No speaker</button>`;
  document.body.appendChild(menuEl);
  const r = (anchor || $(`.seg[data-id="${segId}"] .spk`)).getBoundingClientRect();
  menuEl.style.left = `${r.left}px`;
  menuEl.style.top = `${Math.min(r.bottom + 4, window.innerHeight - menuEl.offsetHeight - 8)}px`;
  $$("button", menuEl).forEach((b) => (b.onclick = () => {
    closeMenu();
    op("set_segment_speaker", { seg_id: segId, speaker: b.dataset.spk || null });
  }));
}

function placeMenu(anchor) {
  document.body.appendChild(menuEl);
  const r = anchor.getBoundingClientRect();
  menuEl.style.left = `${Math.min(r.left, window.innerWidth - menuEl.offsetWidth - 8)}px`;
  menuEl.style.top = `${Math.min(r.bottom + 4, window.innerHeight - menuEl.offsetHeight - 8)}px`;
}

function openCodeMenu(anchor, segId, asQuestion = false) {
  closeMenu();
  if (S.selected !== segId) select(segId, false);
  const cur = codedQuestion(segId);
  const qs = questions();
  const isHere = (q) => asQuestion
    ? (S.part.answers?.[q.id]?.question_segment_ids || []).includes(segId) && S.part.answers[q.id].question_source === "human"
    : cur && cur.q.id === q.id;
  anchor = $(`.seg[data-id="${segId}"] [data-act="${asQuestion ? "code-q" : "code"}"]`) || $(`.seg[data-id="${segId}"]`);
  menuEl = document.createElement("div");
  menuEl.className = "menu";
  menuEl.innerHTML = (qs.length
    ? qs.map((q, i) => `<button data-q="${esc(q.id)}" title="${esc(q.text)}">${qKey(i) ? `<kbd>${asQuestion ? "⇧" : ""}${qKey(i)}</kbd>` : ""} <strong>${qLabel(i)}</strong>
        <span class="muted qtext">${esc(q.text)}</span>${isHere(q) ? " ✓" : ""}</button>`).join("")
    : `<div class="muted" style="padding:6px 10px">No questions yet.</div>`)
    + `<button data-act="edit-q" style="border-top:1px solid var(--line)">Edit questions…</button>`;
  placeMenu(anchor);
  $$("button[data-q]", menuEl).forEach((b) => (b.onclick = () => { closeMenu(); op(asQuestion ? "code_question" : "code_answer", { seg_id: segId, qid: b.dataset.q }); }));
  $('[data-act="edit-q"]', menuEl).onclick = () => { closeMenu(); S.returnTo = location.hash; location.hash = "#/questions"; };
}

function codeByKey(k) {
  const i = k === "0" ? 9 : +k - 1;
  const q = questions()[i];
  if (!q) return toast(questions().length ? `There is no question ${i + 1}.` : "Add the questions first (Edit questions… in the Answers panel).", true);
  const refs = selectedWordRefs();
  if (refs.length) {  // words highlighted with the mouse -> exactly these words are the answer
    window.getSelection().removeAllRanges();
    return op("code_words", { qid: q.id, refs });
  }
  if (S.selected) op("code_answer", { seg_id: S.selected, qid: q.id });
}

// Shift + number: this line (or the highlighted words) is where that question is asked.
function codeQuestionByKey(k) {
  const i = k === "0" ? 9 : +k - 1;
  const q = questions()[i];
  if (!q) return toast(questions().length ? `There is no question ${i + 1}.` : "Add the questions first (Edit questions… in the Answers panel).", true);
  const refs = selectedWordRefs();
  if (refs.length) {
    window.getSelection().removeAllRanges();
    return op("code_question", { qid: q.id, refs });
  }
  if (S.selected) op("code_question", { seg_id: S.selected, qid: q.id });
}

// Same rule as the export: points per category, or for "no answer" / "not asked".
// The project's answer categories (columns of the questions table), then "other".
function categories() {
  const sc = S.part?.scoring || {};
  return [...(sc.categories || []).map((c) => ({ id: c.id, label: c.label, score: c.score })),
    { id: "other", label: sc.other_label || "Other", score: sc.other }];
}
function catLabel(id) { return categories().find((c) => c.id === id)?.label ?? id; }
function scoreOf(a) {
  const sc = S.part.scoring || {};
  if (!a) return null;
  if (a.outcome === "no_answer") return sc.no_answer ?? null;
  if (a.outcome === "not_asked") return sc.not_asked ?? null;
  return a.category ? (categories().find((c) => c.id === a.category)?.score ?? null) : null;
}

// ---------------------------------------------------------------- answers panel
const OUTCOME_LABEL = { answered: "Answered", no_answer: "No answer", not_asked: "Not asked" };

function renderAnswers() {
  const box = $("#ans-list");
  if (!box) return;
  const qs = questions();
  const A = S.part.answers || {};
  if (!qs.length) {
    box.innerHTML = `<p class="muted" style="margin:0">No questions yet. Add them to code answers with the number keys.</p>`;
    return;
  }
  const orphan = Object.keys(A).filter((id) => !qs.some((q) => q.id === id));
  let order = qs.map((q, i) => ({ q, i }));
  if (S.reviewFirst) {
    const rank = new Map(reviewQueue().map((x, k) => [x.q.id, k]));
    order.sort((x, y) => (rank.has(x.q.id) ? rank.get(x.q.id) : 999) - (rank.has(y.q.id) ? rank.get(y.q.id) : 999) || x.i - y.i);
  }
  const nCheck = reviewQueue().length;
  $("#ans-summary").textContent = nCheck ? `${nCheck} to check` : qs.length ? "all coded manually ✓" : "";
  box.innerHTML = order.map(({ q, i }) => {
    const a = A[q.id];
    const ok = a && a.status === "human_confirmed";
    const val = a ? (a.outcome === "answered" ? esc(a.text || "") : `<span class="badge">${OUTCOME_LABEL[a.outcome]}</span>`) : `<span class="muted">not coded</span>`;
    const conf = a && !ok ? `<span class="conf" title="${esc(a.note || `automatic (${(a.source || "").replace("llm:", "")})`)}">? ${a.confidence != null ? Math.round(a.confidence * 100) + "%" : ""}</span>` : "";
    const lat = ok && a.outcome === "answered" && a.start != null && a.question_end != null
      ? `<span class="muted" title="Response latency: answer onset minus end of the question">${(a.start - a.question_end).toFixed(2)} s</span>` : "";
    const aSeg = a && a.outcome === "answered" ? segById(a.words?.[0]?.seg || a.segment_ids?.[0]) : null;
    const onsetQ = aSeg && (a.words?.[0]?.i0 ?? 0) === 0 && onsetToCheck(aSeg)
      ? `<button class="onset-q" data-act="jump-onset" title="The sound of this answer starts before its onset (◂ marker on the line). Check it: S accepts the suggestion.">onset?</button>` : "";
    const pts = scoreOf(a);
    const ptsHTML = pts != null ? `<span class="pts" title="Score (set on the Questions & answers page)">${pts} pt</span>` : "";
    return `<div class="ans-row${ok ? " done" : a ? " sugg" : ""}" data-q="${esc(q.id)}">
      <kbd title="Select a line (or highlight words) and press ${qKey(i)}">${qKey(i) || "·"}</kbd>
      <div class="ans-main"><div class="ans-q" title="${esc(q.text)}"><strong>${qLabel(i)}${q.label ? ` · ${esc(q.label)}` : ""}</strong> ${esc(q.text)}</div>
        <div class="ans-a">${a && a.question_start != null ? `<button class="linkish q-start" data-act="jump-q" title="Start of the question (${a.question_source === "human" ? "marked manually" : "found automatically"}). Click to jump there.">Q ${fmt(a.question_start, 3)}${a.question_source === "human" ? " ✓" : ""}</button> · ` : `<span class="muted" title="Not located. Select the line where it is asked and press Shift+${qKey(i) || "number"}.">Q –</span> · `}${a ? `<button class="linkish" data-act="jump" title="Start of the answer. Click to jump there.">${a.outcome === "answered" && a.start != null ? `A ${fmt(a.start, 3)}` : fmt(a.start ?? a.question_end ?? a.question_start, 3)}</button> ` : ""}${conf} ${val} ${lat} ${ptsHTML} ${onsetQ}</div></div>
      <div class="ans-ctrl">
        ${a && !ok ? `<button data-act="accept" class="accept" title="Accept the suggestion as it is">✓ Accept</button>` : ""}
        ${a && a.outcome === "answered" ? `<select data-act="category" class="cat-sel cat-${a.category || "none"}"
            title="Answer category. 'auto' is suggested from the question's expected answers; choose one to decide yourself.">
          <option value="" ${a.category_source !== "human" ? "selected" : ""}>${a.category && a.category_source !== "human" ? `auto: ${esc(catLabel(a.category))}` : "auto: ?"}</option>
          ${categories().map((c) => `<option value="${esc(c.id)}" ${a.category_source === "human" && a.category === c.id ? "selected" : ""}>${esc(c.label)}</option>`).join("")}
        </select>` : ""}
        <select data-act="outcome" title="Answered / asked but no answer / question not asked">
          <option value="" ${!a ? "selected" : ""}>—</option>
          <option value="answered" ${a?.outcome === "answered" ? "selected" : ""} disabled>Answered</option>
          <option value="no_answer" ${a?.outcome === "no_answer" ? "selected" : ""}>No answer</option>
          <option value="not_asked" ${a?.outcome === "not_asked" ? "selected" : ""}>Not asked</option>
        </select>
      </div>
    </div>`;
  }).join("") + (orphan.length ? `<p class="muted" style="font-size:12px">Codes for removed questions: ${orphan.map(esc).join(", ")}</p>` : "");
  $$(".ans-row", box).forEach((row) => {
    const qid = row.dataset.q;
    const jump = $('[data-act="jump"]', row);
    if (jump) jump.onclick = () => { S._reviewing = qid; jumpToAnswer(qid); };
    const jo = $('[data-act="jump-onset"]', row);
    if (jo) jo.onclick = () => { const a = S.part.answers[qid]; const sid = a.words?.[0]?.seg || a.segment_ids?.[0]; const sg = segById(sid); if (sg) { select(sid); seek(Math.max(0, (onsetHint(sg) ?? sg.vocal_onset ?? sg.start) - 0.4)); } };
    const jq = $('[data-act="jump-q"]', row);
    if (jq) jq.onclick = () => { const a = S.part.answers[qid]; seek(a.question_start); const sid = (a.question_segment_ids || [])[0]; if (sid && segById(sid)) select(sid); };
    const acc = $('[data-act="accept"]', row);
    if (acc) acc.onclick = () => op("confirm_answer", { qid });
    $('[data-act="outcome"]', row).onchange = (e) => op("set_outcome", { qid, outcome: e.target.value });
    const cat = $('[data-act="category"]', row);
    if (cat) cat.onchange = (e) => op("set_category", { qid, category: e.target.value });
  });
}

// ---------------------------------------------------------------- target words panel
function renderTargets() {
  renderCodes();
  renderCheckChip();
  const box = $("#tw-list");
  if (!box) return;
  const hits = S.part.target_hits || [];
  const n = {};
  for (const h of hits) n[h.target_id] = (n[h.target_id] || 0) + 1;
  const tgs = S.part.targets || [];
  const cats = [...new Set(tgs.map((t) => t.category).filter(Boolean))];  // with categories: counts per category
  $("#tw-summary").textContent = cats.length
    ? [...cats, ...(tgs.some((t) => !t.category) ? [""] : [])].map((c) => `${c || "other"} ${tgs.filter((t) => t.category === c).reduce((a, t) => a + (n[t.id] || 0), 0)}`).join(" · ")
    : tgs.map((t) => `${t.text} ${n[t.id] || 0}`).join(" · ");
  box.innerHTML = hits.length ? hits.map((h, i) => {
    const line = segById(h.seg);
    const checked = line?.status === "human_confirmed";
    return `<button class="tw-row${checked ? " done" : ""}" data-i="${i}" title="${esc(line?.text || "")}${h.timing === "word" ? "" : h.timing === "estimated" ? "\n(time estimated: the text was edited)" : "\n(time of the whole line: this word has no time of its own)"}">
      <span class="tw-t">${fmt(h.start, 3)}</span><strong>${esc(h.target)}</strong>
      <span class="muted">${h.category ? `${esc(h.category)} · ` : ""}${esc(h.matched)}${h.timing === "word" ? "" : " ~"}</span><span>${checked ? "✓" : ""}</span></button>`;
  }).join("") : `<p class="muted" style="margin:0">None of the target words occurs in this recording.</p>`;
  $$(".tw-row", box).forEach((b) => (b.onclick = () => {
    const h = hits[+b.dataset.i];
    seek(h.start);
    if (segById(h.seg)) select(h.seg);
  }));
}

async function refreshParticipant() {
  S.part = await api(partUrl(S.part.id));
  renderAnswers();
  renderTargets();
  renderSegments();
}

// ---------------------------------------------------------------- keyboard
// After a mouse click on a button/dropdown/checkbox, give focus back to the page so
// Space and the arrow keys control playback instead of that control.
document.addEventListener("click", (e) => {
  const b = e.target.closest("button, input[type=checkbox]");
  if (b && !b.closest("dialog") && e.detail > 0) b.blur();
});
document.addEventListener("change", (e) => {
  if (e.target.matches("select, input[type=checkbox]") && !e.target.closest("dialog")) e.target.blur();
});

document.addEventListener("keydown", (e) => {
  if ($("dialog[open]")) return;
  if (!S.part || !location.hash.startsWith("#/p/")) return;
  const k = e.key;
  if (tagMenu && menuEl) {  // the code menu is open: a number picks the code
    if (/^[1-9]$/.test(k) && codes()[+k - 1]) { e.preventDefault(); applyTag(codes()[+k - 1].id); }
    else if (k === "Escape") closeMenu();
    return;
  }

  // --- while typing in the segment editor
  if (e.target.tagName === "TEXTAREA" && S.editing) {
    if (k === "Enter" && !e.shiftKey) { e.preventDefault(); saveEdit(); }
    else if (k === "Escape") { e.preventDefault(); S.editing = null; renderSegments(); }
    else if (k === "Tab") {
      e.preventDefault();
      const i = segIndex(S.editing);
      saveEdit(() => { const n = segs()[i + 1]; if (n) { startEdit(n.id); seek(n.start); } });
    }
    // by the key's position (e.code): on a Mac, Option + a letter types another character.
    // Ctrl+Space belongs to macOS itself, so there it is Option+Space.
    else if (e.code === "Space" && (IS_MAC ? e.altKey : e.ctrlKey)) { e.preventDefault(); togglePlay(); }
    else if ((k === "ArrowLeft" || e.code === "KeyJ" || k.toLowerCase() === "j") && e.altKey) { e.preventDefault(); skip(-3); }
    else if ((k === "ArrowRight" || e.code === "KeyL" || k.toLowerCase() === "l") && e.altKey) { e.preventDefault(); skip(3); }
    else if ((e.code === "KeyS" || k.toLowerCase() === "s") && e.altKey) { e.preventDefault(); splitAtCursor(); }
    return;
  }
  if (e.target.matches?.("input, select, textarea")) return;

  const i = segIndex(S.selected);
  const s = segById(S.selected);
  if (k === "z" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); return op("undo"); }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  // Shift + number key: by the key's position, since the character differs per keyboard layout
  const digit = e.shiftKey && !/^[0-9]$/.test(k) && /^(?:Digit|Numpad)([0-9])$/.exec(e.code || "");
  if (digit) { e.preventDefault(); return codeQuestionByKey(digit[1]); }

  switch (k) {
    case " ": e.preventDefault(); togglePlay(); break;
    case "ArrowLeft": e.preventDefault(); stepFrame(-1); break;
    case "ArrowRight": e.preventDefault(); stepFrame(1); break;
    case "ArrowUp":
    case "ArrowDown": {
      e.preventDefault();
      const vis = segs().filter(segVisible);
      const vi = vis.findIndex((x) => x.id === S.selected);
      const n = vis[Math.min(vis.length - 1, Math.max(0, vi + (k === "ArrowUp" ? -1 : 1)))];
      if (n) { select(n.id); seek(n.start); }
      break;
    }
    case "Enter": if (s) { e.preventDefault(); startEdit(s.id); } break;
    case "Delete": if (s) deleteSeg(s.id); break;
    case "Backspace": if (s && IS_MAC) deleteSeg(s.id); break;  // the Delete key of a Mac
    case "?": $("#help").showModal(); break;
    default: {
      const key = k.toLowerCase();
      if (key === "q") stepRate(-1);
      else if (key === "w") setRate(1);
      else if (key === "e") stepRate(1);
      else if (key === "j") skip(-3);
      else if (key === "l") skip(3);
      else if (key === "n") nextToReview();
      else if (key === "u") nextOnsetToCheck();
      else if (key === "k") { if (s) { e.preventDefault(); openTagMenu(s.id); } }
      else if (key === "r") { S.loop = !S.loop; $("#loop").checked = S.loop; toast(`Loop ${S.loop ? "on" : "off"}`); }
      else if (key === "i") { e.preventDefault(); dlgMissing(); }
      else if (key === "insert" || key === "+") { e.preventDefault(); newLine(); }  // Mac keyboards have no Insert
      else if (key === "h") { e.preventDefault(); dlgMissing(true); }
      else if (!s) return;
      else if (key === "c") op("confirm", { seg_id: s.id });
      else if (key === "z") op("merge_with_next", { seg_id: s.id });
      else if (key === "a") op("set_times", { seg_id: s.id, start: video?.currentTime });
      else if (key === "d") op("set_times", { seg_id: s.id, end: video?.currentTime });
      else if (key === "s") {
        useOnsetSuggestion(s);
      }
      else if (/^[0-9]$/.test(k)) codeByKey(k);
    }
  }
});

// ---------------------------------------------------------------- menu bar
// File / Edit / View / Tools / Help. Each item is [label, action, enabled?, shortcut shown, ticked?];
// "-" is a line, a plain string a small heading. Items that do not apply right now are greyed out.
const inRecording = () => !!S.part && location.hash.startsWith("#/p/");
const onProjectPage = () => !!S.state?.project && !!$("#st-add, #sendback");
// Things that live on the project page also work from inside a recording: go there first.
async function onProjectPageDo(fn) {
  if (!onProjectPage()) {
    location.hash = "#/";
    for (let i = 0; i < 80 && !$("#st-add, #sendback"); i++) await new Promise((r) => setTimeout(r, 100));
  }
  if (onProjectPage()) fn();
}
const pressOnProjectPage = (sel) => () => onProjectPageDo(() => {
  const b = $(sel);
  if (!b) return toast(S.project?.review_copy ? "Not used in a reviewer's copy." : "Nothing to do for this project right now.");
  if (b.disabled) return toast(b.title || "Not available right now.", true);
  b.click();
});

function menuSpec() {
  const P = !!S.state?.project, R = inRecording(), s = R ? segById(S.selected) : null;
  const press = (sel) => () => $(sel)?.click();
  const sound = (m) => () => { const el = $("#snd-mode"); el.value = m; el.dispatchEvent(new Event("change")); };
  const viewAs = (v) => () => { $("#view-sel").value = v; setView(v); };
  const recent = (S.state?.recent || []).filter((p) => p.path !== S.state?.project?.root).slice(0, 5);
  return {
    File: [
      ["New project…", () => (location.hash = "#/new")],
      ["Open project…", openProjectDialog],
      ...(recent.length ? ["Recent projects", ...recent.map((p) => [p.name, () => openProject(p.path)])] : []),
      "-",
      ["Add recordings…", pressOnProjectPage("#st-add"), P],
      ["Import metadata…", pressOnProjectPage("#st-meta"), P],
      ["Locate recordings…", () => onProjectPageDo(dlgRelink), P],
      "-",
      ["Export results…", pressOnProjectPage("#export"), P],
      ["Show project folder", () => api("/reveal", { path: S.state.project.root }).catch((e) => toast(e.message, true)), P],
      ["Save as one file…", dlgPackage, P],
      "-",
      ["Close project", closeProject, P],
      ["Setup…", () => (location.hash = "#/setup")],
      ...(canBrowse() ? ["-", ["Quit", () => nativeCall("quit")]] : []),
    ],
    Edit: [
      ["Undo", () => op("undo"), R, IS_MAC ? "⌘Z" : "Ctrl+Z"],
      "-",
      ["New line", newLine, R, IS_MAC ? "+" : "Insert"],
      ["Missing speech…", () => dlgMissing(), R, "I"],
      ["Edit line text", () => startEdit(s.id), !!s, "Enter"],
      ["Mark line as checked", () => op("confirm", { seg_id: s.id }), !!s, "C"],
      ["Put a code on the line…", () => openTagMenu(s.id), !!s && !!S.part.codes.length, "K"],
      ["Next onset to check", nextOnsetToCheck, R, "U"],
      ["Start the line where its sound begins", () => useOnsetSuggestion(s), !!s, "S"],
      ["Merge with next line", () => op("merge_with_next", { seg_id: s.id }), !!s, "Z"],
      ["Delete line", () => deleteSeg(s.id), !!s, IS_MAC ? "⌫" : "Del"],
      "-",
      ["Questions & answers…", () => { S.returnTo = location.hash; location.hash = "#/questions"; }, P],
      ["Target words…", () => dlgTargets(R ? () => renderParticipant(S.part.id) : onProjectPage() ? renderHome : null), P],
      ["Custom codes…", () => dlgCodes(R ? () => renderParticipant(S.part.id) : onProjectPage() ? renderHome : null), P],
      "-",
      ["Reviewer name…", () => askReviewer(false)],
    ],
    View: [
      ["Project page", () => (location.hash = "#/"), P && !onProjectPage()],
      "-",
      "Show in the transcript",
      ["Whole recording", viewAs("all"), R, "", R && S.view === "all"],
      ["Questions only", viewAs("questions"), R, "", R && S.view === "questions"],
      ["Target words only", viewAs("targets"), R && !!S.part.targets.length, "", R && S.view === "targets"],
      ["Coded lines only", viewAs("codes"), R && !!S.part.codes.length, "", R && S.view === "codes"],
      ["Onsets to check", viewAs("check"), R, "", R && S.view === "check"],
      "-",
      ["Video", press("#show-video"), R, "", R && SHOW.video],
      ["Timeline", press("#show-timeline"), R, "", R && SHOW.timeline],
      ["Speaker labels", press("#spk-toggle"), R, "", R && !!S.part.show_speakers],
      "-",
      "Sound view",
      ["Off", sound("off"), R, "", R && SND.mode === "off"],
      ["Waveform", sound("wave"), R, "", R && SND.mode === "wave"],
      ["Spectrogram", sound("spec"), R, "", R && SND.mode === "spec"],
    ],
    Tools: [
      ["Transcribe recordings", pressOnProjectPage("#st-tx"), P],
      ["Find answers", pressOnProjectPage("#st-find"), P],
      ["Add speakers…", pressOnProjectPage("#st-spk"), P],
      "-",
      ...(S.project?.review_copy && P ? [["Send my work back…", pressOnProjectPage("#sendback")]] : [
        ["Share with a second reviewer…", () => dlgShare("give"), P],
        ["Add a reviewer's work…", () => dlgShare("add"), P],
        ["Share questions and codes…", () => dlgShare("scheme"), P]]),
      ["Reliability…", pressOnProjectPage("#reliab"), P],
      ["Transcription settings…", pressOnProjectPage("#st-set"), P],
    ],
    Help: [
      ["Keyboard shortcuts", () => $("#help").showModal(), true, "?"],
      ["User guide", () => api("/open-app", { what: "guide" }).catch((e) => toast(e.message, true))],
      ["Show log files", () => api("/open-app", { what: "logs" }).catch((e) => toast(e.message, true))],
      "-",
      ["About WhisCriber", () => ask("About WhisCriber", `Version ${S.state?.version || "?"}. Transcription and answer coding for research recordings, on your own computer: recordings, transcripts and codes are never uploaded. Built on Whisper, WhisperX and pyannote (see “Citing” in the user guide).`)],
    ],
  };
}

let openMenuName = null;
function openAppMenu(name, btn) {
  closeMenu();
  const items = menuSpec()[name];
  menuEl = document.createElement("div");
  menuEl.className = "menu appmenu";
  menuEl.innerHTML = items.map((it, i) => it === "-" ? "<hr>" : typeof it === "string" ? `<div class="mi-head">${esc(it)}</div>`
    : `<button data-i="${i}" ${it[2] === false ? "disabled" : ""}><span class="mi-tick">${it[4] ? "✓" : ""}</span><span class="mi-label">${esc(it[0])}</span><span class="mi-key">${esc(it[3] || "")}</span></button>`).join("");
  placeMenu(btn);
  openMenuName = name;
  btn.classList.add("open");
  $$("button", menuEl).forEach((b) => (b.onclick = () => { const run = items[+b.dataset.i][1]; closeMenu(); run(); }));
}
(function buildMenuBar() {
  const bar = $("#menubar");
  bar.innerHTML = Object.keys(menuSpec()).map((n) => `<button data-menu="${n}">${n}</button>`).join("");
  $$("button", bar).forEach((b) => {
    let wasOpen = false;
    b.addEventListener("mousedown", () => (wasOpen = openMenuName === b.dataset.menu));  // a second click closes it
    b.onclick = () => { if (!wasOpen) openAppMenu(b.dataset.menu, b); };
    b.onmouseenter = () => { if (openMenuName && openMenuName !== b.dataset.menu) openAppMenu(b.dataset.menu, b); };
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && openMenuName) closeMenu(); }, true);
})();

if (IS_MAC) {  // the names Mac keyboards use
  const names = { Ctrl: "⌘", Alt: "⌥", Delete: "⌫", Insert: "+" };
  $$("#help kbd").forEach((el) => { if (names[el.textContent]) el.textContent = names[el.textContent]; });
  $$("#help tr").forEach((tr) => { const [a, b] = $$("kbd", tr); if (a?.textContent === "⌘" && b?.textContent === "Space") a.textContent = "⌥"; });
}

route();

// A project file the Mac's Finder asked to open (double-click): the app calls this when it is running,
// and the start-up below asks once.
window.whiscriberCheckOpen = async () => {
  try { const r = await api("/pending-open", {}); if (r.path) openProject(r.path); } catch {}
};
setTimeout(window.whiscriberCheckOpen, 1500);
