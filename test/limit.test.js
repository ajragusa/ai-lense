"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { createPassageLimit, TAB_LIMIT, GLOBAL_LIMIT, WINDOW_MS } = require("../src/limit.js");

test("a tab can send one page, then the next passages wait", () => {
  const limit = createPassageLimit({ tabLimit: 2, globalLimit: 10, windowMs: 1000 });
  assert.deepEqual(limit.take(4, 2, 0), { allowed: 2, limited: 0 });
  assert.deepEqual(limit.take(4, 3, 10), { allowed: 0, limited: 3 });
  assert.deepEqual(limit.take(4, 3, 1000), { allowed: 2, limited: 1 });
});

test("tabs share one extension budget", () => {
  const limit = createPassageLimit({ tabLimit: 4, globalLimit: 3, windowMs: 1000 });
  assert.deepEqual(limit.take(1, 2, 0), { allowed: 2, limited: 0 });
  assert.deepEqual(limit.take(2, 2, 10), { allowed: 1, limited: 1 });
  assert.deepEqual(limit.take(2, 2, 1000), { allowed: 2, limited: 0 });
});

test("the default budget covers a long page once a minute", () => {
  assert.equal(TAB_LIMIT, 48);
  assert.equal(GLOBAL_LIMIT, 120);
  assert.equal(WINDOW_MS, 60000);
  const limit = createPassageLimit();
  assert.deepEqual(limit.take(7, 48, 0), { allowed: 48, limited: 0 });
  assert.deepEqual(limit.take(7, 1, 1), { allowed: 0, limited: 1 });
  assert.deepEqual(limit.take(8, 120, 1), { allowed: 48, limited: 72 });
});
