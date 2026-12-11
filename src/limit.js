"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const TAB_LIMIT = 48;
  const GLOBAL_LIMIT = 120;
  const WINDOW_MS = 60 * 1000;

  function createPassageLimit(options) {
    const opts = options || {};
    const tabLimit = opts.tabLimit || TAB_LIMIT;
    const globalLimit = opts.globalLimit || GLOBAL_LIMIT;
    const windowMs = opts.windowMs || WINDOW_MS;
    const now = opts.now || function () { return Date.now(); };
    const tabs = new Map();
    const all = [];

    function prune(stamps, at) {
      const cutoff = at - windowMs;
      while (stamps.length > 0 && stamps[0] <= cutoff) stamps.shift();
    }

    function take(key, count, at) {
      const time = typeof at === "number" ? at : now();
      const wanted = Number.isFinite(count) ? Math.max(0, Math.floor(count)) : 0;
      const id = key == null ? "extension" : String(key);
      let stamps = tabs.get(id);
      if (!stamps) {
        stamps = [];
        tabs.set(id, stamps);
      }
      prune(stamps, time);
      prune(all, time);
      const room = Math.max(0, Math.min(tabLimit - stamps.length, globalLimit - all.length, wanted));
      for (let i = 0; i < room; i += 1) {
        stamps.push(time);
        all.push(time);
      }
      return { allowed: room, limited: wanted - room };
    }

    return { take: take };
  }

  return {
    TAB_LIMIT: TAB_LIMIT,
    GLOBAL_LIMIT: GLOBAL_LIMIT,
    WINDOW_MS: WINDOW_MS,
    createPassageLimit: createPassageLimit,
  };
});
