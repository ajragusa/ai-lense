"use strict";

(function () {
  const lens = globalThis.AILens || (globalThis.AILens = {});
  if (lens.scanBound) return;
  lens.scanBound = true;

  const seen = new Map();
  const scores = new Map();
  let stopWatch = null;
  let armed = false;
  let running = false;
  let queued = false;
  let queuedForce = false;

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
      scores.set(passage.node, { text: passage.text, result: results[index] });
    });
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
    if (typeof lens.pageShare !== "function") return { percent: null };
    return lens.pageShare(passages, results);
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
      pending = chrome.runtime.sendMessage({ type: "page-badge", percent: share.percent });
    } catch (error) {
      pending = null;
    }
    if (pending && typeof pending.then === "function") pending.then(() => {}, () => {});
  }

  function collectPassages() {
    return lens.collect(document) || [];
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
    if (running) {
      queued = true;
      if (force) queuedForce = true;
      return;
    }
    if (!force && (!armed || document.visibilityState !== "visible")) return;
    let passages = [];
    try {
      passages = collectPassages();
    } catch (error) {
      return;
    }
    if (typeof lens.pruneMarks === "function") lens.pruneMarks(document, seen);
    const batch = force || typeof lens.freshPassages !== "function"
      ? passages
      : lens.freshPassages(passages, seen);
    if (batch.length === 0) {
      if (force || armed) publish();
      return;
    }
    running = true;
    remember(batch);
    const texts = batch.map((passage) => passage.text);
    const apply = (results) => {
      try {
        if (force || armed) {
          paint(batch, results);
          rememberScores(batch, results);
        }
      } finally {
        if (force || armed) publish();
        finishQueue();
      }
    };
    let pending;
    try {
      pending = chrome.runtime.sendMessage({ type: "score-passages", texts: texts });
    } catch (error) {
      apply(unavailable(batch));
      return;
    }
    Promise.resolve(pending).then(
      (results) => apply(results || []),
      () => apply(unavailable(batch))
    );
  }

  function onVisible() {
    if (document.visibilityState === "visible") kick(false);
  }

  function arm() {
    armed = true;
    seen.clear();
    scores.clear();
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
      let passages = [];
      try {
        passages = collectPassages();
      } catch (error) {
        sendResponse({ passages: 0 });
        return;
      }
      const texts = passages.map((passage) => passage.text);
      const finish = (results) => {
        try {
          paint(passages, results);
          rememberScores(passages, results);
        } finally {
          try {
            publish();
          } catch (error) {}
          sendResponse({ passages: passages.length });
        }
      };
      remember(passages);
      let pending;
      try {
        pending = chrome.runtime.sendMessage({ type: "score-passages", texts: texts });
      } catch (error) {
        finish(unavailable(passages));
        return;
      }
      Promise.resolve(pending).then(
        (results) => finish(results || []),
        () => finish(unavailable(passages))
      );
      return true;
    }
    if (message.type === "auto-scan") {
      if (message.enabled) arm();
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
      if (state && state.enabled) arm();
    }, () => {});
  }
})();
