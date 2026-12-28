import { mountRunner } from "./runner.js";
const $ = (selector) => document.querySelector(selector);
const view = $("#view");
const pages = {
  overview: "Overview",
  runner: "Run benchmark",
  compare: "Compare runs",
  ranking: "Model ranking",
  review: "Answer review",
};
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const pct = (n) => (n == null ? "—" : (100 * n).toFixed(1) + "%");
const seconds = (n) => (n == null ? "—" : (n / 1000).toFixed(2) + " s");
const sum = (rows, key) => rows.reduce((a, r) => a + (r[key] ?? 0), 0);
const ratio = (a, b) => (b ? a / b : null);
const card = (title, body) => `<section class="card"><h2>${title}</h2>${body}</section>`;
const empty = (title, body) => `<div class="empty"><h2>${title}</h2>${body}</div>`;
const table = (labels, rows) =>
  `<div class="scroll"><table><thead><tr>${labels.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
const kpi = (name, value, hint) =>
  `<div class="kpi"><h3>${name}</h3><strong>${value}</strong><small>${hint}</small></div>`;
const pill = (value, warn = false) => `<span class="pill ${warn ? "warn" : ""}">${esc(value)}</span>`;
const reviewButton = (r) => `<button data-review="${esc(r.id)}">Review</button>`;
const runLabel = (r) => `${r.label} · ${r.model} · ${r.started_at} · ${r.id.slice(0, 6)}`;
const picker = (id, name, items, selected) =>
  `<label>${name}<select id="${id}">${items.map((r) => `<option value="${esc(r.id)}" ${selected === r.id ? "selected" : ""}>${esc(runLabel(r))}</option>`).join("")}</select></label>`;
let data, selectedRun, request;
const selections = {};
const current = () =>
  Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : "overview";

async function read(path, signal) {
  const res = await fetch("/api/" + path, { signal });
  if (!res.ok) throw new Error("Database unavailable. Check the backend path and refresh.");
  return res.json();
}

// A new selection supersedes pending requests, including on slow disks.
async function update(target, fn) {
  request?.abort();
  const controller = new AbortController();
  request = controller;
  target.innerHTML = '<p class="muted">Loading…</p>';
  try {
    const html = await fn(controller.signal);
    if (!controller.signal.aborted) target.innerHTML = html;
  } catch (e) {
    if (!controller.signal.aborted) target.innerHTML = empty("Unable to load data", esc(e.message));
  }
}

function chart(days, series, percent) {
  const values = days.flatMap((d) => series.map((s) => s[1](d))).filter((v) => v != null);
  if (!values.length) return empty("No measurements yet", "Missing scores are excluded.");
  const max = percent ? 1 : Math.max(4, Math.ceil(Math.max(...values) / 4) * 4);
  const fmt = (v) => (percent ? Math.round(v * 100) + "%" : v);
  const start = Date.parse(days[0].day),
    span = Date.parse(days.at(-1).day) - start;
  const x = (d) => (span ? 46 + (432 * (Date.parse(d.day) - start)) / span : 262);
  const y = (v) => 180 - (160 * v) / max;
  let svg = "";
  for (let i = 0; i <= 4; i++) {
    const v = (i * max) / 4;
    svg += `<line x1="46" x2="478" y1="${y(v)}" y2="${y(v)}"/><text x="38" y="${y(v) + 4}" text-anchor="end">${fmt(v)}</text>`;
  }
  let prev = -100;
  for (const d of days)
    if (x(d) - prev > 80) {
      const label = span > 31536000000 ? d.day.slice(0, 7) : d.day.slice(5);
      svg += `<text x="${x(d)}" y="204" text-anchor="middle">${esc(label)}</text>`;
      prev = x(d);
    }
  series.forEach(([label, get], index) => {
    const color = index ? "#4662c7" : "#00796a";
    let line = "",
      last;
    for (const d of days) {
      const v = get(d);
      if (v == null) {
        last = null;
        continue;
      }
      const day = Date.parse(d.day);
      line += (last != null && day - last === 86400000 ? "L" : "M") + x(d) + " " + y(v) + " ";
      last = day;
      svg += `<circle cx="${x(d)}" cy="${y(v)}" r="${days.length > 60 ? 2 : 3.5}" fill="${color}" stroke="white"><title>${esc(d.day)} · ${label}: ${fmt(v)}</title></circle>`;
    }
    svg += `<path d="${line}" stroke="${color}" fill="none" stroke-width="2.25" pointer-events="none"/>`;
  });
  return `<div class="legend">${series.map(([name]) => `<span>${name}</span>`).join("")}</div>
    <svg class="chart" role="img" aria-label="Daily ${series.map((s) => s[0]).join(" and ")}" viewBox="0 0 510 215">${svg}</svg>`;
}

function overview() {
  const { days, runs } = data;
  const n = (key) => sum(days, key);
  const metrics = `<div class="grid kpis">
    ${kpi("Chat attempts", n("attempts"), n("generated") + " generated · " + n("refusals") + " refusals")}
    ${kpi("Grounded", pct(ratio(n("grounded"), n("generated"))), n("grounded") + " grounded answers")}
    ${kpi("Helpful votes", pct(ratio(n("positive"), n("rated"))), n("positive") + " of " + n("rated") + " ratings")}
    ${kpi("Mean latency", seconds(ratio(n("latency"), n("generated"))), "Generated answers")}
    </div>`;
  const plots = days.length
    ? `<div class="grid">
    ${card(
      "Answer quality",
      chart(
        days,
        [
          ["Faithfulness", (d) => d.faithfulness],
          ["Answer relevance", (d) => d.relevance],
        ],
        true,
      ) + `<small>${n("evaluated")} completed evaluations</small>`,
    )}
    ${card(
      "Chat activity",
      chart(
        days,
        [
          ["Attempts", (d) => d.attempts],
          ["Rated", (d) => d.rated],
        ],
        false,
      ) + `<small>${n("errors")} errors · ${n("interrupted")} interrupted</small>`,
    )}
    </div>
    <details><summary>Daily measurements · UTC</summary>${table(
      [
        "Date",
        "Attempts",
        "Generated",
        "Grounded",
        "Faithfulness",
        "Relevance",
        "Helpful / rated",
        "Mean latency",
      ],
      days.map((d) => [
        esc(d.day),
        d.attempts,
        d.generated,
        pct(ratio(d.grounded, d.generated)),
        pct(d.faithfulness),
        pct(d.relevance),
        d.positive + " / " + d.rated,
        seconds(ratio(d.latency, d.generated)),
      ]),
    )}</details>`
    : empty("No chat activity in this period", "Ask a question or choose a wider date range.");
  const recent = runs.length
    ? table(
        ["Run", "Model", "Cases", "Correctness", "Mean time", "Status", ""],
        runs
          .slice(0, 6)
          .map((r) => [
            esc(r.label) + "<small>" + esc(r.started_at) + "</small>",
            esc(r.model),
            r.count + " / " + r.expected,
            pct(r.correctness),
            seconds(r.latency),
            !r.finished_at
              ? pill("Unfinished", true)
              : r.measured < r.expected
                ? pill("Missing scores", true)
                : pill("Finished"),
            reviewButton(r),
          ]),
      )
    : noRuns();
  return metrics + plots + card("Recent benchmarks · all time", recent);
}
const noRuns = () =>
  empty("No benchmark runs yet", "Run <code>make benchmark</code> to collect results.");
const delta = (a, b, time = false) => {
  if (a == null || b == null) return "—";
  const diff = b - a;
  const sign = diff > 0 ? "+" : "";
  return `<span class="${diff === 0 ? "" : (time ? diff < 0 : diff > 0) ? "positive" : "negative"}">${sign}${time ? (diff / 1000).toFixed(2) + " s" : (diff * 100).toFixed(1) + " pp"}</span>`;
};
function regressions(a, b) {
  const prior = new Map(a.results.map((c) => [c.case_id, c]));
  const drops = [];
  for (const item of b.results) {
    const old = prior.get(item.case_id);
    if (old?.correctness == null || item.correctness == null || old.correctness <= item.correctness)
      continue;
    drops.push({ old, item, loss: old.correctness - item.correctness });
  }
  drops.sort((a, b) => b.loss - a.loss);
  return card(
    "Lower correctness · " + drops.length,
    drops.length
      ? drops
          .map(
            ({ old, item }) =>
              `<details><summary>${pill(pct(old.correctness) + " → " + pct(item.correctness), true)}${esc(item.question)}</summary>
    <p class="muted">${esc(item.case_id)} · Reference: ${esc(item.reference)}</p>
    <div class="grid"><div><h3>Baseline</h3><div class="answer">${esc(old.answer)}</div></div>
    <div><h3>Candidate</h3><div class="answer">${esc(item.answer)}</div></div></div></details>`,
          )
          .join("")
      : '<p class="muted">No question received a lower correctness score.</p>',
  );
}
function comparison(a, b) {
  const one = data.runs.find((r) => r.id === a.id),
    two = data.runs.find((r) => r.id === b.id);
  if (a.id === b.id) return empty("Choose two different runs", "Select another baseline or candidate.");
  const warnings = [];
  if (one.cohort !== two.cohort) warnings.push("The case set, dataset, judge or rubric differs.");
  if (!one.eligible || !two.eligible)
    warnings.push("At least one run is incomplete or missing scores or configuration.");
  const metrics = [
    ["Correctness", "correctness"],
    ["Faithfulness", "faithfulness"],
    ["Answer relevance", "answer_relevance"],
    ["Context precision", "context_precision"],
    ["Relevant fraction", "relevant_fraction"],
    ["Mean latency", "mean_latency_ms"],
  ];
  const rows = metrics.map(([label, key]) => {
    const time = key === "mean_latency_ms",
      format = time ? seconds : pct;
    return [
      label,
      format(a.overall[key]),
      format(b.overall[key]),
      delta(a.overall[key], b.overall[key], time),
    ];
  });
  const topics = [...new Set([...Object.keys(a.by_topic), ...Object.keys(b.by_topic)])].sort();
  const topicRows = topics.map((key) => {
    const x = a.by_topic[key],
      y = b.by_topic[key];
    return [
      esc(key),
      x?.count ?? 0,
      y?.count ?? 0,
      pct(x?.correctness),
      pct(y?.correctness),
      delta(x?.correctness, y?.correctness),
    ];
  });
  const keys = [...new Set([...Object.keys(a.config), ...Object.keys(b.config)])].sort();
  const config = table(
    ["Setting", "Baseline", "Candidate"],
    keys.map((k) => [esc(k), esc(a.config[k]), esc(b.config[k])]),
  );
  return `<div class="stack">${warnings.length ? '<p class="warn note">' + warnings.join(" ") + " Compare with caution.</p>" : ""}
    ${card("Overall results", table(["Metric", "Baseline", "Candidate", "Change"], [["Measured cases", one.measured + " / " + one.expected, two.measured + " / " + two.expected, "—"], ...rows]) + '<p class="muted">Candidate minus baseline · pp = percentage points. Technical failures are excluded from correctness.</p>')}
    ${card("Correctness by topic", table(["Topic", "Cases A", "Cases B", "Baseline", "Candidate", "Change"], topicRows))}
    ${warnings.length ? "" : regressions(a, b)}
    <details><summary>Model and retrieval settings</summary>${config}</details>
    <div class="row">Inspect candidate answers ${reviewButton(b)}</div></div>`;
}

function ranking(base) {
  const eligible = data.runs.filter((r) => r.eligible && r.cohort === base.cohort);
  const groups = new Map();
  for (const r of eligible) {
    if (!groups.has(r.model)) groups.set(r.model, []);
    groups.get(r.model).push(r);
  }
  const models = [...groups]
    .map(([model, items]) => ({ model, items, score: sum(items, "correctness") / items.length }))
    .sort((a, b) => b.score - a.score);
  const rows = models.map((m) => [
    models.findIndex((other) => other.score === m.score) + 1,
    esc(m.model),
    pct(m.score),
    m.items.length,
    sum(m.items, "count"),
    seconds(sum(m.items, "latency") / m.items.length),
    reviewButton(m.items[0]),
  ]);
  return (
    card(
      "Ranked by mean correctness",
      `<p class="muted">Judge: ${esc(base.judge)} · ${base.expected} questions per run · ${eligible.length} matching runs of ${data.runs.length} total</p>` +
        table(["Rank", "Model", "Correctness", "Runs", "Cases", "Mean time", "Latest run"], rows),
    ) +
    '<p class="muted">Only finished runs with a correctness value for every case and the same case IDs, dataset, judge and rubric qualify. Refusals count as zero. Retrieval settings may differ.</p>'
  );
}
let activeReport;
function reviewControls(run) {
  activeReport = run;
  const topics = Object.keys(run.by_topic);
  return `<div class="stack"><div class="tools">
    <label>Topic<select id="topic"><option value="">All topics</option>${topics.map((t) => `<option>${esc(t)}</option>`).join("")}</select></label>
    <label>Result<select id="result"><option value="flagged">Below 75% or missing</option><option value="refusal">Refusals</option><option value="error">Technical errors</option><option value="all">All answers</option></select></label>
    <label>Search<input type="search" id="search" placeholder="Question, answer or ID"></label></div>
    <section id="answers" class="card">${answers(run, "", "flagged", "")}</section></div>`;
}
function answers(run, topic, result, term) {
  const cases = run.results
    .filter((c) => {
      if (topic && c.topic !== topic) return false;
      if (result === "flagged" && c.correctness != null && c.correctness >= 0.75) return false;
      if (result === "refusal" && !["no_results", "low_score"].includes(c.status)) return false;
      if (result === "error" && !["generation_error", "judge_error"].includes(c.status)) return false;
      return [c.case_id, c.question, c.reference, c.answer]
        .join(" ")
        .toLowerCase()
        .includes(term.toLowerCase());
    })
    .sort((a, b) => (a.correctness ?? -1) - (b.correctness ?? -1));
  if (!cases.length) return empty("No matching answers", "Change your filters or select another run.");
  return (
    `<h2>${cases.length} of ${run.results.length} cases</h2>` +
    cases
      .map((c, i) => {
        const scores = c.metadata.scores;
        const source = String(c.source).startsWith("https://manual.mikrotik.com/docs/")
          ? `<a href="${esc(c.source)}" target="_blank" rel="noopener noreferrer">Manual source ↗</a>`
          : "";
        return `<details ${i === 0 ? "open" : ""}><summary>${pill(c.correctness == null ? c.status : pct(c.correctness), c.correctness == null || c.correctness < 0.75)}${esc(c.question)}</summary>
      <div class="row muted">${esc(c.case_id)} · ${esc(c.status)} · Faithfulness ${pct(scores?.faithfulness)} · Relevance ${pct(scores?.answer_relevance)} · Context precision ${pct(scores?.context_precision)} ${source}</div>
      <div class="grid"><div><h3>Generated answer</h3><div class="answer">${esc(c.answer || "No answer returned.")}</div></div>
      <div><h3>Reference answer</h3><div class="answer reference">${esc(c.reference)}</div></div></div></details>`;
      })
      .join("")
  );
}
function updateAnswers() {
  $("#answers").innerHTML = answers(
    activeReport,
    $("#topic").value,
    $("#result").value,
    $("#search").value.trim(),
  );
}
function loadSelection() {
  const target = $("#selection");
  for (const field of view.querySelectorAll(".tools select")) selections[field.id] = field.value;
  const get = (id, signal) => read("runs/" + encodeURIComponent(id), signal);
  if (current() === "ranking") {
    target.innerHTML = ranking(data.runs.find((r) => r.id === $("#anchor").value));
  } else if (current() === "compare") {
    update(target, async (signal) => {
      const [a, b] = await Promise.all([
        get($("#baseline").value, signal),
        get($("#candidate").value, signal),
      ]);
      return comparison(a, b);
    });
  } else if (current() === "review") {
    selectedRun = $("#run").value;
    update(target, async (signal) => {
      const run = await get(selectedRun, signal);
      return signal.aborted ? "" : reviewControls(run);
    });
  }
}
function render() {
  const page = current(),
    runs = data.runs;
  if (page === "runner") {
    mountRunner(view, request.signal);
    return;
  }
  if (!data.available) {
    view.innerHTML = empty(
      "No SQLite archive yet",
      "Start the backend or run <code>make benchmark</code>, then refresh.",
    );
    return;
  }
  if (page === "overview") {
    view.innerHTML = overview();
    return;
  }
  if (!runs.length) {
    view.innerHTML = noRuns();
    return;
  }
  let controls;
  if (page === "compare") {
    if (runs.length < 2) {
      view.innerHTML = empty("Two runs required", "Run a second benchmark to compare results.");
      return;
    }
    controls =
      picker("baseline", "A · Baseline", runs, selections.baseline ?? runs[1].id) +
      picker("candidate", "B · Candidate", runs, selections.candidate ?? runs[0].id);
  } else if (page === "ranking") {
    const eligible = runs.filter((r) => r.eligible);
    if (!eligible.length) {
      view.innerHTML = empty(
        "No eligible runs",
        "Finish a benchmark without technical failures to rank models.",
      );
      return;
    }
    controls = picker(
      "anchor",
      "Match the test conditions of",
      eligible,
      selections.anchor ?? eligible[0].id,
    );
  } else {
    controls = picker("run", "Benchmark run", runs, selectedRun);
  }
  view.innerHTML = `<div class="tools">${controls}</div><div class="stack" id="selection"></div>`;
  loadSelection();
}
async function refresh() {
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const page = current();
  document.querySelectorAll("nav a").forEach((link) => {
    if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  $("h1").textContent = pages[page];
  $("#period").hidden = page !== "overview";
  const status = $("#connection");
  status.textContent = "Refreshing…";
  status.classList.remove("ready");
  view.innerHTML = '<p class="muted">Loading…</p>';
  try {
    data = await read("overview?days=" + $("#days").value, controller.signal);
    if (controller.signal.aborted) return;
    status.textContent = data.available ? "Local SQLite" : "No database";
    status.classList.toggle("ready", data.available);
    render();
  } catch (e) {
    if (controller.signal.aborted) return;
    status.textContent = "Unavailable";
    view.innerHTML = empty("Unable to load dashboard", esc(e.message));
  }
}
$("#refresh").onclick = refresh;
$("#days").onchange = refresh;
window.addEventListener("hashchange", refresh);
view.addEventListener("click", (event) => {
  const id = event.target.closest("[data-review]")?.dataset.review;
  if (id) {
    selectedRun = id;
    location.hash = "review";
  }
});
view.addEventListener("change", (event) => {
  if (current() === "runner") return;
  if (["topic", "result"].includes(event.target.id)) updateAnswers();
  else if (event.target.tagName === "SELECT") loadSelection();
});
view.addEventListener("input", (event) => {
  if (event.target.id === "search") updateAnswers();
});
refresh();
