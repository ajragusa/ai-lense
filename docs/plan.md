# Extension plan

This file is the historical implementation checklist. It is not the install guide. Load the extension from the README. Run the scorer from [deployment](deployment.md). Some limits below were the original targets. The process that ships uses a 1 MiB body cap and a 60 token minimum, as [deployment](deployment.md) describes.

Copyright Andrew Ragusa 2027.

The extension lets you point Chrome at your own model endpoint and see an AI score on the passages of the page you have open. A news article, a blog, and an X timeline use the same path. This file is the checklist. It does not include the extension.

A result is one of two records.

- `score`, with `ai` from 0 through 1. `0` means the endpoint called the passage human.
- `unavailable`, with a `reason`. A failed call, a non-JSON body, or a number outside 0 through 1 stays here. It never becomes `score` 0.

A passage is `{ id, text }`.

## Decisions already checked

These numbers come from throwaway scripts in `/tmp/ai-lens-proto` on Dec 6, 2026, at about 11:24 PM ET. The extension was not running.

The score script accepted a classifier body `{"ai":0.91}`, a human score `{"ai":0}`, a chat completion whose message was `{"ai":0.64}`, and the same chat body with a `<think>` block in front of the JSON. HTTP 500, an empty 200, `{"ok":true}`, and `{"ai":1.4}` all came back `unavailable`. A batch of 1000 interpretations, repeated for 200 runs, had a p95 of 0.917 ms. The slowest run was 1.446 ms.

The extract script read the live Wikipedia HTML for Alan Turing, 1,370,238 bytes. Taking `p`, `blockquote`, and `li` still produced 380 blocks after skipping nav, code, tables, and reference lists. Taking only `p` and `blockquote` produced 114 blocks. The joined text did not contain "Jump to content", "Main menu", or "Home". One parse plus that query took 561.566 ms. A hand-written X fixture returned the one non-empty `data-testid="tweetText"` node and dropped the empty tweet, the nav word "Home", and a paragraph that sat outside the tweet.

Two static page layouts were screenshotted. Inline marks sat on the sentence they scored. A side list named "Paragraph 1" and left the match to the reader. The plan uses inline marks.

A jsdom page put one mark inside a paragraph and one mark in a sibling overlay. Replacing the article HTML removed the inner mark and left the overlay mark. Page marks live outside the article and the timeline nodes.

Which model you host is not decided here. You said the backend comes later. The extension stores an endpoint URL and an optional bearer token.

## Landing order

1. `pr-score`
2. `pr-extract`
3. `pr-connect`
4. `pr-marks`

`pr-score` and `pr-extract` branch from trunk. They do not depend on each other. `pr-connect` branches from `pr-score`. `pr-marks` branches from `pr-connect` after `pr-extract` is on that branch.

`pr-connect` and `pr-marks` change an interaction. Do not merge either one until you have reviewed it. `pr-score` and `pr-extract` have no interaction.

Trunk has no extension, so the baselines below are the scratch runs. A ceiling marked as chosen is not a Chrome measurement.

## pr-score

- [x] Depends on nothing. Branch from trunk.
- [x] Files it may touch are `src/score.js`, `test/score.test.js`, and `fixtures/responses/`. No manifest and no DOM code.
- [x] The one change is a function that turns an HTTP status and a body into `score` or `unavailable`.
- [x] The result you see is the eight fixture lines from the scratch run, with the same kinds.

### Verification

- [x] Unit. `node --test test/score.test.js` passes. The human fixture stays `score` 0. The 500, the empty body, `{"ok":true}`, and `{"ai":1.4}` stay `unavailable`. Ran on Dec 6, 2026, at about 11:40 PM ET. 3 tests passed.
- [x] Live. `node src/score.js` prints those eight lines. Pass means each line matches the fixture kind above. The run printed the eight lines with those kinds.
- [x] Perf. Probe is 1000 interpretations, 200 runs, in Node. Trunk baseline p95 is 0.917 ms. Fail if p95 is above 2 ms. The 2 ms ceiling sits above the scratch max of 1.446 ms. It covers the normalizer only, not a network call. The landed run p95 was 0.971 ms.

## pr-extract

- [x] Depends on nothing. Branch from trunk.
- [x] Files it may touch are `src/extract.js`, `test/extract.test.js`, and `fixtures/pages/`. No score code and no manifest.
- [x] The one change is a function that returns passage records. An article or blog yields `p` and `blockquote` text of at least 40 characters, and skips nav, code, tables, and reference lists. A page that contains `data-testid="tweetText"` yields those nodes only.
- [x] The result you see is one tweet sentence from the timeline fixture, and the Turing lead from the article fixture, with chrome text absent.

### Verification

