"use strict";

(function () {
  const lens = globalThis.AILens || (globalThis.AILens = {});
  if (lens.scanBound) return;
  lens.scanBound = true;

  const seen = new Map();
  const scores = new Map();
  let stopWatch = null;
  let armed = false;
  let extensionOn = true;
  let running = false;
  let queued = false;
  let queuedForce = false;
  let quietUntil = 0;
  let resumeTimer = 0;
  let sawLimit = false;

  function beginSpan(name, parent, attributes) {
    try {
      if (typeof lens.startSpan !== "function") return null;
      return lens.startSpan(name, parent, attributes);
    } catch (error) {
      return null;
    }
  }

  function closeSpan(span, attributes) {
    try {
      if (!span || typeof lens.endSpan !== "function") return null;
      return lens.endSpan(span, attributes);
    } catch (error) {
      return null;
    }
  }

  function traceParentOf(span) {
    return span && span.traceparent ? span.traceparent : "";
  }

  function shipSpans(records) {
    const spans = (records || []).filter(Boolean);
    if (spans.length === 0) return;
    try {
      const pending = chrome.runtime.sendMessage({ type: "trace-export", spans: spans });
      if (pending && typeof pending.then === "function") pending.then(() => {}, () => {});
    } catch (error) {}
  }

  function resultKind(results) {
    if (typeof lens.resultKind === "function") return lens.resultKind(results);
    if (!Array.isArray(results) || results.length === 0) return "unavailable";
    const kinds = results.map((row) => (row && row.kind) || "unavailable");
    if (kinds.every((kind) => kind === kinds[0])) return kinds[0];
    return "mixed";
  }

  function paint(passages, results) {
    const rows = results || [];
    if (typeof lens.paintLikely === "function") lens.paintLikely(document, passages, rows);
    else if (typeof lens.paintMarks === "function") lens.paintMarks(document, passages, rows);
  }

  function unavailable(passages) {
    return passages.map(() => ({ kind: "unavailable" }));
  }

  function remember(passages) {
    for (const passage of passages) {
      if (passage.node) seen.set(passage.node, passage.text);
    }
  }

  function rememberScores(passages, results) {
    passages.forEach((passage, index) => {
      if (!passage.node) return;
      const next = results[index];
      const prior = scores.get(passage.node);
      if (next && next.reason === "rate limit" && prior && prior.result && prior.result.kind === "score") return;
      scores.set(passage.node, { text: passage.text, result: next });
    });
  }

  function releaseLimited(passages, results) {
    if (!Array.isArray(results)) return;
    passages.forEach((passage, index) => {
      const row = results[index];
      if (!passage.node || !row || row.reason !== "rate limit") return;
      if (seen.get(passage.node) === passage.text) seen.delete(passage.node);
    });
  }

  function noteLimit(results) {
    sawLimit = Array.isArray(results) && results.some((row) => row && row.reason === "rate limit");
    if (sawLimit) return;
    for (const row of scores.values()) {
      if (row.result && row.result.reason === "rate limit") {
        sawLimit = true;
        return;
      }
    }
  }

  function currentShare() {
    const passages = [];
    const results = [];
    for (const [node, row] of scores) {
      if (node.isConnected === false) {
        scores.delete(node);
        continue;
      }
      passages.push({ text: row.text, node: node });
      results.push(row.result);
    }
    if (typeof lens.pageShare !== "function") return withLimit({ percent: null });
    return withLimit(lens.pageShare(passages, results));
  }

  function publish() {
    let share = { percent: null };
    try {
      share = currentShare();
    } catch (error) {
      share = { percent: null };
    }
    try {
      if (typeof lens.paintBadge === "function") lens.paintBadge(document, share);
    } catch (error) {}
    let pending = null;
    try {
      const message = { type: "page-badge", percent: share.percent };
      if (share && share.reason) message.reason = share.reason;
      if (share && share.confidence != null) message.confidence = share.confidence;
      if (share && share.verdict) message.verdict = share.verdict;
      pending = chrome.runtime.sendMessage(message);
    } catch (error) {
      pending = null;
    }
    if (pending && typeof pending.then === "function") pending.then(() => {}, () => {});
  }

  function collectPassages() {
    return lens.collect(document) || [];
  }

  function requestScores(passages, pageSpan) {
    const groupSpan = beginSpan("group", traceParentOf(pageSpan));
    const groups = typeof lens.scoreGroups === "function"
      ? lens.scoreGroups(passages)
      : passages.map((passage) => [passage]);
    const texts = groups.map((group) => group.map((passage) => passage.text).join("\n\n"));
    const shipped = [closeSpan(groupSpan, { passage_count: passages.length, group_count: texts.length })];
    const scoreSpan = beginSpan("score", traceParentOf(pageSpan), { passage_count: texts.length });
    return askScores(texts, traceParentOf(scoreSpan)).then((results) => {
      shipped.push(closeSpan(scoreSpan, { result: resultKind(results), passage_count: texts.length }));
      shipSpans(shipped);
      if (typeof lens.expandScores === "function") return lens.expandScores(groups, results);
      return Array.isArray(results) ? results : unavailable(passages);
    });
  }

  function askScores(texts, traceparent) {
    return new Promise((resolve) => {
      let settled = false;
      let callbackDone = false;
      const finish = (results) => {
        if (settled) return;
        if (!Array.isArray(results)) return;
        settled = true;
        resolve(results);
      };
      const fail = () => {
        if (settled) return;
        settled = true;
        resolve(null);
      };
      try {
        const message = { type: "score-passages", texts: texts };
        if (traceparent) message.traceparent = traceparent;
        const pending = chrome.runtime.sendMessage(message, (results) => {
          callbackDone = true;
          if (chrome.runtime.lastError) fail();
          else finish(results);
          if (!settled) fail();
        });
        if (pending && typeof pending.then === "function") {
          pending.then((results) => {
            if (Array.isArray(results)) finish(results);
            else if (callbackDone) fail();
          }, () => {
            if (!callbackDone) fail();
          });
        }
      } catch (error) {
        fail();
      }
    });
  }

  function describe(passages, results) {
    rememberScores(passages, results);
    releaseLimited(passages, results);
    noteLimit(results);
    const share = currentShare();
    const response = { passages: passages.length, percent: share.percent };
    if (share.confidence != null) response.confidence = share.confidence;
    if (share.verdict) response.verdict = share.verdict;
    if (share.percent == null && share.scoredCount > 0 && share.totalCount > share.scoredCount) {
      response.reason = share.scoredCount + " of " + share.totalCount + " passages scored";
    } else if (share.percent == null && results.length > 0 && results.every((row) => !row || row.kind !== "score")) {
      const failed = results.find((row) => row && row.reason);
      if (failed) response.reason = failed.reason;
    }
    if (sawLimit) {
      if (share.percent != null && typeof lens.scoreLabel === "function") {
        response.reason = lens.scoreLabel(share.percent, share.confidence, share.verdict) + ", rate limit";
      } else if (response.reason && response.reason !== "rate limit") {
        response.reason = response.reason + ", rate limit";
      } else if (!response.reason) {
        response.reason = "rate limit";
      }
    }
    return response;
  }

  function clock() {
    const view = document.defaultView;
    const start = view && typeof view.setTimeout === "function" ? view.setTimeout.bind(view) : null;
    const stop = view && typeof view.clearTimeout === "function" ? view.clearTimeout.bind(view) : null;
    return {
      start: start || (typeof setTimeout === "function" ? setTimeout : null),
      stop: stop || (typeof clearTimeout === "function" ? clearTimeout : null),
    };
  }

  function clearResume() {
    if (!resumeTimer) return;
    const stop = clock().stop;
    if (stop) stop(resumeTimer);
    resumeTimer = 0;
  }

  function scheduleResume() {
    const wait = quietUntil - Date.now();
    if (wait <= 0 || resumeTimer) return;
    const start = clock().start;
    if (!start) return;
    resumeTimer = start(() => {
      resumeTimer = 0;
      kick(false);
    }, wait);
  }

  function holdForLimit(results) {
    if (!Array.isArray(results)) return;
    if (!results.some((row) => row && row.reason === "rate limit")) return;
    quietUntil = Date.now() + 15000;
    scheduleResume();
  }

  function withLimit(share) {
    if (!share || !sawLimit) return share;
    if (share.percent == null) return Object.assign({}, share, { reason: "rate limit" });
    return Object.assign({}, share, { limited: true });
  }

  function finishQueue() {
    running = false;
    if (!queued) return;
    const next = queuedForce;
    queued = false;
    queuedForce = false;
    kick(next);
  }

  function kick(force) {
    if (!extensionOn) return;
    if (!force && Date.now() < quietUntil) {
      scheduleResume();
      return;
    }
    if (running) {
      queued = true;
      if (force) queuedForce = true;
      return;
    }
    if (!force && (!armed || document.visibilityState !== "visible")) return;
    const pageSpan = beginSpan("page.score", null, { force: Boolean(force) });
    const extractSpan = beginSpan("extract", traceParentOf(pageSpan));
    let passages = [];
    try {
      passages = collectPassages();
    } catch (error) {
      shipSpans([
        closeSpan(extractSpan, { result: "unavailable" }),
        closeSpan(pageSpan, { result: "unavailable" }),
      ]);
      return;
    }
    const extractRecord = closeSpan(extractSpan, { passage_count: passages.length });
    if (typeof lens.pruneMarks === "function") lens.pruneMarks(document, seen);
    const selectSpan = beginSpan("select", traceParentOf(pageSpan));
    const batch = force || typeof lens.freshPassages !== "function"
      ? passages
      : lens.freshPassages(passages, seen);
    const selectRecord = closeSpan(selectSpan, { passage_count: batch.length });
    if (batch.length === 0) {
      if (force || armed) publish();
      shipSpans([extractRecord, selectRecord, closeSpan(pageSpan, { passage_count: 0 })]);
      return;
    }
    running = true;
    remember(batch);
    try {
      if (typeof lens.paintSpinner === "function") lens.paintSpinner(document);
    } catch (error) {}
    const apply = (results) => {
      if (!extensionOn) {
        shipSpans([extractRecord, selectRecord, closeSpan(pageSpan, { result: "off" })]);
        finishQueue();
        return;
      }
      const rows = Array.isArray(results) ? results : unavailable(batch);
      const paintSpan = beginSpan("paint", traceParentOf(pageSpan), { passage_count: batch.length });
      try {
        if (force || armed) {
          paint(batch, rows);
          rememberScores(batch, rows);
          releaseLimited(batch, rows);
          noteLimit(rows);
        }
      } finally {
        if (force || armed) publish();
        holdForLimit(rows);
        shipSpans([
          extractRecord,
          selectRecord,
          closeSpan(paintSpan, { result: resultKind(rows) }),
          closeSpan(pageSpan, { passage_count: batch.length, result: resultKind(rows) }),
        ]);
        finishQueue();
      }
    };
    requestScores(batch, pageSpan).then(apply);
  }

  function onVisible() {
    if (document.visibilityState === "visible") kick(false);
  }

  function arm() {
    armed = true;
    seen.clear();
    scores.clear();
    sawLimit = false;
    clearResume();
    if (typeof lens.clearMarks === "function") lens.clearMarks(document);
    publish();
    if (!stopWatch && typeof lens.watchPassages === "function") {
      stopWatch = lens.watchPassages(document, () => kick(false));
      document.addEventListener("visibilitychange", onVisible);
    }
    if (document.visibilityState === "visible") kick(false);
  }

  function disarm() {
    armed = false;
    sawLimit = false;
    clearResume();
    if (stopWatch) {
      stopWatch();
      stopWatch = null;
    }
    document.removeEventListener("visibilitychange", onVisible);
    if (typeof lens.clearMarks === "function") lens.clearMarks(document);
    seen.clear();
    scores.clear();
    publish();
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message) return;
    if (message.type === "scan") {
      if (!extensionOn) {
        sendResponse({ passages: 0, reason: "AI Lens is off" });
        return;
      }
      const pageSpan = beginSpan("page.score", null, { force: true });
      const extractSpan = beginSpan("extract", traceParentOf(pageSpan));
      let passages = [];
      try {
        passages = collectPassages();
      } catch (error) {
        shipSpans([
          closeSpan(extractSpan, { result: "unavailable" }),
          closeSpan(pageSpan, { result: "unavailable" }),
        ]);
        sendResponse({ passages: 0 });
        return;
      }
      const extractRecord = closeSpan(extractSpan, { passage_count: passages.length });
      if (passages.length === 0) {
        shipSpans([extractRecord, closeSpan(pageSpan, { passage_count: 0 })]);
        sendResponse({ passages: 0 });
        return;
      }
      const finish = (results) => {
        if (!extensionOn) {
          shipSpans([extractRecord, closeSpan(pageSpan, { result: "off" })]);
          try { sendResponse({ passages: 0, reason: "AI Lens is off" }); } catch (error) {}
          return;
        }
        const rows = Array.isArray(results) ? results : unavailable(passages);
        const paintSpan = beginSpan("paint", traceParentOf(pageSpan), { passage_count: passages.length });
        let response = { passages: passages.length };
        try {
          paint(passages, rows);
          response = describe(passages, rows);
        } catch (error) {
          response = { passages: passages.length };
        }
        try {
          sendResponse(response);
        } catch (error) {}
        try {
          publish();
        } catch (error) {}
        holdForLimit(rows);
        shipSpans([
          extractRecord,
          closeSpan(paintSpan, { result: resultKind(rows) }),
          closeSpan(pageSpan, { passage_count: passages.length, result: resultKind(rows) }),
        ]);
      };
      remember(passages);
      try {
        if (typeof lens.paintSpinner === "function") lens.paintSpinner(document);
      } catch (error) {}
      requestScores(passages, pageSpan).then(finish);
      return true;
    }
    if (message.type === "auto-scan") {
      if (Object.hasOwn(message, "extension")) extensionOn = message.extension !== false;
      if (message.enabled && extensionOn) arm();
      else disarm();
    }
  });

  let pendingState = null;
  try {
    pendingState = chrome.runtime.sendMessage({ type: "auto-scan-state" });
  } catch (error) {
    pendingState = null;
  }
  if (pendingState && typeof pendingState.then === "function") {
    pendingState.then((state) => {
      if (state && state.extension === false) extensionOn = false;
      if (extensionOn && state && state.enabled) arm();
    }, () => {});
  }
})();
