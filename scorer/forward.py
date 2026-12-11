import logging
import os
import queue
import sys
import threading

logger = logging.getLogger("ai-lens-scorer")

import numpy as np

from scorer.spans import span

MIN_SCORE_TOKENS = 60


class ContextTooLong(Exception):
    pass


def token_ceiling(text):
    """Most tokens `text` can be. A token consumes at least one UTF-8 byte."""
    return len(text.encode("utf-8"))


def too_small(text, minimum=MIN_SCORE_TOKENS):
    """True when `text` cannot reach `minimum` tokens, including one BOS token.

    This bound does not ask the model. The GGUF path adds one BOS token, so a
    passage has to clear that extra token as well.
    """
    if not text:
        return True
    return token_ceiling(text) + 1 < minimum


class ForwardResult:
    def __init__(self, token_count, raw, ai=None, extra=None):
        self.token_count = token_count
        self.raw = raw
        self.ai = ai
        # JSON fields the scorer adds beside ai and raw. Smaug puts the verdict here.
        self.extra = extra


def ai_from_mesmer(probs):
    """1 - p(human). probs is (human, ai, ai_edited) from Mesmer's document head."""
    ai = 1.0 - float(probs[0])
    if ai < 0.0:
        return 0.0
    if ai > 1.0:
        return 1.0
    return ai


def should_eval(token_count, n_ctx, minimum=MIN_SCORE_TOKENS):
    if n_ctx and token_count > n_ctx:
        raise ContextTooLong()
    return token_count >= minimum


def resolve_gpu_layers(explicit, supported, present):
    if explicit is not None:
        return explicit
    if supported and present:
        return -1
    return 0


def gpu_offload_supported():
    try:
        from llama_cpp import llama_supports_gpu_offload
    except Exception:
        return False
    try:
        return bool(llama_supports_gpu_offload())
    except Exception:
        return False


def gpu_device_present():
    if os.path.exists("/dev/nvidia0") or os.path.exists("/dev/nvidiactl"):
        return True
    gpus = "/proc/driver/nvidia/gpus"
    if os.path.isdir(gpus):
        try:
            return next(os.scandir(gpus), None) is not None
        except OSError:
            return False
    return sys.platform == "darwin"


