"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const pg = require("../src/proseguard.js");
const client = require("../src/client.js");
const { readSettings, activeFields, autoEnabled, bindPopup, PG_HELP } = require("../src/popup.js");
const { handleScoreTexts } = require("../src/background.js");
const { JSDOM } = require("jsdom");

const LONG =
  "The council met on Tuesday to discuss the budget. " +
  "Several residents spoke about road repairs and the library hours. " +
  "After a long debate the council voted to postpone the decision until next week. " +
  "The mayor said the town would publish the revised proposal on Friday morning. " +
  "Everyone agreed the meeting had covered more ground than expected.";

function stubEngine(aiPct) {
  return {
    async initWasmEngine() {},
    analyzeArticle() {
      return {
        aiPct: aiPct,
        confidencePct: 88,
        verdict: aiPct > 50 ? "ai_generated" : "human_written",
      };
    },
  };
}

test("proseguard mode needs no endpoint and clamps its presets", () => {
  const settings = readSettings({ mode: "proseguard", pgGenre: 2, pgSensitivity: 0 });
  assert.equal(settings.mode, "proseguard");
  assert.equal(settings.genreCode, 2);
  assert.equal(settings.sensitivityCode, 0);
  const active = activeFields(settings);
  assert.equal(active.mode, "proseguard");
  assert.equal(active.endpoint, "");
  assert.equal(active.genreCode, 2);
  assert.equal(readSettings({ mode: "proseguard", pgGenre: 9 }).genreCode, 0);
  assert.equal(readSettings({ mode: "proseguard", pgSensitivity: 7 }).sensitivityCode, 1);
  assert.equal(autoEnabled({ mode: "proseguard", scanMode: "automatic" }), true);
  assert.equal(autoEnabled({ mode: "proseguard", scanMode: "manual" }), false);
  assert.match(PG_HELP, /locally/);
  assert.match(PG_HELP, /timing spans only, no passage text/);
  assert.match(PG_HELP, /Short passages are more prone to false positives/);
  // Existing modes keep their endpoint requirement.
  assert.equal(autoEnabled({ mode: "llm", llmEndpoint: "", scanMode: "automatic" }), false);
  assert.equal(autoEnabled({ mode: "scorer", scorerEndpoint: "http://127.0.0.1:9/score", scanMode: "automatic" }), true);
});

test("the client scores proseguard mode locally and never fetches", async () => {
  const previous = globalThis.ProseGuardWasm;
  globalThis.ProseGuardWasm = stubEngine(91);
  const neverFetch = async () => { throw new Error("network must not be used"); };
  try {
    const one = await client.scoreText("", "", LONG, neverFetch, "", "proseguard", null, {
      genreCode: 0,
      sensitivityCode: 1,
    });
    assert.equal(one.kind, "score");
    assert.equal(one.ai, 0.91);
    assert.equal(one.confidence, 0.88);
    assert.equal(one.verdict, "AI");
    const many = await client.scoreTexts("", "", [LONG, "Tiny."], neverFetch, "", "proseguard", null, {
      genreCode: 0,
      sensitivityCode: 1,
    });
    assert.equal(many[0].ai, 0.91);
    assert.equal(many[1].kind, "reason");
  } finally {
    globalThis.ProseGuardWasm = previous;
  }
});

test("a missing or failing engine is unavailable in proseguard mode", async () => {
  const previous = globalThis.ProseGuardWasm;
  globalThis.ProseGuardWasm = undefined;
  try {
    const result = await client.scoreText("", "", LONG, fetch, "", "proseguard", null, {});
    assert.equal(result.kind, "unavailable");
    assert.equal(Object.hasOwn(result, "ai"), false);
  } finally {
    globalThis.ProseGuardWasm = previous;
  }
  globalThis.ProseGuardWasm = {
    async initWasmEngine() {},
    analyzeArticle() { throw new Error("wasm trap"); },
  };
  try {
    const result = await pg.scoreText(LONG, {});
    assert.equal(result.kind, "unavailable");
  } finally {
    globalThis.ProseGuardWasm = previous;
  }
});

