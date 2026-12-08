import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from scorer.curvature import ai_from_raw
from scorer.forward import ContextTooLong
from scorer.gate import PassGate

MAX_BODY = 64 * 1024
SHORT_TOKENS = 100
logger = logging.getLogger("ai-lens-scorer")


class ScoreOutcome:
    def __init__(self, status, payload, result_name, token_count, ai, raw, forward_ms):
        self.status = status
        self.payload = payload
        self.result_name = result_name
        self.token_count = token_count
        self.ai = ai
        self.raw = raw
        self.forward_ms = forward_ms


def decide(text, forward):
    started = time.perf_counter()
    try:
        scored = forward.run(text)
    except ContextTooLong:
        return ScoreOutcome(400, {"reason": "passage exceeds context"}, "error", None, None, None, None)
    forward_ms = (time.perf_counter() - started) * 1000
    if scored.token_count < SHORT_TOKENS:
        return ScoreOutcome(
            200,
            {"reason": "not enough to score"},
            "not enough to score",
            scored.token_count,
            None,
            None,
            forward_ms,
        )
    ai = ai_from_raw(scored.raw)
    return ScoreOutcome(
        200,
        {"ai": ai, "raw": scored.raw},
        "score",
        scored.token_count,
        ai,
        scored.raw,
        forward_ms,
    )


def bearer_ok(header, token):
    if not token or not header:
        return False
    return header == "Bearer " + token


class _NoopSpan:
    def set_attribute(self, key, value):
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class NoopTracer:
    def start_as_current_span(self, name):
        return _NoopSpan()


class Metrics:
    def __init__(self, meter=None):
        self.requests = 0
        self.scores = []
        self.e2e_ms = []
        self.forward_ms = []
        self._counter = meter.create_counter("ai_lens_score_requests") if meter else None
        self._e2e = meter.create_histogram("ai_lens_score_e2e_ms") if meter else None
        self._forward = meter.create_histogram("ai_lens_score_forward_ms") if meter else None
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


def _finish(app, parent, outcome, started):
    parent.set_attribute("result", outcome.result_name)
    parent.set_attribute("model", app.model_name)
    parent.set_attribute("token_count", 0 if outcome.token_count is None else outcome.token_count)
    if outcome.ai is not None:
        parent.set_attribute("ai", outcome.ai)
    if outcome.raw is not None:
        parent.set_attribute("raw", outcome.raw)
    app.metrics.record(
        outcome.result_name,
        outcome.ai,
        (time.perf_counter() - started) * 1000,
        outcome.forward_ms,
    )
    logger.info("result=%s status=%s", outcome.result_name, outcome.status)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            started = time.perf_counter()
            with app.tracer.start_as_current_span("POST /score") as parent:
                outcome = self._dispatch(parent)
                _finish(app, parent, outcome, started)
                _write(self, outcome.status, outcome.payload)

        def _dispatch(self, parent):
            if self.path.split("?", 1)[0] != "/score":
                return ScoreOutcome(404, {"reason": "not found"}, "error", None, None, None, None)
            try:
                declared = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                declared = 0
            if declared <= 0:
                return ScoreOutcome(400, {"reason": "bad request"}, "error", None, None, None, None)
            if declared > MAX_BODY:
                return ScoreOutcome(413, {"reason": "body too large"}, "error", None, None, None, None)
            if not bearer_ok(self.headers.get("Authorization"), app.token):
                return ScoreOutcome(401, {"reason": "unauthorized"}, "unauthorized", None, None, None, None)
            raw = self.rfile.read(declared)
            try:
                body = json.loads(raw.decode("utf-8"))
                text = body["text"]
                if not isinstance(text, str):
                    raise TypeError("text")
            except (json.JSONDecodeError, KeyError, TypeError, UnicodeDecodeError):
                return ScoreOutcome(400, {"reason": "bad request"}, "error", None, None, None, None)
            if not app.gate.enter():
                return ScoreOutcome(429, {"reason": "busy"}, "error", None, None, None, None)
            try:
                with app.tracer.start_as_current_span("forward"):
                    try:
                        return decide(text, app.forward)
                    except Exception:
                        logger.error("forward failed")
                        return ScoreOutcome(500, {"reason": "error"}, "error", None, None, None, None)
            finally:
                app.gate.leave()

    return Handler


def build_app(forward, token, model_name, tracer=None, metrics=None):
    return App(
        forward=forward,
        token=token,
        tracer=tracer or NoopTracer(),
        model_name=model_name,
        metrics=metrics or Metrics(),
    )


def main():
    model_path = os.environ.get("MODEL_PATH", "")
    token = os.environ.get("SCORER_TOKEN", "")
    if not model_path:
        raise SystemExit("MODEL_PATH is not set")
    os.environ["OTEL_SERVICE_NAME"] = "ai-lens-scorer"
    from scorer.forward import LlamaForward
    from scorer.telemetry import build_telemetry

    forward = LlamaForward(model_path)
    tracer, metrics = build_telemetry()
    app = build_app(forward, token, forward.model_name, tracer, metrics)
    server = ThreadingHTTPServer(("0.0.0.0", 8787), make_handler(app))
    logger.info("listening on 8787 model=%s", forward.model_name)
    server.serve_forever()


if __name__ == "__main__":
    main()
