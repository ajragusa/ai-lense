"use strict";

if (typeof importScripts === "function") {
  importScripts("score.js", "popup.js", "client.js", "marks.js");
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

  function showPageBadge(chromeApi, tabId, percent, reason) {
    if (tabId == null || !chromeApi.action || !chromeApi.action.setBadgeText) return;
    const view = marksApi().badgeView(percent);
    chromeApi.action.setBadgeText({ text: view.text, tabId: tabId });
    if (chromeApi.action.setBadgeBackgroundColor) {
      chromeApi.action.setBadgeBackgroundColor({ color: view.color, tabId: tabId });
    }
    if (chromeApi.action.setTitle) {
      const label = view.label || (reason === "not enough to score" ? reason : "");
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
        extension: settings.enabled !== false,
      };
    });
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

  async function handleScoreText(text, chromeApi, fetchImpl) {
    const started = performance.now();
    const stored = await readConfig(chromeApi);
    const result = await lens().scoreText(
      stored.endpoint,
      stored.token,
      text,
      fetchImpl,
      stored.model,
      stored.mode
    );
    return { result: result, elapsedMs: performance.now() - started };
  }

  async function handleScoreTexts(texts, chromeApi, fetchImpl) {
    const started = performance.now();
    const stored = await readConfig(chromeApi);
    const results = await lens().scoreTexts(
      stored.endpoint,
      stored.token,
      texts,
      fetchImpl,
      stored.model,
      stored.mode
    );
    return { results: results, elapsedMs: performance.now() - started };
  }

  function unavailableResults(texts) {
    if (!Array.isArray(texts)) return [];
    return texts.map(() => ({ kind: "unavailable" }));
  }

  function listen(chromeApi, fetchImpl) {
    chromeApi.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message.type === "score-text") {
        handleScoreText(message.text, chromeApi, fetchImpl).then(
          (payload) => sendResponse(payload.result),
          () => sendResponse({ kind: "unavailable" })
        );
        return true;
      }
      if (message.type === "score-passages") {
        handleScoreTexts(message.texts, chromeApi, fetchImpl).then(
          (payload) => sendResponse(payload.results),
          () => sendResponse(unavailableResults(message.texts))
        );
        return true;
      }
      if (message.type === "auto-scan-state") {
        autoScanState(chromeApi).then((state) => sendResponse(state));
        return true;
      }
      if (message.type === "page-badge") {
        const tabId = _sender && _sender.tab ? _sender.tab.id : undefined;
        showPageBadge(chromeApi, tabId, message.percent, message.reason);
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
  };
});
