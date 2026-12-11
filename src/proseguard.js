"use strict";

// Local ProseGuard-ML scoring. The engine (proseguard-wasm-loader.js) embeds
// its WASM binary, so this runs entirely in the background worker: no server,
// no network, no token. A passage that cannot be scored stays "unavailable"
// or a reason — it never becomes a human score of 0.

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    // Deliberately NOT merged onto the shared AILens namespace: this module's
    // scoreText/scoreTexts signatures differ from client.js's, and merging
    // would make correctness depend on script load order.
    root.ProseGuardLens = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const MIN_WORDS = 30;

  const GENRES = [
    { code: 0, label: "General / essays" },
    { code: 1, label: "Academic" },
    { code: 2, label: "News / journalism" },
    { code: 3, label: "Marketing / SEO / social" },
  ];

  const SENSITIVITIES = [
    { code: 0, label: "Conservative (fewer false alarms)" },
    { code: 1, label: "Balanced" },
    { code: 2, label: "Strict audit (catch light edits)" },
  ];

  // Engine verdict strings -> the verdict vocabulary marks.js recognizes.
  const VERDICTS = {
    human_written: "Human",
    ai_generated: "AI",
    hybrid_mixed: "Mixed",
    lightly_polished: "Mixed",
  };

  function clampCode(value, max, fallback) {
    const number = Number(value);
    if (!Number.isInteger(number) || number < 0 || number > max) return fallback;
    return number;
  }

  function clampGenre(value) {
    return clampCode(value, GENRES.length - 1, 0);
  }

  function clampSensitivity(value) {
    return clampCode(value, SENSITIVITIES.length - 1, 1);
  }

  function wordCount(text) {
    const found = String(text || "").match(/\S+/g);
    return found ? found.length : 0;
  }

  function engine() {
    if (typeof globalThis !== "undefined" && globalThis.ProseGuardWasm) {
      return globalThis.ProseGuardWasm;
    }
    return null;
  }

  let initPromise = null;
  let initEngine = null;

  async function init() {
    const pg = engine();
    if (!pg || typeof pg.initWasmEngine !== "function") return false;
    if (!initPromise || initEngine !== pg) {
      initEngine = pg;
      initPromise = Promise.resolve()
        .then(() => pg.initWasmEngine())
        .then(() => true)
        .catch(() => {
          if (initEngine === pg) {
            initPromise = null;
            initEngine = null;
          }
          return false;
        });
    }
    return initPromise;
  }

  function scoreOne(text, options) {
    const pg = engine();
    const body = String(text || "");
    if (wordCount(body) < MIN_WORDS) {
      return { kind: "reason", reason: "not enough to score" };
    }
    if (!pg || typeof pg.analyzeArticle !== "function") {
      return { kind: "unavailable", reason: "proseguard unavailable" };
    }
    let report;
    try {
      report = pg.analyzeArticle(body, {
        genreCode: clampGenre(options && options.genreCode),
        sensitivityCode: clampSensitivity(options && options.sensitivityCode),
      });
    } catch (error) {
      return { kind: "unavailable", reason: "proseguard unavailable" };
    }
    const aiPct = Number(report && report.aiPct);
    if (!Number.isFinite(aiPct)) {
      return { kind: "unavailable", reason: "proseguard unavailable" };
    }
    const record = {
      kind: "score",
      ai: Math.max(0, Math.min(100, aiPct)) / 100,
    };
    const confidencePct = Number(report && report.confidencePct);
    if (Number.isFinite(confidencePct)) {
      record.confidence = Math.max(0, Math.min(100, confidencePct)) / 100;
    }
    const verdict =
      report && Object.hasOwn(VERDICTS, report.verdict) ? VERDICTS[report.verdict] : undefined;
    if (verdict) record.verdict = verdict;
    return record;
  }

  async function scoreText(text, options) {
    if (wordCount(String(text || "")) < MIN_WORDS) {
      return { kind: "reason", reason: "not enough to score" };
    }
    if (!(await init())) {
      return { kind: "unavailable", reason: "proseguard unavailable" };
    }
    return scoreOne(text, options);
  }

  async function scoreTexts(texts, options) {
    const list = Array.isArray(texts) ? texts : [];
    if (list.length === 0) return [];
    if (!(await init())) {
      return list.map((text) =>
        wordCount(String(text || "")) < MIN_WORDS
          ? { kind: "reason", reason: "not enough to score" }
          : { kind: "unavailable", reason: "proseguard unavailable" }
      );
    }
    return list.map((text) => scoreOne(text, options));
  }

  return {
    MIN_WORDS,
    GENRES,
    SENSITIVITIES,
    clampGenre,
    clampSensitivity,
    wordCount,
    init,
    scoreText,
    scoreTexts,
  };
});
