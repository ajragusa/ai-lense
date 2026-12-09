"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const HIGHLIGHT = "ai-lens-ai";
  const registries = new WeakMap();

  function isLikely(result) {
    return Boolean(result && result.kind === "score" && result.ai >= 0.7);
  }

  function freshPassages(passages, seen) {
    const memory = seen || new Map();
    const fresh = [];
    for (const passage of passages) {
      if (!passage.node || memory.get(passage.node) !== passage.text) fresh.push(passage);
    }
    return fresh;
  }

  function registryFor(document) {
    let registry = registries.get(document);
    if (!registry) {
      registry = { marks: new Map(), ranges: new Map() };
      registries.set(document, registry);
    }
    return registry;
  }

  function highlightApi(document) {
    const view = document.defaultView;
    if (!view || !view.CSS || !view.CSS.highlights || typeof view.Highlight !== "function") return null;
    return view;
  }

  function ensureHighlight(document) {
    const view = highlightApi(document);
    if (!view) return null;
    let highlight = view.CSS.highlights.get(HIGHLIGHT);
    if (!highlight) {
      highlight = new view.Highlight();
      view.CSS.highlights.set(HIGHLIGHT, highlight);
    }
    return highlight;
  }

  function dropNode(document, node, seen) {
    const registry = registryFor(document);
    const mark = registry.marks.get(node);
    if (mark) mark.remove();
    registry.marks.delete(node);
    const range = registry.ranges.get(node);
    const view = highlightApi(document);
    if (range && view) {
      const highlight = view.CSS.highlights.get(HIGHLIGHT);
      if (highlight && highlight.delete) highlight.delete(range);
    }
    registry.ranges.delete(node);
    if (seen) seen.delete(node);
  }

  function removeOverlayIfEmpty(document) {
    const overlay = document.getElementById("ai-lens-overlay");
    if (overlay && overlay.childElementCount === 0) overlay.remove();
    return document.getElementById("ai-lens-overlay");
  }

  function placeChip(document, passage, result) {
    const mark = document.createElement("div");
    mark.className = "ai-lens-mark red";
    mark.dataset.passageId = passage.id;
    mark.dataset.kind = "score";
    mark.textContent = "AI " + result.ai;
    if (passage.node && passage.node.getBoundingClientRect) {
      const rect = passage.node.getBoundingClientRect();
      const view = document.defaultView;
      const top = rect.top + (view ? view.scrollY : 0);
      const left = rect.right + (view ? view.scrollX : 0) + 8;
      mark.style.top = top + "px";
      mark.style.left = left + "px";
    }
    return mark;
  }

  function paintLikely(document, passages, results) {
    const registry = registryFor(document);
    const highlight = ensureHighlight(document);
    let overlay = document.getElementById("ai-lens-overlay");
    passages.forEach((passage, index) => {
      const node = passage.node;
      if (!node) return;
      const result = results[index];
      if (!isLikely(result)) {
        dropNode(document, node);
        return;
      }
      if (!overlay) {
        overlay = document.createElement("div");
        overlay.id = "ai-lens-overlay";
        document.body.appendChild(overlay);
      }
      const existing = registry.marks.get(node);
      if (existing) existing.remove();
      const mark = placeChip(document, passage, result);
      overlay.appendChild(mark);
      registry.marks.set(node, mark);
      if (highlight && document.createRange) {
        const previous = registry.ranges.get(node);
        if (previous && highlight.delete) highlight.delete(previous);
        const range = document.createRange();
        range.selectNodeContents(node);
        highlight.add(range);
        registry.ranges.set(node, range);
      }
    });
    return removeOverlayIfEmpty(document);
  }

  function clearMarks(document) {
    const overlay = document.getElementById("ai-lens-overlay");
    if (overlay) overlay.remove();
    const view = highlightApi(document);
    if (view) {
      const highlight = view.CSS.highlights.get(HIGHLIGHT);
      if (highlight && highlight.clear) highlight.clear();
      if (view.CSS.highlights.delete) view.CSS.highlights.delete(HIGHLIGHT);
    }
    registries.delete(document);
  }

  function pruneMarks(document, seen) {
    const registry = registryFor(document);
    for (const node of [...registry.marks.keys()]) {
      if (!node.isConnected) dropNode(document, node, seen);
    }
    for (const node of [...registry.ranges.keys()]) {
      if (!node.isConnected) dropNode(document, node, seen);
    }
    if (seen) {
      for (const node of [...seen.keys()]) {
        if (!node.isConnected) seen.delete(node);
      }
    }
    return removeOverlayIfEmpty(document);
  }

  function pagePassages(document) {
    if (typeof module === "object" && module.exports) return require("./extract.js").collect(document);
    return globalThis.AILens.collect(document);
  }

  function watchPassages(document, onPassages) {
    const view = document.defaultView;
    let timer = 0;
    const observer = new view.MutationObserver((records) => {
      const overlay = document.getElementById("ai-lens-overlay");
      const relevant = records.some((record) => {
        const target = record.target;
        if (!overlay || !target) return true;
        return target !== overlay && !overlay.contains(target);
      });
      if (!relevant) return;
      view.clearTimeout(timer);
      timer = view.setTimeout(() => {
        onPassages(pagePassages(document));
      }, 400);
    });
    observer.observe(document.documentElement, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    return function stop() {
      view.clearTimeout(timer);
      observer.disconnect();
    };
  }

  function createScanQueue(start) {
    let running = false;
    let queued = false;
    let queuedForce = false;
    function kick(force) {
      if (running) {
        queued = true;
        if (force) queuedForce = true;
        return;
      }
      running = true;
      start(Boolean(force), function finish() {
        running = false;
        if (!queued) return;
        const next = queuedForce;
        queued = false;
        queuedForce = false;
        kick(next);
      });
    }
    return kick;
  }

  return {
    isLikely: isLikely,
    freshPassages: freshPassages,
    paintLikely: paintLikely,
    clearMarks: clearMarks,
    pruneMarks: pruneMarks,
    watchPassages: watchPassages,
    createScanQueue: createScanQueue,
  };
});
