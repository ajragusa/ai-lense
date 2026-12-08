"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("http");
const { JSDOM } = require("jsdom");
const { buildScoreRequest, formatResult, bindPopup } = require("../src/popup.js");
const { handleScoreText } = require("../src/background.js");

const PASSAGE = "The council met on Tuesday.";

test("popup request keeps the token out of the body", () => {
  const request = buildScoreRequest("http://127.0.0.1:9/v1/chat/completions", "secret-token", PASSAGE, "local");
  const body = JSON.parse(request.body);
  assert.equal(request.method, "POST");
  assert.equal(body.model, "local");
  assert.equal(body.messages[1].content, PASSAGE);
  assert.equal(body.messages[0].role, "system");
  assert.equal(request.headers.authorization, "Bearer secret-token");
  assert.equal(request.body.includes("secret-token"), false);
  assert.equal(Object.hasOwn(body, "text"), false);
});

test("an empty model is left off the chat request", () => {
  const body = JSON.parse(buildScoreRequest("http://127.0.0.1:9/v1/chat/completions", "", PASSAGE, "").body);
  assert.equal(Object.hasOwn(body, "model"), false);
});

test("a missing token adds no authorization header", () => {
  const request = buildScoreRequest("http://127.0.0.1:9/score", "", PASSAGE);
  assert.equal(Object.hasOwn(request.headers, "authorization"), false);
});

test("formatResult never prints a failed call as score 0", () => {
  assert.equal(formatResult({ kind: "score", ai: 0.91 }), "score 0.91");
  assert.equal(formatResult({ kind: "score", ai: 0 }), "score 0");
  assert.equal(formatResult({ kind: "unavailable", reason: "http 500" }), "unavailable");
});

function listen(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => resolve(server));
  });
}

test("popup click shows the mock score and then unavailable", async () => {
  let mode = "ok";
  const server = await listen((req, res) => {
    if (mode === "ok") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end('{"ai":0.91}');
      return;
    }
    res.writeHead(500);
    res.end("");
  });
  const port = server.address().port;
  const endpoint = "http://127.0.0.1:" + port + "/score";
  const stored = {};
  const chromeApi = {
    storage: {
      local: {
        get(_keys, callback) { callback({ ...stored }); },
        set(values, callback) { Object.assign(stored, values); callback(); },
      },
    },
    runtime: {
      sendMessage(message, callback) {
        handleScoreText(message.text, chromeApi, fetch).then((payload) => callback(payload.result));
      },
    },
  };

  const dom = new JSDOM(`<!doctype html><body>
    <input id="endpoint">
    <input id="token">
    <textarea id="passage"></textarea>
    <button id="score-passage" type="button">Score passage</button>
    <p id="result"></p>
  </body>`);
  const document = dom.window.document;
  bindPopup(document, chromeApi);
  document.getElementById("endpoint").value = endpoint;
  document.getElementById("token").value = "secret-token";
  document.getElementById("passage").value = PASSAGE;

  document.getElementById("score-passage").click();
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(document.getElementById("result").textContent, "score 0.91");
  assert.equal(stored.token, "secret-token");
  assert.equal(JSON.stringify(document.body.innerHTML).includes("secret-token"), false);

  mode = "fail";
  document.getElementById("score-passage").click();
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(document.getElementById("result").textContent, "unavailable");
  assert.equal(document.getElementById("result").textContent.includes("0"), false);

  server.close();
});

test("worker p95 against a local mock stays under 50 ms", async () => {
  const server = await listen((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end('{"ai":0.91}');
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
  await handleScoreText(PASSAGE, chromeApi, fetch);
  const samples = [];
  for (let i = 0; i < 20; i++) {
    const payload = await handleScoreText(PASSAGE, chromeApi, fetch);
    samples.push(payload.elapsedMs);
    assert.equal(payload.result.kind, "score");
    assert.equal(payload.result.ai, 0.91);
  }
  samples.sort((a, b) => a - b);
  const p95 = samples[Math.floor(samples.length * 0.95)];
  assert.ok(p95 < 50, "worker p95 " + p95.toFixed(3) + " ms");
  server.close();
});