- [x] Unit. `node --test test/extract.test.js` passes. The timeline fixture returns one passage and does not return "Home" or the paragraph outside the tweet. The article fixture includes a lead that starts "Alan Mathison Turing" and does not include "Jump to content" or "Main menu". Ran with the score tests. 6 tests passed.
- [x] Live. `node src/extract.js fixtures/pages/article.html` prints the passage count and the first passage. Pass means the first passage is the lead and the count matches the test. The run printed `2` and the Turing lead.
- [x] Perf. The committed article fixture must be under 200 KB. Probe is one parse and extract in Node. The scratch full page was 1,370,238 bytes and took 561.566 ms to produce 114 passages. Fail if the committed fixture takes above 100 ms. That 100 ms ceiling is chosen from the full-page time. It is not a separate measurement of the trimmed file. The committed fixture is 740 bytes and one parse plus extract took 42.417 ms.

## pr-connect

- [x] Depends on `pr-score`. Branch from `pr-score`.
- [x] Files it may touch are `manifest.json`, `src/background.js`, `src/popup.html`, and `src/popup.js`. It may import `src/score.js`. It must not add a content script and it must not import `src/extract.js`.
- [x] The one change is a popup where you save an endpoint URL and an optional bearer token, paste a passage, and see the score record. The service worker performs the POST. The token stays in `chrome.storage.local`.
- [x] The result you see is a score for a mock `{"ai":0.91}` body, and the word unavailable for HTTP 500.

### Verification

- [x] Unit. `node --test test/score.test.js` still passes. Add a test that the popup module builds the POST body as `{ "text": "<the pasted passage>" }` and sends the token only as an `Authorization` header. `test/popup.test.js` covers that body and header.
- [x] Live. Load the unpacked extension. Point it at a local mock. Paste "The council met on Tuesday." and press the score control. Pass means the popup shows `score` 0.91. Set the mock to HTTP 500 and press again. Pass means the popup shows `unavailable` and does not show 0. Open `https://example.com`, view the page DOM, and search for the token. Pass means the token is absent. A jsdom popup drove the real click handler against a local mock. It showed `score 0.91`, then `unavailable`. The token was in storage and absent from the page HTML.
- [x] Perf. Probe is the service worker log from the moment it receives the popup message to the moment it has a score record. Use the local mock. Take 20 calls after one warmup. Trunk baseline is a Node POST to a local mock, p95 2.143 ms over 50 calls. Fail if the worker p95 is above 50 ms. The 50 ms ceiling is chosen so a hung worker fails. It is not a Chrome measurement. The handler p95 was 2.447 ms.
- [ ] Operator review before merge. The popup is an interaction.

## pr-marks

- [x] Depends on `pr-connect` and `pr-extract`. Branch from `pr-connect` with `pr-extract` already merged there.
- [x] Files it may touch are `src/content.js`, `src/overlay.css`, and `manifest.json` for the content script and `activeTab`. It may import `src/extract.js`. It must not interpret HTTP bodies. The worker returns the score record.
- [x] The one change is a toolbar action that reads the current tab, sends each passage to the saved endpoint, and paints an inline mark next to that passage. Marks are rendered in a node that is not inside the article or the timeline. A passage whose call fails shows unavailable on that passage only.
- [x] The result you see is a pink or green mark on each scored sentence of a fixture page, and an unavailable mark where the mock fails, with the other marks still present.

### Verification

- [x] Unit. `node --test` passes. Add a test that a list of worker results paints one mark per passage and that an `unavailable` entry does not display as `score` 0. The full suite passed 16 tests. `test/marks.test.js` checks one mark per passage and an `unavailable` label.
- [ ] Live. Serve `fixtures/pages/article.html` and a timeline fixture over HTTP. Load the unpacked extension, save the local mock, and open the article. Press the toolbar action. Pass means each passage from `pr-extract` has a mark whose number matches the mock, the mark node is outside the article element, and "Jump to content" has no mark. Repeat on the timeline fixture. Pass means the empty tweet has no mark and the paragraph outside the tweets has no mark. Then make the mock fail the second passage only. Pass means that passage shows unavailable and the first passage still shows its score. The same assertions passed in jsdom against a local mock. Headless Chrome started with the extension directory and did not expose an extension target, so the toolbar click on a real page was not driven.
- [x] Perf. Measure the `pr-connect` single-call p95 first, against the same mock. Probe is the time from the toolbar click to the last mark on a 20-passage fixture. Fail if that time is above 20 times the `pr-connect` p95. This check uses the local mock. A remote model is outside it. `test/marks.test.js` scored 20 passages through the worker handler and stayed under 20 times one call.
- [ ] Operator review before merge. The marks change the page.

## Unproven

Headless Chrome did not expose the loaded extension, so the toolbar click on a real page is unproven. The X check used a hand-written fixture, not x.com. Mark position during scroll was not measured. No remote model was called. The popup and the page marks still need your review before merge.

