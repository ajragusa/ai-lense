"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const http = require("http");
const path = require("path");
const { JSDOM } = require("jsdom");
const vm = require("node:vm");
const {
  buildScoreRequest,
  buildBulkScoreRequest,
  buildScorerBulkRequest,
  formatResult,
  showResult,
  bindPopup,
  scoreThisPage,
  readSettings,
  autoEnabled,
  LLM_HELP,
  SCORER_HELP,
  SCAN_HELP,
} = require("../src/popup.js");
const { handleScoreText, handleScoreTexts, listen: listenWorker } = require("../src/background.js");
const listenForScore = listenWorker;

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

test("a bulk chat request lists every passage and keeps the token in the header", () => {
  const request = buildBulkScoreRequest(
    "http://127.0.0.1:9/v1/chat/completions",
    "secret-token",
    ["First passage here.", "Second passage here."],
    "local"
  );
  const body = JSON.parse(request.body);
  assert.equal(body.model, "local");
  assert.match(body.messages[0].content, /\{"scores":\[/);
  assert.match(body.messages[1].content, /Passage 1:\nFirst passage here\./);
  assert.match(body.messages[1].content, /Passage 2:\nSecond passage here\./);
  assert.equal(request.headers.authorization, "Bearer secret-token");
  assert.equal(request.body.includes("secret-token"), false);
});

test("custom scorer sends one list and keeps the token in the header", () => {
  const request = buildScorerBulkRequest(
    "http://127.0.0.1:9/score",
    "secret-token",
    ["First passage here.", "Second passage here."]
  );
  const body = JSON.parse(request.body);
  assert.deepEqual(body, { texts: ["First passage here.", "Second passage here."] });
  assert.equal(Object.hasOwn(body, "messages"), false);
  assert.equal(Object.hasOwn(body, "model"), false);
  assert.equal(request.headers.authorization, "Bearer secret-token");
  assert.equal(request.body.includes("secret-token"), false);
});

test("custom scorer sends text and keeps the token in the header", () => {
  const request = buildScoreRequest("http://127.0.0.1:9/score", "secret-token", PASSAGE, "local", "scorer");
  const body = JSON.parse(request.body);
  assert.deepEqual(body, { text: PASSAGE });
  assert.equal(Object.hasOwn(body, "messages"), false);
  assert.equal(Object.hasOwn(body, "model"), false);
  assert.equal(request.headers.authorization, "Bearer secret-token");
  assert.equal(request.body.includes("secret-token"), false);
});

test("a saved endpoint from the previous build loads into Your LLM", () => {
  const settings = readSettings({
    endpoint: "http://127.0.0.1:8080/v1/chat/completions",
    token: "old-token",
    model: "local",
  });
  assert.equal(settings.mode, "llm");
  assert.equal(settings.llmEndpoint, "http://127.0.0.1:8080/v1/chat/completions");
  assert.equal(settings.llmModel, "local");
  assert.equal(settings.llmToken, "old-token");
  assert.equal(settings.scorerEndpoint, "");
});

test("manual is the default, and a saved automatic choice stays automatic", () => {
  assert.equal(readSettings({}).scanMode, "manual");
  assert.equal(readSettings({ enabled: false }).scanMode, "off");
  assert.equal(readSettings({ autoScan: true }).scanMode, "automatic");
  assert.equal(readSettings({ scanMode: "manual", autoScan: true }).scanMode, "manual");
  assert.equal(autoEnabled({ endpoint: "http://127.0.0.1:9/score" }), false);
  assert.equal(autoEnabled({ mode: "llm", llmEndpoint: "http://127.0.0.1:9/score" }), false);
  assert.equal(autoEnabled({ autoScan: true, mode: "llm", llmEndpoint: "http://127.0.0.1:9/score" }), true);
  assert.equal(autoEnabled({ scanMode: "automatic", mode: "llm", llmEndpoint: "http://127.0.0.1:9/score" }), true);
  assert.equal(autoEnabled({ scanMode: "off", mode: "llm", llmEndpoint: "http://127.0.0.1:9/score" }), false);
  assert.equal(autoEnabled({}), false);
  assert.equal(autoEnabled({ mode: "scorer", scorerEndpoint: "" }), false);
  assert.equal(autoEnabled({ scanMode: "automatic", mode: "scorer", scorerEndpoint: "http://127.0.0.1:9/score" }), true);
  assert.match(SCAN_HELP.manual, /Score this page/);
  assert.match(SCAN_HELP.automatic, /48 passages/);
  assert.match(SCAN_HELP.off, /Nothing is sent/);
});

function chooseScan(document, window, mode) {
  const radio = document.querySelector('input[name="scan"][value="' + mode + '"]');
  radio.checked = true;
  radio.dispatchEvent(new window.Event("change", { bubbles: true }));
}

test("the scan control stores off, manual, and automatic", () => {
  const stored = { mode: "llm", llmEndpoint: "http://llm.example/v1/chat/completions" };
  const dom = popupDom();
  const document = dom.window.document;
  bindPopup(document, memoryChrome(stored));
  assert.equal(document.querySelector('input[name="scan"][value="manual"]').checked, true);
  assert.equal(document.getElementById("scan-help").textContent, SCAN_HELP.manual);
  chooseScan(document, dom.window, "automatic");
  assert.equal(stored.scanMode, "automatic");
  assert.equal(stored.autoScan, true);
  assert.equal(stored.enabled, true);
  assert.equal(document.getElementById("tagline").textContent, "Scores pages you open.");
  chooseScan(document, dom.window, "off");
  assert.equal(stored.scanMode, "off");
  assert.equal(stored.autoScan, false);
  assert.equal(stored.enabled, false);
  assert.equal(document.body.classList.contains("is-off"), true);
  assert.equal(document.getElementById("score-page").disabled, true);
  chooseScan(document, dom.window, "manual");
  assert.equal(stored.scanMode, "manual");
  assert.equal(stored.autoScan, false);
  assert.equal(stored.enabled, true);
  assert.equal(document.getElementById("score-page").disabled, false);
  assert.equal(stored.llmEndpoint, "http://llm.example/v1/chat/completions");
});

test("a page share sets the toolbar badge for that tab", () => {
  let listener;
  const badges = [];
  const chromeApi = {
    runtime: { onMessage: { addListener(fn) { listener = fn; } } },
    action: {
      setBadgeText(details) { badges.push({ kind: "text", ...details }); },
      setBadgeBackgroundColor(details) { badges.push({ kind: "color", ...details }); },
      setTitle(details) { badges.push({ kind: "title", ...details }); },
    },
  };
  listenWorker(chromeApi, fetch);
  listener({ type: "page-badge", percent: 67 }, { tab: { id: 4 } }, () => {});
  assert.equal(badges[0].text, "AI");
  assert.equal(badges[0].tabId, 4);
  assert.equal(badges[1].color, "#8a6a00");
  assert.equal(badges[2].title, "AI Lens AI Assisted");
  listener({ type: "page-badge", percent: null }, { tab: { id: 4 } }, () => {});
  assert.equal(badges[3].text, "");
  assert.equal(badges[5].title, "AI Lens");
  listener({ type: "page-badge", percent: null, reason: "not enough to score" }, { tab: { id: 4 } }, () => {});
  assert.equal(badges[6].text, "");
  assert.equal(badges[8].title, "AI Lens not enough to score");
  listener({ type: "page-badge", percent: null, reason: "rate limit" }, { tab: { id: 4 } }, () => {});
  assert.equal(badges[9].text, "");
  assert.equal(badges[11].title, "AI Lens rate limit");
  listener({ type: "page-badge", percent: 0, confidence: 0.92 }, { tab: { id: 4 } }, () => {});
  assert.equal(badges[12].text, "92%");
  assert.equal(badges[13].color, "#1e7a3a");
  assert.equal(badges[14].title, "AI Lens Human Written 92% confidence");
  listener({ type: "page-badge", percent: 100, confidence: 0.986 }, { tab: { id: 4 } }, () => {});
  assert.equal(badges[15].text, "99%");
  assert.equal(badges[17].title, "AI Lens AI Generated 99% confidence");
});

test("the worker tells open pages when the scan mode changes", async () => {
  const stored = { mode: "llm", llmEndpoint: "http://127.0.0.1:9/score", scanMode: "automatic" };
  const sent = [];
  let onMessage;
  let onChanged;
  const chromeApi = memoryChrome(stored);
  chromeApi.runtime = {
    onMessage: { addListener(fn) { onMessage = fn; } },
  };
  chromeApi.storage.onChanged = { addListener(fn) { onChanged = fn; } };
  chromeApi.tabs = {
    query(query, callback) {
      assert.deepEqual(query.url, ["http://*/*", "https://*/*"]);
      callback([{ id: 4 }, { id: 9 }]);
    },
    sendMessage(id, message, callback) {
      sent.push({ id, message });
      if (callback) callback();
    },
  };
  listenWorker(chromeApi, fetch);
  const state = await new Promise((resolve) => {
    const pending = onMessage({ type: "auto-scan-state" }, {}, resolve);
    assert.equal(pending, true);
  });
  assert.deepEqual(state, { enabled: true, extension: true });
  stored.scanMode = "manual";
  onChanged({ scanMode: { newValue: "manual" } }, "local");
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(sent, [
    { id: 4, message: { type: "auto-scan", enabled: false, extension: true } },
    { id: 9, message: { type: "auto-scan", enabled: false, extension: true } },
  ]);
  sent.length = 0;
  stored.scanMode = "off";
  onChanged({ scanMode: { newValue: "off" } }, "local");
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(sent, [
    { id: 4, message: { type: "auto-scan", enabled: false, extension: false } },
    { id: 9, message: { type: "auto-scan", enabled: false, extension: false } },
  ]);
  sent.length = 0;
  onChanged({ unrelated: { newValue: 1 } }, "local");
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(sent.length, 0);
});

test("formatResult never prints a failed call as score 0", () => {
  assert.equal(formatResult({ kind: "score", ai: 0.91 }), "91% AI");
  assert.equal(formatResult({ kind: "score", ai: 0.25 }), "75% Human");
  assert.equal(formatResult({ kind: "score", ai: 0 }), "100% Human");
  assert.equal(formatResult({ kind: "score", ai: 0, verdict: "Human" }), "Human Written");
  assert.equal(formatResult({ kind: "score", ai: 0, confidence: 0.92, verdict: "Human" }), "Human Written 92% confidence");
  assert.equal(formatResult({ kind: "score", ai: 0, confidence: 0.937, verdict: "Human" }), "Human Written 94% confidence");
  assert.equal(formatResult({ kind: "score", ai: 1, confidence: 0.986, verdict: "AI" }), "AI Generated 99% confidence");
  assert.equal(formatResult({ kind: "unavailable", reason: "http 500" }), "unavailable");
  assert.equal(formatResult({ kind: "reason", reason: "not enough to score" }), "not enough to score");
});

test("the popup prints a short passage in grey", () => {
  const dom = new JSDOM("<p id=\"result\"></p>");
  const node = dom.window.document.getElementById("result");
  showResult(node, { kind: "reason", reason: "not enough to score" });
  assert.equal(node.textContent, "not enough to score");
  assert.equal(node.style.color, "rgb(51, 51, 51)");
  showResult(node, { kind: "unavailable", reason: "http 500" });
  assert.equal(node.textContent, "unavailable");
  assert.equal(node.style.color, "rgb(51, 51, 51)");
  assert.equal(node.textContent.includes("0"), false);
});

function listen(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => resolve(server));
  });
}

