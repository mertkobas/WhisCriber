// Links to GitHub, and the annotated recording at the top of the first page.
{
  // On GitHub Pages the address says which repository this is: <user>.github.io/<repo>/. A custom
  // domain can name it instead: <meta name="repository" content="https://github.com/user/repo">.
  const own = document.querySelector('meta[name="repository"]')?.content;
  const user = location.hostname.match(/^([^.]+)\.github\.io$/)?.[1];
  const repo = own || (user ? `https://github.com/${user}/${location.pathname.split("/")[1] || location.hostname}` : null);
  for (const a of document.querySelectorAll("[data-repo]")) {
    if (repo) a.href = repo + a.dataset.repo;
    else if (a.dataset.repo !== "/releases/latest") a.hidden = true;
  }
  const soon = document.getElementById("soon");
  if (soon && !repo) soon.style.display = "block";
}

if (window.DEMO && document.querySelector(".rec")) {
  const D = window.DEMO, NS = "http://www.w3.org/2000/svg";
  const said = document.querySelector(".said"), found = document.querySelector(".found"), wave = document.querySelector(".wave");
  const svg = wave.querySelector("svg"), head = document.getElementById("head"), btn = document.getElementById("play");
  const audio = new Audio("demo.mp3");
  audio.preload = "none";
  let from = 0, pxs = 1, pad = 0;

  const place = (parent, cls, a, b, text, minW) => {
    const el = document.createElement("div"), w = (b - a) * pxs;
    el.className = cls;
    el.style.left = `${(a - from) * pxs}px`;
    if (minW) el.style.width = `${Math.max(w, minW)}px`;
    else el.style.width = `${w}px`;
    el.append(...text);
    parent.append(el);
    return el;
  };
  const bold = (t) => { const b = document.createElement("b"); b.textContent = t; return b; };

  const draw = () => {
    const W = said.clientWidth, narrow = W < 520;
    from = narrow ? 6.1 : 0;               // a phone shows the second question only
    pxs = W / (D.len - from);
    pad = said.offsetLeft;
    said.replaceChildren();
    found.replaceChildren();
    svg.replaceChildren();
    for (const l of D.lines) {
      if (l.a < from) continue;
      const long = l.t.length > 8;
      const el = place(said, "", l.a, l.b, [l.t], long ? 104 : 0);
      if (!long) el.style.whiteSpace = "nowrap";
    }
    // sound: one bar per sample of the level, yellow where an answer was found
    const H = wave.clientHeight, full = wave.clientWidth, n = D.peaks.length, step = D.len / n;
    const inAnswer = (t) => D.answers.some((x) => t >= x.a - 0.02 && t <= x.b + 0.06);
    const bw = Math.max(1.4, step * pxs * 0.62);
    D.peaks.forEach((v, i) => {
      const t = i * step;
      if (t < from) return;
      const r = document.createElementNS(NS, "rect"), h = Math.max(2, v * H * 0.82);
      r.setAttribute("x", pad + (t - from) * pxs);
      r.setAttribute("y", (H - h) / 2);
      r.setAttribute("width", bw);
      r.setAttribute("height", h);
      r.setAttribute("rx", bw / 2);
      r.setAttribute("fill", inAnswer(t) ? "#ffe08a" : "#ffffff");
      svg.append(r);
    });
    svg.setAttribute("viewBox", `0 0 ${full} ${H}`);
    for (const x of D.answers) {
      if (x.qa < from) continue;
      place(found, "", x.qa, x.qb, [(x.qb - x.qa) * pxs < 100 ? "Question" : `Question ${x.q.slice(1)}`]);
      place(found, "wait", x.qb + 0.04, x.a - 0.04, [bold(`${(x.a - x.qb).toFixed(2)} s`), (x.a - x.qb) * pxs > 90 ? "to answer" : ""]);
      place(found, "ans", x.a, x.b, [bold("Answer")]);
    }
    const echo = D.lines.find((l, i) => i && l.t === D.lines[i - 1].t);  // the experimenter repeating the answer
    if (echo && echo.a >= from && W > 760) place(found, "echo", echo.a, echo.b, ["Repeated by the experimenter: ignored"]).style.whiteSpace = "normal";
    for (const el of found.querySelectorAll(".echo")) { el.style.width = "118px"; }
    move();
  };
  const move = () => { head.style.left = `${pad + Math.max(0, audio.currentTime - from) * pxs}px`; };
  const label = (t) => { btn.querySelector("span").textContent = t; };
  let raf = 0;
  const tick = () => { move(); raf = requestAnimationFrame(tick); };
  const stop = () => { cancelAnimationFrame(raf); label("Play this clip"); };
  btn.addEventListener("click", () => {
    if (!audio.paused) return audio.pause();
    if (audio.currentTime < from || audio.ended) audio.currentTime = from;
    audio.play().then(() => { head.style.display = "block"; label("Stop"); tick(); }).catch(() => label("The sound could not be played"));
  });
  audio.addEventListener("pause", stop);
  audio.addEventListener("ended", () => { head.style.display = "none"; });
  new ResizeObserver(draw).observe(said);
  draw();
}