test("the manifest allows WASM in the extension worker", () => {
  const manifest = JSON.parse(
    fs.readFileSync(path.join(__dirname, "..", "manifest.json"), "utf8")
  );
  assert.match(manifest.content_security_policy.extension_pages, /wasm-unsafe-eval/);
  assert.equal(manifest.background.service_worker, "src/background.js");
  assert.equal(manifest.background.type, undefined);
  assert.match(manifest.description, /locally with ProseGuard/);
});

test("the release zip includes the MIT notices", () => {
  const workflow = fs.readFileSync(
    path.join(__dirname, "..", ".github", "workflows", "release.yml"),
    "utf8"
  );
  const pack = workflow.split("\n").find((line) => line.includes("zip -r"));
  assert.ok(pack, "release workflow packs a zip");
  for (const name of ["manifest.json", "src", "LICENSE", "NOTICE", "proseguard-ML-LICENSE.txt"]) {
    assert.ok(pack.includes(name), name + " is in the release zip");
  }
});

test("docs tell the truth about short passages and local mode", () => {
  const readme = fs.readFileSync(path.join(__dirname, "..", "README.md"), "utf8");
  const about = fs.readFileSync(path.join(__dirname, "..", "src", "popup.html"), "utf8");
  assert.doesNotMatch(readme, /excellent at not flagging/);
  assert.doesNotMatch(readme, /does not ship a model/);
  assert.doesNotMatch(readme, /\*\*Automatic\*\*, once a URL is saved/);
  assert.doesNotMatch(readme, /In \*\*Automatic\*\*, once a URL is saved/);
  assert.match(readme, /50–70\s+words/);
  assert.match(readme, /longer passages do\s+much better/);
  assert.match(readme, /ProseGuard \(local\) needs no URL/);
  assert.match(about, /50 to 70 words/);
  assert.match(about, /more prone to false positives/);
});

