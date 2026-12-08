"use strict";

(function () {
  const lens = globalThis.AILens || (globalThis.AILens = {});
  if (lens.scanBound) return;
  lens.scanBound = true;

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || message.type !== "scan") return;
    const passages = lens.collect(document);
    const texts = passages.map((passage) => passage.text);
    chrome.runtime.sendMessage({ type: "score-passages", texts: texts }, (results) => {
      const failed = chrome.runtime.lastError;
      const painted = failed ? passages.map(() => ({ kind: "unavailable" })) : (results || []);
      try {
        lens.paintMarks(document, passages, painted);
      } finally {
        sendResponse({ passages: passages.length });
      }
    });
    return true;
  });
})();
