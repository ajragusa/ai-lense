# Deployment

**Copyright Andrew Ragusa 2027.**

AI Lens is two programs. The Chrome extension is loaded from this directory. The scorer in `scorer/` is a separate process the extension does not import. You can use the extension with llama.cpp or Ollama and never run `scorer/`. You can run `scorer/` and call it with curl before the extension is loaded.

The process listens on `0.0.0.0` port `8787` and speaks HTTP. There is no bind address, no port variable, and no TLS inside the process. Put a firewall and an HTTPS proxy in front of it before anything other than localhost can open that port.

## Extension

Load the unpacked directory as the [README](../README.md) describes. Point **Custom Scorer** at:

```text
https://scorer.example/score
```

Use `http://127.0.0.1:8787/score` only when the browser and the process are on the same machine. The bearer token in the popup is the same value as `SCORER_TOKEN`. Each mode keeps its own URL and token.

**Trace collector** is optional. Set the collector base URL, such as `http://127.0.0.1:4318`. The extension posts to `<base>/v1/traces` unless the saved URL already ends in `/v1/traces`. **Collector headers** use `key=value` pairs separated by commas, for example `Authorization=Bearer%20<token>`. Those headers go only to the collector. Leave the field empty and the extension exports nothing.

A page scan exports `extract`, `select`, `group`, `score`, and `paint`. The service worker adds `score-passages` and `http.post`, and sends `traceparent` on the score request so the scorer spans hang off the same trace. The service name on those spans is `ai-lens`.

## Scorer layout

Run it from the repository root so `python -m scorer.server` can import the package. Use a current Python 3. The process does not check the version itself.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r scorer/requirements.txt
```

Then install one backend. `scorer/requirements.txt` is the HTTP server and OpenTelemetry. It does not install a model runtime.

| Backend | Extra requirements | When |
| --- | --- | --- |
| GGUF curvature | `pip install -r scorer/requirements-llama.txt` | `MODEL_PATH` ends in `.gguf`, or `SCORER_FORWARD` is `llama`, `gguf`, or `curvature` |
| Mesmer 4B | `pip install -r scorer/requirements-mesmer.txt` | `SCORER_FORWARD=mesmer` |
| Smaug | `pip install -r scorer/requirements-smaug.txt` | `SCORER_FORWARD=smaug` |

`llama-cpp-python` is imported only when a GGUF is loaded. The wheel on PyPI is a CPU build. A CUDA or Metal build is a different install. Follow the current `llama-cpp-python` instructions for that wheel, then start the process the same way. The server turns GPU offload on only when that library reports offload support and a GPU is present (`/dev/nvidia0`, `/proc/driver/nvidia/gpus`, or macOS).

Weights are not in this repository. Download them yourself and keep their licenses. See [NOTICE](../NOTICE).

## Start

`SCORER_TOKEN` is required. An empty token rejects every request with HTTP 401, and the process still listens.

GGUF, Fast-DetectGPT one-pass curvature. The same forward pass samples and scores. It does not call a chat-completions URL.

```bash
SCORER_TOKEN=replace-me MODEL_PATH=/path/to/model.gguf python -m scorer.server
```

Mesmer 4B uses that model's document head. `MODEL_PATH` is `mesmertech/mesmer-ai-detector-4b` or a local folder of that repo. The repo id is the default when `MODEL_PATH` is unset and `SCORER_FORWARD=mesmer`. Download `mesmer_detector.py` with the weights. The file is CC BY-NC-SA 4.0.

```bash
pip install -r scorer/requirements-mesmer.txt
hf download mesmertech/mesmer-ai-detector-4b mesmer_detector.py --local-dir /path/to/mesmer
SCORER_FORWARD=mesmer MODEL_PATH=/path/to/mesmer \
  MESMER_DETECTOR=/path/to/mesmer/mesmer_detector.py MESMER_INT8=1 \
  SCORER_TOKEN=replace-me python -m scorer.server