test("genre and sensitivity options reach the engine clamped", async () => {
  const previous = globalThis.ProseGuardWasm;
  const seen = [];
  globalThis.ProseGuardWasm = {
    async initWasmEngine() {},
    analyzeArticle(_text, options) {
      seen.push(options);
      return { aiPct: 10, confidencePct: 90, verdict: "human_written" };
    },
  };
  try {
    await pg.scoreText(LONG, { genreCode: 2, sensitivityCode: 0 });
    await pg.scoreText(LONG, { genreCode: 99, sensitivityCode: -3 });
    assert.deepEqual(seen[0], { genreCode: 2, sensitivityCode: 0 });
    assert.deepEqual(seen[1], { genreCode: 0, sensitivityCode: 1 });
  } finally {
    globalThis.ProseGuardWasm = previous;
  }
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

function chooseRadio(document, window, name, value) {
  const radio = document.querySelector('input[name="' + name + '"][value="' + value + '"]');
  radio.checked = true;
  radio.dispatchEvent(new window.Event("change", { bubbles: true }));
}

test("switching to proseguard and back keeps the LLM settings", () => {
  const stored = {};
  const dom = popupDom();
  const document = dom.window.document;
  bindPopup(document, memoryChrome(stored));
  document.getElementById("endpoint").value = "http://llm.example/v1/chat/completions";
  document.getElementById("model").value = "local-model";
  document.getElementById("token").value = "llm-token";

  chooseRadio(document, dom.window, "mode", "proseguard");
  assert.equal(document.getElementById("endpoint-fields").hidden, true);
  assert.equal(document.getElementById("pg-fields").hidden, false);
  // Any capture while in proseguard mode (scan toggle here) must not
  // overwrite the LLM fields with the hidden inputs' contents.
  chooseRadio(document, dom.window, "scan", "automatic");
  // The mode switch captured the LLM fields before switching; the scan
  // toggle in proseguard mode must not overwrite them with blanks.
  assert.equal(stored.llmEndpoint, "http://llm.example/v1/chat/completions");
  assert.equal(stored.llmModel, "local-model");
  assert.equal(stored.llmToken, "llm-token");

  chooseRadio(document, dom.window, "mode", "llm");
  assert.equal(document.getElementById("endpoint").value, "http://llm.example/v1/chat/completions");
  assert.equal(document.getElementById("model").value, "local-model");
  assert.equal(document.getElementById("token").value, "llm-token");

  // And a later capture in LLM mode persists them again.
  chooseRadio(document, dom.window, "scan", "manual");
  assert.equal(stored.llmEndpoint, "http://llm.example/v1/chat/completions");
  assert.equal(stored.llmModel, "local-model");
  assert.equal(stored.llmToken, "llm-token");
});

test("the worker scores proseguard mode from stored presets without network", async () => {
  const previous = globalThis.ProseGuardWasm;
  const seen = [];
  globalThis.ProseGuardWasm = {
    async initWasmEngine() {},
    analyzeArticle(_text, options) {
      seen.push(options);
      return { aiPct: 25, confidencePct: 70, verdict: "human_written" };
    },
  };
  const stored = { mode: "proseguard", pgGenre: 2, pgSensitivity: 0, scanMode: "manual" };
  const chromeApi = {
    storage: {
      local: {
        get(_keys, callback) { callback({ ...stored }); },
        set(_values, callback) { if (callback) callback(); },
      },
    },
  };
  try {
    const scored = await handleScoreTexts([LONG], chromeApi, async () => {
      throw new Error("network must not be used");
    });
    assert.equal(scored.results[0].kind, "score");
    assert.equal(scored.results[0].ai, 0.25);
    assert.equal(scored.results[0].verdict, "Human");
    assert.deepEqual(seen[0], { genreCode: 2, sensitivityCode: 0 });
  } finally {
    globalThis.ProseGuardWasm = previous;
  }
});

test("the real embedded WASM scores a passage and never fetches", async () => {
  const vm = require("node:vm");
  const source = fs.readFileSync(
    path.join(__dirname, "..", "src", "proseguard-wasm-loader.js"),
    "utf8"
  );
  let fetchCalls = 0;
  const sandbox = {
    atob: globalThis.atob,
    TextEncoder: globalThis.TextEncoder,
    TextDecoder: globalThis.TextDecoder,
    WebAssembly: globalThis.WebAssembly,
    crypto: globalThis.crypto,
    performance: globalThis.performance,
    console: globalThis.console,
    location: { protocol: "https:" },
    fetch: async () => {
      fetchCalls += 1;
      throw new Error("network must not be used");
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox);
  const engine = sandbox.ProseGuardWasm;
  assert.equal(typeof engine.initWasmEngine, "function");
  assert.equal(typeof engine.analyzeArticle, "function");
  const previous = globalThis.ProseGuardWasm;
  globalThis.ProseGuardWasm = engine;
  try {
    const metadata = await engine.initWasmEngine();
    assert.equal(metadata.ready, true);
    assert.equal(metadata.actualSha256, engine.EXPECTED_WASM_SHA256);
    assert.equal(metadata.byteLength, engine.EXPECTED_WASM_SIZE);
    assert.match(metadata.source, /Embedded Verified Wasm Binary/);
    assert.equal(fetchCalls, 0);
    const report = engine.analyzeArticle(LONG, { genreCode: 0, sensitivityCode: 1 });
    assert.equal(typeof report.aiPct, "number");
    assert.ok(Number.isFinite(report.aiPct));
    assert.equal(typeof report.confidencePct, "number");
    assert.equal(typeof report.verdict, "string");
    const scored = await pg.scoreText(LONG, { genreCode: 0, sensitivityCode: 1 });
    assert.equal(scored.kind, "score");
    assert.equal(typeof scored.ai, "number");
    assert.ok(scored.ai >= 0 && scored.ai <= 1);
    assert.equal(scored.ai, Math.max(0, Math.min(100, report.aiPct)) / 100);
    assert.equal(typeof scored.confidence, "number");
    assert.ok(scored.confidence >= 0 && scored.confidence <= 1);
    assert.ok(["Human", "Mixed", "AI"].includes(scored.verdict));
    assert.equal(Object.hasOwn(scored, "reason"), false);
    assert.equal(fetchCalls, 0);
  } finally {
    globalThis.ProseGuardWasm = previous;
  }
});