test("the popup explains itself and has no passage box", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "src", "popup.html"), "utf8");
  assert.equal(html.includes('id="passage"'), false);
  assert.equal(html.includes("score-passage"), false);
  const dom = popupDom();
  const document = dom.window.document;
  bindPopup(document, memoryChrome({}));
  const about = document.getElementById("about");
  assert.equal(about.hidden, true);
  assert.match(about.textContent, /75% Human/);
  assert.match(about.textContent, /Human Written 92% confidence/);
  assert.match(about.textContent, /AI Generated 99% confidence/);
  assert.match(about.textContent, /Advanced/);
  assert.match(about.textContent, /not enough to score/);
  assert.match(about.textContent, /Manual is the default/);
  assert.match(about.textContent, /48 passages a minute/);
  assert.match(about.textContent, /Authorization: Bearer/);
  assert.match(about.textContent, /Custom Scorer/);
  assert.match(about.textContent, /list of passages/);
  assert.match(about.textContent, /Copyright Andrew Ragusa 2027/);
  document.getElementById("about-open").click();
  assert.equal(document.getElementById("panel").hidden, true);
  assert.equal(about.hidden, false);
  assert.equal(document.getElementById("about-open").hidden, true);
  document.getElementById("about-back").click();
  assert.equal(document.getElementById("panel").hidden, false);
  assert.equal(about.hidden, true);
});

