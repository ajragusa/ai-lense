import hmac
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from scorer.curvature import ai_from_raw
from scorer.forward import MIN_SCORE_TOKENS as SHORT_TOKENS
from scorer.forward import ContextTooLong, ForwardResult, token_ceiling, too_small
from scorer.gate import PassGate
from scorer.spans import mark_error, span

MAX_BODY = 1024 * 1024
# A proxy read timeout is the gap between bytes. A newline this often keeps a
# 60 second gateway attached for the whole forward. JSON ignores the whitespace.
KEEPALIVE_INTERVAL = 15
logger = logging.getLogger("ai-lens-scorer")


class ScoreOutcome:
    def __init__(
        self,
        status,
        payload,
        result_name,
        token_count,
        ai,
        raw,
        forward_ms,
        recorded=False,
    ):
        self.status = status
        self.payload = payload
        self.result_name = result_name
        self.token_count = token_count
        self.ai = ai
        self.raw = raw
        self.forward_ms = forward_ms
        self.recorded = recorded


def _ai_value(scored):
    if scored.ai is not None:
        ai = float(scored.ai)
        if ai < 0.0:
            return 0.0
        if ai > 1.0:
            return 1.0
        return ai
    return ai_from_raw(scored.raw)


def _not_enough(token_count):
    return ScoreOutcome(
        200,
        {"reason": "not enough to score"},
        "not enough to score",
        token_count,
        None,
        None,
        None,
    )


def _context_exceeded():
    return ScoreOutcome(
        400, {"reason": "passage exceeds context"}, "error", None, None, None, None
    )


def _busy():
    return ScoreOutcome(429, {"reason": "busy"}, "error", None, None, None, None)


def _from_scored(scored, forward_ms):
    if scored.token_count < SHORT_TOKENS:
        outcome = _not_enough(scored.token_count)
        outcome.forward_ms = forward_ms
        return outcome
    ai = _ai_value(scored)
    payload = {"ai": ai, "raw": scored.raw}
    for key, value in (getattr(scored, "extra", None) or {}).items():
        if key not in payload and key != "reason":
            payload[key] = value
    return ScoreOutcome(
        200,
        payload,
        "score",
        scored.token_count,
        ai,
        scored.raw,
        forward_ms,
    )


def _without_model(forward, text):
    """A result when the passage can be ignored before a model worker is taken."""
    if too_small(text):
        return _not_enough(token_ceiling(text))
    peek = getattr(forward, "peek", None)
    if peek is None:
        return None
    try:
        result = peek(text)
    except ContextTooLong:
        return _context_exceeded()
    if isinstance(result, ForwardResult) and result.token_count < SHORT_TOKENS:
        return _not_enough(result.token_count)
    return None


def decide(text, forward):
    started = time.perf_counter()
    try:
        scored = forward.run(text)
    except ContextTooLong:
        return _context_exceeded()
    return _from_scored(scored, (time.perf_counter() - started) * 1000)


def _gated(app, score):
    with span("gate") as gate_span:
        entered = app.gate.enter()
        if gate_span is not None and hasattr(gate_span, "set_attribute"):
            gate_span.set_attribute("accepted", bool(entered))
    if not entered:
        return _busy()
    try:
        return score()
    finally:
        app.gate.leave()


def _pack_early(app, outcomes):
    started = time.perf_counter()
    for outcome in outcomes:
        _record(app, outcome, started)
    return ScoreOutcome(
        200,
        [outcome.payload for outcome in outcomes],
        "bulk",
        len(outcomes),
        None,
        None,
        None,
        recorded=True,
    )


def bearer_ok(header, token):
    if not token or not isinstance(header, str):
        return False
    prefix = "Bearer "
    if not header.startswith(prefix):
        return False
    return hmac.compare_digest(header[len(prefix) :], token)


class _NoopSpan:
    def set_attribute(self, key, value):
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class NoopTracer:
    def start_as_current_span(self, name, **_kwargs):
        return _NoopSpan()


