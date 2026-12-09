"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const HIGHLIGHTS = ["ai-lens-green", "ai-lens-yellow", "ai-lens-red"];
  const registries = new WeakMap();

  function isLikely(result) {
    return Boolean(result && result.kind === "score" && result.ai >= 0.7);
  }

  function scoreBand(ai) {
    if (ai < 0.4) return "green";
    if (ai < 0.7) return "yellow";
    return "red";
  }

  function highlightName(band) {
    return "ai-lens-" + band;
  }

  function pageShare(passages, results) {
    let scoredChars = 0;
    let weighted = 0;
    let scoredCount = 0;
    let likelyCount = 0;
    (passages || []).forEach((passage, index) => {
      const result = results && results[index];
      if (!result || result.kind !== "score") return;
      const weight = passage && passage.text ? passage.text.length : 0;
      if (weight === 0) return;
      scoredChars += weight;
      weighted += weight * result.ai;
      scoredCount += 1;
      if (isLikely(result)) likelyCount += 1;
    });
    if (scoredChars === 0) {
      return { percent: null, likelyCount: 0, scoredCount: 0 };
    }
    return {
      percent: Math.round((weighted / scoredChars) * 100),
      likelyCount: likelyCount,
      scoredCount: scoredCount,
    };
  }

  function badgeView(percent) {
    if (percent == null || !Number.isFinite(Number(percent))) {
      return { text: "", color: "#1e7a3a" };
    }
    const value = Math.max(0, Math.min(100, Math.round(Number(percent))));
    let color = "#1e7a3a";
    if (value >= 70) color = "#8c2f2a";
    else if (value >= 40) color = "#8a6a00";
    return { text: value + "%", color: color };
  }

  function shareBand(percent) {
    if (percent < 40) return "green";
    if (percent < 70) return "yellow";
    return "red";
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

  function ensureHighlight(document, name) {
    const view = highlightApi(document);
    if (!view) return null;
    let highlight = view.CSS.highlights.get(name);
    if (!highlight) {
      highlight = new view.Highlight();
      view.CSS.highlights.set(name, highlight);
    }
    return highlight;
  }

  function dropNode(document, node, seen) {
    const registry = registryFor(document);
    const mark = registry.marks.get(node);
    if (mark) mark.remove();
    registry.marks.delete(node);
    const entry = registry.ranges.get(node);
    const view = highlightApi(document);
    if (entry && view) {
      const highlight = view.CSS.highlights.get(entry.name);
      if (highlight && highlight.delete) highlight.delete(entry.range);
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
    mark.className = "ai-lens-mark " + scoreBand(result.ai);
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
    let overlay = document.getElementById("ai-lens-overlay");
    passages.forEach((passage, index) => {
      const node = passage.node;
      if (!node) return;
      const result = results[index];
      if (!result || result.kind !== "score") {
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
      const name = highlightName(scoreBand(result.ai));
      const highlight = ensureHighlight(document, name);
      if (highlight && document.createRange) {
        const previous = registry.ranges.get(node);
        if (previous) {
          const prior = highlightApi(document);
          const oldSet = prior && prior.CSS.highlights.get(previous.name);
          if (oldSet && oldSet.delete) oldSet.delete(previous.range);
        }
        const range = document.createRange();
        range.selectNodeContents(node);
        highlight.add(range);
        registry.ranges.set(node, { range: range, name: name });
      }
    });
    return removeOverlayIfEmpty(document);
  }

  function paintBadge(document, share) {
    if (!document || typeof document.getElementById !== "function" || !document.body) return null;
    const previous = document.getElementById("ai-lens-badge");
    if (!share || share.percent == null) {
      if (previous) previous.remove();
      return null;
    }
    const badge = previous || document.createElement("div");
    badge.id = "ai-lens-badge";
    badge.className = "ai-lens-badge " + shareBand(share.percent);
    badge.textContent = share.percent + "% AI";
    const scored = share.scoredCount || 0;
    badge.title = scored + " scored passage" + (scored === 1 ? "" : "s");
    if (!badge.parentElement) document.body.appendChild(badge);
    return badge;
  }

  function clearMarks(document) {
    const overlay = document.getElementById("ai-lens-overlay");
    if (overlay) overlay.remove();
    const badge = document.getElementById("ai-lens-badge");
    if (badge) badge.remove();
    const view = highlightApi(document);
    if (view) {
      HIGHLIGHTS.forEach((name) => {
        const highlight = view.CSS.highlights.get(name);
        if (highlight && highlight.clear) highlight.clear();
        if (view.CSS.highlights.delete) view.CSS.highlights.delete(name);
      });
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
      const badge = document.getElementById("ai-lens-badge");
      const relevant = records.some((record) => {
        const target = record.target;
        if (!target) return true;
        if (overlay && (target === overlay || overlay.contains(target))) return false;
        if (badge && (target === badge || badge.contains(target))) return false;
        return true;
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
    pageShare: pageShare,
    badgeView: badgeView,
    freshPassages: freshPassages,
    paintLikely: paintLikely,
    paintBadge: paintBadge,
    clearMarks: clearMarks,
    pruneMarks: pruneMarks,
    watchPassages: watchPassages,
    createScanQueue: createScanQueue,
  };
});
