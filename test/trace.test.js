"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");
const { JSDOM } = require("jsdom");

const {
  startSpan,
  endSpan,
  parseTraceparent,
  otlpPayload,
  collectorUrl,
  parseOtelHeaders,
  resultKind,
} = require("../src/trace.js");
const { scoreTexts } = require("../src/client.js");
const { handleScoreTexts, flushTraces } = require("../src/background.js");
const { bindPopup } = require("../src/popup.js");

const PASSAGE = "UNIQUE_PASSAGE_SHOULD_NOT_EXPORT in the trace payload.";

test("a child span keeps the trace id and drops the passage", () => {
  const parent = startSpan("page.score", null, { passage_count: 2, text: PASSAGE, token: "secret-token" });
  const child = startSpan("http.post", parent.traceparent, { passage_count: 1, mode: "scorer" });
  const parsed = parseTraceparent(child.traceparent);
  assert.equal(parsed.traceId, parent.traceId);
  assert.equal(parsed.spanId, child.spanId);
  assert.equal(child.parentSpanId, parent.spanId);
  assert.equal(parent.attributes.text, undefined);
  assert.equal(parent.attributes.token, undefined);
  assert.equal(parent.attributes.passage_count, 2);
  const record = endSpan(child, { "http.status_code": 200, result: "score", body: PASSAGE });
  const encoded = JSON.stringify(otlpPayload([record, endSpan(parent, { result: "score" })]));
  assert.equal(encoded.includes(PASSAGE), false);
  assert.equal(encoded.includes("secret-token"), false);
  assert.equal(encoded.includes("page.score"), true);
  assert.equal(encoded.includes("http.post"), true);
  assert.equal(encoded.includes(parent.traceId), true);
  assert.equal(collectorUrl("http://127.0.0.1:4318/"), "http://127.0.0.1:4318/v1/traces");
  assert.equal(collectorUrl("http://127.0.0.1:4318/v1/traces"), "http://127.0.0.1:4318/v1/traces");
  assert.equal(collectorUrl("file:///tmp/traces"), "");
  assert.deepEqual(parseOtelHeaders("Authorization=Bearer%20otel-secret"), {
    Authorization: "Bearer otel-secret",
  });
  assert.equal(resultKind([{ kind: "score" }, { kind: "unavailable" }]), "mixed");
});

test("a score request carries traceparent and a fallback is its own span", async () => {
  const parent = startSpan("score-passages");
  const spans = [];
  const seen = [];
  let calls = 0;
  const fetchImpl = async (_url, options) => {
    seen.push(options);
    calls += 1;
    if (calls === 1) {
      return { status: 200, text: async () => JSON.stringify({ ai: 0.5 }) };
    }
    const body = JSON.parse(options.body);
    const ai = String(body.text).includes("Second") ? 0.9 : 0.2;
    return { status: 200, text: async () => JSON.stringify({ ai: ai }) };
  };
  const trace = {
    start(name, attributes) {
      return startSpan(name, parent.traceparent, attributes);
    },
    end(span, attributes) {
      spans.push(endSpan(span, attributes));
    },
  };
  const texts = [PASSAGE, "Second passage is long enough to score on its own."];
  const results = await scoreTexts("http://127.0.0.1:9/score", "secret-token", texts, fetchImpl, "", "scorer", trace);
  assert.equal(results[0].ai, 0.2);
  assert.equal(results[1].ai, 0.9);
  assert.equal(seen.length, 3);
  assert.equal(seen[0].headers.authorization, "Bearer secret-token");
  assert.match(seen[0].headers.traceparent, /^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
  assert.equal(seen[0].headers.traceparent.slice(3, 35), parent.traceId);
  assert.equal(spans[0].attributes.result, "fallback");
  assert.equal(spans[0].attributes.bulk, true);
  assert.equal(spans.length, 3);
  const encoded = JSON.stringify(otlpPayload(spans));
  assert.equal(encoded.includes(PASSAGE), false);
  assert.equal(encoded.includes("secret-token"), false);
  assert.equal(encoded.includes("Bearer"), false);
});

test("the service worker exports the trace without the passage", async () => {
  const posts = [];
  const collector = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      posts.push({
        url: req.url,
        authorization: req.headers.authorization,
        body: Buffer.concat(chunks).toString("utf8"),
      });
      res.writeHead(200, { "content-type": "application/json" });
      res.end("{}");
    });
  });
  await new Promise((resolve) => collector.listen(0, "127.0.0.1", resolve));
  const scoreHeaders = [];
  const scoreServer = http.createServer((req, res) => {
    scoreHeaders.push(req.headers.traceparent || "");
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify([{ ai: 0.25 }]));
    });
  });
  await new Promise((resolve) => scoreServer.listen(0, "127.0.0.1", resolve));
  const endpoint = "http://127.0.0.1:" + scoreServer.address().port + "/score";
  const stored = {
    mode: "scorer",
    scorerEndpoint: endpoint,
    scorerToken: "secret-token",
    otelEndpoint: "http://127.0.0.1:" + collector.address().port,
    otelHeaders: "Authorization=Bearer%20otel-secret",
  };
  const page = startSpan("score");
  try {
    const scored = await handleScoreTexts([PASSAGE], memoryChrome(stored), fetch, page.traceparent);
    await flushTraces();
    assert.equal(scored.results[0].ai, 0.25);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].url, "/v1/traces");
    assert.equal(posts[0].authorization, "Bearer otel-secret");
    assert.equal(posts[0].body.includes(PASSAGE), false);
    assert.equal(posts[0].body.includes("secret-token"), false);
    assert.equal(posts[0].body.includes("score-passages"), true);
    assert.equal(posts[0].body.includes("http.post"), true);
    assert.equal(posts[0].body.includes("storage.read"), true);
    assert.equal(posts[0].body.includes(page.traceId), true);
    assert.match(scoreHeaders[0], new RegExp("^00-" + page.traceId + "-[0-9a-f]{16}-01$"));
    const httpSpan = JSON.parse(posts[0].body).resourceSpans[0].scopeSpans[0].spans.find((span) => span.name === "http.post");
    assert.equal(scoreHeaders[0].slice(36, 52), httpSpan.spanId);
    assert.equal(httpSpan.parentSpanId.length, 16);
  } finally {
    collector.close();
    scoreServer.close();
  }
});

