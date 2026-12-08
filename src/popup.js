"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
  if (typeof document !== "undefined" && document.getElementById("score-passage")) {
    api.bindPopup(document, chrome);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function buildScoreRequest(endpoint, token, text, model) {
    const headers = { "content-type": "application/json" };
    if (token) headers.authorization = "Bearer " + token;
    const payload = {
      messages: [
        {
          role: "system",
          content: "Score whether the passage is machine-written. Reply with only JSON {\"ai\": <number from 0 through 1>}. 0 is human. 1 is machine-written.",
        },
        { role: "user", content: text },
      ],
    };
    if (model) payload.model = model;
    return {
      url: endpoint,
      method: "POST",
      headers: headers,
      body: JSON.stringify(payload),
    };
  }

  function formatResult(result) {
    if (result && result.kind === "score") return "score " + result.ai;
    return "unavailable";
  }

  function bindPopup(document, chromeApi) {
    const endpointInput = document.getElementById("endpoint");
    const tokenInput = document.getElementById("token");
    const modelInput = document.getElementById("model");
    const passageInput = document.getElementById("passage");
    const resultNode = document.getElementById("result");

    chromeApi.storage.local.get(["endpoint", "token", "model"], (stored) => {
      if (stored.endpoint) endpointInput.value = stored.endpoint;
      if (stored.token) tokenInput.value = stored.token;
      if (modelInput && stored.model) modelInput.value = stored.model;
    });

    function save(callback) {
      chromeApi.storage.local.set({
        endpoint: endpointInput.value.trim(),
        token: tokenInput.value,
        model: modelInput ? modelInput.value.trim() : "",
      }, callback);
    }

    document.getElementById("score-passage").addEventListener("click", () => {
      const text = passageInput.value;
      save(() => {
        chromeApi.runtime.sendMessage({ type: "score-text", text: text }, (result) => {
          resultNode.textContent = formatResult(result);
        });
      });
    });

    const pageButton = document.getElementById("score-page");
    if (pageButton && chromeApi.tabs) {
      pageButton.addEventListener("click", () => {
        save(() => {
          chromeApi.tabs.query({ active: true, currentWindow: true }, (tabs) => {
            if (!tabs[0]) return;
            chromeApi.tabs.sendMessage(tabs[0].id, { type: "scan" });
          });
        });
      });
    }
  }

  return { buildScoreRequest: buildScoreRequest, formatResult: formatResult, bindPopup: bindPopup };
});
