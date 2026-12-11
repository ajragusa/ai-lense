# AGENTS.md

Copyright Andrew Ragusa 2027. MIT License. See [LICENSE](LICENSE).

AI Lens is a Chrome extension plus a separate Python scorer. The extension does not import `scorer/`. The scorer does not import `src/`.

## Layout

- `src/` and `manifest.json` are the unpacked extension.
- `scorer/` is `python -m scorer.server`. It listens on `127.0.0.1:8787` unless `SCORER_HOST` and `SCORER_PORT` say otherwise.
- `test/` is the Node suite. `scorer/tests/` is the Python suite.
- [README.md](README.md) is the extension guide. [docs/deployment.md](docs/deployment.md) is how each model is deployed.
- [docs/plan.md](docs/plan.md) is a historical checklist. The running limits are in the deployment guide.

## Checks

Python is formatted with Black 25.1.0, line length 88, configured in [pyproject.toml](pyproject.toml). Format before committing Python:

```bash
pip install -r scorer/requirements-dev.txt
black scorer
```

JavaScript is not run through Black. Leave its style alone unless you are editing that file for a behavior change.

```bash
npm ci
npm test
pip install -r scorer/requirements.txt -r scorer/requirements-dev.txt
black --check scorer
python -m unittest discover -s scorer/tests
```

The Python suite stubs the forward pass and does not download a model. Tests that need PyTorch skip when `torch` is not installed. A failed score stays `unavailable`. It does not become a human score of 0. The bearer token is sent only as an `Authorization` header.

## GitHub Actions

Workflows live in `.github/workflows/` and run on GitHub.com, in [ajragusa/ai-lense](https://github.com/ajragusa/ai-lense).

- `ci.yml` runs on pushes to `main` and on pull requests. One job runs `npm test`. The other runs `black --check scorer` and the Python unit tests.
- `release.yml` runs on a `v*` tag. It zips `manifest.json` and `src/` and publishes that zip on the GitHub release. It does not submit the extension to the Chrome Web Store and it does not deploy the scorer.

This workspace's git remote is Origin. Pushing here does not by itself update GitHub.com.

## Leave out of commits

- Model weights, `mesmer_detector.py`, and GGUF files.
- Tokens, collector headers, and passage text from a real page.
- `.audit/`, `.venv/`, and `node_modules/`.
