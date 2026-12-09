"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function parts() {
    if (typeof module === "object" && module.exports) {
      return {
        interpret: require("./score.js").interpret,
        buildScoreRequest: require("./popup.js").buildScoreRequest,
      };
    }
    return {
      interpret: globalThis.AILens.interpret,
      buildScoreRequest: globalThis.AILens.buildScoreRequest,
    };
  }

  async function scoreText(endpoint, token, text, fetchImpl, model, mode) {
    const usedFetch = fetchImpl || fetch;
    const { interpret, buildScoreRequest } = parts();
    if (!endpoint) return { kind: "unavailable", reason: "no endpoint" };
    try {
      const request = buildScoreRequest(endpoint, token, text, model, mode);
      const response = await usedFetch(request.url, {
        method: request.method,
        headers: request.headers,
        body: request.body,
      });
      const body = await response.text();
      return interpret(response.status, body);
    } catch (error) {
      return { kind: "unavailable" };
    }
  }

  async function scoreTexts(endpoint, token, texts, fetchImpl, model, mode) {
    const results = [];
    for (const text of Array.isArray(texts) ? texts : []) {
      results.push(await scoreText(endpoint, token, text, fetchImpl, model, mode));
    }
    return results;
  }

  return { scoreText: scoreText, scoreTexts: scoreTexts };
});
