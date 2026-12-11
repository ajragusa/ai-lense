# Contributing

Copyright Andrew Ragusa 2027. Contributions are accepted under the MIT License in [LICENSE](LICENSE).

## Tests

From the repository root:

```bash
npm install
npm test
python -m unittest discover -s scorer/tests
```

`npm test` runs `node --test`. The Python suite stubs the forward pass. It does not download a model.

## What to leave out

- Model weights, `mesmer_detector.py`, and GGUF files.
- Tokens, collector headers, and passage text from a real page.
- The `.audit/` directory. It is local notes and is gitignored.

## Behavior the tests lock in

A failed score stays `unavailable`. It does not become a human score of `0`. A passage under the minimum length stays `{"reason": "not enough to score"}` and has no `ai`. The bearer token is sent only as an `Authorization` header.

The extension and the scorer are separate programs. A change to one should not import the other.
