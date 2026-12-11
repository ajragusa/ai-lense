"""Smaug-AI-Text-Detector-E4B. One Hugging Face model scores every passage in a request.

The model labels each sentence human, AI-assisted, or AI-generated, then gives the
whole passage a verdict. This wrapper turns those shares into the `ai` number the
extension already paints.
"""

import logging
import os
import re
import time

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
# One Gemma MLP projection at a page window. bf16 wins on AMX; a CPU without it may not.
COMPUTE_M, COMPUTE_K, COMPUTE_N = 1024, 2560, 10240
# Switch off bf16 only when another kernel is clearly faster.
COMPUTE_GAIN = 1.25
# SMAUG_COMPUTE=int8 is ignored. Dynamic int8 washed a confident AI passage
# out to human, so that setting loads the fp32 kernel instead.
COMPUTE_KINDS = ("bf16", "fp32", "int8")
PROBE_KINDS = ("bf16", "fp32")


def word_count(text):
    if not isinstance(text, str) or not text:
        return 0
    return len(text.split())


def _number(value):
    """A real number from a Python or numpy value. None when it is not one."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _index(value):
    """A character offset. Numpy ints count; a fractional value does not."""
    number = _number(value)
    if number is None:
        return None
    index = int(number)
    if index != number:
        return None
    return index


def _unit(value):
    number = _number(value)
    if number is None:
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
        if not isinstance(label, str):
            continue
        start = _index(segment.get("start"))
        end = _index(segment.get("end"))
        if start is None or end is None or end <= start:
            continue
        item = {"label": label, "start": start, "end": end}
        confidence = _number(segment.get("confidence"))
        if confidence is not None:
            item["confidence"] = confidence
        cleaned.append(item)
    return cleaned


def _passage_confidence(segments):
    """Length-weighted mean of the segment confidences. None when none are set."""
    weighted = 0.0
    total = 0
    for segment in segments:
        if "confidence" not in segment:
            continue
        length = segment["end"] - segment["start"]
        if length <= 0:
            continue
        weighted += length * _unit(segment["confidence"])
        total += length
    if total == 0:
        return None
    return round(weighted / total, 3)


def _fields(result):
    share = result.get("share") if isinstance(result, dict) else None
    if not isinstance(share, dict):
        share = {}
    fields = {
        "verdict": (
            result.get("verdict") if isinstance(result.get("verdict"), str) else None
        ),
        "share": {
            "human": _unit(share.get("human", 0.0)),
            "ai_assisted": _unit(share.get("ai_assisted", share.get("assisted", 0.0))),
            "ai_generated": _unit(
                share.get("ai_generated", share.get("generated", 0.0))
            ),
        },
    }
    segments = _segments(result.get("segments"))
    if segments:
        fields["segments"] = segments
    confidence = _passage_confidence(segments) if segments else None
    if confidence is None:
        direct = _number(result.get("confidence") if isinstance(result, dict) else None)
        if direct is not None:
            confidence = round(_unit(direct), 3)
    if confidence is not None:
        fields["confidence"] = confidence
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
                groups = (
                    groups[: index - 1] + [(previous[0], end)] + groups[index + 1 :]
                )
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
    """Sentence groups of 50 to 90 words. One group when that split does not exist."""
    spans = _sentence_spans(text)
    if len(spans) < 2:
        return [(0, len(text))]
    groups = []
    current = [spans[0]]
    for span_range in spans[1:]:
        start = current[0][0]
        have = word_count(text[start : current[-1][1]])
        proposed = word_count(text[start : span_range[1]])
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
    That confidence stays on the human segment so the chip can name it.
    """
    confidence = _one_confidence(result)
    if confidence is None or confidence >= GENERATED_KEEP_CONFIDENCE:
        return result
    segments = _segments(result.get("segments"))
    if not segments or segments[0].get("label") != "ai_generated":
        return result
    kept = round(float(confidence), 3)
    segment = {
        "label": "human",
        "start": segments[0]["start"],
        "end": segments[0]["end"],
        "confidence": kept,
    }
    adjusted = dict(result)
    adjusted["verdict"] = "Human"
    adjusted["confidence"] = kept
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
    item = {
        "label": _majority_label(
            result.get("share") if isinstance(result, dict) else {}
        ),
        "start": start,
        "end": end,
    }
    confidences = [
        segment["confidence"] for segment in segments if "confidence" in segment
    ]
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
        part_share = (
            result.get("share") if isinstance(result.get("share"), dict) else {}
        )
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
    return any(
        key in share
        for key in ("human", "ai_assisted", "assisted", "ai_generated", "generated")
    )


