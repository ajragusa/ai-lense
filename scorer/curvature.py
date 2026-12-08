import math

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
