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
6. Paste a passage and press **Score passage**, or press **Score this page** on an http or https tab.

**Your LLM** is the default. Set the chat-completions URL. Fill in **Model** only when the server requires a name. The extension sends a chat prompt and reads `{"ai": ...}` from the reply. Use this with llama.cpp, Ollama, or any OpenAI-compatible chat-completions URL. The body is `messages`. The system message asks for JSON `{"ai": <number from 0 through 1>}`. The passage is the user message. `model` is included only when that field is non-empty.

**Custom Scorer** is for a program you run. The score comes from token probabilities or a classifier, which a chat call does not return. Set that program's URL. There is no model field. The body is `{ "text": "<passage>" }`. The program returns `ai`, `score`, `probability`, or a chat completion whose content is that JSON. `src/score.js` already accepts those replies. This repository does not ship that program.

Each mode keeps its own URL, model, and token. Switching modes does not clear the other mode. An endpoint saved by an older build loads into **Your LLM**.

The token goes out only as an `Authorization: Bearer` header. The page does not receive the token.

An article yields `p` and `blockquote` text of at least 40 characters. A page with `data-testid="tweetText"` yields those tweets only. Marks are drawn in a node outside the article.

A direct `{ "ai": 0.91 }` body still counts, and so do `score` and `probability`. The usual reply is a chat completion whose message content is that JSON.