def _unreliable(result):
    if not isinstance(result, dict):
        return True
    if result.get("error") or result.get("short"):
        return True
    return not _has_share(result)


class SmaugForward:
    """Scores every passage in one request together. Their windows share one forward."""

    def __init__(self, model, device=None, batch_size=8):
        from scorer.mesmer_speed import configure_threads, gpu_free_bytes

        self.threads = configure_threads()
        requested = (device or "").strip() or None
        chosen = choose_smaug_device(requested, gpu_free_bytes())
        self.tokenizer, self.model = _load_smaug(model, chosen)
        self.device = str(next(self.model.parameters()).device)
        self.batch_size = batch_size
        self.compute = getattr(self.model, "smaug_compute", "bf16")
        self.model_name = (
            os.path.basename(str(model).rstrip("/")) or "Smaug-AI-Text-Detector-E4B"
        )
        self.workers = 1
        if chosen == "cpu" and requested is None:
            logger.info(
                "Smaug stays on CPU; the GPU is missing or has under 18 GiB free"
            )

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
            if _can_batch(self.model):
                self._score_kept(texts, keep, scored)
            else:
                for index in keep:
                    scored[index] = self._analyze(texts[index])
            for index in keep:
                total += scored[index].token_count
            if current is not None and hasattr(current, "set_attribute"):
                current.set_attribute("token_count", total)
        return scored

    def _analyze(self, text):
        result = self.model.analyze(text, self.tokenizer, batch_size=self.batch_size)
        if not _unreliable(result) and _should_resplit(text, result):
            parts = []
            for start, end in _chunks(text):
                part = self.model.analyze(
                    text[start:end], self.tokenizer, batch_size=self.batch_size
                )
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

    def _score_kept(self, texts, keep, scored):
        """One window batch for the page, then one more if any passage has to be split."""
        first = _analyze_many(
            self.model,
            self.tokenizer,
            [texts[index] for index in keep],
            self.batch_size,
        )
        resplit = []
        for index, result in zip(keep, first):
            if not _unreliable(result) and _should_resplit(texts[index], result):
                resplit.append((index, result))
            else:
                scored[index] = _scored_result(_count_weak_generated_as_human(result))
        pieces = []
        owners = []
        for index, original in resplit:
            text = texts[index]
            chunks = _chunks(text)
            if len(chunks) < 2:
                scored[index] = _scored_result(_count_weak_generated_as_human(original))
                continue
            for start, end in chunks:
                pieces.append(text[start:end])
                owners.append((index, start, end))
        if not pieces:
            return
        parts = _analyze_many(self.model, self.tokenizer, pieces, self.batch_size)
        grouped = {}
        for (index, start, end), part in zip(owners, parts):
            bucket = grouped.setdefault(index, [])
            bucket.append((start, end, _count_weak_generated_as_human(part)))
        originals = dict(resplit)
        for index, bucket in grouped.items():
            if any(_unreliable(part) for _start, _end, part in bucket):
                scored[index] = _scored_result(
                    _count_weak_generated_as_human(originals[index])
                )
                continue
            combined = _combine(texts[index], bucket)
            scored[index] = _scored_result(
                combined if combined is not None else originals[index]
            )


def _can_batch(model):
    """The published detector exposes window geometry. Test doubles do not."""
    config = getattr(model, "config", None)
    if (
        config is None
        or not hasattr(config, "window_tokens")
        or not hasattr(config, "scoring_params")
    ):
        return False
    analyze = getattr(model, "analyze", None)
    glob = getattr(analyze, "__globals__", None)
    if not isinstance(glob, dict) and hasattr(analyze, "__func__"):
        glob = getattr(analyze.__func__, "__globals__", None)
    if not isinstance(glob, dict):
        return False
    return all(
        name in glob for name in ("norm_text", "decode_prepared", "prepare", "LABELS")
    )


def _window_units(token_ids, step, stride):
    body = token_ids[1:]
    count = len(body)
    if count == 0:
        return []
    if count <= step:
        starts = [0]
    else:
        starts = list(range(0, count - step, stride)) + [count - step]
    return [(start, token_ids[:1] + body[start : start + step]) for start in starts]