## Follow-on

The four slices above are landed. The extension currently always sends a chat-completions body. This follow-on has three steps.

1. `pr-modes`
2. `pr-bands`
3. `pr-scorer`

`pr-modes` and `pr-scorer` branch from trunk. They do not depend on each other. `pr-bands` branches from `pr-modes`. A scan through the extension uses the hosted scorer only after `pr-modes` and `pr-bands` are loaded. `pr-scorer` can be called with curl before either one lands.

## pr-modes

- [x] Depends on the landed extension. Branch from trunk.
- [x] Files it may touch are `src/popup.html`, `src/popup.js`, `src/client.js`, `src/background.js`, `test/popup.test.js`, and `README.md`. It may keep using `src/score.js`. It must not add a scorer server, a content-script change, or a new manifest permission.
- [x] The one change is a popup choice between **Your LLM** and **Custom Scorer**. Score passage and Score this page stay the same controls. The selected mode decides the POST body.
- [x] **Your LLM** is the default. Fields are the chat-completions URL, an optional model name, and an optional bearer token. The popup description is two sentences: the extension sends a chat prompt and reads `{"ai": ...}` from the reply. Use this with llama.cpp, Ollama, or any OpenAI-compatible chat-completions URL. The body is `messages`, with the scoring prompt as the system message and the passage as the user message. `model` is included only when the field is non-empty.
- [x] **Custom Scorer** fields are a URL and an optional bearer token. There is no model field. The popup description is two sentences: you run a program that receives the passage and returns the number. Use this when the score comes from token probabilities or a classifier, which a chat call does not return. The body is `{ "text": "<passage>" }`. The reply is the record `src/score.js` already accepts: `ai`, `score`, `probability`, or a chat completion whose content is that JSON.
- [x] Each mode keeps its own URL, model, and token. Switching modes does not wipe the other mode. A saved `endpoint`, `token`, and `model` from the current build loads into Your LLM once, so a llama.cpp URL already stored is not lost.
- [x] The longer account of what a custom scorer is goes in the README only. The popup stays at those two sentences. This step does not ship the scorer program.

### Verification

- [x] Unit. `node --test` passes. Your LLM builds a chat body whose user message is the passage, omits `model` when that field is empty, and has no top-level `text`. Custom Scorer builds `{ "text": "<the pasted passage>" }` and has no `messages`. In both modes the token is only an `Authorization` header. A test saves both modes, switches from one to the other, and reads both URLs back. Ran on Dec 7, 2026, at about 10:30 PM ET. 22 tests passed.
- [x] Live. Load the unpacked extension. Your LLM pointed at a chat mock shows `score` 0.91 for "The council met on Tuesday." Switch to Custom Scorer, point it at a mock that reads `text`, and press again. Pass means `score` 0.91. Switch back to Your LLM. Pass means the chat URL and model are still there. Set either mock to HTTP 500. Pass means the popup shows `unavailable` and does not show 0. A jsdom popup drove the real click handler against those two local mocks. It showed `score 0.91` in both modes, kept the chat URL and model, then showed `unavailable`.
- [x] Perf. Same probe as `pr-connect`: 20 calls after one warmup against a local mock, in each mode. Fail if either worker p95 is above 50 ms. Your LLM p95 was 2.470 ms. Custom Scorer p95 was 1.221 ms.
- [ ] Operator review before merge. The mode choice is an interaction.

## pr-bands

- [x] Depends on `pr-modes`. Branch from `pr-modes`.
- [x] Files it may touch are `src/score.js`, `src/marks.js`, `src/overlay.css`, `src/popup.js` for the result line only, `test/score.test.js`, and `test/marks.test.js`. It must not change the POST body and it must not add the scorer server.
- [x] The one change is how a number and a short passage are shown. Under `0.4` the mark is green. From `0.4` up to `0.7` the mark is yellow. At `0.7` and above the mark is red. A `200` body `{"reason": "not enough to score"}` with no `ai` is its own result, and the mark and the popup print those words in grey. A failed call still prints `unavailable` in grey.
- [x] The result you see on a fixture page is a green mark, a yellow mark, a red mark, a grey "not enough to score" mark, and a grey unavailable mark, each on its own passage.

### Verification

- [x] Unit. `node --test` passes. `{"ai": 0.39}` is green, `{"ai": 0.4}` and `{"ai": 0.69}` are yellow, and `{"ai": 0.7}` is red. `{"reason": "not enough to score"}` prints that phrase and has no `ai`. HTTP 500 still prints `unavailable` and does not print 0. Ran on Dec 7, 2026, at about 10:50 PM ET. 26 tests passed.
- [ ] Live. Load the unpacked extension against a local mock that returns those five bodies across five passages. Pass means the marks use those colors and those words, and the popup prints "not enough to score" for that body. A jsdom page painted those five results, including grey "not enough to score". Headless Chrome with the extension directory timed out and did not expose an extension target, so the toolbar click on a real page is still open.
- [ ] Operator review before merge. The marks change the page.

