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

An article yields `p` and `blockquote` text of at least 40 characters. A page with `data-testid="tweetText"` yields those tweets only. Marks are drawn in a node outside the article.

A direct `{ "ai": 0.91 }` body still counts, and so do `score` and `probability`. The usual reply is a chat completion whose message content is that JSON.
