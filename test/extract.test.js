"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");
const { extract } = require("../src/extract.js");

const pages = path.join(__dirname, "..", "fixtures", "pages");

function load(name) {
  const html = fs.readFileSync(path.join(pages, name), "utf8");
  return new JSDOM(html).window.document;
}

function joined(passages) {
  return passages.map((passage) => passage.text).join("\n");
}

test("timeline fixture returns the one tweet", () => {
  const passages = extract(load("timeline.html"));
  assert.equal(passages.length, 1);
  assert.equal(
    passages[0].text,
    "The committee met on Tuesday and approved the budget without a recorded vote."
  );
  const text = joined(passages);
  assert.equal(text.includes("Home"), false);
  assert.equal(text.includes("outside the tweet"), false);
});

test("article fixture keeps the lead and drops chrome", () => {
  const file = path.join(pages, "article.html");
  const bytes = fs.statSync(file).size;
  assert.ok(bytes < 200 * 1024, "article fixture is " + bytes + " bytes");
  const passages = extract(load("article.html"));
  assert.equal(passages[0].text.startsWith("Alan Mathison Turing"), true);
  const text = joined(passages);
  assert.equal(text.includes("Jump to content"), false);
  assert.equal(text.includes("Main menu"), false);
  assert.equal(text.includes("function add"), false);
  assert.equal(text.includes("reference list item"), false);
  assert.equal(text.includes("table cell"), false);
  assert.equal(passages.length, 2);
});

test("hidden text and a password field stay on the page", () => {
  const document = new JSDOM(`<!doctype html><body>
    <p>The council met on Tuesday and approved the budget in a short public session.</p>
    <div style="display:none"><p>The recovery code is hidden in this block and must not be sent.</p></div>
    <p hidden>This collapsed note is long enough to be a passage and must not be sent.</p>
    <p>Visible lead <span style="display:none">plus a concealed recovery code that must not be sent</span> and the rest of the sentence stays.</p>
    <input type="password" value="hunter2-secret-value-that-must-not-be-sent">
  </body>`).window.document;
  const passages = extract(document);
  const text = joined(passages);
  assert.equal(text.includes("The council met"), true);
  assert.equal(text.includes("Visible lead"), true);
  assert.equal(text.includes("recovery code"), false);
  assert.equal(text.includes("collapsed note"), false);
  assert.equal(text.includes("hunter2"), false);
});

test("a page without an article still scores its paragraphs", () => {
  const document = new JSDOM(`<!doctype html><body>
    <header><p>A header line that is long enough to be a passage and must be skipped.</p></header>
    <p>The council met on Tuesday and approved the budget in a short public session.</p>
    <footer><p>A footer line that is long enough to be a passage and must be skipped.</p></footer>
  </body>`).window.document;
  const passages = extract(document);
  assert.equal(passages.length, 1);
  assert.equal(passages[0].text.startsWith("The council met"), true);
});

test("a chat of message blocks is scored, and a short line is not the only passage", () => {
  const document = new JSDOM(`<!doctype html><body>
    <main>
      <div class="thread">
        <div class="msg">how do I install tailscale on my fedora machine today</div>
        <div class="msg">
          <div>On Fedora the recommended way is to use the official repository and then start the daemon.</div>
          <div>The manual method writes a repo file and installs the package with the system package manager.<pre><code>sudo dnf install tailscale</code></pre></div>
        </div>
      </div>
    </main>
  </body>`).window.document;
  const passages = extract(document);
  assert.equal(passages.length, 3);
  assert.equal(passages[0].text.startsWith("how do I install"), true);
  assert.equal(passages[1].text.startsWith("On Fedora"), true);
  assert.equal(passages[2].text.startsWith("The manual method"), true);
  assert.equal(joined(passages).includes("sudo dnf"), false);
});

test("article extract stays under 100 ms", () => {
  const html = fs.readFileSync(path.join(pages, "article.html"), "utf8");
  const started = performance.now();
  const passages = extract(new JSDOM(html).window.document);
  const elapsed = performance.now() - started;
  assert.equal(passages.length, 2);
  assert.ok(elapsed < 100, "extract took " + elapsed.toFixed(3) + " ms");
});