def _tail_attention_masks(encoder, tokens, padding):
    """Explicit causal masks so the KV-shared layers can drop the first copy.

    SDPA leaves the mask empty when every token is real, and then refuses the
    tail cut: a bare causal flag would no longer line up once those query
    positions are gone. The same masks, written out, keep the cut and match a
    full forward.
    """
    import torch

    try:
        from transformers.masking_utils import (
            create_causal_mask,
            create_sliding_window_causal_mask,
        )
    except Exception:
        return padding
    weight = getattr(getattr(encoder, "embed_tokens", None), "weight", None)
    config = getattr(encoder, "config", None)
    if weight is None or config is None:
        return padding
    dummy = torch.empty(
        tokens.shape[0], tokens.shape[1], 1, dtype=weight.dtype, device=tokens.device
    )
    kwargs = {
        "config": config,
        "inputs_embeds": dummy,
        "attention_mask": padding,
        "cache": None,
        "allow_is_causal_skip": False,
    }
    try:
        masks = {
            "full_attention": create_causal_mask(**kwargs),
            "sliding_attention": create_sliding_window_causal_mask(**kwargs),
        }
    except Exception:
        return padding
    if any(not isinstance(mask, torch.Tensor) for mask in masks.values()):
        return padding
    return masks


def _encoder_hiddens(encoder, prepared):
    """Run every length through one layer before the next.

    A separate forward per length casts each uncached weight again. Stepping
    the lengths together keeps that cast in the two shape slots for the whole
    request. The layer modules are the model's own, including the KV-shared
    tail cut.
    """
    import torch
    from transformers.cache_utils import KVSharingDict

    if not hasattr(encoder, "layers") or not hasattr(
        encoder, "first_kv_shared_layer_idx"
    ):
        return None
    states = []
    for tokens, masks, tail in prepared:
        if not isinstance(masks, dict):
            return None
        inputs_embeds = encoder.embed_tokens(tokens)
        per_layer_inputs = None
        if getattr(encoder, "hidden_size_per_layer_input", None):
            per_layer_inputs = encoder.get_per_layer_inputs(tokens, inputs_embeds)
            per_layer_inputs = encoder.project_per_layer_inputs(
                inputs_embeds, per_layer_inputs
            )
        position_ids = torch.arange(
            inputs_embeds.shape[1], device=inputs_embeds.device
        ).unsqueeze(0)
        position_embeddings = {
            layer_type: encoder.rotary_emb(inputs_embeds, position_ids, layer_type)
            for layer_type in encoder.unique_layer_types
        }
        states.append(
            {
                "hidden": inputs_embeds,
                "per_layer_inputs": per_layer_inputs,
                "position_ids": position_ids,
                "position_embeddings": position_embeddings,
                "masks": masks,
                "tail": int(tail),
                "shared": KVSharingDict(None),
            }
        )
    if not states:
        return []
    for index, layer in enumerate(encoder.layers[: encoder.config.num_hidden_layers]):
        layer_type = encoder.config.layer_types[index]
        for state in states:
            if index == encoder.first_kv_shared_layer_idx:
                hidden, per_layer_inputs, position_embeddings, masks = (
                    encoder._maybe_slice_kv_shared_inputs(
                        state["hidden"],
                        state["per_layer_inputs"],
                        state["position_embeddings"],
                        state["masks"],
                        state["tail"],
                        cache=None,
                    )
                )
                state["hidden"] = hidden
                state["per_layer_inputs"] = per_layer_inputs
                state["position_embeddings"] = position_embeddings
                state["masks"] = masks
            per_layer_input = None
            if state["per_layer_inputs"] is not None:
                per_layer_input = state["per_layer_inputs"][:, :, index, :]
            state["hidden"] = layer(
                state["hidden"],
                per_layer_input,
                shared_kv_states=state["shared"],
                position_embeddings=state["position_embeddings"][layer_type],
                attention_mask=state["masks"][layer_type],
                position_ids=state["position_ids"],
                cache=None,
            )
    return [encoder.norm(state["hidden"]) for state in states]


