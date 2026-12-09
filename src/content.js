"use strict";

const seen = new Map();
let stopWatch = null;
let armed = false;

const kick = globalThis.AILens.createScanQueue((force, finish) => {
  if (!force && (!armed || document.visibilityState !== "visible")) {
    finish();
    return;
  }
  const passages = globalThis.AILens.collect(document);
  globalThis.AILens.pruneMarks(document, seen);
  const batch = force ? passages : globalThis.AILens.freshPassages(passages, seen);
  if (batch.length === 0) {
    finish();
    return;
  }
  for (const passage of batch) {
    if (passage.node) seen.set(passage.node, passage.text);
  }
  chrome.runtime.sendMessage({ type: "score-passages", texts: batch.map((passage) => passage.text) }, (results) => {
    if (force || armed) globalThis.AILens.paintLikely(document, batch, results || []);
    finish();
  });
});

function onVisible() {
  if (document.visibilityState === "visible") kick(false);
}

function arm() {
  armed = true;
  seen.clear();
  globalThis.AILens.clearMarks(document);
  if (!stopWatch) {
    stopWatch = globalThis.AILens.watchPassages(document, () => kick(false));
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
  globalThis.AILens.clearMarks(document);
  seen.clear();
}

chrome.runtime.onMessage.addListener((message) => {
  if (!message) return;
  if (message.type === "scan") {
    kick(true);
    return;
  }
  if (message.type === "auto-scan") {
    if (message.enabled) arm();
    else disarm();
  }
});

chrome.runtime.sendMessage({ type: "auto-scan-state" }, (state) => {
  if (state && state.enabled) arm();
});
