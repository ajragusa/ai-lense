"use strict";

(function () {
  const lens = globalThis.AILens || (globalThis.AILens = {});
  if (lens.scanBound) return;
  lens.scanBound = true;

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || message.type !== "scan") return;
    let passages = [];
    try {
      passages = lens.collect(document) || [];
    } catch (error) {
      sendResponse({ passages: 0 });
      return;
    }
    const texts = passages.map((passage) => passage.text);
    const finish = (results) => {
      try {
        lens.paintMarks(document, passages, results);
      } finally {
        sendResponse({ passages: passages.length });
      }
    };
    const unavailable = () => passages.map(() => ({ kind: "unavailable" }));
    let pending;
    try {
      pending = chrome.runtime.sendMessage({ type: "score-passages", texts: texts });
    } catch (error) {
      finish(unavailable());
      return;
    }
    Promise.resolve(pending).then(
      (results) => finish(results || []),
      () => finish(unavailable())
    );
    return true;
  });
})();
