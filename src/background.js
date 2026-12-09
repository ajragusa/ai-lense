"use strict";

if (typeof importScripts === "function") {
  importScripts("score.js", "popup.js", "client.js");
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

  function readConfig(chromeApi) {
    return new Promise((resolve) => {
      chromeApi.storage.local.get(
        ["mode", "endpoint", "token", "model", "llmEndpoint", "llmModel", "llmToken", "scorerEndpoint", "scorerToken"],
        (stored) => {
          const popup = settingsApi();
          resolve(popup.activeFields(popup.readSettings(stored)));
        }
      );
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
    });
  }

  return {
    handleScoreText: handleScoreText,
    handleScoreTexts: handleScoreTexts,
    listen: listen,
  };
});
