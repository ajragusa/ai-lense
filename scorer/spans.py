from contextlib import contextmanager

_tracer = None

# Exact keys only. `token_count` stays; a bearer token or passage must not.
_DROP_KEYS = {
    "authorization",
    "body",
    "content",
    "passage",
    "prompt",
    "headers",
    "text",
    "texts",
    "token",
}
_MAX_STRING = 200


def install(tracer):
    global _tracer
    _tracer = tracer


def _set(current, key, value):
    if current is None or key in _DROP_KEYS or value is None:
        return
    if isinstance(value, str):
        if len(value) > _MAX_STRING or "Bearer " in value:
            return
    elif not isinstance(value, (bool, int, float)):
        return
    setter = getattr(current, "set_attribute", None)
    if setter is not None:
        setter(key, value)


def mark_error(current, exc=None):
    if current is None:
        return
    if exc is not None:
        _set(current, "error.type", type(exc).__name__)
    set_status = getattr(current, "set_status", None)
    if set_status is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode
    except ImportError:
        return
    set_status(Status(StatusCode.ERROR))


@contextmanager
def span(name, **attributes):
    tracer = _tracer
    if tracer is None:
        yield None
        return
    with tracer.start_as_current_span(name) as current:
        for key, value in attributes.items():
            _set(current, key, value)
        try:
            yield current
        except Exception as exc:
            mark_error(current, exc)
            raise
