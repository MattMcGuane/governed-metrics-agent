(function () {
  "use strict";
  const $ = (sel, root) => (root || document).querySelector(sel);
  const YEAR_RANGE = (y) => ({ start: y + "-01-01", end: (Number(y) + 1) + "-01-01" });
  const SHOW_FIRST = 20;

  const QUICK = [
    { label: "sales", tag: "free text, no model needed", payload: { question: "sales" } },
    { label: "what is our profit", tag: "free text, no model needed", payload: { question: "what is our profit" } },
    { label: "what is the outlook for orders", tag: "free text, no model needed", payload: { question: "what is the outlook for orders" } },
    { label: "Final sales by month in 2017", tag: "structured request",
      payload: { request: { metric: "final_sales", time_range: { start: "2017-01-01", end: "2018-01-01", grain: "month" } } } },
    { label: "Returned sales", tag: "structured request", payload: { request: { metric: "returned_sales" } } },
  ];

  async function postJSON(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return r.json();
  }

  function money(n) { return "$" + Number(n).toFixed(4); }

  async function loadStatus() {
    const s = await (await fetch("/api/status")).json();
    const box = $("#status");
    box.replaceChildren();
    const strong = document.createElement("strong");
    strong.textContent = s.model.label;
    const line = document.createElement("span");
    line.textContent = s.session.model_calls === 0
      ? "No model calls this session"
      : s.session.model_calls + " model call(s) this session, est. " + money(s.session.estimated_usd);
    box.append(strong, line);
    if (s.catalog.is_example) {
      const ex = document.createElement("span");
      ex.textContent = " Example catalog in use.";
      box.append(document.createElement("br"), ex);
    }
    const banner = $("#public-banner");
    if (banner) banner.hidden = !s.public;
    if (s.public) {
      const banner = $("#public-banner");
      if (banner && s.banner) {
        const link = banner.querySelector("a");
        banner.childNodes[0].textContent = s.banner + ". ";
        if (link && s.repo) link.href = s.repo;
      }
      $("#hint").textContent = s.model.live
        ? "Free-text questions use a free open model (rate limited). Quick picks and the metric picker never need the model."
        : "The live model is not configured on this demo. Quick picks and the metric picker still run without a model.";
    } else {
      $("#hint").textContent = s.model.live
        ? "Free-text questions go to the model. Quick picks marked 'no model needed' and the metric picker never do."
        : "No key is set, so free-text questions that need the model will say so (needs " + s.model.key_env + "). Everything marked 'no model needed' works as is.";
    }
    return s;
  }

  function fillPicker(s) {
    const m = $("#p-metric");
    m.replaceChildren(...s.metrics.map((x) => {
      const o = document.createElement("option");
      o.value = x.id;
      o.textContent = x.label + (x.supported ? "" : " (not in this dataset)");
      return o;
    }));
    const y = $("#p-year");
    s.years.forEach((yr) => {
      const o = document.createElement("option");
      o.value = String(yr);
      o.textContent = String(yr);
      y.append(o);
    });
  }

  function buildQuick() {
    const box = $("#quick");
    QUICK.forEach((q, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.dataset.index = String(i);
      const name = document.createElement("span");
      name.textContent = q.label;
      const small = document.createElement("small");
      small.textContent = q.tag;
      b.append(name, small);
      box.append(b);
    });
    box.addEventListener("click", (ev) => {
      const b = ev.target.closest("button[data-index]");
      if (b) run(QUICK[Number(b.dataset.index)].payload);
    });
  }

  function pickerRequest() {
    const metric = $("#p-metric").value, dim = $("#p-dim").value, year = $("#p-year").value;
    const req = { metric };
    if (dim === "month") {
      req.time_range = Object.assign(year ? YEAR_RANGE(year) : {}, { grain: "month" });
    } else {
      if (dim) req.dimensions = [dim];
      if (year) req.time_range = YEAR_RANGE(year);
    }
    return req;
  }

  // Bind each choice to the question that produced it, even if the input changes.
  function clarifiedPayload(question, option) {
    const metric = option.metric;
    const q = question.trim();
    // Keep simple requests offline. Only use a structured shortcut when the
    // entire question matches, so extra filters are never silently discarded.
    const simple = q.match(/^(?:(?:how many|show(?: me)?|what (?:are|were)|give me)\s+)?(?:our |the )?(?:sales|revenue)(?: did we (?:make|have|get))?(?: (?:in |for |during )?(\d{4}))?(?: by (month|customer state|order status))?[?.!]*$/i)
      || q.match(/^how much did we sell(?: (?:in |during |for )?(\d{4}))?[?.!]*$/i);
    if (simple) {
      const request = { metric };
      const [, year, group] = simple;
      if (year) request.time_range = YEAR_RANGE(year);
      if (group && group.toLowerCase() === "month") {
        request.time_range = { ...request.time_range, grain: "month" };
      } else if (group) {
        request.dimensions = [group.toLowerCase().replace(" ", "_")];
      }
      return { request };
    }
    // Let the normal router handle complex filters and comparisons with
    // the original wording intact apart from the resolved metric name.
    const term = /\b(?:sales|revenue)\b/i;
    return { question: term.test(q)
      ? q.replace(term, () => option.label)
      : option.label + ": " + q };
  }

  async function run(payload, afterRender) {
    const out = $("#result");
    out.setAttribute("aria-busy", "true");
    try {
      const body = await postJSON("/api/ask", payload);
      if (body.html) {
        out.innerHTML = body.html;  // server-escaped fragment
        if (body.clarify) {
          for (const button of out.querySelectorAll("button.option")) {
            const option = body.clarify.options.find((o) => o.metric === button.dataset.metric);
            if (option) button.addEventListener("click", () => run(clarifiedPayload(body.question, option)));
          }
        }
      } else {
        out.textContent = body.error || "Something went wrong.";
      }
    } catch (err) {
      out.textContent = "Could not reach the local server.";
    }
    out.removeAttribute("aria-busy");
    loadStatus();
    if (afterRender) afterRender();
  }

  // ---- flag drill-down: first 20 ids, all (up to 1000) on request, copy all ----
  async function drill(details) {
    if (details.dataset.loaded) return;
    details.dataset.loaded = "1";
    const box = $(".drill", details);
    box.textContent = "Loading order ids…";
    const request = JSON.parse($("#flags").dataset.request || "null");
    const data = await postJSON("/api/flags", { check: details.dataset.check, request });
    if (data.status !== "answered") {
      box.textContent = data.message || "Could not list the order ids.";
      return;
    }
    const ids = data.ids, total = Number(details.dataset.count) || ids.length;
    box.replaceChildren();
    const info = document.createElement("p");
    info.className = "note";
    const list = document.createElement("ul");
    list.className = "ids";
    const draw = (n) => {
      list.replaceChildren(...ids.slice(0, n).map((id) => {
        const li = document.createElement("li");
        const c = document.createElement("code");
        c.textContent = id;
        li.append(c);
        return li;
      }));
    };
    draw(SHOW_FIRST);
    const capped = ids.length < total;
    const sizeText = ids.length.toLocaleString();
    const setInfo = (n) => {
      info.textContent = "Showing " + Math.min(n, ids.length).toLocaleString() + " of " + total.toLocaleString() + " flagged orders" +
        (capped ? " (the list is capped at " + sizeText + ")" : "") + ".";
    };
    setInfo(SHOW_FIRST);
    const actions = document.createElement("div");
    if (ids.length > SHOW_FIRST) {
      const all = document.createElement("button");
      all.type = "button";
      all.textContent = "Show all " + sizeText;
      all.addEventListener("click", () => { draw(ids.length); setInfo(ids.length); all.remove(); });
      actions.append(all);
    }
    const copy = document.createElement("button");
    copy.type = "button";
    copy.textContent = "Copy all " + sizeText + " ids";
    copy.addEventListener("click", async () => {
      const text = ids.join("\n");
      try { await navigator.clipboard.writeText(text); }
      catch (e) {
        const ta = document.createElement("textarea");
        ta.value = text; document.body.append(ta); ta.select(); document.execCommand("copy"); ta.remove();
      }
      copy.textContent = "Copied";
      setTimeout(() => { copy.textContent = "Copy all " + sizeText + " ids"; }, 1500);
    });
    actions.append(copy);
    box.append(info, list, actions);
  }

  document.addEventListener("toggle", (ev) => {
    const d = ev.target;
    if (d.matches && d.matches("details.flag") && d.open) drill(d);
  }, true);

  $("#ask-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const q = $("#question").value.trim();
    if (q) run({ question: q });
  });
  $("#picker").addEventListener("submit", (ev) => {
    ev.preventDefault();
    run({ request: pickerRequest() });
  });

  buildQuick();
  loadStatus().then((s) => {
    fillPicker(s);
    // #pick=3&open=1 runs a quick pick on load (used for the README screenshot).
    const h = new URLSearchParams(location.hash.slice(1));
    const i = Number(h.get("pick"));
    if (h.has("pick") && QUICK[i]) {
      run(QUICK[i].payload, () => { if (h.get("open")) { const f = $("details.flag"); if (f) f.open = true; } });
    }
  });
})();
