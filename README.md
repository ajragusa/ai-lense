# AI Lens

**Copyright Andrew Ragusa 2027.**

AI Lens is a Chrome extension that scores the passages on the page you have open. Your LLM and Custom Scorer point at a model you run. ProseGuard (local) uses the ProseGuard-ML engine shipped in the extension. The extension does not call a vendor API on its own.

A result is `score` with `ai` from 0 through 1, or `unavailable`. A failed call stays `unavailable`. It does not become a human score of 0.

This repository is released under the MIT License. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Model weights you download stay under their own licenses. The package is marked private so `npm publish` does not upload the extension. The open-source release is this source tree.

## Install the extension

The extension is loaded unpacked. It is not a Chrome Web Store listing.

1. Open `chrome://extensions`.
2. Turn on Developer mode.
3. Choose **Load unpacked** and select this directory.
4. Open the AI Lens popup.
5. Choose **Your LLM**, **Custom Scorer**, or **ProseGuard (local)**.
6. Leave **When to score** on **Manual**, which is the default, and press **Score this page** on an http or https tab. Choose **Automatic** only when a visible page should be scored on its own. **Off** sends nothing.

Permissions in `manifest.json` are `storage`, `activeTab`, and `scripting`, plus host access to `http://*/*` and `https://*/*`. The content script is registered for those pages. **Manual** sends a page only when you press **Score this page**. **Automatic** scores a visible page, including passages that show up later. Your LLM and Custom Scorer do that once a URL is saved. ProseGuard (local) needs no URL. **Off** clears the marks and sends nothing. The saved URL and token stay. A tab sends at most 48 passages a minute, and the extension sends at most 120 a minute across every tab. Past that, those passages stay unmarked and the popup reads rate limit.

## Privacy

In **Your LLM** and **Custom Scorer**, the passage text is sent to the URL you save. **ProseGuard (local)** keeps passage text in the browser. The token goes out only as an `Authorization: Bearer` header, and only for a mode that uses one. The page does not receive the token. The score request is sent by the extension service worker, so it does not appear in the page's network panel. On `chrome://extensions`, open the AI Lens service worker and use that network panel.

**Trace collector** sits under **Advanced**. Leave it empty and the extension exports nothing. When it is set, a scan exports timing spans only, with no passage text. Details are in [SECURITY.md](SECURITY.md).

## What you see

In **Automatic**, a visible page is scanned on its own, including passages that show up later. Your LLM and Custom Scorer start once a URL is saved. ProseGuard (local) needs no URL. Message blocks are collected as well as paragraphs, so a chat is scored in pieces instead of one short line. Each scored passage is highlighted and gets a side chip.

- At 50% and under the chip is green and reads as the human share, so 25% AI is **75% Human**.
- Above 50% and under 70% it is yellow and reads **AI Assisted**.
- At 70% and above it is red and reads that share, for example **70% AI**.
- A Smaug score names the label and the model's confidence: **Human Written 92% confidence**, **AI Assisted 90% confidence**, or **AI Generated 99% confidence**. A Smaug verdict with no confidence number still uses those words, so it does not read 100% Human. The badge uses those words when the page leans one way. A mixed page keeps the share, so 25% AI still reads 75% Human. A page that rounds to 100% human or 100% AI uses the label instead.

A passage with no score stays unmarked. Neighboring passages are joined until a block is about 160 words, and a block stops around 280, so a page of short paragraphs is scored in a few blocks instead of being skipped. The corner badge and the toolbar badge use the same words for the length-weighted average of the text that received a score, and only when that is at least half of the collected text. A couple of paragraphs do not set the badge for the rest of the page. When every passage comes back too short to score, the badge stays and reads **not enough to score**. A spinner sits in that corner, and in the popup, until the reply arrives.

**Manual** is the default, so a page is sent only when you press **Score this page**. **Automatic** scores a visible page on its own. A hidden tab waits until you open it. The same passage text is not sent twice. **Off** stops both. **Help** in the popup explains the marks, the three settings, and the three modes.

An article yields `p`, `blockquote`, `li`, and `div` text of at least 40 characters, and skips nav, code, tables, and reference lists. A page with `data-testid="tweetText"` yields those tweets only. Marks are drawn in a node outside the article.

## Models

Four kinds of model work. The first is any chat model you already host. The other three are detectors loaded by the `scorer/` program in this repository. Each has its own install and start command in [docs/deployment.md](docs/deployment.md).