class Metrics:
    def __init__(self, meter=None):
        self.requests = 0
        self.scores = []
        self.e2e_ms = []
        self.forward_ms = []
        self._counter = (
            meter.create_counter("ai_lens_score_requests") if meter else None
        )
        self._e2e = meter.create_histogram("ai_lens_score_e2e_ms") if meter else None
        self._forward = (
            meter.create_histogram("ai_lens_score_forward_ms") if meter else None
        )
        self._spread = meter.create_histogram("ai_lens_score_ai") if meter else None

    def record(self, result_name, ai, e2e_ms, forward_ms):
        self.requests += 1
        self.e2e_ms.append(e2e_ms)
        if self._counter:
            self._counter.add(1, {"result": result_name})
        if self._e2e:
            self._e2e.record(e2e_ms)
        if forward_ms is not None:
            self.forward_ms.append(forward_ms)
            if self._forward:
                self._forward.record(forward_ms)
        if ai is not None:
            self.scores.append(ai)
            if self._spread:
                self._spread.record(ai)


class App:
    def __init__(self, forward, token, tracer, model_name, metrics):
        self.forward = forward
        self.token = token
        self.tracer = tracer
        self.model_name = model_name
        self.metrics = metrics
        self.gate = PassGate()

    def serve(self, host, port):
        server = ThreadingHTTPServer((host, port), make_handler(self))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server


def _drop_unread(handler, declared):
    """Read a body this response will not score, or close the socket.

    An unread body on a keep-alive connection is parsed as the next request.
    """
    if declared is None or declared < 0 or declared > MAX_BODY + 65536:
        handler.close_connection = True
        return
    if declared == 0:
        if handler.headers.get("Transfer-Encoding"):
            handler.close_connection = True
        return
    try:
        handler.rfile.read(declared)
    except (BrokenPipeError, ConnectionResetError, OSError):
        handler.close_connection = True


def _write(handler, status, payload):
    encoded = json.dumps(payload).encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("content-type", "application/json")
        handler.send_header("content-length", str(len(encoded)))
        handler.end_headers()
        handler.wfile.write(encoded)
    except (BrokenPipeError, ConnectionResetError):
        return


def _chunk(handler, payload):
    raw = payload if isinstance(payload, (bytes, bytearray)) else bytes(payload)
    if not raw:
        return
    handler.wfile.write(b"%x\r\n" % len(raw) + raw + b"\r\n")
    handler.wfile.flush()


