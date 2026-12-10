"""Smaug-AI-Text-Detector-E4B. One Hugging Face model scores every passage in a request.

The model labels each sentence human, AI-assisted, or AI-generated, then gives the
whole passage a verdict. This wrapper turns those shares into the `ai` number the
extension already paints.
"""

import logging
import os

from scorer.forward import MIN_SCORE_TOKENS, ForwardResult, token_ceiling, too_small
from scorer.spans import span

logger = logging.getLogger("ai-lens-scorer")

DEFAULT_MODEL = "abacusai/Smaug-AI-Text-Detector-E4B"
# The model card: under 50 words the label is unreliable and `short` is true.
MIN_WORDS = 50
# Middle of the band the extension paints as AI Assisted (above 0.5 and under 0.7).
# A passage that is only assisted lands here. Generated still counts in full.
ASSISTED_WEIGHT = 0.6
# The bf16 checkpoint is about 15 GiB. Leave room for the window activations.
GPU_FREE_FOR_SMAUG = 18 * 1024**3


def word_count(text):
    if not isinstance(text, str) or not text:
        return 0
    return len(text.split())


def _unit(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number < 0.0:
        return 0.0
    if number > 1.0:
        return 1.0
    return number


def ai_from_smaug(share):
    """Generated share plus assisted share at the AI Assisted mark.

    Human is 0. A passage that is only assisted is 0.6, which the extension
    shows as AI Assisted. A passage that is only generated is 1.
    """
    if not isinstance(share, dict):
        return 0.0
    generated = _unit(share.get("ai_generated", share.get("generated", 0.0)))
    assisted = _unit(share.get("ai_assisted", share.get("assisted", 0.0)))
    ai = generated + ASSISTED_WEIGHT * assisted
    if ai < 0.0:
        return 0.0
    if ai > 1.0:
        return 1.0
    return ai


def choose_smaug_device(requested, free_bytes, need=GPU_FREE_FOR_SMAUG):
    """A requested device wins. Otherwise a crowded or missing GPU stays on CPU."""
    if requested:
        return requested
    if free_bytes is not None and free_bytes >= need:
        return "cuda"
    return "cpu"


def _short_count(text):
    count = token_ceiling(text) if too_small(text) else word_count(text)
    if count >= MIN_SCORE_TOKENS:
        return MIN_SCORE_TOKENS - 1
    return count


def _segments(raw):
    cleaned = []
    for segment in raw or []:
        if not isinstance(segment, dict):
            continue
        label = segment.get("label")
        start = segment.get("start")
        end = segment.get("end")
        if not isinstance(label, str) or isinstance(start, bool) or isinstance(end, bool):
            continue
        if not isinstance(start, int) or not isinstance(end, int) or end <= start:
            continue
        item = {"label": label, "start": start, "end": end}
        confidence = segment.get("confidence")
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
            item["confidence"] = float(confidence)
        cleaned.append(item)
    return cleaned


def _fields(result):
    share = result.get("share") if isinstance(result, dict) else None
    if not isinstance(share, dict):
        share = {}
    fields = {
        "verdict": result.get("verdict") if isinstance(result.get("verdict"), str) else None,
        "share": {
            "human": _unit(share.get("human", 0.0)),
            "ai_assisted": _unit(share.get("ai_assisted", share.get("assisted", 0.0))),
            "ai_generated": _unit(share.get("ai_generated", share.get("generated", 0.0))),
        },
    }
    segments = _segments(result.get("segments"))
    if segments:
        fields["segments"] = segments
    if result.get("truncated") is True:
        fields["truncated"] = True
    return {key: value for key, value in fields.items() if value is not None}


def _has_share(result):
    share = result.get("share")
    if not isinstance(share, dict):
        return False
    return any(key in share for key in ("human", "ai_assisted", "assisted", "ai_generated", "generated"))


def _unreliable(result):
    if not isinstance(result, dict):
        return True
    if result.get("error") or result.get("short"):
        return True
    return not _has_share(result)


class SmaugForward:
    """Calls `model.analyze` once per passage. Windows are batched inside that call."""

    def __init__(self, model, device=None, batch_size=8):
        from scorer.mesmer_speed import configure_threads, gpu_free_bytes

        self.threads = configure_threads()
        requested = (device or "").strip() or None
        chosen = choose_smaug_device(requested, gpu_free_bytes())
        self.tokenizer, self.model = _load_smaug(model, chosen)
        self.device = str(next(self.model.parameters()).device)
        self.batch_size = batch_size
        self.compute = "bf16"
        self.model_name = os.path.basename(str(model).rstrip("/")) or "Smaug-AI-Text-Detector-E4B"
        self.workers = 1
        if chosen == "cpu" and requested is None:
            logger.info("Smaug stays on CPU; the GPU is missing or has under 18 GiB free")

    def run(self, text):
        return self.run_many([text])[0]

    def peek(self, text):
        """ForwardResult when the passage is too short to score. None when it needs analyze."""
        if too_small(text) or word_count(text) < MIN_WORDS:
            return ForwardResult(_short_count(text), 0.0)
        return None

    def run_many(self, texts):
        scored = [None] * len(texts)
        keep = []
        for index, text in enumerate(texts):
            early = self.peek(text)
            if early is not None:
                scored[index] = early
            else:
                keep.append(index)
        if not keep:
            return scored
        with span("predict", passage_count=len(keep)) as current:
            total = 0
            for index in keep:
                scored[index] = self._analyze(texts[index])
                total += scored[index].token_count
            if current is not None and hasattr(current, "set_attribute"):
                current.set_attribute("token_count", total)
        return scored

    def _analyze(self, text):
        result = self.model.analyze(text, self.tokenizer, batch_size=self.batch_size)
        if _unreliable(result):
            try:
                tokens = int(result.get("tokens") or 0) if isinstance(result, dict) else 0
            except (TypeError, ValueError):
                tokens = 0
            if tokens >= MIN_SCORE_TOKENS or tokens < 0:
                tokens = MIN_SCORE_TOKENS - 1
            return ForwardResult(tokens, 0.0)
        share = result.get("share") if isinstance(result.get("share"), dict) else {}
        try:
            tokens = int(result.get("tokens") or 0)
        except (TypeError, ValueError):
            tokens = 0
        if tokens < MIN_SCORE_TOKENS:
            tokens = MIN_SCORE_TOKENS
        raw = _unit(share.get("ai_generated", share.get("generated", 0.0)))
        return ForwardResult(tokens, raw, ai=ai_from_smaug(share), extra=_fields(result))


def _load_smaug(model_id, device):
    from transformers import AutoModel, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_id, trust_remote_code=True)
    model = _from_pretrained(AutoModel, model_id).to(device).eval()
    if tokenizer.pad_token_id is None and tokenizer.eos_token_id is not None:
        tokenizer.pad_token = tokenizer.eos_token
    return tokenizer, model


def _from_pretrained(auto_model, model_id):
    # Strings, so picking a dtype does not import torch. Transformers maps them.
    options = (
        {"dtype": "bfloat16", "low_cpu_mem_usage": True},
        {"torch_dtype": "bfloat16", "low_cpu_mem_usage": True},
        {"dtype": "bfloat16"},
        {"torch_dtype": "bfloat16"},
        {},
    )
    last = None
    for extra in options:
        try:
            return auto_model.from_pretrained(model_id, trust_remote_code=True, **extra)
        except TypeError as exc:
            message = str(exc).lower()
            if "unexpected keyword" not in message and "unrecognized" not in message:
                raise
            last = exc
    raise last
