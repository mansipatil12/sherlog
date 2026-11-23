"use strict";
// All dynamic text is set via textContent / attributes. Never innerHTML: root causes come from model output.
const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";

function el(tag, attrs, text) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
}
function svg(tag, attrs, text) {
  const n = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
}
const pct = (x) => (x === null || x === undefined ? "n/a" : Math.round(x * 100) + "%");
const safeUrl = (u) => (typeof u === "string" && u.startsWith("https://") ? u : null);

async function get(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(path + " -> " + r.status);
  return r.json();
}

function tiles(s) {
  const box = $("tiles");
  box.replaceChildren();
  const items = [
    [s.total, "investigations"], [s.fixed, "PRs opened"],
    [pct(s.fix_rate), "of investigations became a PR"], [s.median_seconds + "s", "median time to diagnose"],
  ];
  for (const [v, l] of items) {
    const t = el("div", { class: "tile" });
    t.append(el("div", { class: "v" }, String(v)), el("div", { class: "l" }, l));
    box.append(t);
  }
}

function types(s) {
  const box = $("types");
  box.replaceChildren();
  const entries = Object.entries(s.by_type || {});
  if (!entries.length) { box.append(el("div", { class: "empty" }, "No investigations yet.")); return; }
  const max = Math.max(...entries.map(([, v]) => v.count));
  for (const [name, v] of entries) {
    const row = el("div", { class: "bar-row" });
    const fill = el("div", { class: "bar-fill" });
    fill.style.width = (v.count / max) * 100 + "%";
    const track = el("div", { class: "bar-track" });
    track.append(fill);
    row.append(el("div", { class: "name" }, name.replaceAll("_", " ")), track, el("div", { class: "n" }, String(v.count)));
    box.append(row);
  }
}

function calibration(c) {
  const r = c.recommendation;
  const reco = $("cal-reco");
  reco.replaceChildren(
    el("strong", {}, ({ keep: "Keep the threshold at ", raise: "Raise the threshold to ", insufficient_data: "Not enough data yet: keep ",
      no_threshold_reaches_target: "No threshold reaches the target: current " })[r.action] + r.threshold),
    el("span", {}, r.reason));

  const box = $("cal-chart");
  box.replaceChildren();
  if (!c.buckets.length) { box.append(el("div", { class: "empty" }, "No merged or closed PRs yet. Run `sherlog sync` after PRs are reviewed.")); return; }
  const W = 560, H = 270, L = 40, B = 34, T = 26, R = 10;
  const x = (v) => L + ((v - 0.5) / 0.5) * (W - L - R);
  const y = (v) => T + (1 - v) * (H - T - B);
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", class: "chart", role: "img",
    "aria-label": "Merge rate by stated confidence bucket" });
  for (const t of [0, 0.25, 0.5, 0.75, 1]) {
    s.append(svg("line", { class: "axis", x1: L, x2: W - R, y1: y(t), y2: y(t) }), svg("text", { x: 4, y: y(t) + 4 }, pct(t)));
  }
  for (const t of [0.5, 0.6, 0.7, 0.8, 0.9, 1.0]) s.append(svg("text", { x: x(t) - 10, y: H - 14 }, t.toFixed(1)));
  s.append(svg("text", { x: L, y: H - 1 }, "stated confidence"));
  s.append(svg("line", { class: "diag", x1: x(0.5), y1: y(0.5), x2: x(1), y2: y(1) }));
  const bw = ((W - L - R) / 10) * 0.7;
  for (const b of c.buckets) {
    const cx = x(b.lo + 0.025);
    const bar = svg("rect", { class: "rate", x: cx - bw / 2, y: y(b.rate), width: bw, height: y(0) - y(b.rate) });
    bar.append(svg("title", {}, `${b.lo}-${b.hi}: ${b.merged}/${b.n} merged (${pct(b.rate)}), 95% CI ${pct(b.ci_low)}-${pct(b.ci_high)}`));
    s.append(bar, svg("line", { class: "ci", x1: cx, x2: cx, y1: y(b.ci_high), y2: y(b.ci_low) }), svg("text", { x: cx - 6, y: y(b.rate) - 4 }, "n=" + b.n));
  }
  s.append(svg("line", { class: "thr", x1: x(c.current_threshold), x2: x(c.current_threshold), y1: 14, y2: y(0) }),
    svg("text", { x: x(c.current_threshold) + 4, y: 10 }, "threshold " + c.current_threshold));
  box.append(s);
  const o = c.overall;
  box.append(el("p", { class: "hint" }, `${c.resolved} resolved PRs (${c.open} still open). Overall merge rate ${pct(o.rate)} ` +
    `(95% CI ${pct(o.ci_low)}-${pct(o.ci_high)}); mean stated confidence ${pct(c.mean_stated_confidence)}; ` +
    `expected calibration error ${c.expected_calibration_error ?? "n/a"}. Bars show the 95% interval for each bucket.`));
}