def _stream_score(handler, score):
    """After the first quiet interval, send 200 and a newline until the model returns.

    A fast answer, including 400 and 429, is still one ordinary response. A score
    that outlasts the interval keeps the proxy reading. The newlines are JSON
    whitespace in front of the body. The body is written only after the newline
    thread has exited, so the two never share the socket.
    """
    lock = threading.Lock()
    stop = threading.Event()
    started = threading.Event()

    def beat():
        if stop.wait(KEEPALIVE_INTERVAL):
            return
        with lock:
            if stop.is_set():
                return
            try:
                handler.send_response(200)
                handler.send_header("content-type", "application/json")
                handler.send_header("transfer-encoding", "chunked")
                handler.end_headers()
                handler.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                stop.set()
                return
            started.set()
        while not stop.wait(KEEPALIVE_INTERVAL):
            try:
                _chunk(handler, b"\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        outcome = score()
    finally:
        with lock:
            stop.set()
        thread.join()
    if not started.is_set():
        return outcome
    try:
        _chunk(handler, json.dumps(outcome.payload).encode("utf-8"))
        handler.wfile.write(b"0\r\n\r\n")
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        return outcome
    outcome.status = 200
    outcome.streamed = True
    return outcome


def _annotate(span, app, outcome):
    span.set_attribute("result", outcome.result_name)
    span.set_attribute("model", app.model_name)
    span.set_attribute(
        "token_count", 0 if outcome.token_count is None else outcome.token_count
    )
    if outcome.result_name == "bulk":
        span.set_attribute(
            "passage_count", 0 if outcome.token_count is None else outcome.token_count
        )
    elif outcome.result_name in ("score", "not enough to score"):
        span.set_attribute("passage_count", 1)
    if outcome.ai is not None:
        span.set_attribute("ai", outcome.ai)
    if outcome.raw is not None:
        span.set_attribute("raw", outcome.raw)


def _record(app, outcome, started):
    app.metrics.record(
        outcome.result_name,
        outcome.ai,
        (time.perf_counter() - started) * 1000,
        outcome.forward_ms,
    )


def _finish(app, parent, outcome, started):
    _annotate(parent, app, outcome)
    parent.set_attribute("http.status_code", outcome.status)
    if outcome.status >= 500:
        mark_error(parent)
    if not outcome.recorded:
        _record(app, outcome, started)
    logger.info("result=%s status=%s", outcome.result_name, outcome.status)


def _passages(body):
    if not isinstance(body, dict):
        raise TypeError("body")
    if "texts" in body:
        texts = body["texts"]
        if not isinstance(texts, list) or len(texts) == 0:
            raise TypeError("texts")
        if any(not isinstance(item, str) for item in texts):
            raise TypeError("texts")
        return texts
    text = body["text"]
    if not isinstance(text, str):
        raise TypeError("text")
    return text


def _score_one(app, text, record):
    started = time.perf_counter()
    with app.tracer.start_as_current_span("forward") as span:
        try:
            outcome = decide(text, app.forward)
        except Exception as exc:
            logger.error("forward failed")
            outcome = ScoreOutcome(
                500, {"reason": "error"}, "error", None, None, None, None
            )
            mark_error(span, exc)
        _annotate(span, app, outcome)
    if record:
        _record(app, outcome, started)
    return outcome


def _score_batch(app, texts):
    started = time.perf_counter()
    with app.tracer.start_as_current_span("forward") as span:
        try:
            scored = app.forward.run_many(texts)
            if len(scored) != len(texts):
                raise RuntimeError("batch length")
        except Exception as exc:
            logger.error("forward failed")
            failed = ScoreOutcome(
                500, {"reason": "error"}, "error", None, None, None, None
            )
            mark_error(span, exc)
            _annotate(span, app, failed)
            for _ in texts:
                _record(app, failed, started)
            return [failed for _ in texts]
        _annotate(
            span, app, ScoreOutcome(200, None, "bulk", len(texts), None, None, None)
        )
    elapsed = (time.perf_counter() - started) * 1000
    outcomes = [_from_scored(item, elapsed) for item in scored]
    for outcome in outcomes:
        _record(app, outcome, started)
    return outcomes


def _score_many(app, texts):
    if hasattr(app.forward, "run_many"):
        return _score_batch(app, texts)
    workers = int(getattr(app.forward, "workers", 1) or 1)

    def run(text):
        return _score_one(app, text, record=True)

    can_overlap = bool(getattr(app.forward, "overlap", False))
    if len(texts) == 1 or (workers <= 1 and not can_overlap):
        return [run(text) for text in texts]
    slots = min(len(texts), max(workers, 1) * 2)
    if slots <= 1:
        return [run(text) for text in texts]
    try:
        from opentelemetry import context as otel_context
    except ImportError:
        otel_context = None
    parent = otel_context.get_current() if otel_context is not None else None

    def bound(text):
        if otel_context is None:
            return run(text)
        token = otel_context.attach(parent)
        try:
            return run(text)
        finally:
            otel_context.detach(token)

    with ThreadPoolExecutor(max_workers=slots) as executor:
        futures = [executor.submit(bound, text) for text in texts]
        return [future.result() for future in futures]


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            self.close_connection = True
            _write(
                self,
                404,
                {"reason": "not found"},
            )

        do_PUT = do_DELETE = do_PATCH = do_GET

        def do_POST(self):
            started = time.perf_counter()
            detach = _attach_remote(self.headers)
            try:
                with _request_span(app.tracer) as parent:
                    route = self.path.split("?", 1)[0]
                    parent.set_attribute("http.method", "POST")
                    if route:
                        parent.set_attribute("http.route", route[:80])
                    outcome = self._dispatch(parent)
                    _finish(app, parent, outcome, started)
                    if not getattr(outcome, "streamed", False):
                        _write(self, outcome.status, outcome.payload)
            finally:
                detach()

        def _declared_length(self):
            raw = self.headers.get("Content-Length")
            if raw is None:
                return 0
            try:
                return int(raw)
            except ValueError:
                return None

        def _dispatch(self, parent):
            declared = self._declared_length()
            route = self.path.split("?", 1)[0]
            if route != "/score":
                _drop_unread(self, declared)
                return ScoreOutcome(
                    404, {"reason": "not found"}, "error", None, None, None, None
                )
            if declared is None or declared < 0:
                self.close_connection = True
                return ScoreOutcome(
                    400, {"reason": "bad request"}, "error", None, None, None, None
                )
            if declared <= 0:
                _drop_unread(self, declared)
                return ScoreOutcome(
                    400, {"reason": "bad request"}, "error", None, None, None, None
                )
            if declared > MAX_BODY:
                _drop_unread(self, declared)
                return ScoreOutcome(
                    413, {"reason": "body too large"}, "error", None, None, None, None
                )
            if not bearer_ok(self.headers.get("Authorization"), app.token):
                _drop_unread(self, declared)
                return ScoreOutcome(
                    401,
                    {"reason": "unauthorized"},
                    "unauthorized",
                    None,
                    None,
                    None,
                    None,
                )
            try:
                with span("read", content_length=declared):
                    raw = self.rfile.read(declared)
                    passages = _passages(json.loads(raw.decode("utf-8")))
            except (json.JSONDecodeError, KeyError, TypeError, UnicodeDecodeError):
                return ScoreOutcome(
                    400, {"reason": "bad request"}, "error", None, None, None, None
                )
            if isinstance(passages, str):
                early = _without_model(app.forward, passages)
                if early is not None:
                    return early
                return _stream_score(
                    self,
                    lambda: _gated(
                        app, lambda: _score_one(app, passages, record=False)
                    ),
                )
            ready = []
            pending_at = []
            pending_texts = []
            for index, text in enumerate(passages):
                outcome = _without_model(app.forward, text)
                ready.append(outcome)
                if outcome is None:
                    pending_at.append(index)
                    pending_texts.append(text)
            if not pending_texts:
                return _pack_early(app, ready)

            def score_rest():
                started = time.perf_counter()
                for outcome in ready:
                    if outcome is not None:
                        _record(app, outcome, started)
                scored = _score_many(app, pending_texts)
                for index, outcome in zip(pending_at, scored):
                    ready[index] = outcome
                return ScoreOutcome(
                    200,
                    [outcome.payload for outcome in ready],
                    "bulk",
                    len(passages),
                    None,
                    None,
                    None,
                    recorded=True,
                )

            return _stream_score(self, lambda: _gated(app, score_rest))

    return Handler


def build_app(forward, token, model_name, tracer=None, metrics=None):
    from scorer.spans import install

    chosen = tracer or NoopTracer()
    install(chosen)
    return App(
        forward=forward,
        token=token,
        tracer=chosen,
        model_name=model_name,
        metrics=metrics or Metrics(),
    )


def _request_span(tracer):
    try:
        from opentelemetry.trace import SpanKind
    except ImportError:
        return tracer.start_as_current_span("POST /score")
    return tracer.start_as_current_span("POST /score", kind=SpanKind.SERVER)


def _attach_remote(headers):
    try:
        from opentelemetry import context as otel_context
        from opentelemetry.propagate import extract
    except ImportError:
        return lambda: None
    carrier = {}
    for key in ("traceparent", "tracestate"):
        value = headers.get(key)
        if value:
            carrier[key] = value
    token = otel_context.attach(extract(carrier))

    def detach(token=token):
        otel_context.detach(token)

    return detach


def _optional_int(name):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(name + " must be a whole number")


def _worker_settings(gpu_resident=False):
    cpus = os.cpu_count() or 1
    raw = os.environ.get("SCORER_WORKERS", "").strip()
    if raw:
        try:
            workers = int(raw)
        except ValueError:
            raise SystemExit("SCORER_WORKERS must be a whole number")
        if workers < 1:
            raise SystemExit("SCORER_WORKERS must be at least 1")
    elif gpu_resident:
        workers = 1
    else:
        workers = max(1, min(4, cpus))
    threads = max(1, cpus // workers)
    return workers, threads


def _forward_kind(model_path):
    """Which scorer to load. An explicit SCORER_FORWARD wins over the file name."""
    flag = os.environ.get("SCORER_FORWARD", "").strip().lower()
    if flag in ("llama", "gguf", "curvature"):
        return "llama"
    if flag in ("mesmer", "smaug"):
        return flag
    lowered = (model_path or "").lower()
    if lowered.endswith(".gguf"):
        return "llama"
    if "smaug" in lowered or "ai-text-detector" in lowered:
        return "smaug"
    if "mesmer" in lowered:
        return "mesmer"
    config = os.path.join(model_path, "config.json") if model_path else ""
    if config and os.path.isfile(config):
        try:
            with open(config, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return "llama"
        if data.get("model_type") == "ai_text_detector":
            return "smaug"
        if "detector" in data:
            return "mesmer"
    return "llama"


def _mesmer_requested(model_path):
    return _forward_kind(model_path) == "mesmer"


def _resolve_model_path(model_path):
    path = (model_path or "").strip()
    if path:
        return path
    flag = os.environ.get("SCORER_FORWARD", "").strip().lower()
    if flag == "mesmer":
        return "mesmertech/mesmer-ai-detector-4b"
    if flag == "smaug":
        from scorer.smaug import DEFAULT_MODEL

        return DEFAULT_MODEL
    return ""


def _smaug_batch():
    raw = os.environ.get("SMAUG_BATCH", "").strip()
    if not raw:
        return 8
    try:
        batch = int(raw)
    except ValueError:
        raise SystemExit("SMAUG_BATCH must be a whole number")
    if batch < 1:
        raise SystemExit("SMAUG_BATCH must be at least 1")
    return batch


def _env_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _load_model(model_path):
    from scorer.forward import ForwardPool, LlamaForward, MesmerForward
    from scorer.forward import (
        gpu_device_present,
        gpu_offload_supported,
        resolve_gpu_layers,
    )

    kind = _forward_kind(model_path)
    if kind == "mesmer":
        budget = os.environ.get("MESMER_TOKENS_PER_BATCH", "").strip()
        forward = MesmerForward(
            model_path,
            int8=_env_flag("MESMER_INT8"),
            device=os.environ.get("MESMER_DEVICE", "").strip() or None,
            tokens_per_batch=int(budget) if budget else None,
        )
        workers = 1
        gpu_layers = 0
        if os.environ.get("SCORER_WORKERS", "").strip():
            logger.info(
                "SCORER_WORKERS is ignored for Mesmer; one model uses all %s cores",
                getattr(forward, "threads", workers),
            )
    elif kind == "smaug":
        from scorer.smaug import SmaugForward

        forward = SmaugForward(
            model_path,
            device=os.environ.get("SMAUG_DEVICE", "").strip() or None,
            batch_size=_smaug_batch(),
        )
        workers = 1
        gpu_layers = 0
        if os.environ.get("SCORER_WORKERS", "").strip():
            logger.info(
                "SCORER_WORKERS is ignored for Smaug; one copy scores a request"
            )
    else:
        gpu_layers = resolve_gpu_layers(
            _optional_int("SCORER_GPU_LAYERS"),
            gpu_offload_supported(),
            gpu_device_present(),
        )
        workers, threads = _worker_settings(gpu_resident=gpu_layers != 0)
        forwards = [
            LlamaForward(model_path, n_threads=threads, n_gpu_layers=gpu_layers)
            for _ in range(workers)
        ]
        forward = forwards[0] if workers == 1 else ForwardPool(forwards)
    return forward, workers, gpu_layers


def listen_address():
    host = os.environ.get("SCORER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    raw = os.environ.get("SCORER_PORT", "8787").strip() or "8787"
    try:
        port = int(raw)
    except ValueError:
        raise SystemExit("SCORER_PORT must be a whole number")
    if port < 1 or port > 65535:
        raise SystemExit("SCORER_PORT must be from 1 through 65535")
    return host, port


def main():
    token = os.environ.get("SCORER_TOKEN", "")
    model_path = _resolve_model_path(os.environ.get("MODEL_PATH", ""))
    if not model_path:
        raise SystemExit("MODEL_PATH is not set")
    os.environ["OTEL_SERVICE_NAME"] = "ai-lens-scorer"
    from scorer.spans import span
    from scorer.telemetry import build_telemetry

    tracer, metrics = build_telemetry()
    with span("model.load") as load:
        forward, workers, gpu_layers = _load_model(model_path)
        if load is not None and hasattr(load, "set_attribute"):
            load.set_attribute("model", forward.model_name)
            load.set_attribute("workers", workers)
            load.set_attribute("gpu_layers", gpu_layers)
    app = build_app(forward, token, forward.model_name, tracer, metrics)
    host, port = listen_address()
    server = ThreadingHTTPServer((host, port), make_handler(app))
    logger.info(
        "listening on %s:%s model=%s workers=%s threads=%s gpu_layers=%s frozen_int8=%s compute=%s fast_delta=%s device=%s",
        host,
        port,
        forward.model_name,
        workers,
        getattr(forward, "threads", 0),
        gpu_layers,
        getattr(forward, "frozen_linears", 0),
        getattr(forward, "compute", "n/a"),
        getattr(forward, "fast_delta", False),
        getattr(forward, "device", "n/a"),
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