| Model | Popup mode | What the number is |
| --- | --- | --- |
| A chat model on llama.cpp, Ollama, or any OpenAI-compatible URL | **Your LLM** | The model writes `{"ai": ...}` or `{"scores":[...]}` from the prompt |
| A GGUF causal language model | **Custom Scorer** | Fast-DetectGPT curvature of that model's token probabilities |
| [mesmertech/mesmer-ai-detector-4b](https://huggingface.co/mesmertech/mesmer-ai-detector-4b) | **Custom Scorer** | The Mesmer document head. `ai` is `1 - p(human)`. Weights are CC BY-NC-SA 4.0 |
| [abacusai/Smaug-AI-Text-Detector-E4B](https://huggingface.co/abacusai/Smaug-AI-Text-Detector-E4B) | **Custom Scorer** | Sentence labels rolled into one passage score. Weights are Apache License 2.0 |
| [ElderRyan/proseguard](https://huggingface.co/ElderRyan/proseguard) (ProseGuard-ML WASM, 679 KiB) | **ProseGuard (local)** | Scored in the service worker by the vendored engine. No server, no endpoint. MIT License (see NOTICE) |

One scorer process loads one of those three detectors. Restart it to switch. The extension can keep a chat URL and a scorer URL at the same time.

- [Deploy a chat model](docs/deployment.md#deploy-a-chat-model) covers llama.cpp's server, Ollama, and any other chat-completions URL.
- [Deploy a GGUF with curvature](docs/deployment.md#deploy-a-gguf-with-curvature) loads a `.gguf` inside `scorer/`. That is a different process from llama.cpp's chat server, even when both read a GGUF.
- [Deploy Mesmer 4B](docs/deployment.md#deploy-mesmer-4b).
- [Deploy Smaug](docs/deployment.md#deploy-smaug).

## Your LLM

**Your LLM** is the default. Set the chat-completions URL. Fill in **Model** only when the server requires a name. llama.cpp's server can leave that field empty when one model is loaded. Ollama requires the name you pulled. Any other OpenAI-compatible chat-completions URL uses the same popup fields.

A page is one chat completion. The passages go out together, and the reply is `{"scores":[...]}` with one number per passage, in the same order. A page longer than 24 passages or about 12,000 characters is split into a few of those requests. If a bulk reply is not a list of that length, those passages are scored one by one. The body is `messages`. `model` is included only when that field is non-empty.

A direct `{"ai": 0.91}` body still counts, and so do `score` and `probability`. The usual reply is a chat completion whose message content is that JSON. A `<think>` block and a surrounding markdown fence are stripped before the JSON is read. A number outside 0 through 1, a non-JSON body, and any HTTP status outside 2xx stay `unavailable`.

## Custom Scorer

**Custom Scorer** is for a program you run. The score comes from token probabilities or a classifier, which a chat call does not return. Set that program's URL. There is no model field.

One passage sends `{ "text": "<passage>" }`. A page sends `{ "texts": ["<passage>", ...] }` and reads a JSON array of the same replies, in the same order. If that array is missing, the page falls back to one passage per request. The program returns `ai`, `score`, `probability`, or a chat completion whose content is that JSON. `src/score.js` already accepts those replies.

Each mode keeps its own URL, model, and token. Switching modes does not clear the other mode. An endpoint saved by an older build loads into **Your LLM**.

The program in this repository is [`scorer/`](scorer/). How to run it, put HTTPS in front of it, and choose a model is in **[docs/deployment.md](docs/deployment.md)**.

## ProseGuard (local)

**ProseGuard (local)** needs no URL and no token. Passages are analyzed in the
service worker by the bundled ProseGuard-ML WebAssembly engine
(`src/proseguard-wasm-loader.js`; its loader verifies the embedded binary's
SHA-256 where WebCrypto is available, as it is in a service worker) and never
leave the browser. The one network path that remains is the same optional
Advanced trace collector as in the other modes: off by default, timing spans
only, no passage text. The manifest therefore allows `'wasm-unsafe-eval'` in the
extension-page CSP — without it Chrome refuses to instantiate WASM.

Two local presets mirror the engine's own calibration (popup **Genre** and
**Sensitivity**): genre is a domain prior (general essays, academic, news,
marketing/SEO/social) and sensitivity trades false alarms against recall
(Conservative / Balanced / Strict audit). Very short passages (under 30 words)
stay unmarked rather than guessed, and a failed engine reads `unavailable`,
never a human score of 0.

Limits, honestly: ProseGuard-ML is a sub-megabyte statistical engine. It is
not reliable at sparing every human passage. Short human passages (about 50–70
words) can still be flagged as AI at high confidence, while longer passages do
much better. It also missed some AI-written passages that larger detectors
catch (vendor OOD-2026: ROC-AUC 0.864, TPR@1%FPR 39.3%). Treat the local mode
as a fast, private first pass — the server modes remain the stronger detectors.
Engine by Ryan Kung / RIST, from [ElderRyan/proseguard](https://huggingface.co/ElderRyan/proseguard); see [NOTICE](NOTICE).

## Develop

The extension tests use Node's built-in test runner. The Python suite does not download a model. How to run each model is in [docs/deployment.md](docs/deployment.md).

```bash
npm install
npm test
pip install -r scorer/requirements.txt -r scorer/requirements-dev.txt
black scorer
python -m unittest discover -s scorer/tests
```

`npm test` runs `node --test`. The suite covers the score record, passage extraction, the popup request, the page marks, and the trace export. Python in `scorer/` is formatted with Black. [AGENTS.md](AGENTS.md) has the commands.

GitHub Actions on [ajragusa/ai-lense](https://github.com/ajragusa/ai-lense) runs the Node tests, `black --check`, and the Python tests on every pull request and every push to `main`. Pushing a `v*` tag publishes a zip of `manifest.json`, `src/`, `LICENSE`, `NOTICE`, and `proseguard-ML-LICENSE.txt` on that GitHub release. The workflow does not deploy the scorer and does not submit the extension to the Chrome Web Store.

`node src/score.js` prints the fixture interpretations. `node src/extract.js fixtures/pages/article.html` prints the passage count and the first passage.

See [CONTRIBUTING.md](CONTRIBUTING.md). [docs/plan.md](docs/plan.md) is the historical implementation checklist. The limits that the running scorer uses are in the deployment guide.

## License

MIT License. Copyright Andrew Ragusa 2027.

The source is MIT. Mesmer 4B and Smaug weights are not in this repository. Mesmer 4B is CC BY-NC-SA 4.0. Smaug-AI-Text-Detector-E4B is Apache License 2.0. The bundled ProseGuard-ML WASM is MIT, from [ElderRyan/proseguard](https://huggingface.co/ElderRyan/proseguard). See [NOTICE](NOTICE).
