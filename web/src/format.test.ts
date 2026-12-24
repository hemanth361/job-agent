import assert from "node:assert/strict";
import { test } from "node:test";

import { ago, bars, pageLabel, percent, safeUrl, score, statusLabel, statusTone } from "./format";

const NOW = new Date("2026-12-24T10:00:00Z");

test("relative times", () => {
  assert.equal(ago("2026-12-24T09:59:30Z", NOW), "just now");
  assert.equal(ago("2026-12-24T10:05:00Z", NOW), "just now"); // a clock a bit ahead never says "-5m ago"
  assert.equal(ago("2026-12-24T09:55:00Z", NOW), "5m ago");
  assert.equal(ago("2026-12-24T04:00:00Z", NOW), "6h ago");
  assert.equal(ago("2026-12-21T10:00:00Z", NOW), "3d ago");
  assert.equal(ago("2026-11-01T10:00:00Z", NOW), "1 Nov 2026");
  assert.equal(ago("not a date", NOW), "");
});

test("numbers", () => {
  assert.equal(score(null), "–");
  assert.equal(score(87.6), "88");
  assert.equal(percent(null), "–"); // nothing applied yet: no rate, not 0%
  assert.equal(percent(0), "0%");
  assert.equal(percent(0.333), "33%");
});

test("page labels", () => {
  assert.equal(pageLabel(0, 50, 428), "1–50 of 428");
  assert.equal(pageLabel(400, 28, 428), "401–428 of 428");
  assert.equal(pageLabel(0, 0, 0), "0 jobs");
  assert.equal(pageLabel(500, 0, 428), "0 of 428");
});

test("status labels and tones", () => {
  assert.equal(statusLabel("linkedin-handoff"), "Linkedin handoff");
  assert.equal(statusLabel("interviewing"), "Interviewing");
  assert.equal(statusTone("offer"), "good");
  assert.equal(statusTone("rejected"), "bad");
  assert.equal(statusTone("applied"), "active");
  assert.equal(statusTone("closed"), "muted");
  assert.equal(statusTone("linkedin-handoff"), "neutral");
});

test("bars scale to the busiest day and never hide a non-zero day", () => {
  assert.deepEqual(bars([0, 0], 40), [0, 0]);
  assert.deepEqual(bars([1, 100, 50, 0], 40), [2, 40, 20, 0]);
  assert.deepEqual(bars([], 40), []);
});

test("only http(s) postings become links", () => {
  assert.equal(safeUrl("https://jobs.example.com/a?b=1"), "https://jobs.example.com/a?b=1");
  for (const bad of ["javascript:alert(1)", " JaVaScRiPt:alert(1)", "data:text/html,x", "/relative", ""]) {
    assert.equal(safeUrl(bad), null);
  }
});
