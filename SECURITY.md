# Security

Copyright Andrew Ragusa 2027.

AI Lens sends the text of a page to an endpoint you configure, and the scorer accepts that text from anyone who has the bearer token. Treat both as private.

## Reporting

Open a private report with the maintainer rather than a public issue when the report includes a token, a passage from a page you scored, or a way to reach the scorer without the token. Do not paste live tokens into issues, traces, or pull requests.

## What stays on your machine

- The bearer token and the collector headers are stored in `chrome.storage.local`. The page does not receive them. They leave the browser only as an `Authorization` header, or as the collector headers you typed, and only to the URL saved for that purpose.
- The scorer does not write the passage or the bearer token to its log, its spans, or its metrics. The HTTP access log is disabled. A forward failure is logged as `forward failed` with no exception text.
- Span attributes drop passage text, prompts, and anything that contains `Bearer `.
- Hidden text is not scored. A `display: none` block, a `hidden` element, and a password field stay on the page.

## What you must configure

- `SCORER_TOKEN` is required. An empty token rejects every `POST /score` with HTTP 401. The process still listens.
- The process listens on `127.0.0.1` port `8787` unless `SCORER_HOST` and `SCORER_PORT` say otherwise. It speaks plain HTTP. There is no TLS in this process. Terminate HTTPS in front of it before any client other than localhost can reach it. `SCORER_HOST=0.0.0.0` is the setting that opens the port on every interface.
- A request that is rejected before it is scored still has its body read, or the connection is closed. Leftover bytes are not parsed as another request.
- The token is a single shared secret compared as the exact header `Authorization: Bearer <token>`. It is not a per-user account.
- Smaug runs the published checkpoint's own code for `abacusai/Smaug-AI-Text-Detector-E4B`, and it runs code in a model directory that is already on disk. Any other Hugging Face repo needs `SCORER_TRUST_REMOTE_CODE=1`. `SCORER_REVISION` pins the snapshot. Review that code before you set the flag.

Deployment steps are in [docs/deployment.md](docs/deployment.md).