```

Smaug-AI-Text-Detector-E4B labels sentences, then the passage. `MODEL_PATH` is `abacusai/Smaug-AI-Text-Detector-E4B` or a local folder. The repo id is the default when `MODEL_PATH` is unset and `SCORER_FORWARD=smaug`. Startup runs the Python files in that Hugging Face repo (`trust_remote_code`). The weights are Apache License 2.0.

```bash
pip install -r scorer/requirements-smaug.txt
SCORER_FORWARD=smaug SCORER_TOKEN=replace-me python -m scorer.server
```

Startup logs the model file name, worker count, thread count, GPU layer count, and device. It does not log the token. The HTTP access log is off.

If `MODEL_PATH` is empty and `SCORER_FORWARD` is not `mesmer` or `smaug`, the process exits with `MODEL_PATH is not set`.

## HTTP API

`POST /score` with `Authorization: Bearer <SCORER_TOKEN>`.

A single passage:

```bash
curl -sS http://127.0.0.1:8787/score \
  -H "Authorization: Bearer $SCORER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text":"<passage>"}'
```

A page:

```bash
curl -sS http://127.0.0.1:8787/score \
  -H "Authorization: Bearer $SCORER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"texts":["<passage>", "<passage>"]}'
```

One passage returns one JSON object. A list returns a JSON array of those objects, in the same order. There is no other route. `POST` to any other path is HTTP 404 `{"reason": "not found"}`. `GET` is not implemented and returns HTTP 501. There is no health URL. A wrong or missing token is the check that the process is up: it returns HTTP 401 `{"reason": "unauthorized"}` without loading the passage into the model.

| Status | When |
| --- | --- |
| 200 | A score, a list of scores, or `{"reason": "not enough to score"}` with no `ai` |
| 400 | Empty body, a body that is not the expected JSON, or a single passage longer than the loaded context (`{"reason": "passage exceeds context"}`) |
| 401 | Missing token, wrong token, or `SCORER_TOKEN` unset |
| 413 | `Content-Length` over 1 MiB (`{"reason": "body too large"}`) |
| 429 | A ninth request is already waiting on the one request in flight (`{"reason": "busy"}`) |
| 500 | The forward pass raised (`{"reason": "error"}`). The exception text is not returned |

A passage under 60 tokens is not enough to score. The GGUF path counts a BOS token, so the byte-length check uses 60 including that token. A passage that cannot reach 60 tokens is answered before it takes a model worker. Tokenizing one that is still under 60 tokens does not take a worker either. In a list, a passage that is too long for the context is one element of the array, `{"reason": "passage exceeds context"}`, and the HTTP status stays 200.

While a model call runs, the response sends a newline every 15 seconds. JSON ignores that whitespace. A proxy that times out on a silent socket can keep the connection. A proxy that buffers the whole upstream response does not see those newlines. Set that proxy's read timeout to at least 3 minutes.

One request runs at a time. Up to eight more wait. The ninth waiting request is HTTP 429. Passages inside one accepted list still run together, as the backend section describes.

## GGUF curvature

A scored passage returns `{"ai": <0 through 1>, "raw": <curvature>}`. Raw curvature `0` is the detector cut, and that cut is `ai` `0.5`. `ai` is a logistic of the raw curvature, clamped to 0 through 1.

`SCORER_WORKERS` is how many copies load at startup. The default is the CPU count capped at 4, and the cores are split across those copies. When llama.cpp can offload and a GPU is present, the model loads on the GPU (`n_gpu_layers` `-1`) and the default is one copy. `SCORER_GPU_LAYERS` overrides that. `0` keeps the model on CPU, and any other count is passed through. `SCORER_WORKERS` still wins when it is set. `SCORER_GPU_LAYERS` must be a whole number.

One copy runs one forward at a time. With several copies, curvature runs after a copy is released, so the next passage can use that copy during the math. Passages in one list run together, up to that many copies.

## Mesmer 4B

`ai` is `1 - p(human)`. `raw` is `p(ai)`. Passages long enough to score share one batched forward. Shorter passages are left out of that forward.

`MESMER_INT8=1` loads the 8-bit weights. At startup those weights are expanded to bf16 once. The detector otherwise repeats that conversion on every layer of every paragraph. Startup times one page-sized projection at each power-of-two thread count and keeps the fastest. It also times that projection in bf16 and in fp32. A small multiply can look fine in bf16 while the page-shaped projection takes minutes, so the check uses the page shape. When fp32 wins, each linear runs in fp32 and rounds the result back to bf16. The stored weights stay bf16. Free memory for the expansion counts cache the kernel can reclaim. The expanded model uses about as much memory as the bf16 checkpoint. If that does not fit, the 8-bit weights stay as they are.

The pure PyTorch gated-delta recurrence is a Python loop of small triangular solves. On a GPU that loop takes minutes for a page, so it runs on the CPU while the matrix multiplies stay on the GPU. If the GPU has less than 10 GiB free, the whole model stays on the CPU. `fla-core`, when it is installed, keeps its own GPU recurrence. The startup log warns when CUDA is on the pure PyTorch kernels.

`SCORER_WORKERS` does not apply. Extra copies would score one paragraph on fewer cores, and one copy already batches the passages in a request. The log says so when the variable is set.

`MESMER_DEVICE` is `cpu` or `cuda`. `MESMER_DETECTOR` is the path to `mesmer_detector.py` when that file is not on `PYTHONPATH`. `MESMER_TOKENS_PER_BATCH` is passed through to the detector when it is set.

## Smaug

A passage under 50 words is `{"reason": "not enough to score"}` and is not given to the model. That is the model card's own short-text rule, and it is also the 60 token floor.

One window of the model applies a single AI-share prior to every token in it, so a passage the model paints as one unsure label can hide a human stretch. A passage over 100 words whose single segment has confidence under 0.8 is scored again in sentence groups of 50 to 90 words. Those shares are combined by length with the model's document rule: Human at 90% human, AI at 80% generated. A confident passage, or one the model already split into more than one segment, stays one call. Confidence is how sure the model is of that segment's label. A human segment stays human. An `ai_generated` segment with confidence under 0.95 is counted as human. Clear generated text from this model lands near 0.986, and the human dialogue it still calls generated lands from about 0.83 to 0.94.

A scored passage returns `ai`, `raw`, `verdict` (`Human`, `Mixed`, or `AI`), and `share` (`human`, `ai_assisted`, `ai_generated`). `raw` is the generated share. `ai` is that share plus 0.6 times the assisted share, so a passage that is only assisted is `0.6` and the extension shows AI Assisted. A passage that is only generated is `1`. A passage that is only human is `0`. `segments` are the sentence ranges, with `label`, `start`, `end`, and `confidence`. Those offsets count characters in the model's cleaned text: line breaks and repeated spaces become one space, and curly quotes and long dashes become plain ones. They are not positions in the raw passage. A passage that was scored again in pieces has one segment per piece, and those offsets are positions in the passage that was sent. The passage text is not copied into the reply. When the token count reaches the model's `max_tokens` (12,000 on the published checkpoint) the reply also has `"truncated": true`.

One copy scores the passages in a request. The windows of every passage in that request go through one forward, instead of one forward per passage. A passage that has to be split shares a second forward with the other splits. `SMAUG_BATCH` is that window batch. The default is 8. It must be a whole number of at least 1. `SCORER_WORKERS` does not apply.

If the GPU has less than 18 GiB free, the model stays on the CPU. `SMAUG_DEVICE` overrides with `cpu` or `cuda`. On CPU, startup times one page-shaped MLP projection before the weights are read, in bf16 and in fp32, at each thread count, and keeps the fastest pair. The fp32 kernel multiplies in fp32 and keeps the checkpoint weights in bf16. The largest linears keep a resident fp32 copy and release those bf16 pages, so the copy fits beside the embeddings on a 16 GiB machine. Linears that do not fit in that copy reuse a shared cast buffer instead of allocating a new one on every multiply. That is the fast path where bf16 is emulated. bf16 stays when it is already the fast kernel, which is what AMX does. int8 is not used: it scored generated text as human. `SMAUG_COMPUTE=int8` is ignored and the fp32 kernel is used instead. The process logs that warning. Windows of equal length share a forward. Different lengths walk each layer together so they share that layer's fp32 weight instead of casting it again. The layers that reuse keys and values score only the second copy of each window. `SMAUG_COMPUTE` is `bf16` or `fp32` when you want to skip the kernel choice. Any other value stops the process. The thread count is still probed.

## Environment

| Variable | Default | Applies |
| --- | --- | --- |
| `SCORER_TOKEN` | empty, and then every request is 401 | All backends |
| `MODEL_PATH` | Mesmer or Smaug repo id when `SCORER_FORWARD` selects one. Required for a GGUF | All backends |
| `SCORER_FORWARD` | Inferred from the path: `.gguf`, a Smaug `model_type` of `ai_text_detector`, or a Mesmer config that contains `detector` | `llama`, `gguf`, `curvature`, `mesmer`, `smaug` |
| `SCORER_WORKERS` | CPU count capped at 4, or 1 when the GGUF is on GPU | GGUF only. Logged and ignored for Mesmer and Smaug |
| `SCORER_GPU_LAYERS` | `-1` when offload works and a GPU is present, otherwise `0` | GGUF only |
| `MESMER_INT8` | off | `1`, `true`, or `yes` loads 8-bit Mesmer weights |
| `MESMER_DEVICE` | CPU when the GPU has under 10 GiB free | `cpu` or `cuda` |
| `MESMER_DETECTOR` | `mesmer_detector` on `PYTHONPATH` | Path to `mesmer_detector.py` |
| `MESMER_TOKENS_PER_BATCH` | The detector's own default | Passed through when set |
| `SMAUG_DEVICE` | CPU when the GPU has under 18 GiB free | `cpu` or `cuda` |
| `SMAUG_BATCH` | `8` | Window batch. Whole number, at least 1 |
| `SMAUG_COMPUTE` | Probed | `bf16` or `fp32`. `int8` is forced to `fp32` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset, and then nothing is exported | Collector base URL |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | falls back to the endpoint above | Traces only |
| `OTEL_EXPORTER_OTLP_METRICS_ENDPOINT` | falls back to the endpoint above | Metrics only |
| `OTEL_EXPORTER_OTLP_HEADERS` | unset | Collector header list |

`main` sets `OTEL_SERVICE_NAME` to `ai-lens-scorer` after the model path is resolved. A value you exported is replaced.

## OpenTelemetry

The passage text and the bearer token are not written to logs, spans, or metrics. The process still starts and scores when the collector is unset.

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>" \
SCORER_TOKEN=replace-me MODEL_PATH=/path/to/model.gguf \
python -m scorer.server
```

