# AI Lens

AI Lens is a Chrome extension that scores the passages on the page you have open. You point it at your own model endpoint.

A result is `score` with `ai` from 0 through 1, or `unavailable`. A failed call stays `unavailable`. It does not become a human score of 0.

## Tests

```bash
npm install
npm test
```

`npm test` runs `node --test`. The suite covers the score record, passage extraction, the popup request, and the page marks.

## Load it in Chrome

1. Open `chrome://extensions`.
2. Turn on Developer mode.
3. Choose Load unpacked and select this directory.
4. Open the AI Lens popup.
5. Choose **Your LLM** or **Custom Scorer**.
6. Press **Score this page** on an http or https tab, or leave **Scan pages automatically** on.

With a URL saved, a visible page is scanned on its own, including passages that show up later. Message blocks are collected as well as paragraphs, so a chat is scored in pieces instead of one short line. Each scored passage is highlighted and gets a side chip. At 50% and under the chip is green and reads as the human share, so 25% is 75% Human. Above 50% it is yellow and reads AI Assisted. At 70% and above it is red and reads 70% AI. A Smaug score reads Human Generated, AI Assisted, or AI Generated, with the model's confidence, so a human passage is Human Generated 92% confidence rather than 100% Human. A passage with no score stays unmarked. Neighboring passages are joined until a block is about 160 words, and a block stops around 280, so a page of short paragraphs is scored in a few blocks instead of being skipped. The corner badge uses the same words for the length-weighted average of the text that received a score, and only when that is at least half of the collected text. A couple of paragraphs do not set the badge for the rest of the page. When every passage comes back too short to score, the badge stays and reads not enough to score. A spinner sits in that corner, and in the popup, until the reply arrives. Uncheck **Scan pages automatically** to stop that. **Score this page** still scores the tab once and prints that average in the popup. Switch **On** to **Off** to stop both. Marks clear, and pages are left alone until you turn it on. **Help** explains the marks and the two modes. A hidden tab waits until you open it. The same passage text is not sent twice.

The score request is sent by the extension service worker, so it does not appear in the page's network panel. On `chrome://extensions`, click the AI Lens service worker and use that network panel.

**Your LLM** is the default. Set the chat-completions URL. Fill in **Model** only when the server requires a name. A page is one chat completion: the passages go out together, and the reply is `{"scores":[...]}` with one number per passage, in the same order. A page longer than 24 passages or about 12,000 characters is split into a few of those requests. If a bulk reply is not a list of that length, those passages are scored one by one. Use this with llama.cpp, Ollama, or any OpenAI-compatible chat-completions URL. The body is `messages`. `model` is included only when that field is non-empty.

**Custom Scorer** is for a program you run. The score comes from token probabilities or a classifier, which a chat call does not return. Set that program's URL. There is no model field. One passage sends `{ "text": "<passage>" }`. A page sends `{ "texts": ["<passage>", ...] }` and reads a JSON array of the same replies, in the same order. If that array is missing, the page falls back to one passage per request. The program returns `ai`, `score`, `probability`, or a chat completion whose content is that JSON. `src/score.js` already accepts those replies. The program in this repository is `scorer/`, below.

Each mode keeps its own URL, model, and token. Switching modes does not clear the other mode. An endpoint saved by an older build loads into **Your LLM**.

The token goes out only as an `Authorization: Bearer` header. The page does not receive the token.

## Hosted scorer

`scorer/` is a separate program. The extension does not import it. A GGUF is scored with the Fast-DetectGPT one-pass curvature: the same forward pass samples and scores. It does not call a chat-completions URL. `SCORER_FORWARD=mesmer` loads Mesmer 4B instead, and uses that model's document head. `SCORER_FORWARD=smaug` loads Smaug-AI-Text-Detector-E4B and uses that model's sentence labels.

```bash
pip install -r scorer/requirements.txt
SCORER_TOKEN=replace-me MODEL_PATH=/path/to/model.gguf python -m scorer.server
```

The process listens on port `8787`. Put HTTPS in front of it. A page can take longer than a minute. While the model runs, the response sends a newline every 15 seconds so a proxy with a 60 second read timeout still returns the JSON. Set that proxy's read timeout to at least 3 minutes when it buffers the upstream.

`POST /score` with `{"text": "<passage>"}` or `{"texts": ["<passage>", ...]}` and `Authorization: Bearer <token>`. `SCORER_TOKEN` is the shared secret. A missing or wrong token is HTTP 401. A single passage returns one object. A list returns a JSON array of those objects, in the same order. A passage under 60 tokens is `{"reason": "not enough to score"}` and has no `ai`. A body over 1 MiB is HTTP 413. A passage longer than the loaded context is `{"reason": "passage exceeds context"}` (HTTP 400 when it was the only passage). A ninth HTTP request waiting on a request already in flight is HTTP 429.