function list(rows) {
  const t = $("list");
  t.replaceChildren();
  if (!rows.length) { t.append(el("caption", { class: "empty" }, "No investigations yet. Run `sherlog investigate --run <url>`.")); return; }
  const head = el("thead"), hr = el("tr");
  for (const h of ["When", "Repo", "Type", "Conf.", "Outcome", "PR", "Root cause"]) hr.append(el("th", {}, h));
  head.append(hr); t.append(head);
  const body = el("tbody");
  for (const r of rows) {
    const tr = el("tr", { tabindex: "0" });
    const open = () => { location.hash = String(r.id); showDetail(r.id); };
    tr.addEventListener("click", open);
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
    const pill = (txt, cls) => { const td = el("td"); if (txt) td.append(el("span", { class: "pill " + cls }, txt)); return td; };
    tr.append(el("td", {}, (r.created_at || "").slice(0, 16).replace("T", " ")), el("td", {}, r.repo),
      el("td", {}, (r.failure_type || "").replaceAll("_", " ")), el("td", {}, pct(r.confidence)),
      pill(r.outcome, r.outcome), pill(r.pr_state, r.pr_state), el("td", { class: "cause" }, r.root_cause || ""));
    body.append(tr);
  }
  t.append(body);
}

function section(title) { return el("h4", {}, title); }

function listOf(items) {
  const ul = el("ul");
  for (const t of items) ul.append(el("li", {}, t));
  return ul;
}