The exporter is OTLP over HTTP. Each `POST /score` is a server span. It continues an incoming `traceparent`. Child spans are `read`, `gate` (time waiting behind another request), and `forward`. A GGUF forward splits into `tokenize`, `eval`, and `curvature`. A pool adds `worker.wait` for a free model copy. Mesmer adds `tokenize` and `predict`. Smaug adds `predict`. Startup exports `model.load`.

Span attributes are the token count, the result (`score`, `not enough to score`, `unauthorized`, `bulk`, or `error`), the `ai` value, the raw curvature, and the model file name. Metrics are `ai_lens_score_requests`, `ai_lens_score_e2e_ms`, `ai_lens_score_forward_ms`, and `ai_lens_score_ai`.

Use the same collector base URL in the extension popup if you want one trace from the page scan through the forward pass.

## Reverse proxy

The newlines that keep a slow score alive are useless if the proxy buffers the response. Turn buffering off, and still give the upstream several minutes.

```nginx
server {
    listen 443 ssl;
    server_name scorer.example;

    # ssl_certificate and ssl_certificate_key go here.

    location /score {
        proxy_pass http://127.0.0.1:8787;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
        client_max_body_size 1m;
    }
}
```

Do not publish port 8787. The token is the only check, and the comparison is a single shared secret on plain HTTP until TLS terminates in front.

