"""Smaug-AI-Text-Detector-E4B. One Hugging Face model scores every passage in a request.

The model labels each sentence human, AI-assisted, or AI-generated, then gives the
whole passage a verdict. This wrapper turns those shares into the `ai` number the
extension already paints.
"""

import logging
import os
import re

from scorer.forward import MIN_SCORE_TOKENS, ForwardResult, token_ceiling, too_small
from scorer.spans import span

logger = logging.getLogger("ai-lens-scorer")

DEFAULT_MODEL = "abacusai/Smaug-AI-Text-Detector-E4B"
# The model card: under 50 words the label is unreliable and `short` is true.
MIN_WORDS = 50
# One window stamps a single AI-share prior onto every token. Past this length,
# a prior the model is unsure of is scored again in smaller pieces.
SPLIT_PAST_WORDS = 100
SPLIT_CONFIDENCE = 0.8
# Confidence is how sure the model is of that segment's own label.
# Clear generated passages land near 0.986. The human dialogue it still
# labels generated lands from 0.827 to 0.937. Below this, that label is dropped.
GENERATED_KEEP_CONFIDENCE = 0.95
# Each piece stays long enough to score and short of the passage that one
# window flattened. The model's own document rule is 90% human, 80% generated.
CHUNK_WORDS = 90
HUMAN_MIN_FRACTION = 0.90
AI_MIN_FRACTION = 0.80
_SENT_BREAK = re.compile(r"[.!?]+[\"')\]]*")
_ABBREVIATION = re.compile(r"(?:Mr|Mrs|Ms|Dr|St|Jr|Sr)\.$")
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


def _sentence_spans(text):
    spans = []
    start = 0
    for match in _SENT_BREAK.finditer(text):
        end = match.end()
        if _ABBREVIATION.search(text[start:end]):
            continue
        if end > start:
            spans.append((start, end))
        start = end
    if start < len(text):
        spans.append((start, len(text)))
    if not spans:
        return [(0, len(text))]
    return spans


def _absorb_short(text, groups):
    changed = True
    while changed and len(groups) >= 2:
        changed = False
        for index, (start, end) in enumerate(groups):
            if word_count(text[start:end]) >= MIN_WORDS:
                continue
            if index == 0:
                following = groups[1]
                groups = [(start, following[1])] + groups[2:]
            else:
                previous = groups[index - 1]
                groups = groups[: index - 1] + [(previous[0], end)] + groups[index + 1 :]
            changed = True
            break
    return groups


def _split_wide(text, start, end):
    if word_count(text[start:end]) <= CHUNK_WORDS:
        return [(start, end)]
    local = _sentence_spans(text[start:end])
    spans = [(start + left, start + right) for left, right in local]
    if len(spans) < 2:
        return [(start, end)]
    best = None
    for cut in range(len(spans) - 1):
        left_end = spans[cut][1]
        left_words = word_count(text[start:left_end])
        right_words = word_count(text[left_end:end])
        if left_words < MIN_WORDS or right_words < MIN_WORDS:
            continue
        both_fit = left_words <= CHUNK_WORDS and right_words <= CHUNK_WORDS
        candidate = (both_fit, -abs(left_words - right_words), left_end)
        if best is None or candidate > best:
            best = candidate
    if best is None:
        return [(start, end)]
    left_end = best[2]
    return _split_wide(text, start, left_end) + _split_wide(text, left_end, end)


def _chunks(text):
    """Sentence groups of 50 to 100 words. One group when that split does not exist."""
    spans = _sentence_spans(text)
    if len(spans) < 2:
        return [(0, len(text))]
    groups = []
    current = [spans[0]]
    for span_range in spans[1:]:
        start = current[0][0]
        have = word_count(text[start:current[-1][1]])
        proposed = word_count(text[start:span_range[1]])
        if have >= MIN_WORDS and proposed > CHUNK_WORDS:
            groups.append((start, current[-1][1]))
            current = [span_range]
        else:
            current.append(span_range)
    groups.append((current[0][0], current[-1][1]))
    groups = _absorb_short(text, groups)
    balanced = []
    for start, end in groups:
        balanced.extend(_split_wide(text, start, end))
    balanced = _absorb_short(text, balanced)
    if len(balanced) < 2:
        return [(0, len(text))]
    if any(word_count(text[start:end]) < MIN_WORDS for start, end in balanced):
        return [(0, len(text))]
    return balanced


