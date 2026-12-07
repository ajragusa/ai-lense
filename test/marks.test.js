"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const http = require("http");
const path = require("path");
const { JSDOM } = require("jsdom");
const { collect } = require("../src/extract.js");
const { paintMarks } = require("../src/marks.js");
const { handleScoreText, handleScoreTexts } = require("../src/background.js");

function documentFrom(name) {
  const html = fs.readFileSync(path.join(__dirname, "..", "fixtures", "pages", name), "utf8");
  return new JSDOM(html).window.document;
}

test("one mark per passage, and a failure is not score 0", () => {
  const document = documentFrom("article.html");
  const passages = collect(document);
  const results = [
    { kind: "score", ai: 0.91 },
    { kind: "unavailable", reason: "http 500" },
  ];
  const overlay = paintMarks(document, passages, results);
  const article = document.querySelector("article");
  assert.equal(overlay.parentElement, document.body);
  assert.equal(article.contains(overlay), false);
  assert.equal(overlay.children.length, passages.length);
  assert.equal(overlay.children[0].textContent, "AI 0.91");
  assert.equal(overlay.children[1].textContent, "unavailable");
  assert.equal(overlay.children[1].dataset.kind, "unavailable");
  const marked = [...overlay.children].map((node) => node.textContent).join("\n");
  assert.equal(marked.includes("Jump to content"), false);
});

test("timeline marks the tweet and not the outside paragraph", () => {
  const document = documentFrom("timeline.html");
  const passages = collect(document);
  const overlay = paintMarks(document, passages, [{ kind: "score", ai: 0.2 }]);
  assert.equal(passages.length, 1);
  assert.equal(overlay.children.length, 1);
  assert.equal(overlay.children[0].textContent, "AI 0.2");
  assert.equal(overlay.children[0].classList.contains("low"), true);
  const article = document.querySelector("article");
  assert.equal(article.contains(overlay), false);
});

test("content script does not read the token or interpret HTTP", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  assert.equal(source.includes("token"), false);
  assert.equal(source.includes("storage"), false);
  assert.equal(source.includes("interpret"), false);
  assert.equal(source.includes("fetch"), false);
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
      const body = JSON.parse(raw);
      if (String(body.text).includes("FAILPASSAGE")) {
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
  const overlay = paintMarks(document, passages, scored.results);
  assert.equal(overlay.children[0].textContent, "AI 0.91");
  assert.equal(overlay.children[1].textContent, "unavailable");
  server.close();
});

test("twenty local passages finish within 20 times one call", async () => {
  const server = await listen((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end('{"ai":0.42}');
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
  assert.equal(many.results.length, 20);
  assert.equal(many.results[0].ai, 0.42);
  assert.ok(many.elapsedMs < one.elapsedMs * 20, "scan " + many.elapsedMs.toFixed(3) + " ms, one call " + one.elapsedMs.toFixed(3) + " ms");
  server.close();
});
