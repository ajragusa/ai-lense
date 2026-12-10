import json
import logging
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from scorer.curvature import ai_from_raw, curvature, curvature_matrix
from scorer.forward import ContextTooLong, ForwardResult, ai_from_mesmer
from scorer.server import MAX_BODY, _mesmer_requested, build_app
from scorer.telemetry import build_telemetry


PASSAGE = "The council met on Tuesday and stayed through the evening vote."
TOKEN = "secret-token"


class FixedForward:
    def __init__(self, token_count, raw=0.0, hold=None):
        self.token_count = token_count
        self.raw = raw
        self.hold = hold
        self.entered = threading.Event()

    def run(self, text):
        self.entered.set()
        if self.hold is not None:
            self.hold.wait(timeout=5)
        return ForwardResult(self.token_count, self.raw)


class LongForward:
    def run(self, text):
        raise ContextTooLong()


class MapForward:
    workers = 1

    def run(self, text):
        if text == "long passage":
            raise ContextTooLong()
        if text == "boom passage":
            raise RuntimeError("boom")
        if text == "short passage":
            return ForwardResult(10, 0.0)
        return ForwardResult(200, 0.0)


class MesmerBatch:
    def __init__(self):
        self.calls = []
        self.workers = 4

    def run(self, text):
        return self.run_many([text])[0]

    def run_many(self, texts):
        self.calls.append(list(texts))
        scored = []
        for text in texts:
            if text == "short":
                scored.append(ForwardResult(12, 0.1, ai=0.2))
            else:
                scored.append(ForwardResult(180, 0.91, ai=0.97))
        return scored


class ParallelForward:
    def __init__(self, workers):
        self.workers = workers
        self.peak = 0
        self._current = 0
        self._lock = threading.Lock()
        self.seen = []

    def run(self, text):
        with self._lock:
            self._current += 1
            self.peak = max(self.peak, self._current)
        time.sleep(0.08 if text == "first" else 0.02)
        with self._lock:
            self._current -= 1
            self.seen.append(text)
        return ForwardResult(200, 1.0 if text == "first" else 0.0)


def stop(server):
    server.shutdown()
    server.server_close()


