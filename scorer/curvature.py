import math

import numpy as np


def _stats(logits, label):
    peak = max(logits)
    shifted = [value - peak for value in logits]
    weights = [math.exp(value) for value in shifted]
    total = sum(weights)
    log_z = math.log(total) + peak
    log_probs = [value - log_z for value in logits]
    probs = [weight / total for weight in weights]
    mean = 0.0
    second = 0.0
    for prob, log_prob in zip(probs, log_probs):
        mean += prob * log_prob
        second += prob * log_prob * log_prob
    variance = second - mean * mean
    if variance < 0:
        variance = 0.0
    return log_probs[label], mean, variance


def curvature(rows):
    log_likelihood = 0.0
    mean = 0.0
    variance = 0.0
    for logits, label in rows:
        token_log_prob, token_mean, token_variance = _stats(logits, label)
        log_likelihood += token_log_prob
        mean += token_mean
        variance += token_variance
    if variance <= 0:
        return 0.0
    return (log_likelihood - mean) / math.sqrt(variance)


def _chunk_rows(rows, vocab):
    # Two float32 buffers per row (shifted logits and exp). Keep that pair near 8 MiB.
    if vocab <= 0:
        return max(1, rows)
    return max(1, min(rows, (8 * 1024 * 1024) // (vocab * 8)))


def curvature_matrix(logits, labels):
    matrix = np.asarray(logits, dtype=np.float32)
    chosen = np.asarray(labels, dtype=np.intp)
    if matrix.size == 0 or chosen.size == 0:
        return 0.0
    rows = matrix.shape[0]
    mean = np.empty(rows, dtype=np.float64)
    second = np.empty(rows, dtype=np.float64)
    observed = np.empty(rows, dtype=np.float64)
    step = _chunk_rows(rows, matrix.shape[1])
    for start in range(0, rows, step):
        end = min(rows, start + step)
        block = matrix[start:end]
        peak = block.max(axis=1, keepdims=True)
        shifted = block - peak
        weights = np.exp(shifted)
        total = weights.sum(axis=1, keepdims=True)
        log_probs = shifted - np.log(total)
        probs = weights / total
        span = end - start
        mean[start:end] = np.sum(probs * log_probs, axis=1, dtype=np.float64)
        second[start:end] = np.sum(
            probs * log_probs * log_probs, axis=1, dtype=np.float64
        )
        observed[start:end] = log_probs[np.arange(span), chosen[start:end]]
    variance = second - mean * mean
    np.maximum(variance, 0.0, out=variance)
    total_variance = float(variance.sum())
    if not math.isfinite(total_variance) or total_variance <= 0:
        return 0.0
    return float(
        (float(observed.sum()) - float(mean.sum())) / math.sqrt(total_variance)
    )


def ai_from_raw(raw):
    if raw >= 20:
        return 1.0
    if raw <= -20:
        return 0.0
    ai = 1.0 / (1.0 + math.exp(-raw))
    if ai < 0:
        return 0.0
    if ai > 1:
        return 1.0
    return ai
