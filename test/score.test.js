"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { interpret, interpretList } = require("../src/score.js");
const cases = require("../fixtures/responses/cases.json");

const expected = [
  { name: "classifier high", kind: "score", ai: 0.91 },
  { name: "classifier human", kind: "score", ai: 0 },
  { name: "chat json", kind: "score", ai: 0.64 },
  { name: "chat with think", kind: "score", ai: 0.2 },
  { name: "http 500", kind: "unavailable", reason: "http 500" },
  { name: "empty 200", kind: "unavailable", reason: "not json" },
  { name: "ok without a score", kind: "unavailable", reason: "no ai probability in 0..1" },
  { name: "score above 1", kind: "unavailable", reason: "no ai probability in 0..1" },
];

test("fixture cases", () => {
  assert.equal(cases.length, expected.length);
  for (let i = 0; i < cases.length; i++) {
    const entry = cases[i];
    const want = expected[i];
    assert.equal(entry.name, want.name);
    const result = interpret(entry.status, entry.body);
    assert.equal(result.kind, want.kind);
    if (want.kind === "score") {
      assert.equal(result.ai, want.ai);
    } else {
      assert.equal(Object.hasOwn(result, "ai"), false);
      assert.equal(result.reason, want.reason);
    }
  }
});

test("payload.score of 0.5", () => {
  const result = interpret(200, JSON.stringify({ score: 0.5 }));
  assert.equal(result.kind, "score");
  assert.equal(result.ai, 0.5);
});

test("chat reply wrapped in a fence", () => {
  const body = JSON.stringify({
    choices: [{ message: { content: "```json\n{\"ai\": 0.7}\n```" } }],
  });
  const result = interpret(200, body);
  assert.equal(result.kind, "score");
  assert.equal(result.ai, 0.7);
});

test("payload.probability of 0.25", () => {
  const result = interpret(200, JSON.stringify({ probability: "0.25" }));
  assert.equal(result.kind, "score");
  assert.equal(result.ai, 0.25);
});

test("a chat reply can score every passage in one list", () => {
  const body = JSON.stringify({
    choices: [{ message: { content: "```json\n{\"scores\":[0.2, 0.81]}\n```" } }],
  });
  const scores = interpretList(200, body, 2);
  assert.equal(scores[0].ai, 0.2);
  assert.equal(scores[1].ai, 0.81);
  const bare = interpretList(200, JSON.stringify([0.1, 0.4]), 2);
  assert.equal(bare[0].ai, 0.1);
  assert.equal(bare[1].ai, 0.4);
  const mixed = interpretList(200, JSON.stringify([{ ai: 0.2, raw: 1 }, { reason: "not enough to score" }]), 2);
  assert.equal(mixed[0].kind, "score");
  assert.equal(mixed[0].ai, 0.2);
  assert.equal(mixed[1].kind, "reason");
  assert.equal(mixed[1].reason, "not enough to score");
  assert.equal(interpretList(200, JSON.stringify({ ai: 0.5 }), 2), null);
  assert.equal(interpretList(200, JSON.stringify({ scores: [0.2] }), 2), null);
  assert.equal(interpretList(500, "", 2), null);
});

test("a Smaug reply keeps its ai and its confidence", () => {
  const body = JSON.stringify({
    ai: 0.6,
    raw: 0,
    verdict: "Mixed",
    share: { human: 0, ai_assisted: 1, ai_generated: 0 },
    segments: [{ label: "ai_assisted", start: 0, end: 40, confidence: 0.9 }],
  });
  const result = interpret(200, body);
  assert.equal(result.kind, "score");
  assert.equal(result.ai, 0.6);
  assert.equal(result.verdict, "Mixed");
  assert.equal(result.confidence, 0.9);
  const stated = interpret(200, JSON.stringify({
    ai: 0,
    verdict: "Human",
    confidence: 0.92,
    segments: [{ label: "human", start: 0, end: 10, confidence: 0.2 }],
  }));
  assert.equal(stated.confidence, 0.92);
  assert.equal(stated.verdict, "Human");
  const weighted = interpret(200, JSON.stringify({
    ai: 1,
    verdict: "AI",
    segments: [
      { label: "human", start: 0, end: 10, confidence: 0.4 },
      { label: "ai_generated", start: 10, end: 90, confidence: 0.95 },
    ],
  }));
  assert.ok(Math.abs(weighted.confidence - (80 / 90)) < 1e-12);
  const plain = interpret(200, JSON.stringify({ ai: 0, raw: -1.2 }));
  assert.equal(Object.hasOwn(plain, "confidence"), false);
  assert.equal(Object.hasOwn(plain, "verdict"), false);
  const rewritten = interpret(200, JSON.stringify({
    ai: 0,
    raw: 0,
    verdict: "Human",
    share: { human: 1, ai_assisted: 0, ai_generated: 0 },
    segments: [{ label: "human", start: 0, end: 120, confidence: 0.937 }],
  }));
  assert.equal(rewritten.verdict, "Human");
  assert.equal(rewritten.confidence, 0.937);
  const stripped = interpret(200, JSON.stringify({
    ai: 0,
    raw: 0,
    verdict: "human",
    share: { human: 1, ai_assisted: 0, ai_generated: 0 },
    segments: [{ label: "human", start: 0, end: 120 }],
  }));
  assert.equal(stripped.verdict, "Human");
  assert.equal(Object.hasOwn(stripped, "confidence"), false);
  assert.equal(stripped.ai, 0);
  const onSegment = interpret(200, JSON.stringify({
    ai: 0,
    verdict: "Human",
    segments: [{ label: "human", start: 0, end: 80, confidence: 0.91 }],
  }));
  assert.equal(onSegment.verdict, "Human");
  assert.ok(Math.abs(onSegment.confidence - 0.91) < 1e-12);
  const offsets = interpret(200, JSON.stringify({
    ai: 0,
    verdict: "Human",
    segments: [{ label: "human", char_start: 0, char_end: 40, confidence: 0.88 }],
  }));
  assert.ok(Math.abs(offsets.confidence - 0.88) < 1e-12);
  const bare = interpret(200, JSON.stringify({
    ai: 0,
    verdict: "Human",
    segments: [{ label: "human", confidence: 0.937 }],
  }));
  assert.ok(Math.abs(bare.confidence - 0.937) < 1e-12);
});

test("a body with only the short-passage reason has no ai", () => {
  const short = interpret(200, JSON.stringify({ reason: "not enough to score" }));
  assert.equal(short.kind, "reason");
  assert.equal(short.reason, "not enough to score");
  assert.equal(Object.hasOwn(short, "ai"), false);
  const failed = interpret(500, "");
  assert.equal(failed.kind, "unavailable");
  assert.equal(Object.hasOwn(failed, "ai"), false);
});
