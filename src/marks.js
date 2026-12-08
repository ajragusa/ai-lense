"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function band(ai) {
    if (ai < 0.4) return "green";
    if (ai < 0.7) return "yellow";
    return "red";
  }

  function label(result) {
    if (result && result.kind === "reason") return result.reason;
    if (!result || result.kind !== "score") return "unavailable";
    return "AI " + result.ai;
  }

  function paintMarks(document, passages, results) {
    const previous = document.getElementById("ai-lens-overlay");
    if (previous) previous.remove();
    const overlay = document.createElement("div");
    overlay.id = "ai-lens-overlay";
    document.body.appendChild(overlay);

    passages.forEach((passage, index) => {
      const result = results[index];
      const mark = document.createElement("div");
      mark.className = "ai-lens-mark";
      mark.dataset.passageId = passage.id;
      mark.textContent = label(result);
      if (result && result.kind === "score") {
        mark.dataset.kind = "score";
        mark.classList.add(band(result.ai));
      } else if (result && result.kind === "reason") {
        mark.dataset.kind = "reason";
        mark.classList.add("grey");
      } else {
        mark.dataset.kind = "unavailable";
        mark.classList.add("grey");
      }
      if (passage.node && passage.node.getBoundingClientRect) {
        const rect = passage.node.getBoundingClientRect();
        const top = rect.top + (document.defaultView ? document.defaultView.scrollY : 0);
        const left = rect.right + (document.defaultView ? document.defaultView.scrollX : 0) + 8;
        mark.style.top = top + "px";
        mark.style.left = left + "px";
      }
      overlay.appendChild(mark);
    });
    return overlay;
  }

  return { paintMarks: paintMarks };
});
