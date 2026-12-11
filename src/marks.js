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

  function confidencePercent(confidence) {
    if (confidence == null || !Number.isFinite(Number(confidence))) return null;
    return Math.max(0, Math.min(100, Math.round(Number(confidence) * 100)));
  }

  function knownVerdict(verdict) {
    if (verdict === "Human" || verdict === "Mixed" || verdict === "AI") return verdict;
    return null;
  }

  function unitConfidence(raw) {
    const number = Number(raw);
    if (!Number.isFinite(number)) return null;
    if (number >= 0 && number <= 1) return number;
    if (number > 1 && number <= 100) return number / 100;
    return null;
  }

  function segmentConfidence(segments) {
    if (!Array.isArray(segments)) return null;
    let weighted = 0;
    let total = 0;
    let plain = 0;
    let count = 0;
    for (const segment of segments) {
      if (!segment) continue;
      const confidence = unitConfidence(segment.confidence);
      if (confidence == null) continue;
      const start = Number(segment.start != null ? segment.start : segment.char_start);
      const end = Number(segment.end != null ? segment.end : segment.char_end);
      if (Number.isFinite(start) && Number.isFinite(end) && end > start) {
        const span = end - start;
        weighted += span * confidence;
        total += span;
      } else {
        plain += confidence;
        count += 1;
      }
    }
    if (total > 0) return weighted / total;
    if (count > 0) return plain / count;
    return null;
  }

  function resultConfidence(result) {
    if (!result) return null;
    const direct = unitConfidence(result.confidence);
    if (direct != null) return direct;
    return segmentConfidence(result.segments);
  }

  function scoreLabel(percent, confidence, verdict) {
    const value = Math.max(0, Math.min(100, Math.round(Number(percent))));
    const sure = confidencePercent(confidence);
    if (sure != null || knownVerdict(verdict)) {
      const tail = sure == null ? "" : " " + sure + "% confidence";
      if (value >= 70) return "AI Generated" + tail;
      if (value > 50) return "AI Assisted" + tail;
      return "Human Written" + tail;
    }
    if (value >= 70) return value + "% AI";
    if (value > 50) return "AI Assisted";
    return (100 - value) + "% Human";
  }

  function scoreBand(ai) {
    const percent = Math.round(Number(ai) * 100);
    if (percent >= 70) return "red";
    if (percent > 50) return "yellow";
    return "green";
  }

  function highlightName(band) {
    return "ai-lens-" + band;
  }

  const GROUP_MIN_WORDS = 160;
  const GROUP_MAX_WORDS = 280;
  const MIN_PAGE_COVERAGE = 0.5;

  function wordCount(text) {
    const found = String(text || "").match(/\S+/g);
    return found ? found.length : 0;
  }

  function scoreGroups(passages) {
    const groups = [];
    let current = [];
    let count = 0;
    function flush() {
      if (current.length === 0) return;
      groups.push(current);
      current = [];
      count = 0;
    }
    (passages || []).forEach((passage) => {
      const words = wordCount(passage && passage.text);
      if (current.length > 0 && count >= GROUP_MIN_WORDS && count + words > GROUP_MAX_WORDS) flush();
      current.push(passage);
      count += words;
      if (count >= GROUP_MAX_WORDS) flush();
    });
    if (current.length > 0 && groups.length > 0 && count < GROUP_MIN_WORDS) {
      const previous = groups[groups.length - 1];
      const previousWords = previous.reduce((sum, passage) => sum + wordCount(passage.text), 0);
      if (previousWords + count <= GROUP_MAX_WORDS + 40) {
        groups[groups.length - 1] = previous.concat(current);
        current = [];
      }
    }
    if (current.length > 0) groups.push(current);
    return groups;
  }

  function expandScores(groups, results) {
    const rows = [];
    const list = Array.isArray(results) ? results : null;
    (groups || []).forEach((group, index) => {
      const result = list && index < list.length && list[index] ? list[index] : { kind: "unavailable" };
      group.forEach(() => rows.push(result));
    });
    return rows;
  }

  function pageShare(passages, results) {
    let totalChars = 0;
    let scoredChars = 0;
    let weighted = 0;
    let scoredCount = 0;
    let likelyCount = 0;
    let band = null;
    let mixedBand = false;
    let confidenceWeight = 0;
    let confidenceChars = 0;
    let smaugCount = 0;
    let pageVerdict = null;
    let mixedVerdict = false;
    const bandWeight = { green: 0, yellow: 0, red: 0 };
    const bandChars = { green: 0, yellow: 0, red: 0 };
    const list = passages || [];
    list.forEach((passage, index) => {
      const weight = passage && passage.text ? passage.text.length : 0;
      totalChars += weight;
      const result = results && results[index];
      if (!result || result.kind !== "score") return;
      if (weight === 0) return;
      scoredChars += weight;
      weighted += weight * result.ai;
      scoredCount += 1;
      if (isLikely(result)) likelyCount += 1;
      const nextBand = scoreBand(result.ai);
      if (band == null) band = nextBand;
      else if (band !== nextBand) mixedBand = true;
      const verdict = knownVerdict(result.verdict);
      const confidence = resultConfidence(result);
      const hasConfidence = confidence != null;
      if (verdict || hasConfidence) smaugCount += 1;
      if (verdict) {
        if (pageVerdict == null) pageVerdict = verdict;
        else if (pageVerdict !== verdict) mixedVerdict = true;
      }
      if (hasConfidence) {
        confidenceWeight += weight * confidence;
        confidenceChars += weight;
        bandWeight[nextBand] += weight * confidence;
        bandChars[nextBand] += weight;
      }
    });
    const coverage = totalChars === 0 ? 0 : scoredChars / totalChars;
    const share = {
      percent: null,
      likelyCount: likelyCount,
      scoredCount: scoredCount,
      totalCount: list.length,
      coverage: coverage,
    };
    if (notEnoughPage(results, list.length)) share.reason = "not enough to score";
    if (scoredChars === 0 || coverage < MIN_PAGE_COVERAGE) return share;
    share.percent = Math.round((weighted / scoredChars) * 100);
    const allSmaug = scoredCount > 0 && smaugCount === scoredCount;
    if (!mixedBand && confidenceChars > 0 && (confidenceChars === scoredChars || allSmaug)) {
      share.confidence = confidenceWeight / confidenceChars;
    }
    if (share.confidence == null && allSmaug && (share.percent === 0 || share.percent === 100)) {
      const dominant = share.percent >= 70 ? "red" : "green";
      if (bandChars[dominant] > 0) {
        share.confidence = bandWeight[dominant] / bandChars[dominant];
      } else if (pageVerdict && !mixedVerdict) {
        share.verdict = pageVerdict;
      } else {
        share.verdict = share.percent >= 70 ? "AI" : "Human";
      }
    } else if (share.confidence == null && allSmaug && !mixedBand && pageVerdict && !mixedVerdict) {
      share.verdict = pageVerdict;
    }
    return share;
  }

  function notEnoughPage(results, count) {
    if (count === 0) return false;
    for (let index = 0; index < count; index += 1) {
      const result = results && results[index];
      if (!result || result.kind !== "reason" || result.reason !== "not enough to score") return false;
    }
    return true;
  }

  function badgeView(percent, confidence, verdict) {
    if (percent == null || !Number.isFinite(Number(percent))) {
      return { text: "", color: "#1e7a3a", label: "" };
    }
    const value = Math.max(0, Math.min(100, Math.round(Number(percent))));
    const label = scoreLabel(value, confidence, verdict);
    const sure = confidencePercent(confidence);
    if (value >= 70) return { text: (sure != null ? sure : value) + "%", color: "#8c2f2a", label: label };
    if (value > 50) return { text: "AI", color: "#8a6a00", label: label };
    return { text: (sure != null ? sure : (100 - value)) + "%", color: "#1e7a3a", label: label };
  }

  function shareBand(percent) {
    if (percent >= 70) return "red";
    if (percent > 50) return "yellow";
    return "green";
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
    mark.textContent = scoreLabel(Math.round(result.ai * 100), resultConfidence(result), result.verdict);
    if (passage.node && passage.node.getBoundingClientRect) {
      const rect = passage.node.getBoundingClientRect();
      const view = document.defaultView;
      const top = rect.top + (view ? view.scrollY : 0);
      const left = rect.right + (view ? view.scrollX : 0) + 14;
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
        if (result && result.reason === "rate limit" && registry.marks.has(node)) return;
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
    separateChips(overlay);
    return removeOverlayIfEmpty(document);
  }

  function separateChips(overlay) {
    if (!overlay) return;
    const chips = [...overlay.children].filter((node) => node.classList.contains("ai-lens-mark"));
    chips.sort((a, b) => (parseFloat(a.style.top) || 0) - (parseFloat(b.style.top) || 0));
    const gap = 30;
    let floor = -Infinity;
    for (const chip of chips) {
      let top = parseFloat(chip.style.top) || 0;
      if (top < floor) top = floor;
      chip.style.top = top + "px";
      floor = top + gap;
    }
  }

  function paintBadge(document, share) {
    if (!document || typeof document.getElementById !== "function" || !document.body) return null;
    const previous = document.getElementById("ai-lens-badge");
    const held = share && share.percent == null && (share.reason === "not enough to score" || share.reason === "rate limit")
      ? share.reason
      : "";
    if (!share || (share.percent == null && !held)) {
      if (previous) previous.remove();
      return null;
    }
    const badge = previous || document.createElement("div");
    badge.id = "ai-lens-badge";
    if (held) {
      badge.className = "ai-lens-badge grey";
      badge.textContent = held;
      badge.title = held;
    } else {
      badge.className = "ai-lens-badge " + shareBand(share.percent);
      badge.textContent = scoreLabel(share.percent, share.confidence != null ? share.confidence : resultConfidence(share), share.verdict);
      const scored = share.scoredCount || 0;
      badge.title = scored + " scored passage" + (scored === 1 ? "" : "s") + (share.limited ? ", rate limit" : "");
    }
    if (!badge.parentElement) document.body.appendChild(badge);
    return badge;
  }

  function paintSpinner(document) {
    if (!document || typeof document.getElementById !== "function" || !document.body) return null;
    const previous = document.getElementById("ai-lens-badge");
    const badge = previous || document.createElement("div");
    badge.id = "ai-lens-badge";
    badge.className = "ai-lens-badge ai-lens-waiting";
    badge.textContent = "";
    badge.title = "Scoring";
    const spinner = document.createElement("div");
    spinner.className = "ai-lens-spinner";
    badge.appendChild(spinner);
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
    scoreLabel: scoreLabel,
    pageShare: pageShare,
    scoreGroups: scoreGroups,
    expandScores: expandScores,
    badgeView: badgeView,
    freshPassages: freshPassages,
    paintLikely: paintLikely,
    paintBadge: paintBadge,
    paintSpinner: paintSpinner,
    clearMarks: clearMarks,
    pruneMarks: pruneMarks,
    watchPassages: watchPassages,
    createScanQueue: createScanQueue,
  };
});