test("turning AI Lens off stores the mode and does not scan", async () => {
  const stored = { mode: "llm", llmEndpoint: "http://127.0.0.1:9/score", scanMode: "manual" };
  const chromeApi = memoryChrome(stored);
  const sent = [];
  chromeApi.tabs = {
    query(_query, callback) { callback([{ id: 4, url: "https://example.com/" }]); },
    sendMessage(tabId, message) {
      sent.push({ tabId, message });
      return Promise.resolve({ passages: 1, percent: 20 });
    },
  };
  chromeApi.scripting = {
    executeScript(details) {
      if (details.func) return Promise.resolve([{ result: true }]);
      return Promise.resolve([]);
    },
    insertCSS() { return Promise.resolve(); },
  };
  const dom = popupDom();
  const document = dom.window.document;
  bindPopup(document, chromeApi);
  assert.equal(document.querySelector('input[name="scan"][value="manual"]').checked, true);
  assert.equal(document.getElementById("score-page").disabled, false);
  assert.equal(document.getElementById("off-note").hidden, true);
  chooseScan(document, dom.window, "off");
  assert.equal(stored.scanMode, "off");
  assert.equal(stored.enabled, false);
  assert.equal(document.getElementById("tagline").textContent, "Off. Pages are left alone.");
  assert.equal(document.body.classList.contains("is-off"), true);
  assert.equal(document.getElementById("off-note").hidden, false);
  assert.equal(document.getElementById("score-page").disabled, true);
  document.getElementById("score-page").click();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent.length, 0);
  assert.equal(stored.llmEndpoint, "http://127.0.0.1:9/score");
});

