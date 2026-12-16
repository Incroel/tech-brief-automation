import { test } from "node:test";
import assert from "node:assert/strict";

import worker, { _internals } from "../src/index.js";

const { isTier0, parseRetryAfterSeconds, adaptiveDelayMinutes } = _internals;

test("tier0 classification flags high-velocity sources only", () => {
  assert.equal(isTier0("https://www.heise.de/rss/heise.rdf"), true);
  assert.equal(isTier0("https://techcrunch.com/feed/"), true);
  assert.equal(isTier0("https://openai.com/news/rss.xml"), true);
  assert.equal(isTier0("https://nicerblog.example/feed"), false);
});

test("retry-after parsing (delta seconds and HTTP date)", () => {
  const now = Date.parse("2026-12-16T12:00:00Z");
  assert.equal(parseRetryAfterSeconds("120", now), 120);
  assert.equal(parseRetryAfterSeconds("Wed, 16 Dec 2026 12:30:00 GMT", now), 1800);
  assert.equal(parseRetryAfterSeconds("garbage", now), null);
  assert.equal(parseRetryAfterSeconds(null, now), null);
});

test("adaptive delay: changed=5m, quiet decays, errors back off, Retry-After wins", () => {
  const now = Date.parse("2026-12-16T12:00:00Z");
  assert.equal(adaptiveDelayMinutes({ changed: true }, now), 5);
  assert.equal(adaptiveDelayMinutes({ changed: false, lastChangedMs: now - 30 * 60000 }, now), 5);
  assert.equal(adaptiveDelayMinutes({ changed: false, lastChangedMs: now - 3 * 3600000 }, now), 15);
  assert.equal(adaptiveDelayMinutes({ changed: false, lastChangedMs: now - 48 * 3600000 }, now), 60);
  assert.equal(adaptiveDelayMinutes({ changed: false }, now), 15);
  assert.equal(adaptiveDelayMinutes({ consecutiveErrors: 2, retryAfterSeconds: null }, now), 10);
  assert.equal(adaptiveDelayMinutes({ consecutiveErrors: 1, retryAfterSeconds: 7200 }, now), 120);
});

test("scheduled handler without token does not throw", async () => {
  const env = {};
  const ctx = { waitUntil(p) { this.p = p; } };
  await worker.scheduled({ scheduledTime: Date.now(), cron: "* * * * *" }, env, ctx);
  assert.equal(ctx.p, undefined); // returns early on TOKEN_NOT_SET
});

test("health endpoint reports db/token flags", async () => {
  const res = await worker.fetch(new Request("https://example.dev/health"), {});
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.db_configured, false);
  assert.equal(body.workflow, "discover.yml");
});