With a GGUF, a longer passage returns `{"ai": <number from 0 through 1>, "raw": <curvature>}`. Raw curvature `0` is the detector cut, and that cut is `ai` `0.5`. A passage too small to reach 60 tokens is ignored before it waits on the model. Tokenizing one that is still under 60 tokens does not take a model worker. One model copy runs one forward at a time. With several copies, curvature runs after a copy is released, so the next passage can use it during that math. `SCORER_WORKERS` is how many copies load at startup; the default is the CPU count capped at 4, and the cores are split across those copies. Passages in one list run together, up to that many at once. When llama.cpp can offload and a GPU is present, the model loads on the GPU (`n_gpu_layers` `-1`) and the default is one copy. `SCORER_GPU_LAYERS` overrides that: `0` keeps the model on CPU, and any other count is passed through. `SCORER_WORKERS` still wins when it is set.

**Mesmer 4B** uses the model's own document head instead of curvature. Set `SCORER_FORWARD=mesmer`. `MODEL_PATH` is `mesmertech/mesmer-ai-detector-4b` or a local folder of that repo; the repo id is the default when `MODEL_PATH` is unset. `MESMER_INT8=1` loads the 8-bit weights. At startup those weights are expanded to bf16 once, which is the conversion the detector otherwise repeats on every layer of every paragraph. Startup times one page-sized projection at each power-of-two thread count and keeps the fastest. Eight threads on a 4-core CPU ran that projection about thirty times slower than four. It also times the projection in bf16 and in fp32. A small multiply can look fine in bf16 while those projections take minutes, so the check uses the page shape. When fp32 wins, each linear runs in fp32 and rounds the result back to bf16, and the stored weights stay bf16. Free memory for the expansion counts cache the kernel can reclaim. The pure PyTorch gated-delta recurrence is a Python loop of small triangular solves. On a GPU that loop takes minutes for a page, so it runs on the CPU while the matrix multiplies stay on the GPU. On a 4-core CPU whose probe picks fp32, a page of a few passages finishes in about 20 seconds. A host whose fastest projection is three or four times slower stays near a minute, which is one forward at that rate. If the GPU has less than 10 GiB free, the whole model stays on the CPU instead of competing with whatever is already resident. The expanded model uses about as much memory as the bf16 checkpoint; if that does not fit, the 8-bit weights stay as they are. `SCORER_WORKERS` does not apply: extra copies would score one paragraph on fewer cores, and one copy already batches the passages in a request. `fla-core`, when it is installed, keeps its own GPU recurrence. `MESMER_DEVICE` overrides cpu or cuda. `MESMER_DETECTOR` is the path to `mesmer_detector.py` when that file is not on `PYTHONPATH`. Download it with the weights:

```bash
pip install -r scorer/requirements-mesmer.txt
hf download mesmertech/mesmer-ai-detector-4b mesmer_detector.py --local-dir /path/to/mesmer
SCORER_FORWARD=mesmer MODEL_PATH=/path/to/mesmer MESMER_DETECTOR=/path/to/mesmer/mesmer_detector.py MESMER_INT8=1 \
  SCORER_TOKEN=replace-me python -m scorer.server
```

Passages long enough to score go through one batched forward. Shorter passages are left out of that forward. `ai` is `1 - p(human)`. `raw` is `p(ai)`. The weights are CC BY-NC-SA 4.0: non-commercial use, with attribution and share-alike. This repo does not ship them.

**Smaug-AI-Text-Detector-E4B** labels every sentence human, AI-assisted, or AI-generated, then labels the whole passage. Set `SCORER_FORWARD=smaug`. `MODEL_PATH` is `abacusai/Smaug-AI-Text-Detector-E4B` or a local folder of that repo; the repo id is the default when `MODEL_PATH` is unset. Point **Custom Scorer** at this server. Startup runs the Python files in that Hugging Face repo (`trust_remote_code`). The weights are Apache 2.0. This repo does not ship them.