function popupDom() {
  const html = fs.readFileSync(path.join(__dirname, "..", "src", "popup.html"), "utf8");
  return new JSDOM(html);
}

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

test("switching modes keeps both URLs", () => {
  const stored = {};
  const dom = popupDom();
  const document = dom.window.document;
  bindPopup(document, memoryChrome(stored));
  document.getElementById("endpoint").value = "http://llm.example/v1/chat/completions";
  document.getElementById("model").value = "local-model";
  document.getElementById("token").value = "llm-token";
  assert.equal(document.getElementById("mode-help").textContent, LLM_HELP);

  chooseMode(document, dom.window, "scorer");
  assert.equal(document.getElementById("model-row").hidden, true);
  assert.equal(document.getElementById("mode-help").textContent, SCORER_HELP);
  document.getElementById("endpoint").value = "http://scorer.example/score";
  document.getElementById("token").value = "scorer-token";

  chooseMode(document, dom.window, "llm");
  assert.equal(document.getElementById("endpoint").value, "http://llm.example/v1/chat/completions");
  assert.equal(document.getElementById("model").value, "local-model");
  assert.equal(document.getElementById("token").value, "llm-token");
  assert.equal(document.getElementById("model-row").hidden, false);

  chooseMode(document, dom.window, "scorer");
  assert.equal(document.getElementById("endpoint").value, "http://scorer.example/score");
  assert.equal(document.getElementById("token").value, "scorer-token");
  assert.equal(stored.llmEndpoint, "http://llm.example/v1/chat/completions");
  assert.equal(stored.llmModel, "local-model");
  assert.equal(stored.scorerEndpoint, "http://scorer.example/score");
  assert.equal(stored.scorerToken, "scorer-token");
});

async function workerP95(stored) {
  await handleScoreText(PASSAGE, memoryChrome(stored), fetch);
  const samples = [];
  for (let i = 0; i < 20; i++) {
    const payload = await handleScoreText(PASSAGE, memoryChrome(stored), fetch);
    samples.push(payload.elapsedMs);
    assert.equal(payload.result.kind, "score");
    assert.equal(payload.result.ai, 0.91);
  }
  samples.sort((a, b) => a - b);
  return samples[Math.floor(samples.length * 0.95)];
}

function pageChrome(ready) {
  const calls = [];
  return {
    calls,
    chromeApi: {
      scripting: {
        executeScript(details) {
          calls.push(details);
          if (details.func) return Promise.resolve([{ result: ready }]);
          return Promise.resolve([]);
        },
        insertCSS(details) {
          calls.push(details);
          return Promise.resolve();
        },
      },
      tabs: {
        sendMessage(tabId, message) {
          calls.push({ tabId, message });
          return Promise.resolve({ passages: 2 });
        },
      },
    },
  };
}

test("score this page injects the content script when the tab has none", async () => {
  const { calls, chromeApi } = pageChrome(false);
  const outcome = await scoreThisPage(chromeApi, { id: 7, url: "https://example.com/story" });
  assert.equal(outcome, null);
  assert.equal(typeof calls[0].func, "function");
  assert.equal(calls[0].func(), false);
  assert.deepEqual(calls[1].files, ["src/extract.js", "src/marks.js", "src/trace.js", "src/content.js"]);
  assert.equal(calls[1].target.tabId, 7);
  assert.deepEqual(calls[2].files, ["src/overlay.css"]);
  assert.equal(calls[2].target.tabId, 7);
  assert.deepEqual(calls[3], { tabId: 7, message: { type: "scan" } });
});

test("score this page leaves an already injected tab alone", async () => {
  const { calls, chromeApi } = pageChrome(true);
  const outcome = await scoreThisPage(chromeApi, { id: 7, url: "http://127.0.0.1:8000/article.html" });
  assert.equal(outcome, null);
  assert.equal(calls.length, 2);
  assert.equal(typeof calls[0].func, "function");
  assert.equal(Object.hasOwn(calls[1], "message"), true);
});

