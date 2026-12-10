import logging
import os
import queue
import sys
import threading

logger = logging.getLogger("ai-lens-scorer")

import numpy as np

MIN_SCORE_TOKENS = 100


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

    def eval_passage(self, text):
        with self._eval_lock:
            return self._eval_locked(text)

    def _eval_locked(self, text):
        tokens = self.llm.tokenize(text.encode("utf-8"), add_bos=True)
        count = len(tokens)
        if not should_eval(count, self.n_ctx):
            return ForwardResult(count, 0.0)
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
        return ForwardResult(count, curvature_matrix(logits, labels))

    def run(self, text):
        pending = self.eval_passage(text)
        if isinstance(pending, ForwardResult):
            return pending
        return self.finish(pending)


class MesmerForward:
    """Mesmer-4B document head. One Detector batches every passage in a request."""

    def __init__(self, model, int8=False, device=None, tokens_per_batch=None):
        from scorer.mesmer_speed import prepare_mesmer

        detector_cls, normalize_text = _load_mesmer()
        kwargs = {"int8": int8}
        if device:
            kwargs["device"] = device
        if tokens_per_batch:
            kwargs["tokens_per_batch"] = tokens_per_batch
        self.detector = detector_cls.from_pretrained(model, **kwargs)
        self.threads, self.frozen_linears = prepare_mesmer(self.detector, int8)
        self.kernels = str(getattr(self.detector, "kernels", ""))
        device_name = str(getattr(self.detector, "device", ""))
        if device_name.startswith("cuda") and self.kernels != "fla":
            logger.warning("mesmer CUDA is using the pure PyTorch kernels; install fla-core")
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
        scored = [None] * len(texts)
        keep = [index for index, count in enumerate(counts) if count >= MIN_SCORE_TOKENS]
        if keep:
            probs = self.detector.predict([texts[index] for index in keep])
            for index, row in zip(keep, probs):
                scored[index] = ForwardResult(counts[index], float(row[1]), ai=ai_from_mesmer(row))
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
        for forward in forwards:
            self._idle.put(forward)
        self.workers = len(forwards)
        self.model_name = forwards[0].model_name
        self.overlap = True

    def run(self, text):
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