def post(port, body, token=TOKEN, timeout=5):
    data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    headers = {"content-type": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(
        "http://127.0.0.1:" + str(port) + "/score",
        data=data,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        return error.code, payload


class CurvatureTests(unittest.TestCase):
    def test_flat_distribution_is_the_cut(self):
        logits = [0.0, 0.0, 0.0, 0.0]
        raw = curvature([(logits, 0), (logits, 3)])
        self.assertEqual(raw, 0.0)
        self.assertEqual(ai_from_raw(raw), 0.5)

    def test_peaked_true_token_is_above_the_cut(self):
        raw = curvature([([5.0, 0.0, 0.0, 0.0], 0)])
        self.assertGreater(raw, 0)
        self.assertGreater(ai_from_raw(raw), 0.5)
        self.assertLessEqual(ai_from_raw(raw), 1)

    def test_matrix_matches_the_row_sum(self):
        import numpy as np

        matrix = np.array(
            [
                [2.0, 0.5, -1.0, 0.25],
                [0.0, 3.0, 1.0, -2.0],
                [-0.5, 0.5, 4.0, 0.0],
            ],
            dtype=np.float64,
        )
        labels = [0, 3, 2]
        rows = [(matrix[index].tolist(), labels[index]) for index in range(len(labels))]
        self.assertAlmostEqual(curvature_matrix(matrix, labels), curvature(rows), places=6)

    def test_mesmer_score_is_one_minus_human(self):
        self.assertAlmostEqual(ai_from_mesmer([0.02, 0.97, 0.01]), 0.98)
        self.assertEqual(ai_from_mesmer([1.0, 0.0, 0.0]), 0.0)
        self.assertEqual(ai_from_mesmer([0.0, 0.2, 0.8]), 1.0)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.forward = FixedForward(token_count=200, raw=0.0)
        self.metrics = None
        self.app = build_app(self.forward, TOKEN, "stub.gguf")
        self.server = self.app.serve("127.0.0.1", 0)
        self.port = self.server.server_address[1]

    def tearDown(self):
        if self.server is not None:
            stop(self.server)
            self.server = None

    def test_short_passage_has_no_ai(self):
        self.forward.token_count = 20
        status, payload = post(self.port, {"text": "Too short."})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"reason": "not enough to score"})
        self.assertNotIn("ai", payload)

    def test_scored_passage_lands_on_the_cut(self):
        status, payload = post(self.port, {"text": PASSAGE})
        self.assertEqual(status, 200)
        self.assertEqual(payload["raw"], 0.0)
        self.assertEqual(payload["ai"], 0.5)
        self.assertGreaterEqual(payload["ai"], 0)
        self.assertLessEqual(payload["ai"], 1)

    def test_missing_token_is_401(self):
        status, payload = post(self.port, {"text": PASSAGE}, token=None)
        self.assertEqual(status, 401)
        self.assertNotIn("ai", payload)
        self.assertNotIn(PASSAGE, json.dumps(payload))

    def test_wrong_token_is_401(self):
        status, payload = post(self.port, {"text": PASSAGE}, token="wrong-token")
        self.assertEqual(status, 401)
        self.assertNotIn("wrong-token", json.dumps(payload))
        self.assertNotIn(PASSAGE, json.dumps(payload))

    def test_texts_come_back_as_one_array(self):
        self.forward = MapForward()
        stop(self.server)
        self.app = build_app(self.forward, TOKEN, "stub.gguf")
        self.server = self.app.serve("127.0.0.1", 0)
        self.port = self.server.server_address[1]
        status, payload = post(
            self.port,
            {"texts": ["scored passage", "short passage", "long passage", "boom passage"]},
        )
        self.assertEqual(status, 200)
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 4)
        self.assertEqual(payload[0]["ai"], 0.5)
        self.assertEqual(payload[0]["raw"], 0.0)
        self.assertEqual(payload[1], {"reason": "not enough to score"})
        self.assertNotIn("ai", payload[1])
        self.assertEqual(payload[2], {"reason": "passage exceeds context"})
        self.assertEqual(payload[3], {"reason": "error"})
        self.assertEqual(self.app.metrics.requests, 4)

    def test_parallel_passages_keep_request_order(self):
        forward = ParallelForward(workers=4)
        stop(self.server)
        self.server = None
        app = build_app(forward, TOKEN, "stub.gguf")
        server = app.serve("127.0.0.1", 0)
        try:
            status, payload = post(
                server.server_address[1],
                {"texts": ["first", "second", "third", "fourth"]},
                timeout=5,
            )
            self.assertEqual(status, 200)
            self.assertGreater(forward.peak, 1)
            self.assertEqual(payload[0]["raw"], 1.0)
            self.assertEqual([item["raw"] for item in payload[1:]], [0.0, 0.0, 0.0])
            self.assertEqual(len(forward.seen), 4)
        finally:
            stop(server)

    def test_texts_are_not_logged(self):
        unique = "UNIQUE_BULK_PASSAGE_NOT_IN_LOGS"
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Grab()
        logger = logging.getLogger("ai-lens-scorer")
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            post(self.port, {"texts": [unique, PASSAGE]})
        finally:
            logger.removeHandler(handler)
        self.assertTrue(records)
        self.assertNotIn(unique, "\n".join(records))
        self.assertNotIn(TOKEN, "\n".join(records))

    def test_mesmer_batch_uses_one_forward(self):
        forward = MesmerBatch()
        stop(self.server)
        self.server = None
        app = build_app(forward, TOKEN, "mesmer-ai-detector-4b")
        server = app.serve("127.0.0.1", 0)
        try:
            status, one = post(server.server_address[1], {"text": "a long enough passage"})
            self.assertEqual(status, 200)
            self.assertAlmostEqual(one["ai"], 0.97)
            self.assertAlmostEqual(one["raw"], 0.91)
            status, payload = post(
                server.server_address[1],
                {"texts": ["a long enough passage", "short", "another long passage"]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(forward.calls), 2)
            self.assertEqual(forward.calls[1], ["a long enough passage", "short", "another long passage"])
            self.assertAlmostEqual(payload[0]["ai"], 0.97)
            self.assertEqual(payload[1], {"reason": "not enough to score"})
            self.assertAlmostEqual(payload[2]["ai"], 0.97)
        finally:
            stop(server)

    def test_mesmer_path_follows_the_model_name(self):
        previous = os.environ.get("SCORER_FORWARD")
        os.environ["SCORER_FORWARD"] = "mesmer"
        try:
            self.assertTrue(_mesmer_requested("/tmp/model.gguf"))
        finally:
            if previous is None:
                os.environ.pop("SCORER_FORWARD", None)
            else:
                os.environ["SCORER_FORWARD"] = previous
        self.assertFalse(_mesmer_requested("/tmp/model.gguf"))
        self.assertTrue(_mesmer_requested("mesmertech/mesmer-ai-detector-4b"))

    def test_empty_texts_is_400(self):
        status, payload = post(self.port, {"texts": []})
        self.assertEqual(status, 400)
        self.assertNotIn("ai", payload)

    def test_body_over_the_limit_is_refused(self):
        blob = b'{"text":"' + (b"a" * (MAX_BODY + 1)) + b'"}'
        status, payload = post(self.port, blob)
        self.assertEqual(status, 413)
        self.assertNotIn("ai", payload)

    def test_context_overflow_is_refused(self):
        stop(self.server)
        self.server = None
        app = build_app(LongForward(), TOKEN, "stub.gguf")
        server = app.serve("127.0.0.1", 0)
        try:
            status, payload = post(server.server_address[1], {"text": PASSAGE})
            self.assertEqual(status, 400)
            self.assertNotIn(PASSAGE, json.dumps(payload))
        finally:
            stop(server)

    def test_ninth_waiter_is_429(self):
        stop(self.server)
        self.server = None
        hold = threading.Event()
        forward = FixedForward(token_count=200, raw=0.0, hold=hold)
        app = build_app(forward, TOKEN, "stub.gguf")
        server = app.serve("127.0.0.1", 0)
        port = server.server_address[1]
        results = []
        lock = threading.Lock()

        def call():
            outcome = post(port, {"text": PASSAGE}, timeout=5)
            with lock:
                results.append(outcome)

        try:
            first = threading.Thread(target=call)
            first.start()
            self.assertTrue(forward.entered.wait(2))
            waiters = [threading.Thread(target=call) for _ in range(8)]
            for waiter in waiters:
                waiter.start()
            deadline = time.time() + 2
            while time.time() < deadline:
                with app.gate._mu:
                    if app.gate._waiting >= 8:
                        break
                time.sleep(0.01)
            else:
                self.fail("eight requests did not start waiting")
            status, payload = post(port, {"text": PASSAGE}, timeout=2)
            self.assertEqual(status, 429)
            self.assertNotIn("ai", payload)
            hold.set()
            first.join(timeout=5)
            for waiter in waiters:
                waiter.join(timeout=5)
        finally:
            hold.set()
            stop(server)

    def test_passage_is_not_logged(self):
        unique = "UNIQUE_PASSAGE_NOT_IN_LOGS"
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Grab()
        logger = logging.getLogger("ai-lens-scorer")
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            post(self.port, {"text": unique})
        finally:
            logger.removeHandler(handler)
        self.assertTrue(records)
        self.assertNotIn(unique, "\n".join(records))
        self.assertNotIn(TOKEN, "\n".join(records))

    def test_stubbed_p95_stays_under_50ms(self):
        post(self.port, {"text": PASSAGE})
        samples = []
        for _ in range(20):
            started = time.perf_counter()
            status, payload = post(self.port, {"text": PASSAGE})
            samples.append((time.perf_counter() - started) * 1000)
            self.assertEqual(status, 200)
            self.assertEqual(payload["ai"], 0.5)
        samples.sort()
        p95 = samples[int(len(samples) * 0.95)]
        self.assertLess(p95, 50, "p95 " + format(p95, ".3f") + " ms")
        self.assertGreaterEqual(self.app.metrics.requests, 21)
        self.assertTrue(self.app.metrics.forward_ms)
        self.assertTrue(self.app.metrics.scores)


class TelemetryTests(unittest.TestCase):
    def test_collector_unset_still_scores(self):
        os.environ.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)
        tracer, metrics = build_telemetry()
        app = build_app(FixedForward(200, 0.0), TOKEN, "stub.gguf", tracer, metrics)
        server = app.serve("127.0.0.1", 0)
        try:
            status, payload = post(server.server_address[1], {"text": PASSAGE})
            self.assertEqual(status, 200)
            self.assertEqual(payload["ai"], 0.5)
        finally:
            stop(server)

    def test_otlp_listener_gets_spans_without_secrets(self):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        posts = []

        class Collector(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                posts.append(self.rfile.read(length))
                body = b"{}"
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                return

        collector = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
        thread = threading.Thread(target=collector.serve_forever, daemon=True)
        thread.start()
        passage = "UNIQUE_PASSAGE_SHOULD_NOT_EXPORT"
        token = "UNIQUE_BEARER_SHOULD_NOT_EXPORT"
        try:
            endpoint = "http://127.0.0.1:" + str(collector.server_address[1]) + "/v1/traces"
            memory = InMemorySpanExporter()
            provider = TracerProvider(resource=Resource.create({"service.name": "ai-lens-scorer"}))
            provider.add_span_processor(SimpleSpanProcessor(memory))
            provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
            app = build_app(
                FixedForward(180, 0.0),
                token,
                "model.gguf",
                provider.get_tracer("ai-lens-scorer"),
            )
            server = app.serve("127.0.0.1", 0)
            try:
                status, payload = post(server.server_address[1], {"text": passage}, token=token)
                self.assertEqual(status, 200)
                self.assertIn("ai", payload)
            finally:
                stop(server)
            provider.force_flush()
            spans = memory.get_finished_spans()
            names = sorted(span.name for span in spans)
            self.assertEqual(names, ["POST /score", "forward"])
            parent = next(span for span in spans if span.name == "POST /score")
            child = next(span for span in spans if span.name == "forward")
            self.assertEqual(child.parent.span_id, parent.context.span_id)
            self.assertEqual(parent.attributes["result"], "score")
            self.assertEqual(parent.attributes["token_count"], 180)
            self.assertEqual(parent.attributes["model"], "model.gguf")
            self.assertEqual(parent.attributes["ai"], 0.5)
            self.assertEqual(parent.attributes["raw"], 0.0)
            self.assertEqual(parent.resource.attributes["service.name"], "ai-lens-scorer")
            blob = b"".join(posts)
            self.assertIn(b"POST /score", blob)
            self.assertIn(b"forward", blob)
            self.assertNotIn(passage.encode(), blob)
            self.assertNotIn(token.encode(), blob)
            for span in spans:
                rendered = json.dumps(dict(span.attributes), default=str)
                self.assertNotIn(passage, rendered)
                self.assertNotIn(token, rendered)
        finally:
            stop(collector)


if __name__ == "__main__":
    unittest.main()