test("score this page reports an empty article and a page it cannot script", async () => {
  const { chromeApi } = pageChrome(true);
  chromeApi.tabs.sendMessage = () => Promise.resolve({ passages: 0 });
  const empty = await scoreThisPage(chromeApi, { id: 7, url: "https://example.com/" });
  assert.equal(empty.reason, "no passages");

  let sent = false;
  const blocked = await scoreThisPage({
    tabs: {
      sendMessage() { sent = true; return Promise.resolve({ passages: 1 }); },
    },
  }, { id: 1, url: "chrome://newtab/" });
  assert.equal(blocked.reason, "this page cannot be scored");
  assert.equal(sent, false);

  const missing = await scoreThisPage({
    scripting: {
      executeScript(details) {
        if (details.func) return Promise.resolve([{ result: false }]);
        return Promise.resolve([]);
      },
      insertCSS() { return Promise.resolve(); },
    },
    tabs: {
      sendMessage() {
        return Promise.reject(new Error("Could not establish connection. Receiving end does not exist."));
      },
    },
  }, { id: 7, url: "https://example.com/" });
  assert.equal(missing.reason, "this page cannot be scored");
});

test("Score this page scans the active tab and shows a page it cannot score", async () => {
  const stored = {};
  const chromeApi = memoryChrome(stored);
  const sent = [];
  let releaseScan;
  const scanGate = new Promise((resolve) => { releaseScan = resolve; });
  let tab = { id: 4, url: "https://example.com/" };
  chromeApi.tabs = {
    query(_query, callback) { callback([tab]); },
    sendMessage(tabId, message) {
      sent.push({ tabId, message });
      return scanGate.then(() => ({ passages: 3, percent: 25 }));
    },
  };
  chromeApi.scripting = {
    executeScript(details) {
      if (details.func) return Promise.resolve([{ result: true }]);
      return Promise.resolve([]);
    },
    insertCSS() { return Promise.resolve(); },
  };
  const dom = popupDom();
  const document = dom.window.document;
  bindPopup(document, chromeApi);
  const button = document.getElementById("score-page");
  button.click();
  button.click();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(sent, [{ tabId: 4, message: { type: "scan" } }]);
  const pending = document.getElementById("result");
  assert.equal(pending.classList.contains("waiting"), true);
  assert.equal(pending.textContent, "Scoring");
  releaseScan();
  await scanGate;
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(document.getElementById("result").classList.contains("waiting"), false);
  assert.equal(document.getElementById("result").textContent, "75% Human");

  tab = { id: 5, url: "chrome://extensions/" };
  button.click();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(document.getElementById("result").textContent, "this page cannot be scored");
  assert.equal(sent.length, 1);
});

test("a short page keeps the corner badge", async () => {
  const listeners = [];
  const messages = [];
  const marks = require("../src/marks.js");
  const { collect } = require("../src/extract.js");
  const code = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  const dom = new JSDOM("<!doctype html><body><article><p>Hi there, this line is long enough to collect as a passage.</p></article></body>");
  const document = dom.window.document;
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  const context = {
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          messages.push(message);
          if (message.type === "auto-scan-state") return Promise.resolve({ enabled: true, extension: true });
          if (message.type === "score-passages") {
            return Promise.resolve(message.texts.map(() => ({ kind: "reason", reason: "not enough to score" })));
          }
          return Promise.resolve();
        },
      },
    },
    document: document,
    AILens: {
      collect: collect,
      paintLikely: marks.paintLikely,
      paintBadge: marks.paintBadge,
      paintSpinner: marks.paintSpinner,
      clearMarks: marks.clearMarks,
      pageShare: marks.pageShare,
      scoreGroups: marks.scoreGroups,
      expandScores: marks.expandScores,
      freshPassages: marks.freshPassages,
      pruneMarks: marks.pruneMarks,
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
  const badge = document.getElementById("ai-lens-badge");
  assert.equal(badge.textContent, "not enough to score");
  assert.equal(badge.classList.contains("grey"), true);
  assert.equal(document.querySelector("article").contains(badge), false);
  const published = messages.find((message) => message.type === "page-badge" && message.reason);
  assert.equal(published.percent, null);
  assert.equal(published.reason, "not enough to score");
  assert.equal(listeners.length, 1);
});

