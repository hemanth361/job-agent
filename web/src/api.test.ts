import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError, errorMessage, request, type Fetch } from "./api";

function fake(status: number, body: unknown, seen: { url?: string; init?: RequestInit } = {}): Fetch {
  return async (url, init) => {
    seen.url = url;
    seen.init = init;
    return new Response(body === undefined ? "not json" : JSON.stringify(body), { status });
  };
}

test("sends the bearer token only when there is one", async () => {
  const seen: { init?: RequestInit } = {};
  await request("/api/summary", {}, fake(200, {}, seen), "t0k");
  assert.equal(new Headers(seen.init?.headers).get("authorization"), "Bearer t0k");
  await request("/api/summary", {}, fake(200, {}, seen), "");
  assert.equal(new Headers(seen.init?.headers).has("authorization"), false);
});

test("a JSON body gets a content type", async () => {
  const seen: { init?: RequestInit } = {};
  await request("/api/jobs/k/status", { method: "POST", body: "{}" }, fake(200, {}, seen), "");
  assert.equal(new Headers(seen.init?.headers).get("content-type"), "application/json");
});

test("errors keep the status and FastAPI's message", async () => {
  await assert.rejects(request("/x", {}, fake(409, { detail: "scored -> offer is not allowed. Send force: true" }), ""),
    (e: unknown) => e instanceof ApiError && e.status === 409 && e.message.includes("Send force"));
  await assert.rejects(request("/x", {}, fake(401, { detail: "missing or wrong bearer token" }), ""),
    (e: unknown) => e instanceof ApiError && e.status === 401);
  await assert.rejects(request("/x", {}, fake(502, undefined), ""), // a proxy's HTML error page
    (e: unknown) => e instanceof ApiError && e.message === "request failed (502)");
});

test("validation errors are joined", () => {
  assert.equal(errorMessage(422, { detail: [{ msg: "too long" }, { msg: "bad" }] }), "too long; bad");
  assert.equal(errorMessage(500, null), "request failed (500)");
});
