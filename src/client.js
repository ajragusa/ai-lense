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
        interpretList: require("./score.js").interpretList,
        buildScoreRequest: require("./popup.js").buildScoreRequest,
        buildBulkScoreRequest: require("./popup.js").buildBulkScoreRequest,
      };
    }
    return {
      interpret: globalThis.AILens.interpret,
      interpretList: globalThis.AILens.interpretList,
      buildScoreRequest: globalThis.AILens.buildScoreRequest,
      buildBulkScoreRequest: globalThis.AILens.buildBulkScoreRequest,
    };
  }

  const BATCH_PASSAGES = 24;
  const BATCH_CHARS = 12000;

  function chunksOf(texts) {
    const chunks = [];
    let current = [];
    let chars = 0;
    for (const text of texts) {
      const size = String(text || "").length;
      if (current.length > 0 && (current.length >= BATCH_PASSAGES || chars + size > BATCH_CHARS)) {
        chunks.push(current);
        current = [];
        chars = 0;
      }
      current.push(text);
      chars += size;
    }
    if (current.length > 0) chunks.push(current);
    return chunks;
  }

  async function scoreBulk(endpoint, token, texts, fetchImpl, model) {
    const { interpretList, buildBulkScoreRequest } = parts();
    if (!endpoint) {
      return texts.map(() => ({ kind: "unavailable", reason: "no endpoint" }));
    }
    try {
      const usedFetch = fetchImpl || fetch;
      const request = buildBulkScoreRequest(endpoint, token, texts, model);
      const response = await usedFetch(request.url, {
        method: request.method,
        headers: request.headers,
        body: request.body,
      });
      const body = await response.text();
      return interpretList(response.status, body, texts.length);
    } catch (error) {
      return null;
    }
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
    const list = Array.isArray(texts) ? texts : [];
    if (mode === "scorer") {
      const results = [];
      for (const text of list) {
        results.push(await scoreText(endpoint, token, text, fetchImpl, model, mode));
      }
      return results;
    }
    const results = [];
    for (const chunk of chunksOf(list)) {
      if (chunk.length === 1) {
        results.push(await scoreText(endpoint, token, chunk[0], fetchImpl, model, mode));
        continue;
      }
      const bulk = await scoreBulk(endpoint, token, chunk, fetchImpl, model);
      if (bulk) {
        results.push(...bulk);
        continue;
      }
      for (const text of chunk) {
        results.push(await scoreText(endpoint, token, text, fetchImpl, model, mode));
      }
    }
    return results;
  }

  return { scoreText: scoreText, scoreTexts: scoreTexts };
});