test("content script registers one scan listener", async () => {
  const listeners = [];
  const painted = [];
  const messages = [];
  const order = [];
  const { pageShare } = require("../src/marks.js");
  const code = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  const context = {
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          messages.push(message);
          order.push(message.type);
          return Promise.resolve([{ kind: "score", ai: 0.2 }]);
        },
      },
    },
    document: {},
    AILens: {
      collect() { return [{ id: "block-0", text: "Hello from the article body.", node: {} }]; },
      paintMarks(_document, passages, results) { painted.push({ passages, results }); },
      pageShare: pageShare,
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  vm.runInContext(code, context);
  assert.equal(listeners.length, 1);
  assert.equal(context.AILens.scanBound, true);
  let replied = null;
  const keep = listeners[0]({ type: "scan" }, {}, (response) => {
    replied = response;
    order.push("response");
  });
  assert.equal(keep, true);
  await new Promise((resolve) => setImmediate(resolve));
  const scored = messages.find((message) => message.type === "score-passages");
  const badge = messages.find((message) => message.type === "page-badge");
  assert.equal(scored.texts[0], "Hello from the article body.");
  assert.equal(badge.percent, 20);
  assert.ok(order.indexOf("response") < order.indexOf("page-badge"));
  assert.equal(replied.passages, 1);
  assert.equal(painted[0].results[0].ai, 0.2);

  context.chrome.runtime.sendMessage = () => Promise.reject(new Error("Could not establish connection. Receiving end does not exist."));
  let failedReply = null;
  listeners[0]({ type: "scan" }, {}, (response) => { failedReply = response; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(failedReply.passages, 1);
  assert.equal(painted[1].results[0].kind, "unavailable");
  assert.equal(Object.hasOwn(painted[1].results[0], "ai"), false);
});

test("a scan is ignored while AI Lens is off", () => {
  const listeners = [];
  const messages = [];
  const code = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  const context = {
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          messages.push(message);
          return Promise.resolve();
        },
      },
    },
    document: {
      visibilityState: "visible",
      removeEventListener() {},
    },
    AILens: {
      collect() { return [{ id: "block-0", text: "Hello from the article body.", node: {} }]; },
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  listeners[0]({ type: "auto-scan", enabled: false, extension: false }, {}, () => {});
  let replied = null;
  const keep = listeners[0]({ type: "scan" }, {}, (response) => { replied = response; });
  assert.equal(keep, undefined);
  assert.equal(replied.reason, "AI Lens is off");
  assert.equal(replied.passages, 0);
  assert.equal(messages.some((message) => message.type === "score-passages"), false);
});

test("a tab stops sending after its passage budget is spent", async () => {
  const texts = Array.from({ length: 49 }, (_value, index) => "Passage " + index + " is long enough to send.");
  const bodies = [];
  const fetchImpl = async (_url, init) => {
    const body = JSON.parse(init.body);
    bodies.push(body);
    return {
      status: 200,
      text: async () => JSON.stringify(body.texts.map(() => ({ ai: 0.2 }))),
    };
  };
  let listener;
  const chromeApi = {
    storage: {
      local: {
        get(_keys, callback) {
          callback({
            mode: "scorer",
            scorerEndpoint: "http://127.0.0.1:9/score",
            scorerToken: "secret",
            scanMode: "manual",
          });
        },
      },
    },
    runtime: { onMessage: { addListener(fn) { listener = fn; } } },
  };
  listenForScore(chromeApi, fetchImpl);
  const first = await new Promise((resolve) => {
    listener({ type: "score-passages", texts: texts }, { tab: { id: 4 } }, resolve);
  });
  assert.equal(first.length, 49);
  assert.equal(first[47].kind, "score");
  assert.equal(first[47].ai, 0.2);
  assert.equal(first[48].reason, "rate limit");
  assert.equal(bodies.length, 1);
  assert.equal(bodies[0].texts.length, 48);
  assert.equal(JSON.stringify(bodies).includes("Passage 48"), false);
  const second = await new Promise((resolve) => {
    listener({ type: "score-passages", texts: ["one more passage that should wait"] }, { tab: { id: 4 } }, resolve);
  });
  assert.equal(second[0].reason, "rate limit");
  assert.equal(bodies.length, 1);
  const other = await new Promise((resolve) => {
    listener({ type: "score-passages", texts: ["a different tab still has room"] }, { tab: { id: 9 } }, resolve);
  });
  assert.equal(other[0].kind, "score");
  assert.equal(bodies.length, 2);
});

