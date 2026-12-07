"use strict";

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.type !== "scan") return;
  const passages = globalThis.AILens.collect(document);
  const texts = passages.map((passage) => passage.text);
  chrome.runtime.sendMessage({ type: "score-passages", texts: texts }, (results) => {
    globalThis.AILens.paintMarks(document, passages, results || []);
    sendResponse({ passages: passages.length });
  });
  return true;
});