## systemd

Run the unit as a user that can read the weight file and cannot read anything else you care about. `Environment=` values are visible to that user.

```ini
[Service]
WorkingDirectory=/opt/ai-lens
Environment=SCORER_TOKEN=replace-me
Environment=MODEL_PATH=/opt/models/model.gguf
Environment=SCORER_GPU_LAYERS=0
ExecStart=/opt/ai-lens/.venv/bin/python -m scorer.server
Restart=on-failure
```

A GGUF load and a Smaug or Mesmer load both happen before the socket accepts connections. The first request does not pay for the weight read. A machine that is still paging the weights in will sit in `model.load`.

## Your LLM, without this scorer

The extension's **Your LLM** mode talks to a chat-completions URL. A local llama.cpp server and Ollama both fit. The model name is optional. llama.cpp's server often accepts an empty model. Ollama requires the name of a model you have pulled.

```text
http://127.0.0.1:8080/v1/chat/completions
```

```text
http://127.0.0.1:11434/v1/chat/completions
```

That server returns a chat completion. It does not return token curvature. Use **Custom Scorer** when you want the program in this repository.

## Tests before you expose it

```bash
python -m unittest discover -s scorer/tests
```

The suite stubs the forward pass. It checks the 60 token floor, the curvature cut at `ai` 0.5, HTTP 401, the 1 MiB cap, and the ninth waiter. It does not time a real GGUF. After the process is up, curl a short line and a passage of a few hundred tokens. The short line returns the reason and no `ai`. The longer one returns `ai` and `raw`. Repeat with the wrong token and expect HTTP 401.
