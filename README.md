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
5. Set the endpoint URL and, if the endpoint needs one, a bearer token.
6. Paste a passage and press **Score passage**, or press **Score this page** on an http or https tab.

Set **Endpoint** to a chat-completions URL, such as `http://127.0.0.1:8080/v1/chat/completions`. **Model** is optional. Fill it in when the server requires a model name. The token goes out only as an `Authorization: Bearer` header. The page does not receive the token.

The service worker sends a chat request. The system message asks for JSON `{"ai": <number from 0 through 1>}`, and the passage is the user message. The extension reads that number from the reply.

## Hosted scorer

`scorer/` is a separate program. The extension does not import it. It loads one GGUF and scores a passage with the Fast-DetectGPT one-pass curvature. The same forward pass samples and scores. It does not call a chat-completions URL.

```bash
pip install -r scorer/requirements.txt
SCORER_TOKEN=replace-me MODEL_PATH=/path/to/model.gguf python -m scorer.server
```

The process listens on port `8787`. Put HTTPS in front of it.

`POST /score` with `{"text": "<passage>"}` and `Authorization: Bearer <token>`. `SCORER_TOKEN` is the shared secret. A missing or wrong token is HTTP 401. A passage under 100 tokens returns `200` with `{"reason": "not enough to score"}` and no `ai`. A longer passage returns `200` with `{"ai": <number from 0 through 1>, "raw": <curvature>}`. Raw curvature `0` is the detector cut, and that cut is `ai` `0.5`. A body over 64 KiB is HTTP 413. A passage longer than the loaded context is HTTP 400. One forward pass runs at a time. A ninth request waiting on that pass is HTTP 429.

The passage text and the bearer token are not written to logs, spans, or metrics. `OTEL_SERVICE_NAME` is `ai-lens-scorer`. Set `OTEL_EXPORTER_OTLP_ENDPOINT` to export. The process still starts and scores when that variable is unset. Each `POST /score` is a span with a child span around the forward pass.

```bash
python -m unittest discover -s scorer/tests
```

An article yields `p` and `blockquote` text of at least 40 characters. A page with `data-testid="tweetText"` yields those tweets only. Marks are drawn in a node outside the article.

A direct `{ "ai": 0.91 }` body still counts, and so do `score` and `probability`. The usual reply is a chat completion whose message content is that JSON.
