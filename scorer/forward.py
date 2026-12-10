import os
import queue


class ContextTooLong(Exception):
    pass


class ForwardResult:
    def __init__(self, token_count, raw, ai=None):
        self.token_count = token_count
        self.raw = raw
        self.ai = ai


def ai_from_mesmer(probs):
    """1 - p(human). probs is (human, ai, ai_edited) from Mesmer's document head."""
    ai = 1.0 - float(probs[0])
    if ai < 0.0:
        return 0.0
    if ai > 1.0:
        return 1.0
    return ai


class LlamaForward:
    def __init__(self, model_path, n_threads=None):
        from llama_cpp import Llama

        self.model_path = model_path
        self.model_name = os.path.basename(model_path)
        kwargs = {"model_path": model_path, "logits_all": True, "verbose": False}
        if n_threads:
            kwargs["n_threads"] = n_threads
            kwargs["n_threads_batch"] = n_threads
        self.llm = Llama(**kwargs)
        n_ctx = getattr(self.llm, "n_ctx", None)
        self.n_ctx = n_ctx() if callable(n_ctx) else int(n_ctx or 0)
        self.workers = 1

    def run(self, text):
        from scorer.curvature import curvature_matrix

        tokens = self.llm.tokenize(text.encode("utf-8"), add_bos=True)
        if self.n_ctx and len(tokens) > self.n_ctx:
            raise ContextTooLong()
        self.llm.reset()
        self.llm.eval(tokens)
        if len(tokens) < 2:
            return ForwardResult(len(tokens), 0.0)
        logits = self.llm.scores[: len(tokens) - 1]
        raw = curvature_matrix(logits, tokens[1:])
        return ForwardResult(len(tokens), raw)


class MesmerForward:
    """Mesmer-4B document head. One Detector batches every passage in a request."""

    def __init__(self, model, int8=False, device=None, tokens_per_batch=None):
        detector_cls, normalize_text = _load_mesmer()
        kwargs = {"int8": int8}
        if device:
            kwargs["device"] = device
        if tokens_per_batch:
            kwargs["tokens_per_batch"] = tokens_per_batch
        self.detector = detector_cls.from_pretrained(model, **kwargs)
        self._normalize = normalize_text
        self.model_name = os.path.basename(str(model).rstrip("/")) or "mesmer-ai-detector-4b"
        self.workers = 1

    def run(self, text):
        return self.run_many([text])[0]

    def run_many(self, texts):
        counts = []
        for text in texts:
            normalized = self._normalize(text)
            counts.append(len(self.detector.tok.encode(normalized, add_special_tokens=False).ids))
        probs = self.detector.predict(list(texts))
        scored = []
        for count, row in zip(counts, probs):
            scored.append(ForwardResult(count, float(row[1]), ai=ai_from_mesmer(row)))
        return scored


def _load_mesmer():
    import importlib.util

    path = os.environ.get("MESMER_DETECTOR", "").strip()
    if path:
        spec = importlib.util.spec_from_file_location("mesmer_detector", path)
        if spec is None or spec.loader is None:
            raise SystemExit("MESMER_DETECTOR is not a Python file")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.Detector, module.normalize_text
    from mesmer_detector import Detector, normalize_text

    return Detector, normalize_text


class ForwardPool:
    def __init__(self, forwards):
        self._idle = queue.Queue()
        for forward in forwards:
            self._idle.put(forward)
        self.workers = len(forwards)
        self.model_name = forwards[0].model_name

    def run(self, text):
        forward = self._idle.get()
        try:
            return forward.run(text)
        finally:
            self._idle.put(forward)