def _one_confidence(result):
    """Confidence when the model painted the passage as a single segment."""
    if not isinstance(result, dict):
        return None
    segments = _segments(result.get("segments"))
    if len(segments) != 1 or "confidence" not in segments[0]:
        return None
    return segments[0]["confidence"]


def _count_weak_generated_as_human(result):
    """A generated label under GENERATED_KEEP_CONFIDENCE is not kept.

    Human and assisted segments stay as they are. The cutoff is on the
    generated label's own confidence, not a comparison with a human score.
    """
    confidence = _one_confidence(result)
    if confidence is None or confidence >= GENERATED_KEEP_CONFIDENCE:
        return result
    segments = _segments(result.get("segments"))
    if not segments or segments[0].get("label") != "ai_generated":
        return result
    segment = {"label": "human", "start": segments[0]["start"], "end": segments[0]["end"]}
    adjusted = dict(result)
    adjusted["verdict"] = "Human"
    adjusted["share"] = {"human": 1.0, "ai_assisted": 0.0, "ai_generated": 0.0}
    adjusted["segments"] = [segment]
    return adjusted


def _should_resplit(text, result):
    if word_count(text) <= SPLIT_PAST_WORDS:
        return False
    confidence = _one_confidence(result)
    if confidence is None or confidence >= SPLIT_CONFIDENCE:
        return False
    return len(_chunks(text)) >= 2


def _majority_label(share):
    if not isinstance(share, dict):
        return "human"
    ranks = (
        ("human", _unit(share.get("human", 0.0))),
        ("ai_assisted", _unit(share.get("ai_assisted", share.get("assisted", 0.0)))),
        ("ai_generated", _unit(share.get("ai_generated", share.get("generated", 0.0)))),
    )
    return max(ranks, key=lambda item: item[1])[0]


def _document_verdict(share):
    if share["human"] >= HUMAN_MIN_FRACTION:
        return "Human"
    if share["ai_generated"] >= AI_MIN_FRACTION:
        return "AI"
    return "Mixed"


def _placed_segments(start, end, text, result):
    piece = text[start:end]
    scored = result.get("text_scored") if isinstance(result, dict) else None
    segments = _segments(result.get("segments"))
    if isinstance(scored, str) and scored == piece and segments:
        placed = []
        for segment in segments:
            item = {
                "label": segment["label"],
                "start": start + segment["start"],
                "end": start + segment["end"],
            }
            if "confidence" in segment:
                item["confidence"] = segment["confidence"]
            if item["end"] > item["start"]:
                placed.append(item)
        if placed:
            return placed
    item = {"label": _majority_label(result.get("share") if isinstance(result, dict) else {}), "start": start, "end": end}
    confidences = [segment["confidence"] for segment in segments if "confidence" in segment]
    if confidences:
        item["confidence"] = sum(confidences) / len(confidences)
    return [item]


def _combine(text, parts):
    total = sum(end - start for start, end, _result in parts)
    if total <= 0:
        return None
    share = {"human": 0.0, "ai_assisted": 0.0, "ai_generated": 0.0}
    tokens = 0
    segments = []
    truncated = False
    for start, end, result in parts:
        weight = (end - start) / total
        part_share = result.get("share") if isinstance(result.get("share"), dict) else {}
        share["human"] += weight * _unit(part_share.get("human", 0.0))
        share["ai_assisted"] += weight * _unit(
            part_share.get("ai_assisted", part_share.get("assisted", 0.0))
        )
        share["ai_generated"] += weight * _unit(
            part_share.get("ai_generated", part_share.get("generated", 0.0))
        )
        try:
            tokens += int(result.get("tokens") or 0)
        except (TypeError, ValueError):
            pass
        if result.get("truncated") is True:
            truncated = True
        segments.extend(_placed_segments(start, end, text, result))
    combined = {
        "verdict": _document_verdict(share),
        "share": share,
        "segments": segments,
        "tokens": tokens,
        "short": False,
    }
    if truncated:
        combined["truncated"] = True
    return combined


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
        if not _unreliable(result) and _should_resplit(text, result):
            parts = []
            for start, end in _chunks(text):
                part = self.model.analyze(text[start:end], self.tokenizer, batch_size=self.batch_size)
                if _unreliable(part):
                    parts = []
                    break
                parts.append((start, end, _count_weak_generated_as_human(part)))
            if len(parts) >= 2:
                combined = _combine(text, parts)
                if combined is not None:
                    result = combined
            else:
                result = _count_weak_generated_as_human(result)
        else:
            result = _count_weak_generated_as_human(result)
        return _scored_result(result)


def _scored_result(result):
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
