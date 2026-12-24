import assert from "node:assert/strict";
import { test } from "node:test";

import { DEFAULTS, PAGE_SIZE, apiQuery, fromSearch, toSearch, update, type Filters } from "./filters";

test("defaults give a clean URL and read back as defaults", () => {
  assert.equal(toSearch(DEFAULTS), "");
  assert.deepEqual(fromSearch(""), DEFAULTS);
});

test("every field round-trips through the address bar", () => {
  const f: Filters = { tab: "closed", q: "Beta 100% Labs", minScore: 80, remote: false, sort: "company",
                       order: "asc", page: 2 };
  const search = toSearch(f);
  assert.equal(search, "?tab=closed&q=Beta+100%25+Labs&min=80&remote=0&sort=company&order=asc&page=3");
  assert.deepEqual(fromSearch(search), f);
});

test("malformed or hostile params fall back to defaults instead of reaching the API", () => {
  const f = fromSearch("?tab=__proto__&min=-5&remote=yes&sort=score;drop&order=sideways&page=0");
  assert.deepEqual(f, DEFAULTS);
  assert.equal(fromSearch("?min=101").minScore, null);
  assert.equal(fromSearch("?min=7.5").minScore, null);
  assert.equal(fromSearch("?page=abc").page, 0);
  assert.equal(fromSearch(`?q=${"x".repeat(500)}`).q.length, 200); // the API's max_length
});

test("API query maps tabs to statuses and pages to offsets", () => {
  const p = new URLSearchParams(apiQuery({ ...DEFAULTS, tab: "closed", page: 3, minScore: 70, remote: true }));
  assert.deepEqual(p.getAll("status"), ["rejected", "withdrawn", "skipped", "closed", "blocked"]);
  assert.equal(p.get("offset"), String(3 * PAGE_SIZE));
  assert.equal(p.get("limit"), String(PAGE_SIZE));
  assert.equal(p.get("min_score"), "70");
  assert.equal(p.get("remote"), "true");
  assert.equal(new URLSearchParams(apiQuery(DEFAULTS)).getAll("status").length, 0); // "All" sends none
  assert.equal(new URLSearchParams(apiQuery({ ...DEFAULTS, q: "   " })).has("q"), false);
});

test("changing a filter goes back to page 1, paging keeps the filters", () => {
  const onPage3 = { ...DEFAULTS, q: "sdet", page: 2 };
  assert.equal(update(onPage3, { tab: "applied" }).page, 0);
  assert.deepEqual(update(onPage3, { page: 3 }), { ...onPage3, page: 3 });
});
