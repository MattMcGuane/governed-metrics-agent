// Run from the repository root with node --test tests/clarification.test.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const script = fs.readFileSync("src/governed_metrics_agent/web/static/app.js", "utf8");

async function choose(question, metric = "total_sales") {
  const elements = new Map();
  function element(key) {
    if (!elements.has(key)) elements.set(key, {
      dataset: {}, append() {}, replaceChildren() {}, setAttribute() {}, removeAttribute() {},
      addEventListener(name, callback) { this[name] = callback; },
      querySelectorAll() { return [button]; }
    });
    return elements.get(key);
  }
  const button = element("button");
  button.dataset.metric = metric;
  const document = Object.assign(element("document"), {
    querySelector: element, createElement: () => element(Symbol())
  });
  const sent = [];
  const fetch = async (url, init) => {
    if (url === "/api/status") return { json: () => ({
      model: {}, session: {}, catalog: {}, metrics: [], years: []
    }) };
    sent.push(JSON.parse(init.body));
    return { json: () => ({
      html: "<button></button>", question,
      clarify: { options: [{ metric, label: "Total sales" }] }
    }) };
  };
  vm.runInNewContext(script, { document, fetch, location: { hash: "" }, URLSearchParams });
  element("#question").value = question;
  element("#ask-form").submit({ preventDefault() {} });
  await new Promise(setImmediate);
  element("#question").value = "sales in 2016";
  if (button.click) button.click();
  else document.click({ target: { closest: () => button } });
  return sent[1];
}

test("clarification preserves the submitted year even after editing the input", async () => {
  for (const q of ["How much did we sell in 2018?", "Sales in 2018", "How many sales did we have in 2018?"]) {
    assert.deepEqual(await choose(q), { request: { metric: "total_sales",
      time_range: { start: "2018-01-01", end: "2019-01-01" } } });
  }
});
test("bare sales still uses the offline picker", async () => {
  assert.deepEqual(await choose("sales", "final_sales"), { request: { metric: "final_sales" } });
});
test("monthly breakdown survives clarification", async () => {
  assert.deepEqual(await choose("sales in 2017 by month"), { request: { metric: "total_sales",
    time_range: { start: "2017-01-01", end: "2018-01-01", grain: "month" } } });
});
test("retain complex constraints for the router instead of guessing a scope", async () => {
  assert.deepEqual(await choose("sales in SP in 2018 vs 2017"), {
    question: "Total sales in SP in 2018 vs 2017"
  });
});
