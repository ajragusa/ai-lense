"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const http = require("http");
const path = require("path");
const { JSDOM } = require("jsdom");
const { collect } = require("../src/extract.js");
const {
  isLikely,
  scoreLabel,
  pageShare,
  scoreGroups,
  expandScores,
  badgeView,
  freshPassages,
  paintLikely,
  paintBadge,
  paintSpinner,
  clearMarks,
  pruneMarks,
  watchPassages,
  createScanQueue,
} = require("../src/marks.js");
const { interpret } = require("../src/score.js");
const { handleScoreText, handleScoreTexts } = require("../src/background.js");

function documentFrom(name) {
  const html = fs.readFileSync(path.join(__dirname, "..", "fixtures", "pages", name), "utf8");
  return new JSDOM(html).window.document;
}

function installHighlight(document) {
  const highlights = new Map();
  document.defaultView.Highlight = class Highlight {
    constructor() {
      this.ranges = new Set();
    }
    add(range) {
      this.ranges.add(range);
    }
    delete(range) {
      this.ranges.delete(range);
    }
    clear() {
      this.ranges.clear();
    }
  };
  document.defaultView.CSS = {
    highlights: {
      get(name) { return highlights.get(name) || null; },
      set(name, value) { highlights.set(name, value); },
      delete(name) { highlights.delete(name); },
    },
  };
  return highlights;
}

test("one mark per likely passage, and a failure is not score 0", () => {
  const document = documentFrom("article.html");
  installHighlight(document);
  const passages = collect(document);
  const results = [
    { kind: "score", ai: 0.91 },
    { kind: "unavailable", reason: "http 500" },
  ];
  const overlay = paintLikely(document, passages, results);
  const article = document.querySelector("article");
  assert.equal(overlay.parentElement, document.body);
  assert.equal(article.contains(overlay), false);
  assert.equal(overlay.children.length, 1);
  assert.equal(overlay.children[0].textContent, "91% AI");
  assert.equal(overlay.children[0].classList.contains("red"), true);
  const marked = [...overlay.children].map((node) => node.textContent).join("\n");
  assert.equal(marked.includes("unavailable"), false);
  assert.equal(marked.includes("Jump to content"), false);
  const highlight = document.defaultView.CSS.highlights.get("ai-lens-red");
  assert.equal(highlight.ranges.size, 1);
});

test("timeline marks a tweet in its score band and not the outside paragraph", () => {
  const document = documentFrom("timeline.html");
  installHighlight(document);
  const passages = collect(document);
  assert.equal(passages.length, 1);
  const low = paintLikely(document, passages, [{ kind: "score", ai: 0.2 }]);
  assert.equal(low.children.length, 1);
  assert.equal(low.children[0].textContent, "80% Human");
  assert.equal(low.children[0].classList.contains("green"), true);
  const overlay = paintLikely(document, passages, [{ kind: "score", ai: 0.91 }]);
  assert.equal(overlay.children.length, 1);
  assert.equal(overlay.children[0].textContent, "91% AI");
  assert.equal(overlay.children[0].classList.contains("red"), true);
  const article = document.querySelector("article");
  assert.equal(article.contains(overlay), false);
});

test("a rate limit leaves a score that is already on the page", () => {
  const dom = new JSDOM("<!doctype html><body><article><p>One</p><p>Two</p></article></body>");
  const document = dom.window.document;
  const nodes = [...document.querySelectorAll("p")];
  const passages = nodes.map((node, index) => ({ id: "p" + index, text: "passage " + index, node }));
  paintLikely(document, passages, [
    { kind: "score", ai: 0.2 },
    { kind: "score", ai: 0.91 },
  ]);
  const overlay = paintLikely(document, passages, [
    { kind: "score", ai: 0.2 },
    { kind: "reason", reason: "rate limit" },
  ]);
  assert.equal(overlay.children.length, 2);
  assert.deepEqual([...overlay.children].map((node) => node.textContent).sort(), ["80% Human", "91% AI"]);
  paintLikely(document, passages, [
    { kind: "unavailable" },
    { kind: "score", ai: 0.91 },
  ]);
  assert.equal(document.getElementById("ai-lens-overlay").children.length, 1);
});

