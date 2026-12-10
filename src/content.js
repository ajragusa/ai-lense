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
      const message = { type: "page-badge", percent: share.percent };
      if (share && share.reason) message.reason = share.reason;
      pending = chrome.runtime.sendMessage(message);
    } catch (error) {
      pending = null;
    }
    if (pending && typeof pending.then === "function") pending.then(() => {}, () => {});
  }

  function collectPassages() {
    return lens.collect(document) || [];
  }

  function requestScores(passages) {
    const groups = typeof lens.scoreGroups === "function"
      ? lens.scoreGroups(passages)
      : passages.map((passage) => [passage]);
    const texts = groups.map((group) => group.map((passage) => passage.text).join("\n\n"));
    return askScores(texts).then((results) => {
      if (typeof lens.expandScores === "function") return lens.expandScores(groups, results);
      return Array.isArray(results) ? results : unavailable(passages);
    });
  }

  function askScores(texts) {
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
        const pending = chrome.runtime.sendMessage({ type: "score-passages", texts: texts }, (results) => {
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
    const share = currentShare();
    const response = { passages: passages.length, percent: share.percent };
    if (share.percent == null && share.scoredCount > 0 && share.totalCount > share.scoredCount) {
      response.reason = share.scoredCount + " of " + share.totalCount + " passages scored";
    } else if (share.percent == null && results.length > 0 && results.every((row) => !row || row.kind !== "score")) {
      const failed = results.find((row) => row && row.reason);
      if (failed) response.reason = failed.reason;
    }
    return response;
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
    try {
      if (typeof lens.paintSpinner === "function") lens.paintSpinner(document);
    } catch (error) {}
    const apply = (results) => {
      if (!extensionOn) {
        finishQueue();
        return;
      }
      const rows = Array.isArray(results) ? results : unavailable(batch);
      try {
        if (force || armed) {
          paint(batch, rows);
          rememberScores(batch, rows);
        }
      } finally {
        if (force || armed) publish();
        finishQueue();
      }
    };
    requestScores(batch).then(apply);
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
      if (!extensionOn) {
        sendResponse({ passages: 0, reason: "AI Lens is off" });
        return;
      }
      let passages = [];
      try {
        passages = collectPassages();
      } catch (error) {
        sendResponse({ passages: 0 });
        return;
      }
      if (passages.length === 0) {
        sendResponse({ passages: 0 });
        return;
      }
      const finish = (results) => {
        if (!extensionOn) {
          try { sendResponse({ passages: 0, reason: "AI Lens is off" }); } catch (error) {}
          return;
        }
        const rows = Array.isArray(results) ? results : unavailable(passages);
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
      };
      remember(passages);
      try {
        if (typeof lens.paintSpinner === "function") lens.paintSpinner(document);
      } catch (error) {}
      requestScores(passages).then(finish);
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
