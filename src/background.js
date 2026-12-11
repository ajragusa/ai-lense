"use strict";

// proseguard-wasm-loader.js stays in this top-level importScripts list.
// A Chrome MV3 service worker throws NetworkError if importScripts() runs
// after the initial evaluation, and ServiceWorkerGlobalScope disallows
// dynamic import() in both classic and module workers. A module worker
// also cannot call importScripts(), which these classic scripts use.
if (typeof importScripts === "function") {
  importScripts("limit.js", "trace.js", "score.js", "popup.js", "proseguard-wasm-loader.js", "proseguard.js", "client.js", "marks.js");
}

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (typeof importScripts === "function" && typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
    api.listen(chrome, fetch);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function lens() {
    if (typeof module === "object" && module.exports) return require("./client.js");
    return globalThis.AILens;
  }

  function settingsApi() {
    if (typeof module === "object" && module.exports) return require("./popup.js");
    return globalThis.AILens;
  }

  function marksApi() {
    if (typeof module === "object" && module.exports) return require("./marks.js");
    return globalThis.AILens;
  }

  function traceApi() {
    try {
      if (typeof module === "object" && module.exports) return require("./trace.js");
      return globalThis.AILens;
    } catch (error) {
      return null;
    }
  }

  let _pendingExport = Promise.resolve();

  function openTrace(name, parent, attributes) {
    const api = traceApi();
    if (!api || typeof api.startSpan !== "function") {
      return {
        parent: "",
        start() { return null; },
        end() {},
        finish() { return []; },
      };
    }
    const span = api.startSpan(name, parent, attributes);
    const spans = [];
    return {
      parent: span.traceparent,
      start(child, attrs) {
        const started = api.startSpan(child, span.traceparent, attrs);
        return started;
      },
      end(child, attrs) {
        if (!child) return;
        spans.push(api.endSpan(child, attrs));
      },
      finish(attrs) {
        spans.push(api.endSpan(span, attrs));
        return spans.filter(Boolean);
      },
    };
  }

  function readOtel(chromeApi) {
    return new Promise((resolve) => {
      try {
        chromeApi.storage.local.get(["otelEndpoint", "otelHeaders"], (stored) => resolve(stored || {}));
      } catch (error) {
        resolve({});
      }
    });
  }

  async function exportSpans(records, chromeApi, fetchImpl) {
    const api = traceApi();
    if (!api || !records || records.length === 0) return;
    const stored = await readOtel(chromeApi);
    const url = api.collectorUrl(stored.otelEndpoint);
    if (!url) return;
    const headers = Object.assign(
      { "content-type": "application/json" },
      api.parseOtelHeaders(stored.otelHeaders)
    );
    const used = fetchImpl || fetch;
    await used(url, {
      method: "POST",
      headers: headers,
      body: JSON.stringify(api.otlpPayload(records, "ai-lens")),
    });
  }

  function scheduleExport(chromeApi, fetchImpl, records) {
    try {
      const job = Promise.resolve()
        .then(() => exportSpans(records, chromeApi, fetchImpl))
        .catch(() => {});
      _pendingExport = _pendingExport.then(() => job).catch(() => {});
    } catch (error) {}
  }

  function flushTraces() {
    return _pendingExport;
  }

  function showPageBadge(chromeApi, tabId, percent, reason, confidence, verdict) {
    if (tabId == null || !chromeApi.action || !chromeApi.action.setBadgeText) return;
    const view = marksApi().badgeView(percent, confidence, verdict);
    chromeApi.action.setBadgeText({ text: view.text, tabId: tabId });
    if (chromeApi.action.setBadgeBackgroundColor) {
      chromeApi.action.setBadgeBackgroundColor({ color: view.color, tabId: tabId });
    }
    if (chromeApi.action.setTitle) {
      const label = view.label || (reason ? String(reason) : "");
      chromeApi.action.setTitle({
        title: label ? "AI Lens " + label : "AI Lens",
        tabId: tabId,
      });
    }
  }

  const STORED_KEYS = [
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
  ];

  function readStored(chromeApi) {
    return new Promise((resolve) => {
      chromeApi.storage.local.get(STORED_KEYS, (stored) => resolve(stored || {}));
    });
  }

  function readConfig(chromeApi) {
    return readStored(chromeApi).then((stored) => {
      const popup = settingsApi();
      return popup.activeFields(popup.readSettings(stored));
    });
  }

  function autoScanState(chromeApi) {
    return readStored(chromeApi).then((stored) => {
      const settings = settingsApi().readSettings(stored);
      return {
        enabled: settingsApi().autoEnabled(stored),
        extension: settings.scanMode !== "off",
      };
    });
  }

  function limitApi() {
    if (typeof module === "object" && module.exports) return require("./limit.js");
    return globalThis.AILens;
  }

  function rateRows(count) {
    const rows = [];
    for (let i = 0; i < count; i += 1) rows.push({ kind: "reason", reason: "rate limit" });
    return rows;
  }

  function senderKey(sender) {
    if (sender && sender.tab && sender.tab.id != null) return sender.tab.id;
    return "extension";
  }

  function broadcastAuto(chromeApi, state) {
    if (!chromeApi.tabs || !chromeApi.tabs.query) return;
    chromeApi.tabs.query({ url: ["http://*/*", "https://*/*"] }, (tabs) => {
      (tabs || []).forEach((tab) => {
        if (!tab || tab.id === undefined) return;
        chromeApi.tabs.sendMessage(tab.id, {
          type: "auto-scan",
          enabled: state.enabled,
          extension: state.extension !== false,
        }, () => {
          if (chromeApi.runtime && chromeApi.runtime.lastError) return;
        });
      });
    });
  }

  async function handleScoreText(text, chromeApi, fetchImpl, traceparent) {
    const started = performance.now();
    const trace = openTrace("score-text", traceparent, { passage_count: 1 });
    let finished = null;
    try {
      const storageSpan = trace.start("storage.read");
      const stored = await readConfig(chromeApi);
      trace.end(storageSpan);
      const result = await lens().scoreText(
        stored.endpoint,
        stored.token,
        text,
        fetchImpl,
        stored.model,
        stored.mode,
        trace,
        { genreCode: stored.genreCode, sensitivityCode: stored.sensitivityCode }
      );
      finished = trace.finish({ mode: stored.mode, result: result && result.kind ? result.kind : "unavailable" });
      return { result: result, elapsedMs: performance.now() - started };
    } catch (error) {
      if (!finished) finished = trace.finish({ result: "unavailable" });
      throw error;
    } finally {
      if (finished) scheduleExport(chromeApi, fetchImpl, finished);
    }
  }

  async function handleScoreTexts(texts, chromeApi, fetchImpl, traceparent) {
    const started = performance.now();
    const count = Array.isArray(texts) ? texts.length : 0;
    const trace = openTrace("score-passages", traceparent, { passage_count: count });
    let finished = null;
    try {
      const storageSpan = trace.start("storage.read");
      const stored = await readConfig(chromeApi);
      trace.end(storageSpan);
      const results = await lens().scoreTexts(
        stored.endpoint,
        stored.token,
        texts,
        fetchImpl,
        stored.model,
        stored.mode,
        trace,
        { genreCode: stored.genreCode, sensitivityCode: stored.sensitivityCode }
      );
      const api = traceApi();
      const kind = api && typeof api.resultKind === "function" ? api.resultKind(results) : "score";
      finished = trace.finish({ mode: stored.mode, passage_count: count, result: kind });
      return { results: results, elapsedMs: performance.now() - started };
    } catch (error) {
      if (!finished) finished = trace.finish({ result: "unavailable" });
      throw error;
    } finally {
      if (finished) scheduleExport(chromeApi, fetchImpl, finished);
    }
  }

  function unavailableResults(texts) {
    if (!Array.isArray(texts)) return [];
    return texts.map(() => ({ kind: "unavailable" }));
  }

  function listen(chromeApi, fetchImpl) {
    const passages = limitApi().createPassageLimit();
    const maxTexts = 500;
    chromeApi.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message.type === "score-text") {
        const budget = passages.take(senderKey(_sender), 1);
        if (budget.allowed === 0) {
          sendResponse({ kind: "reason", reason: "rate limit" });
          return true;
        }
        handleScoreText(message.text, chromeApi, fetchImpl, message.traceparent).then(
          (payload) => sendResponse(payload.result),
          () => sendResponse({ kind: "unavailable" })
        );
        return true;
      }
      if (message.type === "score-passages") {
        const texts = Array.isArray(message.texts) ? message.texts.slice(0, maxTexts) : [];
        const budget = passages.take(senderKey(_sender), texts.length);
        if (budget.allowed === 0) {
          sendResponse(rateRows(texts.length));
          return true;
        }
        const slice = texts.slice(0, budget.allowed);
        handleScoreTexts(slice, chromeApi, fetchImpl, message.traceparent).then(
          (payload) => sendResponse((payload.results || []).concat(rateRows(budget.limited))),
          () => sendResponse(unavailableResults(slice).concat(rateRows(budget.limited)))
        );
        return true;
      }
      if (message.type === "trace-export") {
        const spans = Array.isArray(message.spans) ? message.spans : [];
        scheduleExport(chromeApi, fetchImpl, spans);
        return;
      }
      if (message.type === "auto-scan-state") {
        autoScanState(chromeApi).then((state) => sendResponse(state));
        return true;
      }
      if (message.type === "page-badge") {
        const tabId = _sender && _sender.tab ? _sender.tab.id : undefined;
        showPageBadge(chromeApi, tabId, message.percent, message.reason, message.confidence, message.verdict);
      }
    });
    if (chromeApi.storage && chromeApi.storage.onChanged) {
      chromeApi.storage.onChanged.addListener((changes, area) => {
        if (area !== "local") return;
        const relevant = Object.keys(changes).some((key) => STORED_KEYS.includes(key));
        if (!relevant) return;
        autoScanState(chromeApi).then((state) => broadcastAuto(chromeApi, state));
      });
    }
  }

  return {
    handleScoreText: handleScoreText,
    handleScoreTexts: handleScoreTexts,
    listen: listen,
    flushTraces: flushTraces,
  };
});
