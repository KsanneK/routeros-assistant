// The server owns the job. Leaving this tab only stops this view's requests.
const busy = (job) => ["checking", "running"].includes(job.state);
const fields = [
  ["rag_top_k", "Top K", 1, 20],
  ["rag_min_score", "Minimum match", 0, 1, "any"],
  ["rag_dense_limit", "Dense search limit", 5, 100],
  ["rag_sparse_limit", "Sparse search limit", 5, 100],
  ["rag_rerank_candidates", "Rerank candidates", 5, 40],
  ["llm_temperature", "Temperature", 0, 1, "any"],
  ["llm_max_tokens", "Max output tokens", 128, 8192],
];

async function api(endpoint, signal, body) {
  const init = { signal };
  if (body) {
    init.method = "POST";
    init.headers = { "Content-Type": "application/json", "X-Dashboard-Action": "benchmark" };
    init.body = JSON.stringify(body);
  }
  const res = await fetch("/api/benchmark/" + endpoint, init);
  const data = await res.json();
  if (!res.ok)
    throw new Error(typeof data.detail === "string" ? data.detail : "Check the values and try again.");
  return data;
}

export function mountRunner(view, signal) {
  view.innerHTML = `
    <div class="runner">
      <form class="card" id="settings">
        <h2>Benchmark settings</h2>
        <fieldset disabled>
          <div class="tools"><label>Run label<input name="label" required maxlength="80" value="baseline"></label>
          <label>Topic<select name="topic"></select></label>
          <label>Questions<input name="limit" type="number" min="1" max="100" required value="100"></label></div>
          <div class="tools"><label>Answer model<select required name="llm_model"></select></label>
            <label>Judge model<select required name="rag_eval_model"></select></label></div>
          <p class="muted" id="index-info">Loading local models…</p>
          <h3>Retrieval and generation</h3>
          <div class="tools toggles">
            <label><input type="checkbox" name="rag_query_rewrite"> Rewrite queries</label>
            <label><input type="checkbox" name="rag_rerank"> Rerank passages</label>
          </div>
          <div class="numeric">${fields
            .map(
              ([name, label, min, max, step = 1]) =>
                `<label>${label}<input required type="number" name="${name}" min="${min}" max="${max}" step="${step}"></label>`,
            )
            .join("")}</div>
          <div class="row"><button class="primary" type="submit">Start benchmark</button><small>Applies to this run only</small></div>
        </fieldset>
        <p id="form-error" role="alert" hidden class="warn note"></p>
      </form>
      <section class="card" id="live">
        <div class="row"><h2>Live progress</h2><span class="pill" id="state">Connecting</span></div>
        <p id="job-name"></p>
        <progress aria-label="Completed questions" value="0" max="1"></progress>
        <div class="row"><strong id="fraction"></strong><small id="percent"></small></div>
        <p id="stage" class="muted"></p><p id="question"></p>
        <div id="counts" class="grid"></div>
        <p id="job-error" role="alert" class="warn note" hidden></p>
        <div class="row">
          <button type="button" id="cancel" hidden>Cancel run</button>
          <button type="button" id="inspect" hidden>Review answers</button>
        </div>
        <small>Results are saved after each question. You can leave this tab and return while the dashboard is running.</small>
      </section>
    </div>`;
  const $ = (selector) => view.querySelector(selector);
  const form = $("#settings"),
    inputs = form.elements,
    fieldset = $("fieldset");
  const cancel = $("#cancel"),
    inspect = $("#inspect");
  let job,
    ready = false,
    sending = false,
    timer,
    version = 0;

  function message(selector, text) {
    const target = $(selector);
    target.hidden = !text;
    target.textContent = text || "";
  }
  function lock() {
    fieldset.disabled = !job || !ready || sending || busy(job);
    cancel.disabled = sending;
  }
  function draw(next) {
    const changed = job?.id !== next.id;
    job = next;
    if (ready && changed && busy(job)) populate(job.options);
    lock();
    const counts = job.statuses || {};
    const value = job.completed || 0;
    const percent = job.total ? Math.round((value / job.total) * 100) : 0;
    const errors = (counts.generation_error || 0) + (counts.judge_error || 0);
    $("#state").textContent = job.state === "completed" && errors ? "Completed with errors" : job.state;
    $("#state").classList.toggle("warn", job.state === "failed" || errors > 0);
    $("#job-name").textContent = job.options
      ? `${job.options.label} · ${job.options.llm_model} → ${job.options.rag_eval_model}`
      : "Ready for a new run";
    $("progress").max = job.total || 1;
    $("progress").value = value;
    $("#fraction").textContent = job.total ? `${value} of ${job.total} questions` : "No active run";
    $("#percent").textContent = percent + "%";
    const elapsed = job.elapsed || 0;
    $("#stage").textContent = job.id
      ? [job.stage, Math.floor(elapsed / 60) + "m " + (elapsed % 60) + "s elapsed"]
          .filter(Boolean)
          .join(" · ")
      : "";
    $("#question").textContent =
      job.question || (job.state === "checking" ? "Checking local models and Qdrant…" : "");
    const metrics = [
      ["Correctness", job.correctness == null ? "—" : (job.correctness * 100).toFixed(1) + "%"],
      ["Scored", counts.scored || 0],
      ["Refusals", (counts.no_results || 0) + (counts.low_score || 0)],
      ["Errors", errors],
    ];
    $("#counts").innerHTML = metrics
      .map(([name, v]) => `<div><small>${name}</small><strong>${v}</strong></div>`)
      .join("");
    cancel.hidden = !busy(job);
    inspect.hidden = !value;
    inspect.dataset.review = job.id || "";
    message("#job-error", job.error);
  }
  async function sync(action, body) {
    clearTimeout(timer);
    const token = ++version;
    if (body) {
      sending = true;
      lock();
    }
    try {
      const result = await api(action, signal, body);
      if (!signal.aborted && token === version) draw(result);
    } catch (e) {
      if (!signal.aborted && token === version) {
        if (body) message("#form-error", e.message);
        else message("#job-error", "Connection lost. Retrying…");
      }
    } finally {
      if (!signal.aborted && token === version) {
        sending = false;
        lock();
        timer = setTimeout(() => sync("status"), job && busy(job) ? 1000 : 4000);
      }
    }
  }
  signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  function populate(values) {
    for (const [key, value] of Object.entries(values)) {
      const input = inputs.namedItem(key);
      if (!input) continue;
      if (input.type === "checkbox") input.checked = value;
      else input.value = value;
    }
    inputs.limit.max = inputs.topic.selectedOptions[0].dataset.count;
    inputs.rag_rerank_candidates.disabled = !inputs.rag_rerank.checked;
  }
  inputs.topic.onchange = () => {
    inputs.limit.max = inputs.topic.selectedOptions[0].dataset.count;
    inputs.limit.value = inputs.limit.max;
  };
  inputs.rag_rerank.onchange = () => {
    inputs.rag_rerank_candidates.disabled = !inputs.rag_rerank.checked;
  };
  form.onsubmit = (event) => {
    event.preventDefault();
    if (fieldset.disabled) return;
    const body = {};
    for (const el of inputs) {
      if (!el.name) continue;
      body[el.name] =
        el.type === "checkbox" ? el.checked : el.type === "number" ? el.valueAsNumber : el.value;
    }
    message("#form-error", null);
    sync("start", body);
  };
  cancel.onclick = () => sync(job.id + "/cancel", {});
  sync("status");
  api("options", signal)
    .then((options) => {
      if (signal.aborted) return;
      const topics = Object.entries(options.topics);
      for (const [key, count] of [["", topics.reduce((n, [, size]) => n + size, 0)], ...topics]) {
        const option = new Option(key || "All topics", key);
        option.dataset.count = count;
        inputs.topic.add(option);
      }
      if (!options.models.length)
        throw new Error("No local chat models found. Install a model and refresh.");
      for (const field of ["llm_model", "rag_eval_model"]) {
        inputs[field].add(new Option("Choose a model", ""));
        for (const model of options.models) inputs[field].add(new Option(model, model));
      }
      $("#index-info").textContent = `Index: ${options.collection} · Embeddings: ${options.embedding}`;
      populate(job && busy(job) ? job.options : options.defaults);
      ready = true;
      lock();
    })
    .catch((e) => {
      if (signal.aborted) return;
      $("#index-info").textContent = "Use Refresh to retry model discovery.";
      message("#form-error", e.message);
    });
}
