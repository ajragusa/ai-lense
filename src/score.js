"use strict";

const THINK_BLOCK = /<think>.*?<\/think>/s;

function readProbability(payload) {
  if (payload === null || typeof payload !== "object") return undefined;
  if (payload.ai !== undefined && payload.ai !== null) return payload.ai;
  if (payload.score !== undefined && payload.score !== null) return payload.score;
  if (payload.probability !== undefined && payload.probability !== null) {
    return payload.probability;
  }
  return undefined;
}

function asNumber(raw) {
  if (typeof raw === "number") return raw;
  if (typeof raw !== "string") return Number.NaN;
  const text = raw.trim();
  if (text === "") return Number.NaN;
  return Number(text);
}

function sliceJson(text, open, close) {
  const start = text.indexOf(open);
  const end = text.lastIndexOf(close);
  if (start === -1 || end <= start) return null;
  try {
    return JSON.parse(text.slice(start, end + 1));
  } catch {
    return null;
  }
}

function parseModelJson(text) {
  let cleaned = text.replace(THINK_BLOCK, "").trim();
  cleaned = cleaned.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "").trim();
  try {
    return JSON.parse(cleaned);
  } catch {
    const object = sliceJson(cleaned, "{", "}");
    if (object) return object;
    const list = sliceJson(cleaned, "[", "]");
    if (list) return list;
    throw new Error("not json");
  }
}

function scoreItem(item) {
  if (item && typeof item === "object") {
    return interpret(200, JSON.stringify(item));
  }
  const ai = asNumber(item);
  if (Number.isFinite(ai) && ai >= 0 && ai <= 1) return { kind: "score", ai };
  return { kind: "unavailable", reason: "no ai probability in 0..1" };
}

function smaugVerdict(payload) {
  if (!payload || typeof payload !== "object" || typeof payload.verdict !== "string") return null;
  const verdict = payload.verdict.trim().toLowerCase();
  if (verdict === "human") return "Human";
  if (verdict === "mixed") return "Mixed";
  if (verdict === "ai") return "AI";
  return null;
}

function smaugShape(payload) {
  if (!payload || typeof payload !== "object") return false;
  if (smaugVerdict(payload)) return true;
  const share = payload.share;
  if (share && typeof share === "object") {
    const keys = ["human", "ai_assisted", "ai_generated", "assisted", "generated"];
    if (keys.some((key) => share[key] != null)) return true;
  }
  const segments = Array.isArray(payload.segments) ? payload.segments : [];
  return segments.some((segment) => segment && typeof segment.label === "string");
}

function unitConfidence(raw) {
  const number = asNumber(raw);
  if (!Number.isFinite(number)) return null;
  if (number >= 0 && number <= 1) return number;
  if (number > 1 && number <= 100) return number / 100;
  return null;
}

function smaugConfidence(payload) {
  if (!smaugShape(payload)) return null;
  const direct = unitConfidence(payload.confidence);
  if (direct != null) return direct;
  const segments = Array.isArray(payload.segments) ? payload.segments : [];
  let weighted = 0;
  let total = 0;
  let plain = 0;
  let count = 0;
  for (const segment of segments) {
    if (!segment || typeof segment !== "object") continue;
    const confidence = unitConfidence(segment.confidence);
    if (confidence == null) continue;
    const start = asNumber(segment.start != null ? segment.start : segment.char_start);
    const end = asNumber(segment.end != null ? segment.end : segment.char_end);
    if (Number.isFinite(start) && Number.isFinite(end) && end > start) {
      const span = end - start;
      weighted += span * confidence;
      total += span;
    } else {
      plain += confidence;
      count += 1;
    }
  }
  if (total > 0) return weighted / total;
  if (count > 0) return plain / count;
  return null;
}

function withSmaug(record, payload) {
  if (!smaugShape(payload)) return record;
  const verdict = smaugVerdict(payload);
  if (verdict) record.verdict = verdict;
  const confidence = smaugConfidence(payload);
  if (confidence != null) record.confidence = confidence;
  return record;
}

function interpretList(httpStatus, bodyText, count) {
  if (!Number.isInteger(count) || count < 1) return null;
  if (httpStatus < 200 || httpStatus >= 300) return null;
  let data;
  try {
    data = JSON.parse(bodyText);
  } catch {
    return null;
  }
  let payload = data;
  const content = data && data.choices && data.choices[0] && data.choices[0].message
    ? data.choices[0].message.content
    : undefined;
  if (typeof content === "string") {
    try {
      payload = parseModelJson(content);
    } catch {
      return null;
    }
  }
  const list = Array.isArray(payload) ? payload : payload && payload.scores;
  if (!Array.isArray(list) || list.length !== count) return null;
  return list.map(scoreItem);
}

function interpret(httpStatus, bodyText) {
  if (httpStatus < 200 || httpStatus >= 300) {
    return { kind: "unavailable", reason: "http " + httpStatus };
  }

  let data;
  try {
    data = JSON.parse(bodyText);
  } catch {
    return { kind: "unavailable", reason: "not json" };
  }

  let payload = data;
  const content = data?.choices?.[0]?.message?.content;
  if (typeof content === "string") {
    try {
      payload = parseModelJson(content);
    } catch {
      return { kind: "unavailable", reason: "model text was not json" };
    }
  }

  const raw = readProbability(payload);
  const ai = asNumber(raw);
  if (Number.isFinite(ai) && ai >= 0 && ai <= 1) {
    return withSmaug({ kind: "score", ai }, payload);
  }
  if (raw === undefined && payload && payload.reason === "not enough to score") {
    return { kind: "reason", reason: "not enough to score" };
  }
  return { kind: "unavailable", reason: "no ai probability in 0..1" };
}

function bench(cases) {
  const samples = new Array(200);
  const span = cases.length;
  for (let run = 0; run < 200; run++) {
    const start = performance.now();
    for (let call = 0; call < 1000; call++) {
      const item = cases[call % span];
      interpret(item.status, item.body);
    }
    samples[run] = performance.now() - start;
  }
  samples.sort((a, b) => a - b);
  const p95 = samples[Math.floor(samples.length * 0.95)];
  console.log("bench 1000 interprets x 200 runs, p95 ms " + p95.toFixed(3));
  if (p95 > 2) process.exit(1);
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { interpret, interpretList };
} else if (typeof globalThis !== "undefined") {
  globalThis.AILens = Object.assign(globalThis.AILens || {}, { interpret, interpretList });
}

if (typeof module !== "undefined" && require.main === module) {
  const cases = require("../fixtures/responses/cases.json");
  if (process.argv.includes("--bench")) {
    bench(cases);
  } else {
    for (const item of cases) {
      console.log(
        item.name + " -> " + JSON.stringify(interpret(item.status, item.body))
      );
    }
  }
}