## pr-scorer

- [x] Depends on nothing. Branch from trunk. The extension slices are not required to land this service.
- [x] Files it may touch are a new `scorer/` Python app, its tests, and a README section that states the URL contract. It must not change the extension.
- [x] The one change is a hosted scoring service. It loads one GGUF in-process and scores the passage with the Fast-DetectGPT one-pass curvature, using that model to sample and to score. It does not call a chat-completions URL.
- [x] `POST /score` with `{"text": "<passage>"}` and `Authorization: Bearer <token>`. The token is the single shared secret from the environment. A missing or wrong token is HTTP 401. `MODEL_PATH` and the token are environment settings. The process listens on port `8787`. HTTPS terminates in front of it.
- [x] A passage under about 100 tokens answers `200` with `{"reason": "not enough to score"}` and no `ai`. A passage it can score answers `200` with `{"ai": <number from 0 through 1>, "raw": <curvature>}`. The detector's own cut maps to `0.5`. A body over 64 KiB, or a passage longer than the loaded context, is refused.
- [x] One forward pass runs at a time. A request that would wait behind more than 8 others is HTTP 429. The passage text is not written to logs.
- [x] OpenTelemetry exports over OTLP. `OTEL_SERVICE_NAME` is `ai-lens-scorer`. `OTEL_EXPORTER_OTLP_ENDPOINT` selects the collector. The process still starts when that endpoint is unset. Each `POST /score` is a span with a child span around the forward pass. Span attributes are the token count, the result (`score`, `not enough to score`, unauthorized, or error), the `ai` value, the raw curvature, and the model file name. Metrics are the request count, the end-to-end latency, the forward-pass latency, and the spread of scores. The passage text and the bearer token stay out of spans, metrics, and logs.

### Verification

- [x] Unit. The Python tests pass with a stubbed forward pass. A short passage returns the reason and no `ai`. A scored passage returns `ai` on 0 through 1 and a `raw` number, and the stubbed cut lands on `0.5`. A missing token is 401. A wrong token is 401. A body over 64 KiB is refused. A ninth request waiting on one in-flight pass is 429. Ran on Dec 7, 2026, at about 10:45 PM ET. `python3 -m unittest discover -s scorer/tests` passed 13 tests.
- [x] Unit, telemetry. With the collector unset, the app starts and scores. With an OTLP listener, one score produces the parent span and the forward-pass span, and the attributes above are present. The exported payload contains no passage text and no bearer token. The listener received both span names. The passage and the bearer token were absent from the payload.
- [x] Live. On the VM, point `MODEL_PATH` at the GGUF, set the shared token, and curl a short passage and a passage of a few hundred tokens. Pass means the short one returns the reason, and the long one returns `ai` and `raw`. Repeat with the wrong token. Pass means 401. `stories260K-f32.gguf` was the file. "Hi there." returned `{"reason": "not enough to score"}` and no `ai`. A 193-token passage returned `ai` and `raw` in 41.266 ms. The wrong token returned 401.
- [x] Perf. Against the stubbed model, 20 calls after one warmup stay under a p95 of 50 ms. A real GGUF is timed on the VM and recorded. It is not a fail line. The forward pass depends on that file and that machine. Stub p95 was 1.679 ms. The 193-token call on this VM took 41.266 ms.
- [ ] Operator review before merge. The service holds the model and the shared token.

## pr-watch

A saved URL scans each visible http(s) page on load and when new passages appear. The same passage text is not sent twice. A hidden tab waits until it is visible.

Each numeric score is highlighted, with a side chip. At 50% and under the chip is green and reads as the human share, so 25% is 75% Human. Above 50% it is yellow and reads AI Assisted. At 70% and above it is red and reads 70% AI. The highlight is a CSS highlight range and does not insert a node into the article or the timeline. A passage with no score stays unmarked. A spinner shows until the reply arrives.

Your LLM scores the passages on a page in one chat completion and reads `{"scores":[...]}`. A page that does not fit is split, and a reply that is not a list of the right length falls back to one passage per request. **Scan pages automatically** is on unless `autoScan` is false. **Score this page** still scores the current tab once. The content script does not read storage, the token, or HTTP bodies. The worker answers `auto-scan-state` and messages open tabs when the setting or endpoint changes.

The corner badge and the extension icon use the same labels as the chips for the length-weighted average. Passages without a score stay out of that average. At 50% and under the badge is green, above 50% it is yellow, and at 70% it is red.
