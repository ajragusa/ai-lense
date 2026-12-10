"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const TRACEPARENT = /^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$/;
  const DROP_KEYS = {
    authorization: true,
    body: true,
    content: true,
    passage: true,
    prompt: true,
    text: true,
    texts: true,
    token: true,
    headers: true,
  };
  const MAX_STRING = 200;

  function randomHex(bytes) {
    const buffer = new Uint8Array(bytes);
    const web = globalThis.crypto && globalThis.crypto.getRandomValues ? globalThis.crypto : null;
    if (web) web.getRandomValues(buffer);
    else require("crypto").randomFillSync(buffer);
    let hex = "";
    for (let i = 0; i < buffer.length; i++) hex += buffer[i].toString(16).padStart(2, "0");
    if (/^0+$/.test(hex)) return randomHex(bytes);
    return hex;
  }

  function nowNano() {
    const ms = (typeof performance !== "undefined" ? performance.timeOrigin + performance.now() : Date.now());
    return String(Math.round(ms * 1e6));
  }

  function parseTraceparent(header) {
    const match = TRACEPARENT.exec(String(header || "").trim().toLowerCase());
    if (!match) return null;
    if (/^0+$/.test(match[1]) || /^0+$/.test(match[2])) return null;
    return { traceId: match[1], spanId: match[2], flags: match[3] };
  }

  function formatTraceparent(traceId, spanId) {
    return "00-" + traceId + "-" + spanId + "-01";
  }

  function parentOf(parent) {
    if (!parent) return null;
    if (typeof parent === "string") return parseTraceparent(parent);
    return parseTraceparent(parent.traceparent || "");
  }

  function sanitizeAttributes(attributes) {
    const clean = {};
    const source = attributes || {};
    for (const key of Object.keys(source)) {
      if (DROP_KEYS[key]) continue;
      const value = source[key];
      if (typeof value === "string") {
        if (value.length > MAX_STRING || value.indexOf("Bearer ") !== -1) continue;
        clean[key] = value;
      } else if (typeof value === "boolean" || (typeof value === "number" && Number.isFinite(value))) {
        clean[key] = value;
      }
    }
    return clean;
  }

  function startSpan(name, parent, attributes) {
    const parsed = parentOf(parent);
    const traceId = parsed ? parsed.traceId : randomHex(16);
    const spanId = randomHex(8);
    return {
      name: String(name || "span").slice(0, 80),
      traceId: traceId,
      spanId: spanId,
      parentSpanId: parsed ? parsed.spanId : "",
      traceparent: formatTraceparent(traceId, spanId),
      startTimeUnixNano: nowNano(),
      attributes: sanitizeAttributes(attributes),
    };
  }

  function endSpan(span, attributes) {
    if (!span) return null;
    return {
      name: span.name,
      traceId: span.traceId,
      spanId: span.spanId,
      parentSpanId: span.parentSpanId || "",
      startTimeUnixNano: span.startTimeUnixNano,
      endTimeUnixNano: nowNano(),
      attributes: sanitizeAttributes(Object.assign({}, span.attributes, attributes)),
      kind: span.kind || 1,
    };
  }

  function attrValue(value) {
    if (typeof value === "boolean") return { boolValue: value };
    if (typeof value === "number" && Number.isInteger(value)) return { intValue: String(value) };
    if (typeof value === "number") return { doubleValue: value };
    return { stringValue: String(value).slice(0, MAX_STRING) };
  }

  function otlpPayload(spans, serviceName) {
    const exported = [];
    for (const span of spans || []) {
      if (!span || !span.traceId || !span.spanId) continue;
      const record = {
        traceId: span.traceId,
        spanId: span.spanId,
        name: span.name,
        kind: span.kind || 1,
        startTimeUnixNano: String(span.startTimeUnixNano),
        endTimeUnixNano: String(span.endTimeUnixNano || span.startTimeUnixNano),
        attributes: Object.keys(span.attributes || {}).map((key) => ({
          key: key,
          value: attrValue(span.attributes[key]),
        })),
        status: span.status && span.status.code ? { code: span.status.code } : {},
      };
      if (span.parentSpanId) record.parentSpanId = span.parentSpanId;
      exported.push(record);
    }
    return {
      resourceSpans: [
        {
          resource: {
            attributes: [{ key: "service.name", value: { stringValue: serviceName || "ai-lens" } }],
          },
          scopeSpans: [{ scope: { name: "ai-lens" }, spans: exported }],
        },
      ],
    };
  }

  function collectorUrl(endpoint) {
    const raw = String(endpoint || "").trim();
    if (!/^https?:\/\//i.test(raw)) return "";
    const base = raw.replace(/\/+$/, "");
    if (base.endsWith("/v1/traces")) return base;
    return base + "/v1/traces";
  }

  function parseOtelHeaders(spec) {
    const headers = {};
    const raw = String(spec || "").trim();
    if (!raw) return headers;
    for (const part of raw.split(",")) {
      const piece = part.trim();
      const eq = piece.indexOf("=");
      if (eq <= 0) continue;
      let name = piece.slice(0, eq).trim();
      let value = piece.slice(eq + 1).trim();
      try {
        name = decodeURIComponent(name);
        value = decodeURIComponent(value);
      } catch (error) {
        continue;
      }
      if (name) headers[name] = value;
    }
    return headers;
  }

  function resultKind(results) {
    if (!Array.isArray(results) || results.length === 0) return "unavailable";
    const kinds = results.map((row) => (row && row.kind) || "unavailable");
    if (kinds.every((kind) => kind === kinds[0])) return kinds[0];
    return "mixed";
  }

  return {
    startSpan: startSpan,
    endSpan: endSpan,
    parseTraceparent: parseTraceparent,
    otlpPayload: otlpPayload,
    collectorUrl: collectorUrl,
    parseOtelHeaders: parseOtelHeaders,
    sanitizeAttributes: sanitizeAttributes,
    resultKind: resultKind,
  };
});
