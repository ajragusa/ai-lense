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

The service worker sends `POST` with a JSON body `{ "text": "..." }`. The token goes out only as an `Authorization: Bearer` header. The page does not receive the token.

An article yields `p` and `blockquote` text of at least 40 characters. A page with `data-testid="tweetText"` yields those tweets only. Marks are drawn in a node outside the article.

The endpoint can answer with `{ "ai": 0.91 }`, `{ "score": 0.5 }`, `{ "probability": "0.25" }`, or a chat completion whose message content is that JSON.
