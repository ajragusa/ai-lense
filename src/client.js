"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function pgLocal() {
    try {
      if (typeof module === "object" && module.exports) return require("./proseguard.js");
    } catch (error) {}
    return globalThis.ProseGuardLens || null;
  }

  function parts() {
    if (typeof module === "object" && module.exports) {
      return {
        interpret: require("./score.js").interpret,
        interpretList: require("./score.js").interpretList,
        buildScoreRequest: require("./popup.js").buildScoreRequest,
        buildBulkScoreRequest: require("./popup.js").buildBulkScoreRequest,
        buildScorerBulkRequest: require("./popup.js").buildScorerBulkRequest,
      };
    }
    return {
      interpret: globalThis.AILens.interpret,
      interpretList: globalThis.AILens.interpretList,
      buildScoreRequest: globalThis.AILens.buildScoreRequest,
      buildBulkScoreRequest: globalThis.AILens.buildBulkScoreRequest,
      buildScorerBulkRequest: globalThis.AILens.buildScorerBulkRequest,
    };
  }

  const BATCH_PASSAGES = 24;
  const BATCH_CHARS = 12000;

  function targetOf(endpoint) {
    try {
      const url = new URL(endpoint);
      return { "server.address": url.host, "http.route": url.pathname.slice(0, 80) };
    } catch (error) {
      return {};
    }
  }

  function childSpan(trace, name, attributes) {
    if (!trace || typeof trace.start !== "function") return null;
    try {
      const span = trace.start(name, attributes);
      if (span) span.kind = 3;
      return span;
    } catch (error) {
      return null;
    }
  }

  function endChild(trace, span, attributes) {
    if (!trace || !span || typeof trace.end !== "function") return;
    try {
      trace.end(span, attributes);
    } catch (error) {}
  }

  function applyTrace(headers, span) {
    if (span && span.traceparent) headers.traceparent = span.traceparent;
  }

  function resultKind(results) {
    if (typeof module === "object" && module.exports) {
      try {
        return require("./trace.js").resultKind(results);
      } catch (error) {}
    }
    if (globalThis.AILens && typeof globalThis.AILens.resultKind === "function") {
      return globalThis.AILens.resultKind(results);
    }
    if (!Array.isArray(results) || results.length === 0) return "unavailable";
    const kinds = results.map((row) => (row && row.kind) || "unavailable");
    if (kinds.every((kind) => kind === kinds[0])) return kinds[0];
    return "mixed";
  }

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

  async function scoreBulk(endpoint, token, texts, fetchImpl, model, trace) {
    const { interpretList, buildBulkScoreRequest } = parts();
    const span = childSpan(trace, "http.post", Object.assign({
      passage_count: texts.length,
      mode: "llm",
      bulk: true,
    }, targetOf(endpoint)));
    if (!endpoint) {
      endChild(trace, span, { result: "no endpoint" });
      return texts.map(() => ({ kind: "unavailable", reason: "no endpoint" }));
    }
    try {
      const usedFetch = fetchImpl || fetch;
      const request = buildBulkScoreRequest(endpoint, token, texts, model);
      applyTrace(request.headers, span);
      const response = await usedFetch(request.url, {
        method: request.method,
        headers: request.headers,
        body: request.body,
      });
      const body = await response.text();
      const interpreted = interpretList(response.status, body, texts.length);
      if (!interpreted) {
        endChild(trace, span, { "http.status_code": response.status, result: "fallback" });
        return null;
      }
      endChild(trace, span, { "http.status_code": response.status, result: resultKind(interpreted) });
      return interpreted;
    } catch (error) {
      endChild(trace, span, { result: "fallback" });
      return null;
    }
  }

  async function scoreScorerBulk(endpoint, token, texts, fetchImpl, trace) {
    const { interpretList, buildScorerBulkRequest } = parts();
    const span = childSpan(trace, "http.post", Object.assign({
      passage_count: texts.length,
      mode: "scorer",
      bulk: true,
    }, targetOf(endpoint)));
    if (!endpoint) {
      endChild(trace, span, { result: "no endpoint" });
      return texts.map(() => ({ kind: "unavailable", reason: "no endpoint" }));
    }
    try {
      const usedFetch = fetchImpl || fetch;
      const request = buildScorerBulkRequest(endpoint, token, texts);
      applyTrace(request.headers, span);
      const response = await usedFetch(request.url, {
        method: request.method,
        headers: request.headers,
        body: request.body,
      });
      const body = await response.text();
      const interpreted = interpretList(response.status, body, texts.length);
      if (!interpreted) {
        endChild(trace, span, { "http.status_code": response.status, result: "fallback" });
        return null;
      }
      endChild(trace, span, { "http.status_code": response.status, result: resultKind(interpreted) });
      return interpreted;
    } catch (error) {
      endChild(trace, span, { result: "fallback" });
      return null;
    }
  }

  async function scoreText(endpoint, token, text, fetchImpl, model, mode, trace, pgOptions) {
    if (mode === "proseguard") {
      const local = pgLocal();
      const span = childSpan(trace, "proseguard.analyze", {
        passage_count: 1,
        mode: "proseguard",
        genre: pgOptions && pgOptions.genreCode,
        sensitivity: pgOptions && pgOptions.sensitivityCode,
      });
      let result;
      try {
        result = local ? await local.scoreText(text, pgOptions || {}) : { kind: "unavailable", reason: "proseguard unavailable" };
      } catch (error) {
        result = { kind: "unavailable", reason: "proseguard unavailable" };
      }
      endChild(trace, span, { result: result && result.kind ? result.kind : "unavailable" });
      return result;
    }
    const usedFetch = fetchImpl || fetch;
    const { interpret, buildScoreRequest } = parts();
    const span = childSpan(trace, "http.post", Object.assign({
      passage_count: 1,
      mode: mode === "scorer" ? "scorer" : "llm",
      bulk: false,
    }, targetOf(endpoint)));
    if (!endpoint) {
      endChild(trace, span, { result: "no endpoint" });
      return { kind: "unavailable", reason: "no endpoint" };
    }
    try {
      const request = buildScoreRequest(endpoint, token, text, model, mode);
      applyTrace(request.headers, span);
      const response = await usedFetch(request.url, {
        method: request.method,
        headers: request.headers,
        body: request.body,
      });
      const body = await response.text();
      const result = interpret(response.status, body);
      endChild(trace, span, { "http.status_code": response.status, result: result.kind || "unavailable" });
      return result;
    } catch (error) {
      endChild(trace, span, { result: "unavailable" });
      return { kind: "unavailable" };
    }
  }

  async function scoreTexts(endpoint, token, texts, fetchImpl, model, mode, trace, pgOptions) {
    const list = Array.isArray(texts) ? texts : [];
    if (mode === "proseguard") {
      const results = [];
      for (const text of list) {
        results.push(await scoreText(endpoint, token, text, fetchImpl, model, mode, trace, pgOptions));
      }
      return results;
    }
    if (mode === "scorer") {
      if (list.length === 0) return [];
      const bulk = await scoreScorerBulk(endpoint, token, list, fetchImpl, trace);
      if (bulk) return bulk;
      const results = [];
      for (const text of list) {
        results.push(await scoreText(endpoint, token, text, fetchImpl, model, mode, trace));
      }
      return results;
    }
    const results = [];
    for (const chunk of chunksOf(list)) {
      if (chunk.length === 1) {
        results.push(await scoreText(endpoint, token, chunk[0], fetchImpl, model, mode, trace));
        continue;
      }
      const bulk = await scoreBulk(endpoint, token, chunk, fetchImpl, model, trace);
      if (bulk) {
        results.push(...bulk);
        continue;
      }
      for (const text of chunk) {
        results.push(await scoreText(endpoint, token, text, fetchImpl, model, mode, trace));
      }
    }
    return results;
  }

  return { scoreText: scoreText, scoreTexts: scoreTexts };
});
