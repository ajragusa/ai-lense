"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.AILens = Object.assign(root.AILens || {}, api);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const SKIP = "nav, header, footer, aside, pre, code, script, style, noscript, .reflist, .refbegin, .navbox, .vertical-navbox, #toc, .mw-editsection, table";

  function clean(node) {
    return node.textContent.replace(/\s+/g, " ").trim();
  }

  function blocks(container) {
    const passages = [];
    for (const node of container.querySelectorAll("p, blockquote")) {
      if (node.closest(SKIP)) continue;
      const text = clean(node);
      if (text.length < 40) continue;
      passages.push({ id: "block-" + passages.length, text: text, node: node });
    }
    return passages;
  }

  function collect(document) {
    const tweets = [...document.querySelectorAll('[data-testid="tweetText"]')];
    if (tweets.length > 0) {
      const passages = [];
      for (const node of tweets) {
        const text = clean(node);
        if (text.length === 0) continue;
        passages.push({ id: "tweet-" + passages.length, text: text, node: node });
      }
      return passages;
    }

    const container = document.querySelector("article") || document.querySelector("main");
    if (container) {
      const inside = blocks(container);
      if (inside.length > 0) return inside;
    }
    if (!document.body) return [];
    return blocks(document.body);
  }

  function extract(document) {
    return collect(document).map((passage) => ({ id: passage.id, text: passage.text }));
  }

  return { extract: extract, collect: collect };
});

if (typeof module !== "undefined" && require.main === module) {
  const fs = require("fs");
  const { JSDOM } = require("jsdom");
  const file = process.argv[2];
  if (!file) {
    console.error("usage: node src/extract.js <html-file>");
    process.exit(1);
  }
  const html = fs.readFileSync(file, "utf8");
  const started = performance.now();
  const passages = module.exports.extract(new JSDOM(html).window.document);
  const elapsed = performance.now() - started;
  console.log(String(passages.length));
  console.log(passages[0] ? passages[0].text : "");
  if (process.argv.includes("--time")) {
    console.log("ms " + elapsed.toFixed(3));
  }
}