test("chips stay on one line and do not cover the chip above", () => {
  const dom = new JSDOM("<!doctype html><body><article><p></p><p></p><p></p></article></body>");
  const document = dom.window.document;
  const nodes = [...document.querySelectorAll("p")];
  nodes.forEach((node, index) => {
    node.getBoundingClientRect = () => ({ top: 100 + index * 8, right: 640, bottom: 120, left: 80, width: 560, height: 20 });
  });
  const passages = nodes.map((node, index) => ({ id: "p" + index, text: "passage " + index, node }));
  const overlay = paintLikely(document, passages, [
    { kind: "score", ai: 0.22 },
    { kind: "score", ai: 0.6 },
    { kind: "score", ai: 0.88 },
  ]);
  const tops = [...overlay.children].map((chip) => parseFloat(chip.style.top));
  assert.equal(overlay.children[0].textContent, "78% Human");
  assert.equal(overlay.children[1].textContent, "AI Assisted");
  assert.equal(overlay.children[2].textContent, "88% AI");
  assert.ok(tops[1] >= tops[0] + 30);
  assert.ok(tops[2] >= tops[1] + 30);
  const css = fs.readFileSync(path.join(__dirname, "..", "src", "overlay.css"), "utf8");
  assert.match(css, /white-space:\s*nowrap/);
  assert.match(css, /width:\s*max-content/);
  assert.match(css, /\.ai-lens-mark\.green::before[\s\S]*border-radius:\s*50%/);
  assert.match(css, /\.ai-lens-mark\.yellow::before[\s\S]*rotate\(45deg\)/);
});

test("a Smaug chip names the lean and the confidence", () => {
  const dom = new JSDOM("<!doctype html><body><article><p></p><p></p><p></p></article></body>");
  const document = dom.window.document;
  const nodes = [...document.querySelectorAll("p")];
  const passages = nodes.map((node, index) => ({ id: "p" + index, text: "passage " + index, node }));
  const overlay = paintLikely(document, passages, [
    { kind: "score", ai: 0, confidence: 0.92, verdict: "Human" },
    { kind: "score", ai: 0.6, confidence: 0.9, verdict: "Mixed" },
    { kind: "score", ai: 1, confidence: 0.986, verdict: "AI" },
  ]);
  assert.equal(overlay.children[0].textContent, "Human Written 92% confidence");
  assert.equal(overlay.children[0].classList.contains("green"), true);
  assert.equal(overlay.children[1].textContent, "AI Assisted 90% confidence");
  assert.equal(overlay.children[1].classList.contains("yellow"), true);
  assert.equal(overlay.children[2].textContent, "AI Generated 99% confidence");
  assert.equal(overlay.children[2].classList.contains("red"), true);
  const held = paintLikely(document, passages, [
    { kind: "score", ai: 0, verdict: "Human", segments: [{ label: "human", start: 0, end: 40, confidence: 0.91 }] },
    { kind: "score", ai: 0, confidence: 0.937, verdict: "Human" },
    { kind: "score", ai: 1, confidence: 0.97, verdict: "AI" },
  ]);
  assert.equal(held.children[0].textContent, "Human Written 91% confidence");
  assert.equal(held.children[0].classList.contains("green"), true);
  assert.equal(held.children[1].textContent, "Human Written 94% confidence");
  assert.equal(held.children[2].textContent, "AI Generated 97% confidence");
});