def _forward_length_groups(model, sequence_groups, device, phi):
    """Score every equal-length window batch, sharing one layer walk."""
    import torch

    encoder = getattr(model, "encoder", None)
    token_head = getattr(model, "token_head", None)
    window_head = getattr(model, "window_head", None)
    threads = getattr(model, "smaug_threads", None)
    if threads:
        torch.set_num_threads(int(threads))
    prepared = []
    tails = []
    for sequences in sequence_groups:
        tokens = torch.tensor(sequences, dtype=torch.long, device=device)
        masks = _tail_attention_masks(encoder, tokens, torch.ones_like(tokens))
        tail = max(1, (tokens.shape[1] - 1) // 2)
        prepared.append((tokens, masks, tail))
        tails.append(tail)
    with torch.inference_mode():
        hiddens = None
        if (
            encoder is not None
            and isinstance(token_head, torch.nn.Linear)
            and isinstance(window_head, torch.nn.Linear)
        ):
            hiddens = _encoder_hiddens(encoder, prepared)
        if hiddens is None:
            return [
                _forward_windows(model, sequences, device, phi)
                for sequences in sequence_groups
            ]
        scored = []
        for hidden, tail in zip(hiddens, tails):
            if hidden.shape[1] != tail:
                hidden = hidden[:, -tail:]
            hidden = hidden.float()
            token_logits = token_head(hidden)
            window_logits = window_head(hidden[:, -1])
            probs = torch.softmax(token_logits.float(), -1).cpu().numpy()
            window_probs = torch.softmax(window_logits.float(), -1)
            prior = window_probs @ phi.to(window_probs.device)
            prior = (prior / prior.sum(1, keepdim=True)).cpu().numpy()
            scored.append((probs, prior))
    return scored


def _forward_windows(model, sequences, device, phi):
    """One equal-length batch of doubled windows. The KV-shared layers score only the second copy."""
    import torch

    tokens = torch.tensor(sequences, dtype=torch.long, device=device)
    mask = torch.ones_like(tokens)
    threads = getattr(model, "smaug_threads", None)
    if threads:
        torch.set_num_threads(int(threads))
    encoder = getattr(model, "encoder", None)
    token_head = getattr(model, "token_head", None)
    window_head = getattr(model, "window_head", None)
    with torch.inference_mode():
        if (
            encoder is not None
            and isinstance(token_head, torch.nn.Linear)
            and isinstance(window_head, torch.nn.Linear)
        ):
            tail = max(1, (tokens.shape[1] - 1) // 2)
            hidden = encoder(
                input_ids=tokens,
                attention_mask=_tail_attention_masks(encoder, tokens, mask),
                logits_to_keep=tail,
            ).last_hidden_state
            if hidden.shape[1] != tail:
                hidden = hidden[:, -tail:]
            hidden = hidden.float()
            token_logits = token_head(hidden)
            window_logits = window_head(hidden[:, -1])
        else:
            out = model(input_ids=tokens, attention_mask=mask)
            token_logits = out.token_logits
            window_logits = out.window_logits
    probs = torch.softmax(token_logits.float(), -1).cpu().numpy()
    window_probs = torch.softmax(window_logits.float(), -1)
    prior = window_probs @ phi.to(window_probs.device)
    prior = (prior / prior.sum(1, keepdim=True)).cpu().numpy()
    return probs, prior


def _token_probs_many(model, tokenizer, texts, batch_size):
    """Same window math as the model's `_token_probs`, for every passage in one forward."""
    import numpy as np
    import torch

    config = model.config
    device = model.device
    step = config.window_tokens - 1
    stride = config.window_step
    encoded = []
    jobs = []
    for index, text in enumerate(texts):
        enc = tokenizer(text, return_offsets_mapping=True)
        ids = enc["input_ids"][: config.max_tokens + 1]
        offsets = enc["offset_mapping"][1 : len(ids)]
        encoded.append((ids, offsets))
        for start, window in _window_units(ids, step, stride):
            jobs.append((index, start, window))
    totals = []
    for ids, offsets in encoded:
        rows = max(0, len(ids) - 1)
        totals.append(
            (np.zeros((rows, 3)), np.zeros((rows, 3)), np.zeros((rows, 1)), offsets)
        )
    if not jobs:
        return [
            (tot / np.maximum(cnt, 1), pri / np.maximum(cnt, 1), off)
            for tot, pri, cnt, off in totals
        ]
    share = torch.linspace(0, 1, config.num_share_buckets, device=device)
    phi = torch.stack(
        [
            torch.clamp(1 - 2 * share, min=0),
            torch.clamp(1 - 2 * (share - 0.5).abs(), min=0),
            torch.clamp(2 * share - 1, min=0),
        ],
        1,
    )
    by_length = {}
    for job in jobs:
        sequence = job[2] + job[2][1:]
        by_length.setdefault(len(sequence), []).append((job, sequence))
    chunks = []
    for items in by_length.values():
        for start_item in range(0, len(items), batch_size):
            chunks.append(items[start_item : start_item + batch_size])
    if chunks:
        scored = _forward_length_groups(
            model, [[item[1] for item in chunk] for chunk in chunks], device, phi
        )
        for chunk, (probs, prior) in zip(chunks, scored):
            for row, (index, start, window) in enumerate(item[0] for item in chunk):
                # The second copy is the tail. A full forward returns the whole doubled
                # window; the KV-shared layers may return only that tail.
                if probs.shape[1] == len(window) - 1:
                    piece = probs[row]
                else:
                    piece = probs[row, len(window) : 2 * len(window) - 1]
                total, prior_total, count, _offsets = totals[index]
                total[start : start + len(piece)] += piece
                prior_total[start : start + len(piece)] += prior[row]
                count[start : start + len(piece)] += 1
    ready = []
    for total, prior_total, count, offsets in totals:
        safe = np.maximum(count, 1)
        ready.append((total / safe, prior_total / safe, offsets))
    return ready


def _analyze_many(model, tokenizer, texts, batch_size):
    glob = model.analyze.__globals__
    norm_text = glob["norm_text"]
    decode_prepared = glob["decode_prepared"]
    prepare = glob["prepare"]
    labels = glob["LABELS"]
    norms = [norm_text(text) if isinstance(text, str) else "" for text in texts]
    rows = _token_probs_many(model, tokenizer, norms, batch_size)
    decoded = [None] * len(norms)
    preps = []
    valid = []
    for index, (text, (probs, segp, offsets)) in enumerate(zip(norms, rows)):
        if len(probs) == 0:
            decoded[index] = {"error": "empty text"}
            continue
        preps.append(prepare({"probs": probs, "segp": segp, "offsets": offsets}, text))
        valid.append(index)
    if not preps:
        return decoded
    decisions = decode_prepared(preps, model.config.scoring_params, with_marginals=True)
    for index, decision in zip(valid, decisions):
        text = norms[index]
        segments = []
        for segment in decision["segments"]:
            start = max(0, segment["char_start"])
            end = min(len(text), segment["char_end"])
            if end <= start:
                continue
            segments.append(
                {
                    "start": start,
                    "end": end,
                    "label": labels[segment["label"]],
                    "confidence": round(segment["confidence"], 3),
                }
            )
        if segments:
            segments[0]["start"] = 0
            segments[-1]["end"] = len(text)
        decoded[index] = {
            "verdict": decision["verdict"],
            "share": {
                "human": round(decision["f_human"], 4),
                "ai_assisted": round(decision["f_assisted"], 4),
                "ai_generated": round(decision["f_generated"], 4),
            },
            "segments": segments,
            "words": len(text.split()),
            "tokens": len(rows[index][0]),
            "short": len(text.split()) < 50,
            "truncated": len(rows[index][0]) >= model.config.max_tokens,
            "text_scored": text,
        }
    return decoded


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


def _mem_available():
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def choose_smaug_runtime(samples, mem_available=None):
    """Pick a kernel and the thread count that made it fast.

    samples is (kind, threads, seconds). bf16 stays unless another kernel is clearly
    faster. A tie keeps more threads. fp32 compute keeps a resident fp32 copy of the big linears.
    """
    best = {}
    for kind, threads, seconds in samples:
        if kind not in COMPUTE_KINDS:
            continue
        seconds = float(seconds)
        threads = int(threads)
        previous = best.get(kind)
        if (
            previous is None
            or seconds < previous[0]
            or (seconds == previous[0] and threads > previous[1])
        ):
            best[kind] = (seconds, threads)
    chosen = choose_smaug_compute(
        tuple((kind, seconds) for kind, (seconds, _threads) in best.items()),
        mem_available,
    )
    picked = best.get(chosen)
    return chosen, None if picked is None else picked[1]


def choose_smaug_compute(samples, mem_available=None):
    """Pick bf16 unless fp32 is clearly faster.

    int8 is ignored. Dynamic int8 turned a generated passage into a human one,
    so a faster int8 sample must not become the kernel.
    """
    del mem_available
    timing = {}
    for name, seconds in samples:
        if name not in ("bf16", "fp32"):
            continue
        timing[name] = float(seconds)
    if "bf16" not in timing:
        return "bf16"
    chosen = "bf16"
    best = timing["bf16"]
    seconds = timing.get("fp32")
    if seconds is not None and seconds * COMPUTE_GAIN < best:
        chosen = "fp32"
    return chosen


def _best_seconds(fn):
    fn()
    best = None
    for _ in range(2):
        started = time.perf_counter()
        fn()
        sample = time.perf_counter() - started
        best = sample if best is None else min(best, sample)
    return best


def _probe_int8(weight):
    """A dynamic int8 linear. quantize_dynamic only replaces a Linear that has a parent."""
    import torch
    import torch.nn as nn

    class Holder(nn.Module):
        def __init__(self):
            super().__init__()
            self.lin = nn.Linear(weight.shape[1], weight.shape[0], bias=False)
            with torch.no_grad():
                self.lin.weight.copy_(weight)

    holder = Holder()
    _quantize_module(holder)
    return holder.lin


def measure_runtime_samples(kinds=PROBE_KINDS):
    """Seconds for one page-shaped MLP projection at each thread count."""
    import torch
    import torch.nn.functional as F

    from scorer.mesmer_speed import thread_candidates, usable_cpus

    wanted = tuple(kind for kind in kinds if kind in COMPUTE_KINDS)
    left = torch.randn(COMPUTE_M, COMPUTE_K)
    weight = torch.randn(COMPUTE_N, COMPUTE_K)
    quantized = _probe_int8(weight) if "int8" in wanted else None
    samples = []
    for count in thread_candidates(usable_cpus()):
        torch.set_num_threads(int(count))
        bf16_left = left.to(torch.bfloat16)
        bf16_weight = weight.to(torch.bfloat16)
        if "bf16" in wanted:
            samples.append(
                ("bf16", count, _best_seconds(lambda: F.linear(bf16_left, bf16_weight)))
            )
        if "fp32" in wanted:
            # Same bf16 weights, fp32 multiply. This is the fast kernel where bf16 is emulated.
            samples.append(
                (
                    "fp32",
                    count,
                    _best_seconds(
                        lambda: F.linear(bf16_left.float(), bf16_weight.float())
                    ),
                )
            )
        if quantized is not None:
            samples.append(("int8", count, _best_seconds(lambda: quantized(left))))
    return tuple(samples)


def _requested_compute():
    raw = os.environ.get("SMAUG_COMPUTE", "").strip().lower()
    if not raw:
        return None
    if raw == "int8":
        # The quantized linears drop the token signal the detector reads, and the
        # human prior then labels generated text as human.
        logger.warning("SMAUG_COMPUTE=int8 labels generated text as human; using fp32")
        return "fp32"
    if raw not in ("bf16", "fp32"):
        raise SystemExit("SMAUG_COMPUTE must be bf16 or fp32")
    return raw


def apply_smaug_compute(model, kind):
    """bf16 is the checkpoint. fp32 multiplies in fp32. Big linears keep an fp32 copy."""
    if kind == "fp32":
        _fp32_linears(model)
    elif kind == "int8":
        _quantize_linears(model)
    model.smaug_compute = kind if kind in COMPUTE_KINDS else "bf16"
    return model


_FP32_HIDDEN = {}
_FP32_WEIGHTS = {}
_FP32_BIAS = {}
_FP32_CACHED = {}
_FP32_CACHED_BYTES = 0
# Linears are about 8 GiB stored as bf16, so a full fp32 copy is about 16 GiB.
# Keep as many as fit, then drop the bf16 pages of the ones we copied. Leave
# room for the two fp32 slots that let every length in a request share one cast.
_FP32_CACHE_BUDGET = 9 * 1024**3
_FP32_CACHE_RESERVE = 1536 * 1024**2
_FP32_CACHE_MIN = 1024 * 1024
_FP32_PIN = {}
_FP32_PIN_SLOTS = 2


def _release_bf16_pages(tensor):
    """Drop resident pages of a weight whose fp32 copy is already cached.

    The multiply reads the copy. Whole pages inside the weight are released so
    the edge of the allocation, which can share a page with another tensor, stays.
    """
    import ctypes

    ptr = tensor.data_ptr()
    nbytes = tensor.nbytes
    page = 4096
    if ptr == 0 or nbytes <= page:
        return
    start = (ptr + page - 1) & ~(page - 1)
    end = (ptr + nbytes) & ~(page - 1)
    if end <= start:
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.madvise(ctypes.c_void_p(start), ctypes.c_size_t(end - start), ctypes.c_int(4))


def _fp32_view(cache, tensor):
    """Copy into a reused fp32 buffer. A fresh cast every call spends more time allocating than copying."""
    import torch

    if tensor.dtype == torch.float32:
        return tensor
    key = (tensor.shape, tensor.device.type, tensor.device.index)
    buf = cache.get(key)
    if buf is None:
        buf = torch.empty(tensor.shape, dtype=torch.float32, device=tensor.device)
        cache[key] = buf
    buf.copy_(tensor)
    return buf


def _cached_fp32_weight(weight):
    """Keep the fp32 copy of a large weight. Smaller ones reuse one buffer per shape."""
    global _FP32_CACHED_BYTES
    import torch

    if weight.dtype == torch.float32:
        return weight
    if weight.numel() < _FP32_CACHE_MIN:
        return _fp32_view(_FP32_WEIGHTS, weight)
    key = weight.data_ptr()
    cached = _FP32_CACHED.get(key)
    if cached is not None:
        return cached
    nbytes = weight.numel() * 4
    if _FP32_CACHED_BYTES + nbytes > _FP32_CACHE_BUDGET:
        return _pinned_fp32_weight(weight)
    available = _mem_available()
    if available is not None and available < nbytes + _FP32_CACHE_RESERVE:
        return _pinned_fp32_weight(weight)
    cached = weight.detach().to(dtype=torch.float32)
    _FP32_CACHED[key] = cached
    _FP32_CACHED_BYTES += nbytes
    _release_bf16_pages(weight)
    return cached


def _pinned_fp32_weight(weight):
    """Reuse up to two fp32 copies of one shape.

    Gate and up projections share a shape. Two slots keep both live so every
    length in the request multiplies the same copy instead of casting again.
    """
    import torch

    key = (weight.shape, weight.device.type, weight.device.index)
    slots = _FP32_PIN.get(key)
    if slots is None:
        slots = []
        _FP32_PIN[key] = slots
    ptr = weight.data_ptr()
    for slot_ptr, buf in slots:
        if slot_ptr == ptr:
            return buf
    if len(slots) >= _FP32_PIN_SLOTS:
        _old_ptr, buf = slots.pop(0)
    else:
        buf = torch.empty(weight.shape, dtype=torch.float32, device=weight.device)
    buf.copy_(weight)
    slots.append((ptr, buf))
    return buf


def _fp32_linears(model):
    """Multiply linears in fp32. The checkpoint weights stay bf16.

    A CPU without bf16 multiply hardware is much faster in fp32. The largest
    linears keep a resident fp32 copy and release the bf16 pages. The rest reuse
    one cast buffer. Embedding tables stay bf16; they are lookups, and a fresh
    fp32 copy of them would be about 7 GiB.
    """
    import torch.nn as nn

    heads = {}
    for name in ("token_head", "window_head"):
        head = getattr(model, name, None)
        if isinstance(head, nn.Linear):
            heads[name] = head
            setattr(model, name, nn.Identity())
    found = []
    for parent in model.modules():
        for name, child in parent.named_children():
            if isinstance(child, nn.Linear):
                found.append((parent, name, child))
    for parent, name, child in found:
        setattr(parent, name, _Fp32Linear(child))
    for name, head in heads.items():
        head.float()
        setattr(model, name, head)


def _Fp32Linear(inner):
    import torch.nn as nn
    import torch.nn.functional as F

    class Fp32Linear(nn.Module):
        def __init__(self, wrapped):
            super().__init__()
            self.inner = wrapped

        def forward(self, hidden):
            bias = self.inner.bias
            return F.linear(
                _fp32_view(_FP32_HIDDEN, hidden),
                _cached_fp32_weight(self.inner.weight),
                None if bias is None else _fp32_view(_FP32_BIAS, bias),
            )

    return Fp32Linear(inner)


def _quantize_module(model):
    import warnings

    import torch

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        warnings.simplefilter("ignore", UserWarning)
        torch.ao.quantization.quantize_dynamic(
            model, {torch.nn.Linear}, dtype=torch.qint8, inplace=True
        )


def _quantize_linears(model):
    import torch
    import torch.nn as nn

    # quantize_dynamic only replaces Linear children, and the score heads must stay fp32.
    # Embeddings stay bf16. Each quantized linear casts its own input, so a bf16
    # activation does not force the 262144-row tables up to fp32.
    heads = {}
    for name in ("token_head", "window_head"):
        head = getattr(model, name, None)
        if isinstance(head, nn.Linear):
            heads[name] = head
            setattr(model, name, nn.Identity())
    for module in model.modules():
        for child in module.children():
            if isinstance(child, nn.Linear):
                child.float()
    _quantize_module(model)
    for name, head in heads.items():
        head.float()
        setattr(model, name, head)
    wrapped = []
    for parent in model.modules():
        for name, child in parent.named_children():
            if "quantized.dynamic" in type(child).__module__:
                wrapped.append((parent, name, child))
    for parent, name, child in wrapped:
        setattr(parent, name, _FloatInput(child))


def _FloatInput(inner):
    """Dynamic int8 linears reject bf16. The cast is the activation, not the embedding table."""
    import torch.nn as nn

    class FloatInput(nn.Module):
        def __init__(self, wrapped):
            super().__init__()
            self.inner = wrapped

        def forward(self, hidden):
            import torch

            if hidden.dtype != torch.float32:
                hidden = hidden.float()
            return self.inner(hidden)

    return FloatInput(inner)


def _remote_code_allowed(model_id):
    """Run published checkpoint code, or code that is already a local directory.

    Any other Hugging Face repo id stays off until SCORER_TRUST_REMOTE_CODE is set.
    """
    flag = os.environ.get("SCORER_TRUST_REMOTE_CODE", "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if model_id and os.path.exists(model_id):
        return True
    return model_id == DEFAULT_MODEL


_remote_warned = set()


def _pretrained_options(model_id):
    options = {}
    if _remote_code_allowed(model_id):
        options["trust_remote_code"] = True
    elif model_id not in _remote_warned:
        _remote_warned.add(model_id)
        logger.warning(
            "remote model code stays off for %s; set SCORER_TRUST_REMOTE_CODE=1 after reviewing it",
            model_id,
        )
    revision = os.environ.get("SCORER_REVISION", "").strip()
    if revision:
        options["revision"] = revision
    return options


def _load_smaug(model_id, device):
    from transformers import AutoModel, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_id, **_pretrained_options(model_id))
    if tokenizer.pad_token_id is None and tokenizer.eos_token_id is not None:
        tokenizer.pad_token = tokenizer.eos_token
    # Time the kernels before the 15 GiB weights are resident. A probe that runs
    # after the load measures swap, and then every kernel looks the same.
    compute = "bf16"
    threads = None
    if not str(device).startswith("cuda"):
        import torch

        requested = _requested_compute()
        samples = measure_runtime_samples(
            PROBE_KINDS if requested is None else (requested,)
        )
        if requested is None:
            compute, threads = choose_smaug_runtime(samples, _mem_available())
        else:
            compute = requested
            matching = [item for item in samples if item[0] == requested]
            if matching:
                threads = min(matching, key=lambda item: (item[2], -item[1]))[1]
        if threads:
            threads = int(threads)
            torch.set_num_threads(threads)
        logger.info(
            "Smaug compute probe %s chosen %s%s",
            " ".join(
                "%s@%s=%.0fms" % (kind, count, seconds * 1000)
                for kind, count, seconds in samples
            ),
            compute,
            "" if threads is None else "@%s" % threads,
        )
    model = _from_pretrained(AutoModel, model_id).to(device).eval()
    if threads:
        model.smaug_threads = threads
    if str(device).startswith("cuda"):
        model.smaug_compute = "bf16"
    else:
        apply_smaug_compute(model, compute)
    return tokenizer, model


def _from_pretrained(auto_model, model_id):
    # Strings, so picking a dtype does not import torch. Transformers maps them.
    base = _pretrained_options(model_id)
    options = (
        {"dtype": "bfloat16", "low_cpu_mem_usage": True},
        {"torch_dtype": "bfloat16", "low_cpu_mem_usage": True},
        {"dtype": "bfloat16"},
        {"torch_dtype": "bfloat16"},
        {},
    )
    last = None
    for extra in options:
        kwargs = dict(base)
        kwargs.update(extra)
        try:
            return auto_model.from_pretrained(model_id, **kwargs)
        except TypeError as exc:
            message = str(exc).lower()
            if "unexpected keyword" not in message and "unrecognized" not in message:
                raise
            last = exc
    raise last