A passage under 50 words is `{"reason": "not enough to score"}` and is not given to the model. One window of the model applies a single AI-share prior to every token in it, so a passage the model paints as one unsure label can hide a human stretch. A passage over 100 words whose single segment has confidence under 0.8 is scored again in sentence groups of 50 to 90 words, and those shares are combined by length with the same document rule (Human at 90% human, AI at 80% generated). A confident passage, or one the model already split into more than one segment, stays one call. Confidence is how sure the model is of that segment's label. A human segment stays human. An `ai_generated` segment with confidence under 0.95 is counted as human. Clear generated text from this model lands near 0.986, and the human dialogue it still calls generated lands from about 0.83 to 0.94. The model reads the first 12,000 tokens of a longer passage. A scored passage returns `ai`, `raw`, `verdict` (`Human`, `Mixed`, or `AI`), `confidence`, and `share` (`human`, `ai_assisted`, `ai_generated`). `raw` is the generated share. `ai` is that share plus 0.6 times the assisted share, so a passage that is only assisted is `0.6`, a passage that is only generated is `1`, and a passage that is only human is `0`. `confidence` is the length-weighted mean of the segment confidences. The extension shows that confidence: Human Generated 92% confidence, AI Assisted 90% confidence, or AI Generated 99% confidence. A generated label under 0.95 is still counted as human, and it keeps that confidence so the chip does not collapse to 100% Human. A page whose passages lean the same way uses that wording. A page that mixes leans keeps the length-weighted share. `segments` are the sentence ranges, with `label`, `start`, `end`, and `confidence`. Those offsets count characters in the model's cleaned text: line breaks and repeated spaces become one space, and curly quotes and long dashes become plain ones. They are not positions in the raw passage. A passage that was scored again in pieces has one segment per piece, and those offsets are positions in the passage that was sent. The passage text is not copied into the reply. When the model stopped at 12,000 tokens the reply also has `"truncated": true`.

One copy scores the passages in a request. The windows of every passage in that request go through one forward, instead of one forward per passage. A passage that has to be split shares a second forward with the other splits. `SMAUG_BATCH` is that window batch; the default is 8. `SCORER_WORKERS` does not apply. If the GPU has less than 18 GiB free, the model stays on the CPU. `SMAUG_DEVICE` overrides cpu or cuda. On CPU, startup times one page-shaped MLP projection before the weights are read, in bf16 and in fp32, at each thread count, and keeps the fastest pair. The fp32 kernel multiplies in fp32 and keeps the checkpoint weights in bf16. The largest linears keep a resident fp32 copy and release those bf16 pages, so the copy fits beside the embeddings on a 16 GiB machine. Linears that do not fit in that copy reuse a shared cast buffer instead of allocating a new one on every multiply. That is the fast path where bf16 is emulated. bf16 stays when it is already the fast kernel, which is what AMX does. int8 is not used: it scored generated text as human. `SMAUG_COMPUTE=int8` is ignored and the fp32 kernel is used instead. Windows of equal length share a forward. Different lengths walk each layer together so they share that layer's fp32 weight instead of casting it again. The layers that reuse keys and values score only the second copy of each window. `SMAUG_COMPUTE` is `bf16` or `fp32` when you want to skip the kernel choice. The thread count is still probed.

```bash
pip install -r scorer/requirements-smaug.txt
SCORER_FORWARD=smaug SCORER_TOKEN=replace-me python -m scorer.server
```

The passage text and the bearer token are not written to logs, spans, or metrics. `OTEL_SERVICE_NAME` is `ai-lens-scorer`. Set `OTEL_EXPORTER_OTLP_ENDPOINT` to the collector base URL, such as `http://127.0.0.1:4318`. `OTEL_EXPORTER_OTLP_HEADERS` is the collector header list, for example `Authorization=Bearer%20<token>`. The process still starts and scores when the endpoint is unset. Each `POST /score` is a server span. It continues an incoming `traceparent`. Child spans are `read`, `gate` (time waiting behind another request), and `forward`. A GGUF forward splits into `tokenize`, `eval`, and `curvature`. A pool adds `worker.wait` for a free model copy. Mesmer adds `tokenize` and `predict`. Smaug adds `predict`. Startup exports `model.load`.

The extension exports the other half of that trace when **Trace collector** is set under **Advanced** in the popup. Use the same base URL. A page scan then has `extract`, `select`, `group`, `score`, and `paint` spans, and the service worker adds `score-passages` and `http.post`. The worker sends `traceparent` on the score request, so the scorer spans hang off the same trace. **Collector headers** use the same `key=value` form and go only to the collector. Leave the field empty and the extension exports nothing.

```bash
python -m unittest discover -s scorer/tests
```

An article yields `p` and `blockquote` text of at least 40 characters. A page with `data-testid="tweetText"` yields those tweets only. Marks are drawn in a node outside the article.

A direct `{ "ai": 0.91 }` body still counts, and so do `score` and `probability`. The usual reply is a chat completion whose message content is that JSON.