class LlamaForward:
    def __init__(self, model_path, n_threads=None, n_gpu_layers=0):
        from llama_cpp import Llama

        self.model_path = model_path
        self.model_name = os.path.basename(model_path)
        kwargs = {"model_path": model_path, "logits_all": True, "verbose": False}
        if n_threads:
            kwargs["n_threads"] = n_threads
            kwargs["n_threads_batch"] = n_threads
        if n_gpu_layers:
            kwargs["n_gpu_layers"] = n_gpu_layers
        self.llm = Llama(**kwargs)
        n_ctx = getattr(self.llm, "n_ctx", None)
        self.n_ctx = n_ctx() if callable(n_ctx) else int(n_ctx or 0)
        self.n_gpu_layers = n_gpu_layers
        self.workers = 1
        self.overlap = True
        self._eval_lock = threading.Lock()
        self._tokenize_lock = threading.Lock()

    def _vocab_lock(self):
        lock = getattr(self, "_tokenize_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._tokenize_lock = lock
        return lock

    def _consider(self, text):
        """Tokenize without the eval lock. A short passage never reaches eval."""
        if too_small(text):
            return ForwardResult(token_ceiling(text), 0.0)
        with span("tokenize") as current:
            with self._vocab_lock():
                tokens = self.llm.tokenize(text.encode("utf-8"), add_bos=True)
            count = len(tokens)
            if current is not None and hasattr(current, "set_attribute"):
                current.set_attribute("token_count", count)
        if not should_eval(count, self.n_ctx):
            return ForwardResult(count, 0.0)
        return tokens, count

    def peek(self, text):
        """ForwardResult when the passage will not be scored. None when it needs eval."""
        considered = self._consider(text)
        if isinstance(considered, ForwardResult):
            return considered
        return None

    def eval_passage(self, text):
        considered = self._consider(text)
        if isinstance(considered, ForwardResult):
            return considered
        tokens, count = considered
        with self._eval_lock:
            return self._eval_tokens(tokens, count)

    def _eval_tokens(self, tokens, count):
        with span("eval", token_count=count):
            self.llm.reset()
            self.llm.eval(tokens)
            used = count - 1
            if used < 1:
                return ForwardResult(count, 0.0)
            scores = self.llm.scores
            logits = np.empty((used, scores.shape[1]), dtype=np.float32)
            np.copyto(logits, scores[:used])
            return logits, tokens[1:], count

    def finish(self, pending):
        from scorer.curvature import curvature_matrix

        logits, labels, count = pending
        with span("curvature", token_count=count):
            raw = curvature_matrix(logits, labels)
        return ForwardResult(count, raw)

    def run(self, text):
        pending = self.eval_passage(text)
        if isinstance(pending, ForwardResult):
            return pending
        return self.finish(pending)


class MesmerForward:
    """Mesmer-4B document head. One Detector batches every passage in a request."""

    def __init__(self, model, int8=False, device=None, tokens_per_batch=None):
        from scorer.mesmer_speed import (
            choose_mesmer_device,
            gpu_free_bytes,
            prepare_mesmer,
        )

        detector_cls, normalize_text = _load_mesmer()
        free = gpu_free_bytes()
        device = choose_mesmer_device(device, free)
        if device == "cpu" and free is not None:
            logger.info("Mesmer stays on CPU; the GPU has %s bytes free", free)
        kwargs = {"int8": int8}
        if device:
            kwargs["device"] = device
        if tokens_per_batch:
            kwargs["tokens_per_batch"] = tokens_per_batch
        self.detector = detector_cls.from_pretrained(model, **kwargs)
        self.threads, self.frozen_linears = prepare_mesmer(self.detector, int8)
        self.compute = getattr(self.detector, "compute", "bf16")
        self.fast_delta = bool(getattr(self.detector, "fast_delta", False))
        self.device = str(getattr(self.detector, "device", ""))
        self.kernels = str(getattr(self.detector, "kernels", ""))
        device_name = str(getattr(self.detector, "device", ""))
        if (
            device_name.startswith("cuda")
            and self.kernels != "fla"
            and not self.fast_delta
        ):
            logger.warning(
                "mesmer CUDA is using the pure PyTorch kernels; install fla-core"
            )
        self._normalize = normalize_text
        self.model_name = (
            os.path.basename(str(model).rstrip("/")) or "mesmer-ai-detector-4b"
        )
        self.workers = 1

    def run(self, text):
        return self.run_many([text])[0]

    def _count(self, text):
        normalized = self._normalize(text)
        return len(self.detector.tok.encode(normalized, add_special_tokens=False).ids)

    def peek(self, text):
        """ForwardResult when the passage will not be scored. None when it needs predict."""
        if too_small(text):
            return ForwardResult(token_ceiling(text), 0.0)
        with span("tokenize") as current:
            count = self._count(text)
            if current is not None and hasattr(current, "set_attribute"):
                current.set_attribute("token_count", count)
        if count < MIN_SCORE_TOKENS:
            return ForwardResult(count, 0.0)
        return None

    def run_many(self, texts):
        with span("tokenize", passage_count=len(texts)) as current:
            counts = []
            keep = []
            for index, text in enumerate(texts):
                if too_small(text):
                    counts.append(token_ceiling(text))
                    continue
                count = self._count(text)
                counts.append(count)
                if count >= MIN_SCORE_TOKENS:
                    keep.append(index)
            if current is not None and hasattr(current, "set_attribute"):
                current.set_attribute("token_count", sum(counts))
        scored = [None] * len(texts)
        if keep:
            with span("predict", passage_count=len(keep)):
                probs = self.detector.predict([texts[index] for index in keep])
            for index, row in zip(keep, probs):
                scored[index] = ForwardResult(
                    counts[index], float(row[1]), ai=ai_from_mesmer(row)
                )
        for index, count in enumerate(counts):
            if scored[index] is None:
                scored[index] = ForwardResult(count, 0.0)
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
        self._members = list(forwards)
        for forward in self._members:
            self._idle.put(forward)
        self.workers = len(self._members)
        self.model_name = self._members[0].model_name
        self.overlap = True

    def _skip(self, text):
        if too_small(text):
            return ForwardResult(token_ceiling(text), 0.0)
        peek = getattr(self._members[0], "peek", None)
        if peek is None:
            return None
        result = peek(text)
        if isinstance(result, ForwardResult) and result.token_count < MIN_SCORE_TOKENS:
            return result
        return None

    def peek(self, text):
        skipped = self._skip(text)
        if skipped is not None:
            return skipped
        return None

    def run(self, text):
        skipped = self._skip(text)
        if skipped is not None:
            return skipped
        with span("worker.wait"):
            forward = self._idle.get()
        try:
            if not hasattr(forward, "eval_passage"):
                return forward.run(text)
            pending = forward.eval_passage(text)
        finally:
            self._idle.put(forward)
        if isinstance(pending, ForwardResult):
            return pending
        return forward.finish(pending)