test("a capped page keeps its score and names the rate limit", async () => {
  const listeners = [];
  const marks = require("../src/marks.js");
  const code = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  const nodeA = { isConnected: true };
  const nodeB = { isConnected: true };
  const context = {
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          if (message.type === "score-passages") {
            return Promise.resolve([
              { kind: "score", ai: 0.25 },
              { kind: "reason", reason: "rate limit" },
            ]);
          }
          return Promise.resolve();
        },
      },
    },
    document: { visibilityState: "visible", addEventListener() {}, removeEventListener() {} },
    AILens: {
      collect() {
        return [
          { id: "a", text: "Alpha passage is long enough to score on its own today.", node: nodeA },
          { id: "b", text: "Beta passage is long enough to score on its own today.", node: nodeB },
        ];
      },
      paintLikely() {},
      pageShare: marks.pageShare,
      scoreLabel: marks.scoreLabel,
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  let replied = null;
  listeners[0]({ type: "scan" }, {}, (response) => { replied = response; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(replied.percent, 25);
  assert.equal(replied.reason, "75% Human, rate limit");
});

test("automatic scanning retries a capped passage after the pause", async () => {
  const listeners = [];
  const messages = [];
  const marks = require("../src/marks.js");
  const code = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  let now = 1_000_000;
  const pending = [];
  const node = { isConnected: true };
  const document = {
    visibilityState: "visible",
    addEventListener() {},
    removeEventListener() {},
    defaultView: {
      setTimeout(fn, ms) {
        pending.push({ fn: fn, at: now + ms });
        return pending.length;
      },
      clearTimeout(id) {
        if (pending[id - 1]) pending[id - 1].fn = null;
      },
    },
  };
  const context = {
    Date: { now() { return now; } },
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          messages.push(message);
          if (message.type === "auto-scan-state") return Promise.resolve({ enabled: true, extension: true });
          if (message.type === "score-passages") {
            return Promise.resolve(message.texts.map(() => ({ kind: "reason", reason: "rate limit" })));
          }
          return Promise.resolve();
        },
      },
    },
    document: document,
    AILens: {
      collect() { return [{ id: "block-0", text: "Hello from the article body.", node: node }]; },
      freshPassages: marks.freshPassages,
      paintLikely() {},
      pageShare() { return { percent: null }; },
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
  const sent = () => messages.filter((message) => message.type === "score-passages").length;
  assert.equal(sent(), 1);
  assert.equal(pending.length, 1);
  now += 15000;
  const due = pending.filter((item) => item.fn && item.at <= now);
  due.forEach((item) => item.fn());
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent(), 2);
});

test("automatic scanning pauses after a rate limit", async () => {
  const listeners = [];
  const messages = [];
  const code = fs.readFileSync(path.join(__dirname, "..", "src", "content.js"), "utf8");
  const document = {
    visibilityState: "visible",
    addEventListener() {},
    removeEventListener() {},
  };
  const context = {
    chrome: {
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        sendMessage(message) {
          messages.push(message);
          if (message.type === "auto-scan-state") return Promise.resolve({ enabled: true, extension: true });
          if (message.type === "score-passages") {
            return Promise.resolve(message.texts.map(() => ({ kind: "reason", reason: "rate limit" })));
          }
          return Promise.resolve();
        },
      },
    },
    document: document,
    AILens: {
      collect() { return [{ id: "block-0", text: "Hello from the article body.", node: {} }]; },
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
  const sent = () => messages.filter((message) => message.type === "score-passages").length;
  assert.equal(sent(), 1);
  listeners[0]({ type: "auto-scan", enabled: true, extension: true }, {}, () => {});
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent(), 1);
});

