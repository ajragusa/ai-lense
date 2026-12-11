"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
  if (typeof document !== "undefined" && document.getElementById("endpoint")) {
    const browser = typeof chrome !== "undefined" && chrome.storage && chrome.storage.local
      ? chrome
      : {
          storage: {
            local: {
              get(_keys, callback) { callback({}); },
              set(_values, callback) { if (typeof callback === "function") callback(); },
            },
          },
        };
    api.bindPopup(document, browser);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const LLM = "llm";
  const SCORER = "scorer";
  const PG = "proseguard";
  const STORAGE_KEYS = [
    "mode",
    "endpoint",
    "token",
    "model",
    "llmEndpoint",
    "llmModel",
    "llmToken",
    "scorerEndpoint",
    "scorerToken",
    "pgGenre",
    "pgSensitivity",
    "scanMode",
    "autoScan",
    "enabled",
    "otelEndpoint",
    "otelHeaders",
  ];

  function pgLists() {
    try {
      if (typeof module === "object" && module.exports) return require("./proseguard.js");
    } catch (error) {}
    if (typeof globalThis !== "undefined" && globalThis.ProseGuardLens) {
      return globalThis.ProseGuardLens;
    }
    return null;
  }

  function clampGenre(value) {
    const loaded = pgLists();
    if (loaded && typeof loaded.clampGenre === "function") return loaded.clampGenre(value);
    const number = Number(value);
    return Number.isInteger(number) && number >= 0 && number <= 3 ? number : 0;
  }

  function clampSensitivity(value) {
    const loaded = pgLists();
    if (loaded && typeof loaded.clampSensitivity === "function") return loaded.clampSensitivity(value);
    const number = Number(value);
    return Number.isInteger(number) && number >= 0 && number <= 2 ? number : 1;
  }

  function chatPayload(text, model) {
    const payload = {
      messages: [
        {
          role: "system",
          content:
            'Score whether the passage is machine-written. Reply with only JSON {"ai": <number from 0 through 1>}. 0 is human. 1 is machine-written.',
        },
        { role: "user", content: text },
      ],
    };
    if (model) payload.model = model;
    return payload;
  }

  function bulkPayload(texts, model) {
    const body = texts.map((text, index) => "Passage " + (index + 1) + ":\n" + text).join("\n\n");
    const payload = {
      messages: [
        {
          role: "system",
          content:
            'Score each passage. Reply with only JSON {"scores":[<number from 0 through 1>, ...]} with one number per passage, in the same order. 0 is human. 1 is machine-written.',
        },
        { role: "user", content: body },
      ],
    };
    if (model) payload.model = model;
    return payload;
  }

  function buildBulkScoreRequest(endpoint, token, texts, model) {
    const headers = { "content-type": "application/json" };
    if (token) headers.authorization = "Bearer " + token;
    return {
      url: endpoint,
      method: "POST",
      headers: headers,
      body: JSON.stringify(bulkPayload(texts, model)),
    };
  }

  function buildScorerBulkRequest(endpoint, token, texts) {
    const headers = { "content-type": "application/json" };
    if (token) headers.authorization = "Bearer " + token;
    return {
      url: endpoint,
      method: "POST",
      headers: headers,
      body: JSON.stringify({ texts: texts }),
    };
  }

  function buildScoreRequest(endpoint, token, text, model, mode) {
    const headers = { "content-type": "application/json" };
    if (token) headers.authorization = "Bearer " + token;
    const payload = mode === SCORER ? { text: text } : chatPayload(text, model);
    return {
      url: endpoint,
      method: "POST",
      headers: headers,
      body: JSON.stringify(payload),
    };
  }

  function scoreLabel(percent, confidence, verdict) {
    if (typeof module === "object" && module.exports) return require("./marks.js").scoreLabel(percent, confidence, verdict);
    return globalThis.AILens.scoreLabel(percent, confidence, verdict);
  }

  function formatResult(result) {
    if (result && result.kind === "score") {
      return scoreLabel(Math.round(result.ai * 100), result.confidence, result.verdict);
    }
    if (result && result.kind === "reason") return result.reason;
    return "unavailable";
  }

  function showResult(node, result) {
    node.classList.remove("waiting");
    node.textContent = formatResult(result);
    node.style.color = result && result.kind === "score" ? "" : "#333333";
  }

  function scanModeOf(data) {
    if (data.scanMode === "off" || data.scanMode === "manual" || data.scanMode === "automatic") {
      return data.scanMode;
    }
    if (data.enabled === false) return "off";
    if (data.autoScan === true) return "automatic";
    return "manual";
  }

  function readSettings(stored) {
    const data = stored || {};
    const scanMode = scanModeOf(data);
    const fields = data.mode === LLM || data.mode === SCORER || data.mode === PG
      ? {
          mode: data.mode,
          llmEndpoint: data.llmEndpoint || "",
          llmModel: data.llmModel || "",
          llmToken: data.llmToken || "",
          scorerEndpoint: data.scorerEndpoint || "",
          scorerToken: data.scorerToken || "",
        }
      : {
          mode: LLM,
          llmEndpoint: data.endpoint || "",
          llmModel: data.model || "",
          llmToken: data.token || "",
          scorerEndpoint: "",
          scorerToken: "",
        };
    return Object.assign(fields, {
      genreCode: clampGenre(data.pgGenre),
      sensitivityCode: clampSensitivity(data.pgSensitivity),
      scanMode: scanMode,
      otelEndpoint: data.otelEndpoint || "",
      otelHeaders: data.otelHeaders || "",
    });
  }

  function autoEnabled(stored) {
    const settings = readSettings(stored);
    if (settings.scanMode !== "automatic") return false;
    if (settings.mode === PG) return true;
    const endpoint = activeFields(settings).endpoint;
    return Boolean(String(endpoint || "").trim());
  }

  function activeFields(settings) {
    const pgFields = {
      genreCode: clampGenre(settings.genreCode),
      sensitivityCode: clampSensitivity(settings.sensitivityCode),
    };
    if (settings.mode === PG) {
      return Object.assign({
        endpoint: "",
        token: "",
        model: "",
        mode: PG,
      }, pgFields);
    }
    if (settings.mode === SCORER) {
      return Object.assign({
        endpoint: settings.scorerEndpoint,
        token: settings.scorerToken,
        model: "",
        mode: SCORER,
      }, pgFields);
    }
    return Object.assign({
      endpoint: settings.llmEndpoint,
      token: settings.llmToken,
      model: settings.llmModel,
      mode: LLM,
    }, pgFields);
  }

  function toStored(settings) {
    return {
      mode: settings.mode,
      llmEndpoint: settings.llmEndpoint,
      llmModel: settings.llmModel,
      llmToken: settings.llmToken,
      scorerEndpoint: settings.scorerEndpoint,
      scorerToken: settings.scorerToken,
      pgGenre: clampGenre(settings.genreCode),
      pgSensitivity: clampSensitivity(settings.sensitivityCode),
      scanMode: settings.scanMode,
      autoScan: settings.scanMode === "automatic",
      enabled: settings.scanMode !== "off",
      otelEndpoint: settings.otelEndpoint || "",
      otelHeaders: settings.otelHeaders || "",
    };
  }

  const LLM_HELP =
    'A page goes out as one chat prompt. The reply is {"scores":[...]}, one number per passage. Use this with llama.cpp, Ollama, or any OpenAI-compatible chat-completions URL.';
  const PG_HELP =
    "Scored locally with the bundled ProseGuard-ML WASM engine. No server and no endpoint: passage text never leaves this browser. The optional Advanced trace collector receives timing spans only, no passage text. Short passages are more prone to false positives. Pick a genre preset and sensitivity.";
  const SCORER_HELP =
    "A page goes out as one list of passages. The reply is an array, one result per passage, and the passages are scored together.";
  const PASSAGE_LIMIT = (function () {
    try {
      if (typeof module === "object" && module.exports) return require("./limit.js").TAB_LIMIT;
    } catch (error) {}
    if (globalThis.AILens && globalThis.AILens.TAB_LIMIT) return globalThis.AILens.TAB_LIMIT;
    return 48;
  })();
  const SCAN_HELP = {
    off: "Pages are left alone. Nothing is sent.",
    manual: "Nothing is sent until you press Score this page.",
    automatic: "A visible page is scored on its own. This tab sends at most " + PASSAGE_LIMIT + " passages a minute.",
  };
  const TAGLINE = {
    off: "Off. Pages are left alone.",
    manual: "Scores this page when you ask.",
    automatic: "Scores pages you open.",
  };
  const CONTENT_FILES = ["src/extract.js", "src/marks.js", "src/trace.js", "src/content.js"];
  const CONTENT_CSS = ["src/overlay.css"];

  function httpPage(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url);
  }

  function cannotScore() {
    return { kind: "reason", reason: "this page cannot be scored" };
  }

  function frameResult(value) {
    if (Array.isArray(value) && value[0] && Object.hasOwn(value[0], "result")) return value[0].result;
    return value;
  }

  async function ensureContent(chromeApi, tabId) {
    const probed = await chromeApi.scripting.executeScript({
      target: { tabId: tabId },
      func: () => Boolean(globalThis.AILens && globalThis.AILens.scanBound),
    });
    if (frameResult(probed) === true) return;
    await chromeApi.scripting.executeScript({
      target: { tabId: tabId },
      files: CONTENT_FILES,
    });
    await chromeApi.scripting.insertCSS({
      target: { tabId: tabId },
      files: CONTENT_CSS,
    });
  }

  function sendScan(chromeApi, tabId) {
    const result = chromeApi.tabs.sendMessage(tabId, { type: "scan" });
    if (result && typeof result.then === "function") return result;
    return Promise.resolve(result);
  }

  async function scoreThisPage(chromeApi, tab) {
    if (!tab || tab.id == null || (tab.url && !httpPage(tab.url))) return cannotScore();
    try {
      if (chromeApi.scripting) await ensureContent(chromeApi, tab.id);
      const response = await sendScan(chromeApi, tab.id);
      if (!response) return { kind: "reason", reason: "no passages" };
      if (response.reason) return { kind: "reason", reason: response.reason };
      if (response.passages === 0) return { kind: "reason", reason: "no passages" };
      if (response.percent != null) {
        return { kind: "reason", reason: scoreLabel(response.percent, response.confidence, response.verdict) };
      }
      return null;
    } catch (error) {
      return cannotScore();
    }
  }

  function bindPopup(document, chromeApi) {
    const endpointInput = document.getElementById("endpoint");
    const tokenInput = document.getElementById("token");
    const modelInput = document.getElementById("model");
    const resultNode = document.getElementById("result");
    const modelRow = document.getElementById("model-row");
    const endpointFields = document.getElementById("endpoint-fields");
    const pgFields = document.getElementById("pg-fields");
    const genreSelect = document.getElementById("pg-genre");
    const sensitivitySelect = document.getElementById("pg-sensitivity");
    const helpNode = document.getElementById("mode-help");
    const scanHelp = document.getElementById("scan-help");
    const tagline = document.getElementById("tagline");
    const offNote = document.getElementById("off-note");
    const panel = document.getElementById("panel");
    const about = document.getElementById("about");
    const aboutOpen = document.getElementById("about-open");
    const pageButton = document.getElementById("score-page");
    const otelEndpointInput = document.getElementById("otel-endpoint");
    const otelHeadersInput = document.getElementById("otel-headers");
    const advancedPanel = document.getElementById("advanced-panel");
    let settings = readSettings({});

    function showAbout(open) {
      if (panel) panel.hidden = open;
      if (about) about.hidden = !open;
      if (aboutOpen) aboutOpen.hidden = open;
    }

    function paint() {
      const active = activeFields(settings);
      const scanMode = settings.scanMode === "off" || settings.scanMode === "automatic" ? settings.scanMode : "manual";
      settings.scanMode = scanMode;
      if (settings.mode !== PG) {
        if (endpointInput) endpointInput.value = active.endpoint;
        if (tokenInput) tokenInput.value = active.token;
        if (modelInput) modelInput.value = active.model;
      }
      if (modelRow) modelRow.hidden = settings.mode !== LLM;
      if (endpointFields) endpointFields.hidden = settings.mode === PG;
      if (pgFields) pgFields.hidden = settings.mode !== PG;
      if (genreSelect) genreSelect.value = String(clampGenre(settings.genreCode));
      if (sensitivitySelect) sensitivitySelect.value = String(clampSensitivity(settings.sensitivityCode));
      if (helpNode) helpNode.textContent = settings.mode === PG ? PG_HELP : settings.mode === SCORER ? SCORER_HELP : LLM_HELP;
      if (scanHelp) scanHelp.textContent = SCAN_HELP[scanMode];
      if (tagline) tagline.textContent = TAGLINE[scanMode];
      if (offNote) offNote.hidden = scanMode !== "off";
      if (pageButton) pageButton.disabled = scanMode === "off";
      if (otelEndpointInput) otelEndpointInput.value = settings.otelEndpoint || "";
      if (otelHeadersInput) otelHeadersInput.value = settings.otelHeaders || "";
      if (advancedPanel && settings.otelEndpoint) advancedPanel.open = true;
      document.body.classList.toggle("is-off", scanMode === "off");
      document.querySelectorAll('input[name="mode"]').forEach((radio) => {
        radio.checked = radio.value === settings.mode;
      });
      document.querySelectorAll('input[name="scan"]').forEach((radio) => {
        radio.checked = radio.value === scanMode;
      });
    }

    function capture() {
      if (genreSelect) settings.genreCode = clampGenre(genreSelect.value);
      if (sensitivitySelect) settings.sensitivityCode = clampSensitivity(sensitivitySelect.value);
      captureTrace();
      if (settings.mode === PG) return;
      if (settings.mode === SCORER) {
        settings.scorerEndpoint = endpointInput.value.trim();
        settings.scorerToken = tokenInput.value;
        return;
      }
      settings.llmEndpoint = endpointInput.value.trim();
      settings.llmToken = tokenInput.value;
      settings.llmModel = modelInput ? modelInput.value.trim() : "";
    }

    function captureTrace() {
      if (otelEndpointInput) settings.otelEndpoint = otelEndpointInput.value.trim();
      if (otelHeadersInput) settings.otelHeaders = otelHeadersInput.value;
    }

    function persist(callback) {
      capture();
      captureTrace();
      chromeApi.storage.local.set(toStored(settings), callback);
    }

    function persistTrace() {
      captureTrace();
      chromeApi.storage.local.set({
        otelEndpoint: settings.otelEndpoint || "",
        otelHeaders: settings.otelHeaders || "",
      });
    }

    chromeApi.storage.local.get(STORAGE_KEYS, (stored) => {
      settings = readSettings(stored);
      paint();
    });

    document.querySelectorAll('input[name="mode"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (!radio.checked) return;
        capture();
        settings.mode = radio.value === SCORER ? SCORER : radio.value === PG ? PG : LLM;
        paint();
        chromeApi.storage.local.set(toStored(settings));
      });
    });

    document.querySelectorAll('input[name="scan"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (!radio.checked) return;
        capture();
        settings.scanMode = radio.value === "off" || radio.value === "automatic" ? radio.value : "manual";
        paint();
        chromeApi.storage.local.set(toStored(settings));
      });
    });

    if (genreSelect) {
      genreSelect.addEventListener("change", () => {
        settings.genreCode = clampGenre(genreSelect.value);
        chromeApi.storage.local.set(toStored(settings));
      });
    }
    if (sensitivitySelect) {
      sensitivitySelect.addEventListener("change", () => {
        settings.sensitivityCode = clampSensitivity(sensitivitySelect.value);
        chromeApi.storage.local.set(toStored(settings));
      });
    }
    if (otelEndpointInput) otelEndpointInput.addEventListener("change", persistTrace);
    if (otelHeadersInput) otelHeadersInput.addEventListener("change", persistTrace);

    if (aboutOpen) aboutOpen.addEventListener("click", () => showAbout(true));
    const aboutBack = document.getElementById("about-back");
    if (aboutBack) aboutBack.addEventListener("click", () => showAbout(false));

    if (pageButton && chromeApi.tabs) {
      let scanInFlight = false;
      pageButton.addEventListener("click", () => {
        if (scanInFlight || settings.scanMode === "off") return;
        scanInFlight = true;
        resultNode.classList.add("waiting");
        resultNode.textContent = "Scoring";
        resultNode.style.color = "#333333";
        persist(() => {
          chromeApi.tabs.query({ active: true, currentWindow: true }, (tabs) => {
            const tab = tabs && tabs[0];
            scoreThisPage(chromeApi, tab).then((outcome) => {
              if (outcome) showResult(resultNode, outcome);
              else {
                resultNode.classList.remove("waiting");
                resultNode.textContent = "";
                resultNode.style.color = "";
              }
            }).finally(() => {
              scanInFlight = false;
            });
          });
        });
      });
    }
  }

  return {
    buildScoreRequest: buildScoreRequest,
    buildBulkScoreRequest: buildBulkScoreRequest,
    buildScorerBulkRequest: buildScorerBulkRequest,
    formatResult: formatResult,
    showResult: showResult,
    bindPopup: bindPopup,
    scoreThisPage: scoreThisPage,
    readSettings: readSettings,
    activeFields: activeFields,
    autoEnabled: autoEnabled,
    LLM_HELP: LLM_HELP,
    SCORER_HELP: SCORER_HELP,
    PG_HELP: PG_HELP,
    SCAN_HELP: SCAN_HELP,
  };
});