async function showDetail(id) {
  const d = await get("/api/investigations/" + id);
  const box = $("detail");
  box.hidden = false;
  box.replaceChildren();
  const close = el("button", { type: "button" }, "Close");
  close.addEventListener("click", () => { box.hidden = true; });
  box.append(close, el("h3", {}, `${d.repo} · run ${d.run_id} · #${d.id}`));
  const dl = el("dl");
  const add = (k, v) => { if (v !== null && v !== undefined && v !== "") { dl.append(el("dt", {}, k), el("dd", {}, String(v))); } };
  add("Job", d.job); add("Failure type", (d.failure_type || "").replaceAll("_", " "));
  add("Confidence", pct(d.confidence)); add("Risk", d.risk); add("Outcome", d.outcome);
  add("Patch verification", d.verification); add("PR state", d.pr_state);
  add("Flaky rate (measured)", d.flaky_rate === null ? "" : pct(d.flaky_rate));
  add("Time to diagnose", d.seconds_to_diagnose + "s"); add("Model", d.model);
  add("In plain words", d.summary);
  add("Root cause", d.root_cause);
  if (d.fix && d.fix.summary) add("Proposed fix", d.fix.summary);
  box.append(dl);
  const u = safeUrl(d.pr_url);
  if (u) { box.append(el("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, "Open pull request")); }
  if (d.fix && d.fix.edits) for (const e of d.fix.edits) {
    box.append(el("pre", {}, `${e.path}\n- ${e.old}\n+ ${e.new}`));
  }
  const diag = d.details && d.details.diagnosis;
  if (diag && diag.evidence && diag.evidence.length) {
    box.append(section("Evidence"), listOf(diag.evidence.map((e) => `${e.source}: ${e.excerpt}`)));
  }
  if (diag && diag.rejected_hypotheses && diag.rejected_hypotheses.length) {
    box.append(section("Ruled out"), listOf(diag.rejected_hypotheses));
  }
  if (d.steps && d.steps.length) {
    const det = el("details");
    det.append(el("summary", {}, `Investigation steps (${d.steps.length})`));
    for (const st of d.steps) {
      const blk = el("div", { class: "step" });
      blk.append(el("div", { class: "step-h" }, `step ${st.n}` + (st.text ? ": " + st.text.slice(0, 300) : "")));
      for (const t of st.tools) {
        blk.append(el("div", { class: "tool" }, `${t.name} ${JSON.stringify(t.args).slice(0, 200)}`));
        if (t.result) blk.append(el("pre", {}, t.result.slice(0, 600)));
      }
      det.append(blk);
    }
    box.append(det);
  }
  box.append(chatPanel(d));
}

function chatPanel(d) {
  const wrap = el("div", { class: "chat" });
  wrap.append(section("Ask about this investigation"));
  if (!d.has_transcript) {
    wrap.append(el("p", { class: "hint" }, "No transcript was stored for this investigation, so there is nothing to ask about."));
    return wrap;
  }
  wrap.append(el("p", { class: "hint" }, "Answers come only from what sherlog stored for this run. If it never looked at something, it should say so."));
  const log = el("div", { class: "chat-log", "aria-live": "polite" });
  const input = el("input", { type: "text", maxlength: "2000", placeholder: "e.g. Why did you rule out the dependency?", "aria-label": "Question" });
  const send = el("button", { type: "button" }, "Ask");
  const history = [];
  const bubble = (who, text) => { const b = el("div", { class: "msg " + who }); b.append(el("strong", {}, who === "me" ? "You" : "sherlog"), el("div", {}, text)); log.append(b); log.scrollTop = log.scrollHeight; return b; };
  async function ask(q) {
    q = (q || input.value).trim();
    if (!q) return;
    input.value = ""; send.disabled = true;
    bubble("me", q);
    const wait = bubble("bot", "Thinking...");
    try {
      const r = await fetch(`/api/investigations/${d.id}/chat`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, history }) });
      const j = await r.json();
      wait.remove();
      if (!r.ok) { bubble("err", j.error || "Request failed"); }
      else { bubble("bot", j.answer); history.push({ role: "user", content: q }, { role: "assistant", content: j.answer }); }
    } catch (e) { wait.remove(); bubble("err", "Request failed: " + e.message); }
    send.disabled = false; input.focus();
  }
  const chips = el("div", { class: "chips" });
  for (const q of ["Why did you rule out the other hypotheses?", "What evidence supports the root cause?",
    "How sure are you, and what did you not verify?", "What would you check next?"]) {
    const c = el("button", { type: "button", class: "chip" }, q);
    c.addEventListener("click", () => ask(q));
    chips.append(c);
  }
  send.addEventListener("click", () => ask());
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") ask(); });
  const row = el("div", { class: "chat-row" });
  row.append(input, send);
  wrap.append(chips, log, row);
  return wrap;
}

async function main() {
  try {
    const [sum, rows] = await Promise.all([get("/api/summary"), get("/api/investigations")]);
    tiles(sum.stats); types(sum.stats); calibration(sum.calibration); list(rows);
    const m = location.hash.match(/^#(\d+)$/);  // deep link: /#12 opens investigation 12
    if (m) showDetail(Number(m[1]));
  } catch (e) {
    $("tiles").replaceChildren(el("div", { class: "empty" }, "Could not load data: " + e.message));
  }
}
main();