test("a handler rejection still answers the page", async () => {
  let listener;
  const chromeApi = {
    storage: {
      local: {
        get() { throw new Error("storage down"); },
      },
    },
    runtime: {
      onMessage: { addListener(fn) { listener = fn; } },
    },
  };
  listenForScore(chromeApi, fetch);
  let replied = null;
  const keep = listener({ type: "score-passages", texts: ["alpha passage"] }, {}, (results) => {
    replied = results;
  });
  assert.equal(keep, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(replied.length, 1);
  assert.equal(replied[0].kind, "unavailable");
  assert.equal(Object.hasOwn(replied[0], "ai"), false);
});

test("a rejected page score still answers the popup", async () => {
  let listener;
  const chromeApi = {
    storage: {
      local: {
        get(_keys, callback) {
          callback({ mode: "llm", llmEndpoint: "http://127.0.0.1:9/score", llmToken: "", llmModel: "" });
        },
      },
    },
    runtime: {
      onMessage: { addListener(fn) { listener = fn; } },
    },
  };
  listenForScore(chromeApi, () => Promise.reject(new Error("connect ECONNREFUSED")));
  let replied = null;
  const keep = listener({ type: "score-passages", texts: ["alpha passage", "beta passage"] }, {}, (results) => {
    replied = results;
  });
  assert.equal(keep, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(replied.length, 2);
  assert.equal(replied[0].kind, "unavailable");
  assert.equal(replied[1].kind, "unavailable");
  assert.equal(Object.hasOwn(replied[0], "ai"), false);
});

test("Your LLM scores a page in one completion and falls back when the list is missing", async () => {
  let shape = "list";
  const bodies = [];
  const server = await listen((req, res) => {
    let raw = "";
    req.on("data", (chunk) => { raw += chunk; });
    req.on("end", () => {
      bodies.push(raw);
      let parsed = null;
      try {
        parsed = JSON.parse(raw);
      } catch {
        parsed = null;
      }
      if (parsed && Array.isArray(parsed.texts)) {
        res.writeHead(200, { "content-type": "application/json" });
        if (shape === "object") {
          res.end(JSON.stringify({ ai: 0.5 }));
          return;
        }
        res.end(JSON.stringify(parsed.texts.map((text) => ({
          ai: String(text).includes("Second") ? 0.9 : 0.2,
        }))));
        return;
      }
      const count = (raw.match(/Passage \d+:/g) || []).length;
      res.writeHead(200, { "content-type": "application/json" });
      if (count > 1 && shape === "list") {
        const scores = [];
        for (let i = 0; i < count; i++) scores.push(0.42);
        if (count === 2) {
          scores[0] = 0.2;
          scores[1] = 0.81;
        }
        res.end(JSON.stringify({
          choices: [{ message: { content: JSON.stringify({ scores: scores }) } }],
        }));
        return;
      }
      if (count > 1) {
        res.end(JSON.stringify({ ai: 0.5 }));
        return;
      }
      const ai = raw.includes("Second") ? 0.9 : 0.2;
      res.end(JSON.stringify({ ai: ai }));
    });
  });
  const endpoint = "http://127.0.0.1:" + server.address().port + "/v1/chat/completions";
  const stored = { mode: "llm", llmEndpoint: endpoint, llmToken: "secret-token", llmModel: "local" };
  try {
    const scored = await handleScoreTexts(
      ["First passage here.", "Second passage here."],
      memoryChrome(stored),
      fetch
    );
    assert.equal(bodies.length, 1);
    assert.equal(bodies[0].includes("secret-token"), false);
    assert.equal(scored.results[0].ai, 0.2);
    assert.equal(scored.results[1].ai, 0.81);

    shape = "one";
    bodies.length = 0;
    const again = await handleScoreTexts(
      ["First passage here.", "Second passage here."],
      memoryChrome(stored),
      fetch
    );
    assert.equal(bodies.length, 3);
    assert.equal(again.results[0].ai, 0.2);
    assert.equal(again.results[1].ai, 0.9);

    bodies.length = 0;
    const many = [];
    for (let i = 0; i < 25; i++) many.push("Block " + i + " is long enough to score on its own.");
    shape = "list";
    const wide = await handleScoreTexts(many, memoryChrome(stored), fetch);
    assert.equal(bodies.length, 2);
    assert.equal(wide.results.length, 25);
    assert.equal(wide.results[0].ai, 0.42);
    assert.equal(wide.results[24].kind, "score");

    bodies.length = 0;
    stored.mode = "scorer";
    stored.scorerEndpoint = endpoint;
    stored.scorerToken = "secret-token";
    shape = "array";
    const custom = await handleScoreTexts(
      ["First passage here.", "Second passage here."],
      memoryChrome(stored),
      fetch
    );
    assert.equal(bodies.length, 1);
    assert.deepEqual(JSON.parse(bodies[0]).texts, ["First passage here.", "Second passage here."]);
    assert.equal(bodies[0].includes("secret-token"), false);
    assert.equal(custom.results[0].ai, 0.2);
    assert.equal(custom.results[1].ai, 0.9);

    bodies.length = 0;
    shape = "object";
    const fell = await handleScoreTexts(
      ["First passage here.", "Second passage here."],
      memoryChrome(stored),
      fetch
    );
    assert.equal(bodies.length, 3);
    assert.equal(JSON.parse(bodies[1]).text, "First passage here.");
    assert.equal(JSON.parse(bodies[2]).text, "Second passage here.");
    assert.equal(fell.results[0].ai, 0.2);
    assert.equal(fell.results[1].ai, 0.9);
  } finally {
    server.close();
  }
});

test("worker p95 against a local mock stays under 50 ms in each mode", async () => {
  const server = await listen((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end('{"ai":0.91}');
  });
  const endpoint = "http://127.0.0.1:" + server.address().port + "/score";
  const llmP95 = await workerP95({
    mode: "llm",
    llmEndpoint: endpoint,
    llmToken: "secret-token",
    llmModel: "",
  });
  const scorerP95 = await workerP95({
    mode: "scorer",
    scorerEndpoint: endpoint,
    scorerToken: "secret-token",
  });
  assert.ok(llmP95 < 50, "Your LLM worker p95 " + llmP95.toFixed(3) + " ms");
  assert.ok(scorerP95 < 50, "Custom Scorer worker p95 " + scorerP95.toFixed(3) + " ms");
  server.close();
});