test("a page scan continues one trace and leaves the passage out of it", async () => {
  const messages = [];
  const traceCode = fs.readFileSync(path.join(__dirname, "..", "src", "trace.js"), "utf8");
  const contentCode = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  const context = {
    chrome: {
      runtime: {
        onMessage: { addListener() {} },
        sendMessage(message) {
          messages.push(message);
          if (message.type === "score-passages") return Promise.resolve([{ kind: "score", ai: 0.2 }]);
          return Promise.resolve();
        },
      },
    },
    crypto: webcrypto,
    document: { visibilityState: "hidden" },
    AILens: {
      collect() {
        return [{ id: "block-0", text: PASSAGE, node: {} }];
      },
      paintLikely() {},
      pageShare() {
        return { percent: 20, scoredCount: 1, totalCount: 1 };
      },
    },
  };
  vm.createContext(context);
  vm.runInContext(traceCode, context);
  vm.runInContext(contentCode, context);
  let replied = null;
  const keep = context.chrome.runtime.onMessage.addListener;
  assert.equal(typeof keep, "function");
  const listeners = [];
  context.chrome.runtime.onMessage = {
    addListener(fn) { listeners.push(fn); },
  };
  // content.js already registered on the stub. Re-run is a no-op once scanBound is set.
  const source = contentCode.replace("if (lens.scanBound) return;", "if (false) return;");
  const second = {
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          messages.push(message);
          if (message.type === "score-passages") return Promise.resolve([{ kind: "score", ai: 0.2 }]);
          return Promise.resolve({ enabled: false });
        },
      },
    },
    crypto: webcrypto,
    document: { visibilityState: "hidden" },
    AILens: context.AILens,
  };
  vm.createContext(second);
  vm.runInContext(traceCode, second);
  vm.runInContext(source, second);
  assert.equal(listeners.length, 1);
  const held = listeners[0]({ type: "scan" }, {}, (response) => { replied = response; });
  assert.equal(held, true);
  await new Promise((resolve) => setImmediate(resolve));
  const scored = messages.find((message) => message.type === "score-passages");
  assert.equal(scored.texts[0], PASSAGE);
  assert.match(scored.traceparent, /^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
  const exported = messages.filter((message) => message.type === "trace-export");
  assert.ok(exported.length >= 1);
  const encoded = JSON.stringify(exported);
  assert.equal(encoded.includes(PASSAGE), false);
  assert.equal(encoded.includes("extract"), true);
  assert.equal(encoded.includes("paint"), true);
  assert.equal(encoded.includes("page.score"), true);
  assert.equal(replied.passages, 1);
  const content = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  assert.equal(content.includes("token"), false);
  assert.equal(content.includes("storage"), false);
  assert.equal(content.includes("interpret"), false);
  assert.equal(content.includes("fetch"), false);
});

test("the collector URL survives a mode switch", () => {
  const stored = {};
  const html = fs.readFileSync(path.join(__dirname, "..", "src", "popup.html"), "utf8");
  const dom = new JSDOM(html);
  const document = dom.window.document;
  bindPopup(document, memoryChrome(stored));
  assert.equal(document.getElementById("advanced-panel").open, false);
  assert.equal(document.getElementById("advanced-panel").textContent.includes("A page goes out as one chat prompt"), true);
  assert.equal(document.querySelector("#panel > #mode-help"), null);
  document.getElementById("otel-endpoint").value = "http://127.0.0.1:4318";
  document.getElementById("otel-headers").value = "Authorization=Bearer otel-secret";
  document.getElementById("otel-endpoint").dispatchEvent(new dom.window.Event("change"));
  document.getElementById("endpoint").value = "http://llm.example/v1/chat/completions";
  chooseMode(document, dom.window, "scorer");
  assert.equal(document.getElementById("otel-endpoint").value, "http://127.0.0.1:4318");
  assert.equal(document.getElementById("advanced-panel").open, true);
  assert.equal(stored.otelEndpoint, "http://127.0.0.1:4318");
  assert.equal(stored.otelHeaders, "Authorization=Bearer otel-secret");
  assert.equal(stored.llmEndpoint, "http://llm.example/v1/chat/completions");
});

function memoryChrome(stored) {
  return {
    storage: {
      local: {
        get(_keys, callback) { callback({ ...stored }); },
        set(values, callback) {
          Object.assign(stored, values);
          if (callback) callback();
        },
      },
    },
  };
}

function chooseMode(document, window, mode) {
  const radio = document.querySelector('input[name="mode"][value="' + mode + '"]');
  radio.checked = true;
  radio.dispatchEvent(new window.Event("change", { bubbles: true }));
}