test("every numeric score is chipped and highlighted in its band", () => {
  const dom = new JSDOM("<!doctype html><body><article><p></p><p></p><p></p><p></p><p></p><p></p></article></body>");
  const document = dom.window.document;
  installHighlight(document);
  const nodes = [...document.querySelectorAll("p")];
  const passages = nodes.map((node, index) => ({ id: "p" + index, text: "passage " + index, node }));
  const results = [
    { kind: "score", ai: 0.39 },
    { kind: "score", ai: 0.4 },
    { kind: "score", ai: 0.69 },
    { kind: "score", ai: 0.7 },
    { kind: "reason", reason: "not enough to score" },
    { kind: "unavailable", reason: "http 500" },
  ];
  results.forEach((result, index) => {
    assert.equal(isLikely(result), index === 3);
  });
  const overlay = paintLikely(document, passages, results);
  assert.equal(overlay.children.length, 4);
  assert.equal(overlay.children[0].classList.contains("green"), true);
  assert.equal(overlay.children[0].textContent, "61% Human");
  assert.equal(overlay.children[1].classList.contains("green"), true);
  assert.equal(overlay.children[1].textContent, "60% Human");
  assert.equal(overlay.children[2].classList.contains("yellow"), true);
  assert.equal(overlay.children[2].textContent, "AI Assisted");
  assert.equal(overlay.children[3].classList.contains("red"), true);
  assert.equal(overlay.children[3].textContent, "70% AI");
  assert.equal(overlay.textContent.includes("not enough to score"), false);
  assert.equal(overlay.textContent.includes("unavailable"), false);
  assert.equal(document.defaultView.CSS.highlights.get("ai-lens-green").ranges.size, 2);
  assert.equal(document.defaultView.CSS.highlights.get("ai-lens-yellow").ranges.size, 1);
  assert.equal(document.defaultView.CSS.highlights.get("ai-lens-red").ranges.size, 1);
  assert.equal(document.querySelector("article").contains(overlay), false);
});

