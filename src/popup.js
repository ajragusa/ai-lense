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
  function buildScoreRequest(endpoint, token, text) {
    const headers = { "content-type": "application/json" };
    if (token) headers.authorization = "Bearer " + token;
    return {
      url: endpoint,
      method: "POST",
      headers: headers,
      body: JSON.stringify({ text: text }),
    };
  }

  function formatResult(result) {
    if (result && result.kind === "score") return "score " + result.ai;
    return "unavailable";
  }

  function bindPopup(document, chromeApi) {
    const endpointInput = document.getElementById("endpoint");
    const tokenInput = document.getElementById("token");
    const passageInput = document.getElementById("passage");
    const resultNode = document.getElementById("result");

    chromeApi.storage.local.get(["endpoint", "token"], (stored) => {
      if (stored.endpoint) endpointInput.value = stored.endpoint;
      if (stored.token) tokenInput.value = stored.token;
    });

    document.getElementById("score-passage").addEventListener("click", () => {
      const endpoint = endpointInput.value.trim();
      const token = tokenInput.value;
      const text = passageInput.value;
      chromeApi.storage.local.set({ endpoint: endpoint, token: token }, () => {
        chromeApi.runtime.sendMessage({ type: "score-text", text: text }, (result) => {
          resultNode.textContent = formatResult(result);
        });
      });
    });
  }

  return { buildScoreRequest: buildScoreRequest, formatResult: formatResult, bindPopup: bindPopup };
});