test("five local bodies highlight each score in its band", () => {
  const bodies = [
    [200, JSON.stringify({ ai: 0.39 })],
    [200, JSON.stringify({ ai: 0.55 })],
    [200, JSON.stringify({ ai: 0.91 })],
    [200, JSON.stringify({ reason: "not enough to score" })],
    [500, ""],
  ];
  const results = bodies.map(([status, body]) => interpret(status, body));
  const dom = new JSDOM("<!doctype html><body><article><p></p><p></p><p></p><p></p><p></p></article></body>");
  const document = dom.window.document;
  const nodes = [...document.querySelectorAll("p")];
  installHighlight(document);
  const passages = nodes.map((node, index) => ({ id: "p" + index, text: "passage " + index, node }));
  const overlay = paintLikely(document, passages, results);
  const css = fs.readFileSync(path.join(__dirname, "..", "src", "overlay.css"), "utf8");
  assert.equal(overlay.children.length, 3);
  assert.equal(overlay.children[0].classList.contains("green"), true);
  assert.equal(overlay.children[0].textContent, "61% Human");
  assert.equal(overlay.children[1].classList.contains("yellow"), true);
  assert.equal(overlay.children[1].textContent, "AI Assisted");
  assert.equal(overlay.children[2].classList.contains("red"), true);
  assert.equal(overlay.children[2].textContent, "91% AI");
  assert.equal(overlay.textContent.includes("not enough to score"), false);
  assert.equal(overlay.textContent.includes("unavailable"), false);
  const highlight = document.defaultView.CSS.highlights.get("ai-lens-red");
  assert.equal(highlight.ranges.size, 1);
  const range = highlight.ranges.values().next().value;
  assert.equal(range.startContainer, passages[2].node);
  assert.match(css, /\.ai-lens-mark\.green[\s\S]*#d9ead3/);
  assert.match(css, /\.ai-lens-mark\.yellow[\s\S]*#fff2cc/);
  assert.match(css, /\.ai-lens-mark\.red[\s\S]*#f3d2cf/);
  assert.match(css, /\.ai-lens-mark\.grey[\s\S]*#eeeeee/);
  assert.match(css, /::highlight\(ai-lens-red\)[\s\S]*#f3d2cf/);
  assert.match(css, /::highlight\(ai-lens-green\)[\s\S]*#d9ead3/);
  assert.equal(document.querySelector("article").contains(overlay), false);
});

test("short paragraphs are scored together, and one block score covers each of them", () => {
  const passages = [];
  for (let i = 0; i < 8; i++) {
    passages.push({ text: ("word" + i + " ").repeat(50).trim() });
  }
  const groups = scoreGroups(passages);
  const seen = groups.reduce((sum, group) => sum + group.length, 0);
  assert.equal(seen, passages.length);
  assert.ok(groups.length >= 2);
  assert.ok(groups.length < passages.length);
  for (const group of groups) {
    const words = group.join ? group.reduce((sum, passage) => sum + passage.text.split(/\s+/).length, 0) : 0;
    assert.ok(words >= 150, "group has " + words + " words");
  }
  const results = groups.map((_group, index) => ({ kind: "score", ai: index === 0 ? 0.2 : 0.8 }));
  const rows = expandScores(groups, results);
  assert.equal(rows.length, passages.length);
  assert.equal(rows[0].ai, 0.2);
  assert.equal(rows[rows.length - 1].ai, results[results.length - 1].ai);
  const share = pageShare(passages, rows);
  assert.ok(share.percent != null);
  assert.equal(share.scoredCount, passages.length);
});

test("the page badge is the length-weighted average score", () => {
  const human = "a".repeat(30);
  const machine = "b".repeat(70);
  const share = pageShare(
    [{ text: human }, { text: machine }, { text: "cccc" }],
    [
      { kind: "score", ai: 0.2 },
      { kind: "score", ai: 0.7 },
      { kind: "unavailable", reason: "http 500" },
    ]
  );
  assert.equal(share.percent, 55);
  assert.equal(share.likelyCount, 1);
  assert.equal(share.scoredCount, 2);
  const short = pageShare([{ text: "hello" }], [{ kind: "reason", reason: "not enough to score" }]);
  assert.equal(short.percent, null);
  assert.equal(short.reason, "not enough to score");
  const failed = pageShare([{ text: "hello" }], [{ kind: "unavailable", reason: "http 500" }]);
  assert.equal(failed.percent, null);
  assert.equal(failed.reason, undefined);
  const scoredBit = "a".repeat(80);
  const unscored = "b".repeat(400);
  const partial = pageShare(
    [{ text: scoredBit }, { text: scoredBit }, { text: unscored }],
    [
      { kind: "score", ai: 0.8 },
      { kind: "score", ai: 0.8 },
      { kind: "reason", reason: "not enough to score" },
    ]
  );
  assert.equal(partial.percent, null);
  assert.equal(partial.reason, undefined);
  assert.equal(partial.scoredCount, 2);
  assert.equal(partial.totalCount, 3);
  const humanBlock = "h".repeat(100);
  const machineBlock = "a".repeat(100);
  const uniform = pageShare(
    [{ text: humanBlock }, { text: humanBlock }],
    [
      { kind: "score", ai: 0, confidence: 0.9 },
      { kind: "score", ai: 0, confidence: 0.8 },
    ]
  );
  assert.equal(uniform.percent, 0);
  assert.ok(Math.abs(uniform.confidence - 0.85) < 1e-12);
  const mixed = pageShare(
    [{ text: humanBlock }, { text: machineBlock }],
    [
      { kind: "score", ai: 0, confidence: 0.9 },
      { kind: "score", ai: 1, confidence: 0.99 },
    ]
  );
  assert.equal(mixed.percent, 50);
  assert.equal(Object.hasOwn(mixed, "confidence"), false);
  assert.equal(Object.hasOwn(mixed, "verdict"), false);
  const rewritten = pageShare(
    [{ text: humanBlock }, { text: humanBlock }],
    [
      { kind: "score", ai: 0, verdict: "Human" },
      { kind: "score", ai: 0, verdict: "Human" },
    ]
  );
  assert.equal(rewritten.percent, 0);
  assert.equal(Object.hasOwn(rewritten, "confidence"), false);
  assert.equal(rewritten.verdict, "Human");
  assert.equal(scoreLabel(0, null, "Human"), "Human Written");
  const kept = pageShare(
    [{ text: humanBlock }, { text: humanBlock }],
    [
      { kind: "score", ai: 0, verdict: "Human", segments: [{ label: "human", confidence: 0.91 }] },
      { kind: "score", ai: 0, verdict: "Human", segments: [{ label: "human", confidence: 0.93 }] },
    ]
  );
  assert.equal(kept.percent, 0);
  assert.ok(Math.abs(kept.confidence - 0.92) < 1e-12);
  assert.equal(scoreLabel(kept.percent, kept.confidence, kept.verdict), "Human Written 92% confidence");
  assert.equal(scoreLabel(0, 0.937, "Human"), "Human Written 94% confidence");
  const mostlyHuman = pageShare(
    [{ text: "h".repeat(10000) }, { text: "a".repeat(40) }],
    [
      { kind: "score", ai: 0, verdict: "Human" },
      { kind: "score", ai: 1, confidence: 0.97, verdict: "AI" },
    ]
  );
  assert.equal(mostlyHuman.percent, 0);
  assert.equal(mostlyHuman.verdict, "Human");
  assert.equal(scoreLabel(mostlyHuman.percent, mostlyHuman.confidence, mostlyHuman.verdict), "Human Written");
  assert.equal(scoreLabel(25), "75% Human");
  assert.equal(scoreLabel(28), "72% Human");
  assert.equal(scoreLabel(50), "50% Human");
  assert.equal(scoreLabel(51), "AI Assisted");
  assert.equal(scoreLabel(70), "70% AI");
  assert.equal(scoreLabel(0, 0.92), "Human Written 92% confidence");
  assert.equal(scoreLabel(100, 0.986), "AI Generated 99% confidence");
  assert.equal(scoreLabel(60, 0.9), "AI Assisted 90% confidence");
  assert.equal(badgeView(null).text, "");
  assert.equal(badgeView(0).text, "100%");
  assert.equal(badgeView(0).label, "100% Human");
  assert.equal(badgeView(0, 0.92).text, "92%");
  assert.equal(badgeView(0, 0.92).label, "Human Written 92% confidence");
  assert.equal(badgeView(0, 0.92).color, "#1e7a3a");
  assert.equal(badgeView(100, 0.986).text, "99%");
  assert.equal(badgeView(100, 0.986).label, "AI Generated 99% confidence");
  assert.equal(badgeView(60, 0.9).text, "AI");
  assert.equal(badgeView(60, 0.9).label, "AI Assisted 90% confidence");
  assert.equal(badgeView(0).color, "#1e7a3a");
  assert.equal(badgeView(39).color, "#1e7a3a");
  assert.equal(badgeView(50).color, "#1e7a3a");
  assert.equal(badgeView(51).text, "AI");
  assert.equal(badgeView(51).color, "#8a6a00");
  assert.equal(badgeView(70).text, "70%");
  assert.equal(badgeView(70).label, "70% AI");
  assert.equal(badgeView(70).color, "#8c2f2a");

  const dom = new JSDOM("<!doctype html><body><article><p>Lead</p></article></body>");
  const document = dom.window.document;
  const badge = paintBadge(document, share);
  const article = document.querySelector("article");
  assert.equal(badge.textContent, "AI Assisted");
  assert.equal(badge.classList.contains("yellow"), true);
  assert.equal(badge.title, "2 scored passages");
  assert.equal(badge.parentElement, document.body);
  assert.equal(article.contains(badge), false);
  const css = fs.readFileSync(path.join(__dirname, "..", "src", "overlay.css"), "utf8");
  assert.match(css, /#ai-lens-badge[\s\S]*position:\s*fixed/);
  paintBadge(document, { percent: 10, likelyCount: 0, scoredCount: 2 });
  assert.equal(document.getElementById("ai-lens-badge").classList.contains("green"), true);
  assert.equal(document.getElementById("ai-lens-badge").textContent, "90% Human");
  paintBadge(document, { percent: 0, confidence: 0.92, scoredCount: 2 });
  assert.equal(document.getElementById("ai-lens-badge").textContent, "Human Written 92% confidence");
  paintBadge(document, { percent: 0, verdict: "Human", scoredCount: 1 });
  assert.equal(document.getElementById("ai-lens-badge").textContent, "Human Written");
  assert.equal(document.getElementById("ai-lens-badge").classList.contains("green"), true);
  paintBadge(document, { percent: 100, confidence: 0.986, scoredCount: 1 });
  assert.equal(document.getElementById("ai-lens-badge").textContent, "AI Generated 99% confidence");
  assert.equal(document.getElementById("ai-lens-badge").classList.contains("red"), true);
  const waiting = paintSpinner(document);
  assert.equal(waiting.classList.contains("ai-lens-waiting"), true);
  assert.equal(waiting.querySelector(".ai-lens-spinner").className, "ai-lens-spinner");
  assert.match(css, /@keyframes ai-lens-spin/);
  const note = paintBadge(document, short);
  assert.equal(note, document.getElementById("ai-lens-badge"));
  assert.equal(note.textContent, "not enough to score");
  assert.equal(note.classList.contains("grey"), true);
  paintBadge(document, { percent: 25, scoredCount: 2, limited: true });
  assert.equal(document.getElementById("ai-lens-badge").textContent, "75% Human");
  assert.match(document.getElementById("ai-lens-badge").title, /rate limit/);
  paintBadge(document, { percent: null, reason: "rate limit" });
  assert.equal(document.getElementById("ai-lens-badge").textContent, "rate limit");
  assert.equal(document.getElementById("ai-lens-badge").classList.contains("grey"), true);
  assert.equal(note.classList.contains("ai-lens-waiting"), false);
  assert.equal(note.querySelector(".ai-lens-spinner"), null);
  assert.equal(article.contains(note), false);
  assert.match(css, /#ai-lens-badge\.grey[\s\S]*#eeeeee/);
  assert.match(css, /#ai-lens-badge\.grey[\s\S]*nowrap/);
  paintBadge(document, partial);
  assert.equal(document.getElementById("ai-lens-badge"), null);
  paintBadge(document, failed);
  assert.equal(document.getElementById("ai-lens-badge"), null);
  clearMarks(document);
  assert.equal(document.getElementById("ai-lens-badge"), null);
});

test("content script does not read the token or interpret HTTP", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  assert.equal(source.includes("token"), false);
  assert.equal(source.includes("storage"), false);
  assert.equal(source.includes("interpret"), false);
  assert.equal(source.includes("fetch"), false);
  assert.equal(source.includes("auto-scan-state"), true);
  assert.equal(source.includes("score-passages"), true);
});

test("a passage is scored once until its text changes or a new one appears", () => {
  const document = documentFrom("article.html");
  const passages = collect(document);
  const seen = new Map();
  const first = freshPassages(passages, seen);
  assert.equal(first.length, passages.length);
  first.forEach((passage) => seen.set(passage.node, passage.text));
  assert.equal(freshPassages(passages, seen).length, 0);
  passages[0].node.textContent = passages[0].text + " more";
  const again = freshPassages(collect(document), seen);
  assert.equal(again.length, 1);
  assert.equal(again[0].node, passages[0].node);
  seen.set(again[0].node, again[0].text);
  const article = document.querySelector("article");
  const added = document.createElement("p");
  added.textContent = "A new paragraph that is long enough to be collected from the article body.";
  article.appendChild(added);
  const fresh = freshPassages(collect(document), seen);
  assert.equal(fresh.length, 1);
  assert.equal(fresh[0].node, added);
});

test("a removed passage loses its chip and highlight", () => {
  const document = documentFrom("article.html");
  const highlights = installHighlight(document);
  const passages = collect(document);
  const seen = new Map();
  passages.forEach((passage) => seen.set(passage.node, passage.text));
  paintLikely(document, passages, [
    { kind: "score", ai: 0.91 },
    { kind: "score", ai: 0.2 },
  ]);
  assert.equal(document.getElementById("ai-lens-overlay").children.length, 2);
  passages[0].node.remove();
  pruneMarks(document, seen);
  assert.equal(document.getElementById("ai-lens-overlay").children.length, 1);
  assert.equal(document.getElementById("ai-lens-overlay").children[0].textContent, "80% Human");
  assert.equal(seen.has(passages[0].node), false);
  assert.equal(seen.has(passages[1].node), true);
  assert.equal(highlights.get("ai-lens-red").ranges.size, 0);
  assert.equal(highlights.get("ai-lens-green").ranges.size, 1);
  clearMarks(document);
  assert.equal(highlights.has("ai-lens-red"), false);
  assert.equal(highlights.has("ai-lens-green"), false);
});

test("new passages are reported once after a burst, and overlay edits are ignored", async () => {
  const dom = new JSDOM("<!doctype html><body><article><p>The council met on Tuesday and approved the full budget.</p></article></body>");
  const document = dom.window.document;
  const calls = [];
  const stop = watchPassages(document, (passages) => calls.push(passages.length));
  const article = document.querySelector("article");
  const first = document.createElement("p");
  first.textContent = "A later paragraph that is long enough to count as its own passage here.";
  const second = document.createElement("p");
  second.textContent = "Another later paragraph that is also long enough to count as a passage.";
  article.appendChild(first);
  article.appendChild(second);
  await new Promise((resolve) => setTimeout(resolve, 700));
  assert.equal(calls.length, 1);
  assert.equal(calls[0], 3);
  stop();
  article.appendChild(document.createElement("p")).textContent = "This one arrives after the watcher has stopped and must be ignored entirely.";
  await new Promise((resolve) => setTimeout(resolve, 700));
  assert.equal(calls.length, 1);

  const overlay = document.createElement("div");
  overlay.id = "ai-lens-overlay";
  document.body.appendChild(overlay);
  const quiet = [];
  const stopQuiet = watchPassages(document, (passages) => quiet.push(passages.length));
  overlay.appendChild(document.createElement("div"));
  await new Promise((resolve) => setTimeout(resolve, 700));
  assert.equal(quiet.length, 0);
  stopQuiet();
});

test("a scan during a scan runs once afterward", () => {
  const started = [];
  let finish = null;
  const kick = createScanQueue((force, done) => {
    started.push(force);
    finish = done;
  });
  kick(false);
  kick(false);
  kick(true);
  assert.deepEqual(started, [false]);
  finish();
  assert.deepEqual(started, [false, true]);
  finish();
  assert.deepEqual(started, [false, true]);
});

function listen(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => resolve(server));
  });
}

test("a failed second passage leaves the first score in place", async () => {
  const server = await listen((req, res) => {
    let raw = "";
    req.on("data", (chunk) => { raw += chunk; });
    req.on("end", () => {
      if (raw.includes("FAILPASSAGE")) {
        res.writeHead(500);
        res.end("");
        return;
      }
      res.writeHead(200, { "content-type": "application/json" });
      res.end('{"ai":0.91}');
    });
  });
  const port = server.address().port;
  const chromeApi = {
    storage: {
      local: {
        get(_keys, callback) {
          callback({ endpoint: "http://127.0.0.1:" + port + "/score", token: "secret-token" });
        },
      },
    },
  };
  const document = documentFrom("article.html");
  const passages = collect(document);
  passages[1].text = "FAILPASSAGE " + passages[1].text;
  const scored = await handleScoreTexts(passages.map((passage) => passage.text), chromeApi, fetch);
  const overlay = paintLikely(document, passages, scored.results);
  assert.equal(overlay.children.length, 1);
  assert.equal(overlay.children[0].textContent, "91% AI");
  assert.equal(overlay.textContent.includes("unavailable"), false);
  assert.equal(document.querySelector("article").contains(overlay), false);
  server.close();
});

test("twenty local passages finish within 20 times one call", async () => {
  let calls = 0;
  const server = await listen((req, res) => {
    let raw = "";
    req.on("data", (chunk) => { raw += chunk; });
    req.on("end", () => {
      calls += 1;
      const count = (raw.match(/Passage \d+:/g) || []).length;
      res.writeHead(200, { "content-type": "application/json" });
      if (count > 1) {
        const scores = [];
        for (let i = 0; i < count; i++) scores.push(0.42);
        res.end(JSON.stringify({ scores: scores }));
        return;
      }
      res.end('{"ai":0.42}');
    });
  });
  const port = server.address().port;
  const chromeApi = {
    storage: {
      local: {
        get(_keys, callback) {
          callback({ endpoint: "http://127.0.0.1:" + port + "/score", token: "t" });
        },
      },
    },
  };
  const one = await handleScoreText("The council met on Tuesday and approved the budget.", chromeApi, fetch);
  const texts = [];
  for (let i = 0; i < 20; i++) {
    texts.push("Passage " + i + " is long enough to be scored on its own in this fixture.");
  }
  const many = await handleScoreTexts(texts, chromeApi, fetch);
  assert.equal(calls, 2);
  assert.equal(many.results.length, 20);
  assert.equal(many.results[0].ai, 0.42);
  assert.equal(many.results[19].ai, 0.42);
  assert.ok(many.elapsedMs < one.elapsedMs * 20, "scan " + many.elapsedMs.toFixed(3) + " ms, one call " + one.elapsedMs.toFixed(3) + " ms");
  server.close();
});
