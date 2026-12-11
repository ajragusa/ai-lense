import json
import logging
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from scorer.curvature import ai_from_raw, curvature, curvature_matrix
from scorer.forward import (
    MIN_SCORE_TOKENS,
    ContextTooLong,
    ForwardPool,
    ForwardResult,
    LlamaForward,
    MesmerForward,
    ai_from_mesmer,
    resolve_gpu_layers,
    should_eval,
    too_small,
)
from scorer.mesmer_speed import (
    WARMUP_TEXT,
    configure_threads,
    dequant_rows,
    fastest_thread_count,
    freeze_quantized_linears,
    install_fp32_linear,
    measure_page_seconds,
    prefer_fp32,
    thread_candidates,
    usable_cpus,
    call_on_cpu,
    choose_mesmer_device,
    prepare_mesmer,
    read_meminfo,
    room_to_expand,
)
from scorer.server import (
    MAX_BODY,
    _forward_kind,
    _mesmer_requested,
    _resolve_model_path,
    _score_many,
    _smaug_batch,
    _worker_settings,
    build_app,
    listen_address,
)
from scorer.smaug import (
    MIN_WORDS,
    SmaugForward,
    _chunks,
    _from_pretrained,
    _probe_int8,
    _requested_compute,
    _encoder_hiddens,
    _tail_attention_masks,
    _window_units,
    ai_from_smaug,
    apply_smaug_compute,
    choose_smaug_compute,
    choose_smaug_device,
    choose_smaug_runtime,
)
from scorer.spans import install, span
from scorer.telemetry import build_telemetry, flush, shutdown


PASSAGE = (
    "The council met on Tuesday and stayed through the evening vote. "
    "They read the minutes aloud before anyone left the chamber."
)
TOKEN = "secret-token"


def require_torch(test):
    try:
        import torch
    except ImportError:
        test.skipTest("torch is not installed")
    return torch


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

    def __init__(self):
        self.seen = []

    def run(self, text):
        self.seen.append(text)
        if "long passage" in text:
            raise ContextTooLong()
        if "boom passage" in text:
            raise RuntimeError("boom")
        if "short passage" in text:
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
        time.sleep(0.08 if text.startswith("first") else 0.02)
        with self._lock:
            self._current -= 1
            self.seen.append(text)
        return ForwardResult(200, 1.0 if text.startswith("first") else 0.0)


def stop(server):
    server.shutdown()
    server.server_close()


def _read_response(sock):
    sock.settimeout(2)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    while len(rest) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        rest += chunk
    return head + b"\r\n\r\n" + rest[:length]


def post(port, body, token=TOKEN, timeout=5, headers=None):
    data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    request_headers = {"content-type": "application/json"}
    if token is not None:
        request_headers["Authorization"] = "Bearer " + token
    if headers:
        request_headers.update(headers)
    headers = request_headers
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
        self.assertAlmostEqual(
            curvature_matrix(matrix, labels), curvature(rows), places=6
        )

    def test_float32_matrix_matches_the_row_sum(self):
        import numpy as np

        rng = np.random.default_rng(1)
        matrix = rng.normal(size=(8, 64)).astype(np.float32)
        labels = rng.integers(0, 64, size=8)
        rows = [(matrix[index].tolist(), int(labels[index])) for index in range(8)]
        self.assertAlmostEqual(
            curvature_matrix(matrix, labels), curvature(rows), places=4
        )

    def test_mesmer_score_is_one_minus_human(self):
        self.assertAlmostEqual(ai_from_mesmer([0.02, 0.97, 0.01]), 0.98)
        self.assertEqual(ai_from_mesmer([1.0, 0.0, 0.0]), 0.0)
        self.assertEqual(ai_from_mesmer([0.0, 0.2, 0.8]), 1.0)

    def test_smaug_score_puts_assisted_in_the_middle_band(self):
        human = {"human": 1.0, "ai_assisted": 0.0, "ai_generated": 0.0}
        assisted = {"human": 0.0, "ai_assisted": 1.0, "ai_generated": 0.0}
        generated = {"human": 0.0, "ai_assisted": 0.0, "ai_generated": 1.0}
        mixed = {"human": 0.05, "ai_assisted": 0.05, "ai_generated": 0.9}
        self.assertEqual(ai_from_smaug(human), 0.0)
        self.assertAlmostEqual(ai_from_smaug(assisted), 0.6)
        self.assertEqual(ai_from_smaug(generated), 1.0)
        self.assertAlmostEqual(ai_from_smaug(mixed), 0.93)
        self.assertEqual(ai_from_smaug({"ai_generated": 0.9, "ai_assisted": 0.9}), 1.0)
        self.assertEqual(ai_from_smaug(None), 0.0)
        self.assertEqual(MIN_WORDS, 50)


class ForwardSpeedTests(unittest.TestCase):
    def _llama(self, model, n_ctx=512):
        forward = LlamaForward.__new__(LlamaForward)
        forward.llm = model
        forward.n_ctx = n_ctx
        forward._eval_lock = threading.Lock()
        forward._tokenize_lock = threading.Lock()
        return forward

    def test_tiny_passage_skips_tokenize(self):
        class Model:
            def tokenize(self, data, add_bos=True):
                raise AssertionError("tokenize")

            def eval(self, tokens):
                raise AssertionError("eval")

        forward = self._llama(Model())
        tiny = "a" * (MIN_SCORE_TOKENS - 2)
        borderline = "a" * (MIN_SCORE_TOKENS - 1)
        self.assertTrue(too_small(tiny))
        self.assertFalse(too_small(borderline))
        self.assertTrue(too_small(""))
        scored = forward.run(tiny)
        self.assertEqual(scored.token_count, len(tiny))
        self.assertLess(scored.token_count, MIN_SCORE_TOKENS)

    def test_short_passage_does_not_eval(self):
        class Model:
            def __init__(self):
                self.evals = 0

            def tokenize(self, data, add_bos=True):
                return [1, 2, 3]

            def reset(self):
                raise AssertionError("reset")

            def eval(self, tokens):
                self.evals += 1

        forward = self._llama(Model())
        scored = forward.run("a" * MIN_SCORE_TOKENS)
        self.assertEqual(scored.token_count, 3)
        self.assertEqual(forward.llm.evals, 0)
        self.assertEqual(MIN_SCORE_TOKENS, 60)
        self.assertFalse(should_eval(59, 512))
        self.assertTrue(should_eval(60, 512))

    def test_scored_passage_evals_once(self):
        import numpy as np

        class Model:
            def __init__(self):
                self.evals = 0
                self.scores = np.zeros((200, 8), dtype=np.float32)

            def tokenize(self, data, add_bos=True):
                return [1] + [0] * 119

            def reset(self):
                return None

            def eval(self, tokens):
                self.evals += 1
                self.seen = len(tokens)

        forward = self._llama(Model())
        scored = forward.run("a" * 120)
        self.assertEqual(forward.llm.evals, 1)
        self.assertEqual(forward.llm.seen, 120)
        self.assertEqual(scored.token_count, 120)
        self.assertEqual(scored.raw, 0.0)

    def test_context_overflow_does_not_eval(self):
        class Model:
            def tokenize(self, data, add_bos=True):
                return list(range(600))

            def eval(self, tokens):
                raise AssertionError("eval")

        forward = self._llama(Model())
        with self.assertRaises(ContextTooLong):
            forward.run("a" * 600)

    def test_pool_frees_the_model_before_curvature(self):
        class Probe:
            def __init__(self):
                self.free = False
                self.model_name = "probe"

            def eval_passage(self, text):
                return text

            def finish(self, text):
                self.free = pool._idle.qsize() == 1
                return ForwardResult(MIN_SCORE_TOKENS, 0.25)

        probe = Probe()
        pool = ForwardPool([probe])
        scored = pool.run("a" * 120)
        self.assertTrue(probe.free)
        self.assertEqual(scored.token_count, MIN_SCORE_TOKENS)
        self.assertAlmostEqual(scored.raw, 0.25)

    def test_mesmer_skips_short_texts(self):
        class Encoding:
            def __init__(self, text):
                self.ids = [0] * (12 if text.startswith("s") else 140)

        class Detector:
            def __init__(self):
                self.texts = None
                self.encoded = []
                self.tok = self

            def encode(self, text, add_special_tokens=False):
                self.encoded.append(text)
                return Encoding(text)

            def predict(self, texts):
                self.texts = list(texts)
                return [[0.2, 0.7, 0.1] for _ in texts]

        forward = MesmerForward.__new__(MesmerForward)
        forward.detector = Detector()
        forward._normalize = lambda text: text
        medium = "s" + ("a" * 120)
        long = "b" * 140
        scored = forward.run_many(["short", medium, long])
        self.assertEqual(forward.detector.encoded, [medium, long])
        self.assertEqual(forward.detector.texts, [long])
        self.assertEqual(scored[0].token_count, len("short"))
        self.assertIsNone(scored[0].ai)
        self.assertEqual(scored[1].token_count, 12)
        self.assertIsNone(scored[1].ai)
        self.assertAlmostEqual(scored[2].ai, 0.8)
        self.assertAlmostEqual(scored[2].raw, 0.7)

    def test_pool_ignores_a_short_passage_while_eval_runs(self):
        class Probe:
            def __init__(self):
                self.model_name = "probe"
                self.in_eval = threading.Event()
                self.release = threading.Event()

            def peek(self, text):
                if "skip" in text:
                    return ForwardResult(15, 0.0)
                return None

            def eval_passage(self, text):
                self.in_eval.set()
                self.release.wait(2)
                return ForwardResult(MIN_SCORE_TOKENS, 0.1)

        probe = Probe()
        pool = ForwardPool([probe])
        holder = threading.Thread(target=lambda: pool.run("b" * 140))
        holder.start()
        self.assertTrue(probe.in_eval.wait(1))
        started = time.perf_counter()
        tiny = pool.run("Hi")
        skipped = pool.run("skip " + ("a" * 120))
        elapsed = time.perf_counter() - started
        probe.release.set()
        holder.join(2)
        self.assertLess(elapsed, 0.3)
        self.assertEqual(tiny.token_count, len("Hi"))
        self.assertEqual(skipped.token_count, 15)
        self.assertLess(skipped.token_count, MIN_SCORE_TOKENS)

    def test_next_passage_starts_while_curvature_runs(self):
        class OneModel:
            overlap = True
            workers = 1

            def __init__(self):
                self.first_released = threading.Event()
                self.second_entered = threading.Event()
                self._lock = threading.Lock()
                self.saw_overlap = False

            def run(self, text):
                if text == "second":
                    self.first_released.wait(0.3)
                    self.second_entered.set()
                    with self._lock:
                        time.sleep(0.01)
                    return ForwardResult(MIN_SCORE_TOKENS, 0.0)
                with self._lock:
                    time.sleep(0.02)
                self.first_released.set()
                self.saw_overlap = self.second_entered.wait(0.3)
                return ForwardResult(MIN_SCORE_TOKENS, 0.0)

        forward = OneModel()
        outcomes = _score_many(build_app(forward, TOKEN, "stub"), ["first", "second"])
        self.assertTrue(forward.saw_overlap)
        self.assertEqual(
            [item.token_count for item in outcomes],
            [MIN_SCORE_TOKENS, MIN_SCORE_TOKENS],
        )

    def test_gpu_layers_follow_the_device(self):
        self.assertEqual(resolve_gpu_layers(None, False, True), 0)
        self.assertEqual(resolve_gpu_layers(None, True, False), 0)
        self.assertEqual(resolve_gpu_layers(None, True, True), -1)
        self.assertEqual(resolve_gpu_layers(0, True, True), 0)
        self.assertEqual(resolve_gpu_layers(20, False, False), 20)

    def test_gpu_resident_model_is_one_worker(self):
        previous = os.environ.pop("SCORER_WORKERS", None)
        try:
            workers, threads = _worker_settings(gpu_resident=True)
            self.assertEqual(workers, 1)
            self.assertGreaterEqual(threads, 1)
            cpu_workers, _threads = _worker_settings(gpu_resident=False)
            self.assertGreaterEqual(cpu_workers, 1)
            self.assertLessEqual(cpu_workers, 4)
        finally:
            if previous is not None:
                os.environ["SCORER_WORKERS"] = previous
        os.environ["SCORER_WORKERS"] = "3"
        try:
            workers, _threads = _worker_settings(gpu_resident=True)
            self.assertEqual(workers, 3)
        finally:
            os.environ.pop("SCORER_WORKERS", None)


class MesmerSpeedTests(unittest.TestCase):
    def test_int8_linears_expand_once_and_match_the_per_forward_dequant(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")

        class Backbone(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.proj = torch.nn.Module()
                self.proj.weight = torch.randint(-40, 40, (16416, 8), dtype=torch.int8)
                self.proj.scale = torch.rand(16416) * 0.02 + 0.001
                self.kept = torch.nn.Module()
                self.kept.weight = torch.ones(4, 4)

        class Detector:
            def __init__(self):
                self.backbone = Backbone()
                self.calls = []

            def predict(self, texts):
                self.calls.append(list(texts))

        detector = Detector()
        weight = detector.backbone.proj.weight.clone()
        scale = detector.backbone.proj.scale.clone()
        expected = (weight.float() * scale.float()[:, None]).to(torch.bfloat16)
        threads, frozen = prepare_mesmer(detector, int8=True)
        self.assertGreaterEqual(threads, 1)
        self.assertEqual(frozen, 1)
        self.assertIsNone(detector.backbone.proj.scale)
        self.assertEqual(detector.backbone.proj.weight.dtype, torch.bfloat16)
        self.assertTrue(torch.equal(detector.backbone.proj.weight, expected))
        self.assertTrue(
            torch.equal(detector.backbone.proj.weight, dequant_rows(weight, scale))
        )
        self.assertTrue(torch.equal(detector.backbone.kept.weight, torch.ones(4, 4)))
        self.assertEqual(detector.calls, [[WARMUP_TEXT]])

    def test_bf16_load_still_warms_up_without_expanding(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")
        del torch

        class Detector:
            def __init__(self):
                self.calls = []

            def predict(self, texts):
                self.calls.append(list(texts))

        detector = Detector()
        threads, frozen = prepare_mesmer(detector, int8=False)
        self.assertGreaterEqual(threads, 1)
        self.assertEqual(frozen, 0)
        self.assertEqual(detector.calls, [[WARMUP_TEXT]])

    def test_tight_memory_leaves_the_int8_weights_packed(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")

        import scorer.mesmer_speed as speed

        class Backbone(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.proj = torch.nn.Module()
                self.proj.weight = torch.zeros(8, 4, dtype=torch.int8)
                self.proj.scale = torch.ones(8)

        class Detector:
            def __init__(self):
                self.backbone = Backbone()
                self.calls = []

            def predict(self, texts):
                self.calls.append(list(texts))

        detector = Detector()
        original = speed.available_ram
        speed.available_ram = lambda: 0
        try:
            _threads, frozen = speed.prepare_mesmer(detector, int8=True)
        finally:
            speed.available_ram = original
        self.assertEqual(frozen, 0)
        self.assertEqual(detector.backbone.proj.weight.dtype, torch.int8)
        self.assertIsNotNone(detector.backbone.proj.scale)
        self.assertEqual(detector.calls, [[WARMUP_TEXT]])

    def test_expansion_needs_a_margin_of_free_ram(self):
        margin = 512 * 1024 * 1024
        self.assertTrue(room_to_expand(1000, 1000 + margin))
        self.assertFalse(room_to_expand(1000, 1000 + margin - 1))

    def test_reclaimable_cache_counts_as_room_to_expand(self):
        info = read_meminfo("MemFree:           100 kB\nMemAvailable:     8000000 kB\n")
        self.assertEqual(info["MemFree"], 100 * 1024)
        self.assertEqual(info["MemAvailable"], 8000000 * 1024)
        self.assertFalse(room_to_expand(1000, info["MemFree"]))
        self.assertTrue(room_to_expand(1000, info["MemAvailable"]))

    def test_a_failing_recurrence_keeps_the_eager_kernel(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")

        import scorer.mesmer_speed as speed

        class Kernel:
            def __init__(self):
                self.calls = 0

            def delta(self, *args, **kwargs):
                self.calls += 1
                return ("eager", None)

        class Layer:
            def __init__(self, kernel):
                self.mixer = type("Mixer", (), {})()
                self.mixer.k = kernel

        class Backbone(torch.nn.Module):
            def __init__(self, layer):
                super().__init__()
                self.layers = [layer]

        class Detector:
            def __init__(self, kernels):
                self.device = "cuda"
                self.kernels = kernels
                self.kernel = Kernel()
                self.backbone = Backbone(Layer(self.kernel))
                self.calls = []

            def predict(self, texts):
                self.backbone.layers[0].mixer.k.delta(torch.zeros(1, 2))
                self.calls.append(list(texts))

        def boom(*args, **kwargs):
            raise RuntimeError("recurrence failed")

        module = sys.modules.get("mesmer_detector")
        fake = type(sys)("mesmer_detector")
        fake.torch_chunk_gated_delta_rule = boom
        sys.modules["mesmer_detector"] = fake
        detector = Detector("torch")
        try:
            threads, frozen = speed.prepare_mesmer(detector, int8=False)
            fla = Detector("fla")
            speed.prepare_mesmer(fla, int8=False)
        finally:
            if module is None:
                sys.modules.pop("mesmer_detector", None)
            else:
                sys.modules["mesmer_detector"] = module
        self.assertGreaterEqual(threads, 1)
        self.assertEqual(frozen, 0)
        self.assertFalse(detector.fast_delta)
        self.assertEqual(detector.calls, [[WARMUP_TEXT]])
        self.assertEqual(detector.kernel.calls, 1)
        self.assertEqual(detector.kernel.delta(torch.zeros(1)), ("eager", None))
        self.assertFalse(fla.fast_delta)
        self.assertEqual(fla.kernel.delta(torch.zeros(1)), ("eager", None))

    def test_recurrence_result_stays_on_the_incoming_device(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")

        seen = []

        def rule(*args, **kwargs):
            seen.append(args[0].device.type)
            self.assertEqual(kwargs["g"].device.type, "cpu")
            return args[0] + 1, None

        query = torch.zeros(2, 3)
        out, state = call_on_cpu(rule, (query,), {"g": torch.ones(2)})
        self.assertEqual(seen, ["cpu"])
        self.assertTrue(torch.equal(out, torch.ones(2, 3)))
        self.assertIsNone(state)
        self.assertEqual(out.device, query.device)

    def test_a_crowded_gpu_keeps_mesmer_on_cpu(self):
        self.assertEqual(choose_mesmer_device(None, None), None)
        self.assertEqual(choose_mesmer_device(None, 12 * 1024**3), None)
        self.assertEqual(choose_mesmer_device(None, 1024**3), "cpu")
        self.assertEqual(choose_mesmer_device("cuda", 1024**3), "cuda")
        self.assertEqual(choose_mesmer_device("cpu", 12 * 1024**3), "cpu")

    def test_fp32_is_chosen_only_when_it_is_clearly_faster(self):
        self.assertTrue(prefer_fp32(1.6, 1.0))
        self.assertFalse(prefer_fp32(1.5, 1.0))
        self.assertFalse(prefer_fp32(1.0, 2.0))

    def test_thread_candidates_cover_powers_of_two(self):
        self.assertEqual(thread_candidates(1), [1])
        self.assertEqual(thread_candidates(4), [1, 2, 4])
        self.assertEqual(thread_candidates(6), [1, 2, 4, 6])
        self.assertEqual(thread_candidates(8), [1, 2, 4, 8])

    def test_a_slower_extra_thread_count_is_dropped(self):
        self.assertEqual(
            fastest_thread_count([(1, 0.28), (2, 0.14), (4, 0.08), (8, 2.1)]), 4
        )
        self.assertEqual(fastest_thread_count([(1, 0.28), (2, 0.14), (4, 0.08)]), 4)
        self.assertEqual(
            fastest_thread_count([(1, 0.20), (2, 0.10), (4, 0.08), (8, 0.04)]), 8
        )
        self.assertEqual(fastest_thread_count([(4, 0.077), (8, 0.080)]), 8)
        self.assertEqual(fastest_thread_count([(1, 0.28)]), 1)

    def test_eight_threads_lose_the_page_projection_on_four_cores(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")
        del torch
        if usable_cpus() != 4:
            self.skipTest("the 8-thread stall was measured on 4 cpus")
        four = measure_page_seconds(4)
        eight = measure_page_seconds(8)
        self.assertEqual(
            fastest_thread_count([(1, four * 4), (4, four), (8, eight)]), 4
        )
        self.assertGreater(
            eight,
            four * 2,
            "4 threads %.1f ms, 8 threads %.1f ms" % (four * 1000, eight * 1000),
        )
        configure_threads()

    def test_fp32_linear_matches_the_rounded_product(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")

        class Layer(torch.nn.Module):
            def __init__(self, weight, scale):
                super().__init__()
                self.weight = weight
                self.scale = scale

            def forward(self, activations):
                weight = (
                    self.weight
                    if self.scale is None
                    else dequant_rows(self.weight, self.scale)
                )
                return torch.nn.functional.linear(activations, weight)

        generator = torch.Generator().manual_seed(1)
        bf16 = Layer(torch.randn(8, 4, dtype=torch.bfloat16, generator=generator), None)
        install_fp32_linear(bf16)
        activations = torch.randn(2, 5, 4, dtype=torch.bfloat16, generator=generator)
        with torch.autocast(device_type="cpu", dtype=torch.bfloat16):
            got = bf16(activations)
        expect = torch.nn.functional.linear(
            activations.float(), bf16.weight.float()
        ).to(torch.bfloat16)
        self.assertTrue(torch.equal(got, expect))
        self.assertEqual(bf16.weight.dtype, torch.bfloat16)

        packed = torch.randint(-20, 20, (6, 4), dtype=torch.int8, generator=generator)
        scale = torch.rand(6, generator=generator) * 0.02 + 0.001
        int8 = Layer(packed, scale)
        install_fp32_linear(int8)
        with torch.autocast(device_type="cpu", dtype=torch.bfloat16):
            got = int8(activations)
        decoded = dequant_rows(packed, scale)
        expect = torch.nn.functional.linear(activations.float(), decoded.float()).to(
            torch.bfloat16
        )
        self.assertTrue(torch.equal(got, expect))
        self.assertEqual(int8.weight.dtype, torch.int8)
        self.assertIsNotNone(int8.scale)

    def test_cuda_keeps_the_bf16_linears(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")

        import scorer.mesmer_speed as speed

        class Backbone(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.proj = torch.nn.Module()
                self.proj.weight = torch.ones(4, 4, dtype=torch.bfloat16)
                self.proj.scale = None

        class Detector:
            def __init__(self):
                self.backbone = Backbone()
                self.device = "cuda"
                self.calls = []

            def predict(self, texts):
                self.calls.append(list(texts))

        detector = Detector()
        original = speed.fp32_linear_is_faster
        speed.fp32_linear_is_faster = lambda: True
        try:
            _threads, frozen = speed.prepare_mesmer(detector, int8=False)
        finally:
            speed.fp32_linear_is_faster = original
        self.assertEqual(frozen, 0)
        self.assertEqual(detector.compute, "bf16")
        self.assertFalse(getattr(detector.backbone.proj, "_fp32_linear", False))

    def test_page_linears_finish_within_a_minute_without_fast_bf16(self):
        """The Scotty post is 4 groups. On AVX2 the chosen page linears stay under 30 seconds."""
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")
        del torch
        mkldnn = __import__("torch").backends.mkldnn
        if not mkldnn.is_available():
            self.skipTest("mkldnn is not available")

        script = r"""
import time
import torch
import torch.nn.functional as F
from scorer.mesmer_speed import (
    PAGE_K, PAGE_M, PAGE_N, PAGE_PROJECTIONS,
    configure_threads, install_fp32_linear, measure_linear_pair, prefer_fp32,
)

configure_threads()
bf16_s, fp32_s = measure_linear_pair()
chosen = prefer_fp32(bf16_s, fp32_s)

def residual_drift():
    generator = torch.Generator().manual_seed(3)
    hidden = torch.randn(32, 256, dtype=torch.bfloat16, generator=generator)
    weights = [(torch.randn(256, 256, generator=generator) / 16).to(torch.bfloat16) for _ in range(8)]

    def run(fp32):
        state = hidden
        for weight in weights:
            if fp32:
                with torch.autocast(device_type="cpu", enabled=False):
                    step = F.linear(state.float(), weight.float()).to(torch.bfloat16)
            else:
                with torch.autocast(device_type="cpu", dtype=torch.bfloat16):
                    step = F.linear(state, weight)
            state = state + F.silu(step)
        return state

    left, right = run(False), run(True)
    delta = (left.float() - right.float()).abs()
    scale = left.float().abs().mean().clamp(min=1e-6)
    return float(delta.max()), float(delta.mean() / scale)

class Layer(torch.nn.Module):
    def __init__(self, weight):
        super().__init__()
        self.weight = weight
        self.scale = None

    def forward(self, activations):
        return F.linear(activations, self.weight)

def page_seconds(fp32):
    generator = torch.Generator().manual_seed(1)
    layer = Layer(torch.randn(PAGE_N, PAGE_K, dtype=torch.bfloat16, generator=generator))
    activations = torch.randn(PAGE_M, PAGE_K, dtype=torch.bfloat16, generator=generator)
    if fp32:
        install_fp32_linear(layer)

    def run():
        with torch.autocast(device_type="cpu", dtype=torch.bfloat16):
            return layer(activations)

    run()
    best = None
    for _ in range(2):
        started = time.perf_counter()
        run()
        sample = time.perf_counter() - started
        best = sample if best is None else min(best, sample)
    return best

drift_max, drift_rel = residual_drift() if chosen else (0.0, 0.0)
page = page_seconds(chosen)
print("chosen", int(chosen))
print("bf16_probe", round(bf16_s, 6))
print("fp32_probe", round(fp32_s, 6))
print("page", round(page, 6))
print("budget", round(page * PAGE_PROJECTIONS, 3))
print("drift_max", round(drift_max, 6))
print("drift_rel", round(drift_rel, 6))
"""
        env = os.environ.copy()
        env["ONEDNN_MAX_CPU_ISA"] = "AVX2"
        completed = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        values = {}
        for line in completed.stdout.splitlines():
            key, _, raw = line.partition(" ")
            if key in (
                "chosen",
                "bf16_probe",
                "fp32_probe",
                "page",
                "budget",
                "drift_max",
                "drift_rel",
            ):
                values[key] = raw
        self.assertEqual(
            set(values),
            {
                "chosen",
                "bf16_probe",
                "fp32_probe",
                "page",
                "budget",
                "drift_max",
                "drift_rel",
            },
        )
        chosen = values["chosen"] == "1"
        self.assertEqual(
            chosen,
            prefer_fp32(float(values["bf16_probe"]), float(values["fp32_probe"])),
        )
        budget = float(values["budget"])
        self.assertLess(budget, 30.0, completed.stdout)
        if chosen:
            self.assertLess(float(values["drift_max"]), 0.25, completed.stdout)
            self.assertLess(float(values["drift_rel"]), 0.001, completed.stdout)

    def test_expanded_projection_is_faster_than_dequant_every_call(self):
        try:
            import torch
        except ImportError:
            self.skipTest("torch is not installed")
        mkldnn = getattr(torch.backends, "mkldnn", None)
        if mkldnn is None or not mkldnn.is_available():
            self.skipTest("mkldnn is not available")

        configure_threads()

        class Block(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.proj = torch.nn.Module()
                generator = torch.Generator().manual_seed(0)
                # One Mesmer MLP projection: hidden 2560, intermediate 9216, paragraph of 192 tokens.
                self.proj.weight = torch.randint(
                    -127, 127, (9216, 2560), dtype=torch.int8, generator=generator
                )
                self.proj.scale = torch.rand(9216, generator=generator) * 0.02 + 0.001

        block = Block()
        packed = block.proj.weight
        scale = block.proj.scale
        tokens = torch.randn(1, 192, 2560, dtype=torch.bfloat16)

        def per_forward():
            return torch.nn.functional.linear(tokens, dequant_rows(packed, scale))

        def best(fn, calls=4, samples=3):
            fn()
            elapsed = None
            last = None
            for _ in range(samples):
                started = time.perf_counter()
                for _call in range(calls):
                    last = fn()
                sample = time.perf_counter() - started
                elapsed = sample if elapsed is None else min(elapsed, sample)
            return elapsed / calls, last

        per_call, per_out = best(per_forward)
        self.assertEqual(freeze_quantized_linears(block), 1)

        def expanded():
            return torch.nn.functional.linear(tokens, block.proj.weight)

        frozen_call, frozen_out = best(expanded)
        self.assertTrue(torch.equal(per_out, frozen_out))
        speedup = per_call / frozen_call
        self.assertGreater(
            speedup,
            4,
            "per-forward "
            + format(per_call * 1000, ".2f")
            + " ms, expanded "
            + format(frozen_call * 1000, ".2f")
            + " ms",
        )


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
        self.forward.token_count = 59
        status, payload = post(self.port, {"text": "Too short."})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"reason": "not enough to score"})
        self.assertNotIn("ai", payload)
        self.assertFalse(self.forward.entered.is_set())
        self.forward.token_count = 59
        status, payload = post(self.port, {"text": PASSAGE})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"reason": "not enough to score"})
        self.assertNotIn("ai", payload)
        self.forward.token_count = 60
        status, payload = post(self.port, {"text": PASSAGE})
        self.assertEqual(status, 200)
        self.assertIn("ai", payload)

    def test_a_slow_score_sends_whitespace_before_the_json(self):
        import scorer.server as server

        previous = server.KEEPALIVE_INTERVAL
        server.KEEPALIVE_INTERVAL = 0.05
        stop(self.server)
        self.server = None
        hold = threading.Event()
        forward = FixedForward(token_count=200, raw=0.0, hold=hold)
        app = build_app(forward, TOKEN, "stub.gguf")
        running = app.serve("127.0.0.1", 0)
        port = running.server_address[1]
        found = {}

        def call():
            data = json.dumps({"text": PASSAGE}).encode("utf-8")
            request = urllib.request.Request(
                "http://127.0.0.1:" + str(port) + "/score",
                data=data,
                headers={
                    "content-type": "application/json",
                    "Authorization": "Bearer " + TOKEN,
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                found["status"] = response.status
                found["raw"] = response.read()

        worker = threading.Thread(target=call)
        try:
            worker.start()
            self.assertTrue(forward.entered.wait(2))
            time.sleep(0.16)
            hold.set()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            raw = found["raw"]
            self.assertEqual(found["status"], 200)
            self.assertIn(b"\n", raw.split(b"{", 1)[0])
            self.assertIn("ai", json.loads(raw.decode("utf-8")))
        finally:
            server.KEEPALIVE_INTERVAL = previous
            stop(running)

    def test_small_passage_does_not_wait_on_the_model(self):
        stop(self.server)
        self.server = None
        hold = threading.Event()
        forward = FixedForward(token_count=200, raw=0.0, hold=hold)
        app = build_app(forward, TOKEN, "stub.gguf")
        server = app.serve("127.0.0.1", 0)
        port = server.server_address[1]

        def call():
            post(port, {"text": PASSAGE}, timeout=5)

        try:
            worker = threading.Thread(target=call)
            worker.start()
            self.assertTrue(forward.entered.wait(2))
            started = time.perf_counter()
            status, payload = post(port, {"text": "Hi"}, timeout=1)
            elapsed = time.perf_counter() - started
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"reason": "not enough to score"})
            self.assertLess(elapsed, 0.3)
            status, payload = post(port, {"texts": ["Hi", "Yo"]}, timeout=1)
            self.assertEqual(status, 200)
            self.assertEqual(
                payload,
                [{"reason": "not enough to score"}, {"reason": "not enough to score"}],
            )
        finally:
            hold.set()
            worker.join(5)
            stop(server)

    def test_token_short_passage_does_not_wait_on_the_model(self):
        class PeekForward:
            def __init__(self):
                self.hold = threading.Event()
                self.entered = threading.Event()
                self.ran = []

            def peek(self, text):
                if "brief" in text:
                    return ForwardResult(20, 0.0)
                return None

            def run(self, text):
                self.entered.set()
                self.ran.append(text)
                self.hold.wait(5)
                return ForwardResult(180, 0.0)

        stop(self.server)
        self.server = None
        forward = PeekForward()
        app = build_app(forward, TOKEN, "stub.gguf")
        server = app.serve("127.0.0.1", 0)
        port = server.server_address[1]
        brief = ("a" * 140) + " brief"

        def call():
            post(port, {"text": PASSAGE}, timeout=5)

        try:
            worker = threading.Thread(target=call)
            worker.start()
            self.assertTrue(forward.entered.wait(2))
            started = time.perf_counter()
            status, payload = post(port, {"text": brief}, timeout=1)
            elapsed = time.perf_counter() - started
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"reason": "not enough to score"})
            self.assertLess(elapsed, 0.3)
            self.assertEqual(forward.ran, [PASSAGE])
            self.assertNotIn("brief", " ".join(forward.ran))
        finally:
            forward.hold.set()
            worker.join(5)
            stop(server)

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
        scored = ("scored passage " * 8).strip()
        longer = ("long passage " * 8).strip()
        boom = ("boom passage " * 8).strip()
        status, payload = post(
            self.port,
            {"texts": [scored, "short passage", longer, boom]},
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
        self.assertEqual(self.forward.seen, [scored, longer, boom])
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
                {
                    "texts": [
                        ("first " * 20).strip(),
                        ("second " * 20).strip(),
                        ("third " * 20).strip(),
                        ("fourth " * 20).strip(),
                    ]
                },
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
        unique = "UNIQUE_BULK_PASSAGE_NOT_IN_LOGS " * 4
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
            long_enough = ("a long enough passage " * 6).strip()
            another = ("another long passage " * 6).strip()
            status, one = post(server.server_address[1], {"text": long_enough})
            self.assertEqual(status, 200)
            self.assertAlmostEqual(one["ai"], 0.97)
            self.assertAlmostEqual(one["raw"], 0.91)
            status, payload = post(
                server.server_address[1],
                {"texts": [long_enough, "short", another]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(forward.calls), 2)
            self.assertEqual(forward.calls[1], [long_enough, another])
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

    def test_smaug_reply_keeps_the_verdict_and_skips_short_text(self):
        class Model:
            def __init__(self):
                self.texts = []
                self.batches = []

            def analyze(self, text, tokenizer, batch_size=8):
                self.texts.append(text)
                self.batches.append(batch_size)
                if "assisted" in text:
                    return {
                        "verdict": "Mixed",
                        "share": {
                            "human": 0.0,
                            "ai_assisted": 1.0,
                            "ai_generated": 0.0,
                        },
                        "segments": [
                            {
                                "label": "ai_assisted",
                                "start": 0,
                                "end": 12,
                                "confidence": 0.9,
                            }
                        ],
                        "words": 60,
                        "tokens": 80,
                        "short": False,
                        "text_scored": text,
                    }
                return {
                    "verdict": "AI",
                    "share": {"human": 0.05, "ai_assisted": 0.05, "ai_generated": 0.9},
                    "segments": [
                        {"label": "human", "start": 0, "end": 4, "confidence": 0.4},
                        "skip-me",
                        {"label": "ai_generated", "start": 5, "end": 5},
                    ],
                    "words": 80,
                    "tokens": 40,
                    "short": False,
                    "truncated": True,
                    "text_scored": text,
                }

        forward = SmaugForward.__new__(SmaugForward)
        forward.model = Model()
        forward.tokenizer = object()
        forward.batch_size = 4
        forward.workers = 1
        forward.model_name = "Smaug-AI-Text-Detector-E4B"
        stop(self.server)
        self.server = None
        app = build_app(forward, TOKEN, forward.model_name)
        server = app.serve("127.0.0.1", 0)
        try:
            assisted = "assisted " * 60
            generated = "UNIQUE_SMAUG_PASSAGE " * 60
            short = "tiny " * 49
            status, one = post(server.server_address[1], {"text": assisted.strip()})
            self.assertEqual(status, 200)
            self.assertAlmostEqual(one["ai"], 0.6)
            self.assertEqual(one["raw"], 0.0)
            self.assertEqual(one["verdict"], "Mixed")
            self.assertEqual(one["share"]["ai_assisted"], 1.0)
            self.assertEqual(
                one["segments"],
                [{"label": "ai_assisted", "start": 0, "end": 12, "confidence": 0.9}],
            )
            self.assertEqual(one["confidence"], 0.9)
            self.assertNotIn("text_scored", one)
            self.assertNotIn(assisted.strip(), json.dumps(one))
            status, payload = post(
                server.server_address[1],
                {"texts": [generated.strip(), short.strip(), assisted.strip()]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(forward.model.texts), 3)
            self.assertNotIn(short.strip(), forward.model.texts)
            self.assertEqual(forward.model.batches, [4, 4, 4])
            self.assertAlmostEqual(payload[0]["ai"], 0.93)
            self.assertEqual(payload[0]["raw"], 0.9)
            self.assertEqual(payload[0]["verdict"], "AI")
            self.assertTrue(payload[0]["truncated"])
            self.assertEqual(
                payload[0]["segments"],
                [{"label": "human", "start": 0, "end": 4, "confidence": 0.4}],
            )
            self.assertEqual(payload[0]["confidence"], 0.4)
            self.assertEqual(payload[2]["confidence"], 0.9)
            self.assertNotIn("UNIQUE_SMAUG_PASSAGE", json.dumps(payload[0]))
            self.assertEqual(payload[1], {"reason": "not enough to score"})
            self.assertAlmostEqual(payload[2]["ai"], 0.6)
        finally:
            stop(server)

    def test_smaug_resplits_a_long_unsure_passage(self):
        opening = (
            "It is a truth universally acknowledged, that a single man in possession of a "
            "good fortune, must be in want of a wife. However little known the feelings or "
            "views of such a man may be on his first entering a neighbourhood, this truth "
            "is so well fixed in the minds of the surrounding families, that he is "
            "considered the rightful property of some one or other of their daughters."
        )
        dialogue = (
            " My dear Mr. Bennet, said his lady to him one day, have you heard that "
            "Netherfield Park is let at last? Mr. Bennet replied that he had not. But it "
            "is, returned she; for Mrs. Long has just been here, and she told me all about "
            "it. Why, my dear, you must know, Mrs. Long says that Netherfield is taken by "
            "a young man of large fortune from the north of England; that he came down on "
            "Monday in a chaise and four to see the place."
        )
        passage = opening + dialogue
        pieces = _chunks(passage)
        self.assertEqual(len(pieces), 2)
        self.assertEqual(passage[pieces[0][0] : pieces[0][1]], opening)
        self.assertEqual(passage[pieces[1][0] : pieces[1][1]], dialogue)
        for start, end in pieces:
            self.assertGreaterEqual(len(passage[start:end].split()), MIN_WORDS)
            self.assertLessEqual(len(passage[start:end].split()), 100)

        class Model:
            def __init__(self):
                self.texts = []

            def analyze(self, text, tokenizer, batch_size=8):
                self.texts.append(text)
                if "universally" in text and "Netherfield" in text:
                    label, share, confidence, tokens = (
                        "ai_generated",
                        {"human": 0.0, "ai_assisted": 0.0, "ai_generated": 1.0},
                        0.637,
                        200,
                    )
                    verdict = "AI"
                elif "universally" in text:
                    label, share, confidence, tokens = (
                        "human",
                        {"human": 1.0, "ai_assisted": 0.0, "ai_generated": 0.0},
                        0.919,
                        80,
                    )
                    verdict = "Human"
                else:
                    label, share, confidence, tokens = (
                        "ai_generated",
                        {"human": 0.0, "ai_assisted": 0.0, "ai_generated": 1.0},
                        0.986,
                        90,
                    )
                    verdict = "AI"
                return {
                    "verdict": verdict,
                    "share": share,
                    "segments": [
                        {
                            "label": label,
                            "start": 0,
                            "end": len(text),
                            "confidence": confidence,
                        }
                    ],
                    "words": len(text.split()),
                    "tokens": tokens,
                    "short": False,
                    "text_scored": text,
                }

        forward = SmaugForward.__new__(SmaugForward)
        forward.model = Model()
        forward.tokenizer = object()
        forward.batch_size = 8
        scored = forward._analyze(passage)
        self.assertEqual(len(forward.model.texts), 3)
        self.assertEqual(scored.extra["verdict"], "Mixed")
        self.assertGreater(scored.extra["share"]["human"], 0.4)
        self.assertGreater(scored.extra["share"]["ai_generated"], 0.4)
        self.assertLess(scored.ai, 0.8)
        self.assertGreater(scored.ai, 0.4)
        self.assertEqual(scored.token_count, 80 + 90)
        labels = [segment["label"] for segment in scored.extra["segments"]]
        self.assertEqual(labels, ["human", "ai_generated"])
        self.assertNotIn(passage, str(scored.extra))

        sure = "Certain human prose. " + ("word " * 120)
        calls = []

        class Sure:
            def analyze(self, text, tokenizer, batch_size=8):
                calls.append(text)
                return {
                    "verdict": "Human",
                    "share": {"human": 1.0, "ai_assisted": 0.0, "ai_generated": 0.0},
                    "segments": [
                        {
                            "label": "human",
                            "start": 0,
                            "end": len(text),
                            "confidence": 0.99,
                        }
                    ],
                    "words": len(text.split()),
                    "tokens": 140,
                    "short": False,
                    "text_scored": text,
                }

        forward.model = Sure()
        scored = forward._analyze(sure.strip())
        self.assertEqual(len(calls), 1)
        self.assertEqual(scored.extra["verdict"], "Human")
        self.assertEqual(scored.ai, 0.0)

    def test_smaug_drops_a_generated_label_below_clear_confidence(self):
        class Model:
            def analyze(self, text, tokenizer, batch_size=8):
                if "human-label" in text:
                    label, confidence, share, verdict = (
                        "human",
                        0.90,
                        {"human": 1.0, "ai_assisted": 0.0, "ai_generated": 0.0},
                        "Human",
                    )
                elif "clear-generated" in text:
                    label, confidence, share, verdict = (
                        "ai_generated",
                        0.986,
                        {"human": 0.0, "ai_assisted": 0.0, "ai_generated": 1.0},
                        "AI",
                    )
                else:
                    label, confidence, share, verdict = (
                        "ai_generated",
                        0.937,
                        {"human": 0.0, "ai_assisted": 0.0, "ai_generated": 1.0},
                        "AI",
                    )
                return {
                    "verdict": verdict,
                    "share": share,
                    "segments": [
                        {
                            "label": label,
                            "start": 0,
                            "end": len(text),
                            "confidence": confidence,
                        }
                    ],
                    "words": len(text.split()),
                    "tokens": 80,
                    "short": False,
                    "text_scored": text,
                }

        forward = SmaugForward.__new__(SmaugForward)
        forward.model = Model()
        forward.tokenizer = object()
        forward.batch_size = 8
        weak = forward._analyze(("weak generated " * 30).strip())
        self.assertEqual(weak.extra["verdict"], "Human")
        self.assertEqual(weak.ai, 0.0)
        self.assertEqual(weak.extra["segments"][0]["label"], "human")
        self.assertEqual(weak.extra["segments"][0]["confidence"], 0.937)
        self.assertEqual(weak.extra["confidence"], 0.937)
        held = forward._analyze("A human-label passage. " + ("word " * 60))
        self.assertEqual(held.extra["verdict"], "Human")
        self.assertEqual(held.extra["segments"][0]["confidence"], 0.90)
        self.assertEqual(held.extra["confidence"], 0.9)
        clear = forward._analyze("Some clear-generated prose. " + ("word " * 60))
        self.assertEqual(clear.extra["verdict"], "AI")
        self.assertEqual(clear.ai, 1.0)
        self.assertEqual(clear.extra["segments"][0]["confidence"], 0.986)
        self.assertEqual(clear.extra["confidence"], 0.986)

    def test_smaug_page_batch_drops_a_weak_generated_label(self):
        import types

        torch = require_torch(self)

        module = types.ModuleType("fake_detector")

        def norm_text(text):
            return " ".join(str(text).split())

        def prepare(row, text=None):
            return {"row": row, "text": text}

        def decode_prepared(preps, params, with_marginals=True):
            decoded = []
            for prep in preps:
                clear = "clear-generated" in prep["text"]
                decoded.append(
                    {
                        "verdict": "AI",
                        "f_human": 0.0,
                        "f_assisted": 0.0,
                        "f_generated": 1.0,
                        "segments": [
                            {
                                "char_start": 0,
                                "char_end": len(prep["text"]),
                                "label": "generated",
                                "confidence": 0.986 if clear else 0.90,
                            }
                        ],
                    }
                )
            return decoded

        module.norm_text = norm_text
        module.decode_prepared = decode_prepared
        module.prepare = prepare
        module.LABELS = {
            "human": "human",
            "assisted": "ai_assisted",
            "generated": "ai_generated",
        }
        exec(
            "def analyze(self, text, tokenizer, batch_size=8):\n"
            "    raise AssertionError('a page is one forward')\n",
            module.__dict__,
        )

        class Model(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.config = types.SimpleNamespace(
                    window_tokens=32,
                    window_step=16,
                    max_tokens=1000,
                    num_share_buckets=15,
                    scoring_params={},
                )
                self.device = "cpu"
                self.anchor = torch.nn.Parameter(torch.zeros(1))

            def forward(self, input_ids, attention_mask):
                batch, length = input_ids.shape
                return types.SimpleNamespace(
                    token_logits=torch.zeros(batch, length, 3),
                    window_logits=torch.zeros(batch, 15),
                )

        model = Model()
        model.analyze = types.MethodType(module.analyze, model)
        forward = SmaugForward.__new__(SmaugForward)
        forward.model = model
        forward.tokenizer = type(
            "Tok",
            (),
            {
                "pad_token_id": 0,
                "__call__": lambda self, text, return_offsets_mapping=False: {
                    "input_ids": [1, 2, 3, 4],
                    "offset_mapping": [(0, 1), (1, 2), (2, 3), (3, 4)],
                },
            },
        )()
        forward.batch_size = 8
        weak = "weak generated " + ("word " * 60)
        clear = "clear-generated " + ("word " * 60)
        scored = forward.run_many([weak.strip(), clear.strip()])
        self.assertEqual(scored[0].extra["verdict"], "Human")
        self.assertEqual(scored[0].ai, 0.0)
        self.assertEqual(scored[0].extra["segments"][0]["label"], "human")
        self.assertEqual(scored[1].extra["verdict"], "AI")
        self.assertEqual(scored[1].ai, 1.0)
        self.assertEqual(scored[1].extra["segments"][0]["confidence"], 0.986)

    def test_smaug_path_follows_the_flag_and_the_model_name(self):
        previous = os.environ.get("SCORER_FORWARD")
        os.environ["SCORER_FORWARD"] = "smaug"
        try:
            self.assertEqual(_forward_kind("/tmp/model.gguf"), "smaug")
            self.assertEqual(
                _resolve_model_path(""), "abacusai/Smaug-AI-Text-Detector-E4B"
            )
            self.assertFalse(_mesmer_requested("abacusai/Smaug-AI-Text-Detector-E4B"))
        finally:
            if previous is None:
                os.environ.pop("SCORER_FORWARD", None)
            else:
                os.environ["SCORER_FORWARD"] = previous
        self.assertEqual(_forward_kind("abacusai/Smaug-AI-Text-Detector-E4B"), "smaug")
        self.assertEqual(_forward_kind("/tmp/smaug.gguf"), "llama")
        self.assertEqual(_forward_kind("mesmertech/mesmer-ai-detector-4b"), "mesmer")
        self.assertEqual(_resolve_model_path("/tmp/local"), "/tmp/local")
        os.environ["SCORER_FORWARD"] = "llama"
        try:
            self.assertEqual(
                _forward_kind("abacusai/Smaug-AI-Text-Detector-E4B"), "llama"
            )
        finally:
            if previous is None:
                os.environ.pop("SCORER_FORWARD", None)
            else:
                os.environ["SCORER_FORWARD"] = previous

    def test_smaug_config_and_batch(self):
        import tempfile

        previous = os.environ.get("SMAUG_BATCH")
        os.environ.pop("SMAUG_BATCH", None)
        try:
            self.assertEqual(_smaug_batch(), 8)
            os.environ["SMAUG_BATCH"] = "3"
            self.assertEqual(_smaug_batch(), 3)
            os.environ["SMAUG_BATCH"] = "0"
            with self.assertRaises(SystemExit):
                _smaug_batch()
            os.environ["SMAUG_BATCH"] = "nope"
            with self.assertRaises(SystemExit):
                _smaug_batch()
        finally:
            if previous is None:
                os.environ.pop("SMAUG_BATCH", None)
            else:
                os.environ["SMAUG_BATCH"] = previous
        with tempfile.TemporaryDirectory() as folder:
            with open(
                os.path.join(folder, "config.json"), "w", encoding="utf-8"
            ) as handle:
                json.dump({"model_type": "ai_text_detector"}, handle)
            self.assertEqual(_forward_kind(folder), "smaug")
        with tempfile.TemporaryDirectory() as folder:
            with open(
                os.path.join(folder, "config.json"), "w", encoding="utf-8"
            ) as handle:
                json.dump({"detector": {"kind": "mesmer"}}, handle)
            self.assertEqual(_forward_kind(folder), "mesmer")
        self.assertEqual(choose_smaug_device("cpu", 64 * 1024**3), "cpu")
        self.assertEqual(choose_smaug_device(None, None), "cpu")
        self.assertEqual(choose_smaug_device("", 20 * 1024**3), "cuda")
        self.assertEqual(choose_smaug_device(None, 8 * 1024**3), "cpu")

    def test_smaug_compute_stays_on_bf16_unless_fp32_is_clearly_faster(self):
        # A much faster int8 sample is ignored. That kernel scores generated text as human.
        samples = (("bf16", 1.0), ("fp32", 0.9), ("int8", 0.05))
        self.assertEqual(
            choose_smaug_compute(samples, mem_available=64 * 1024**3), "bf16"
        )
        self.assertEqual(
            choose_smaug_compute(samples, mem_available=8 * 1024**3), "bf16"
        )
        tight = (("bf16", 1.0), ("fp32", 0.4), ("int8", 0.05))
        self.assertEqual(choose_smaug_compute(tight, mem_available=8 * 1024**3), "fp32")
        self.assertEqual(
            choose_smaug_compute(tight, mem_available=64 * 1024**3), "fp32"
        )
        close = (("bf16", 1.0), ("fp32", 0.9), ("int8", 0.85))
        self.assertEqual(
            choose_smaug_compute(close, mem_available=64 * 1024**3), "bf16"
        )
        runtime = (
            ("bf16", 4, 1.0),
            ("bf16", 8, 0.9),
            ("fp32", 4, 0.4),
            ("fp32", 8, 0.5),
            ("int8", 4, 0.2),
            ("int8", 8, 0.05),
        )
        self.assertEqual(
            choose_smaug_runtime(runtime, mem_available=64 * 1024**3), ("fp32", 4)
        )
        self.assertEqual(
            choose_smaug_runtime(runtime, mem_available=8 * 1024**3), ("fp32", 4)
        )
        slow_fp32 = (("bf16", 4, 1.0), ("fp32", 4, 0.95), ("int8", 4, 0.05))
        self.assertEqual(
            choose_smaug_runtime(slow_fp32, mem_available=8 * 1024**3), ("bf16", 4)
        )

    def test_smaug_int8_request_uses_the_fp32_kernel(self):
        previous = os.environ.get("SMAUG_COMPUTE")
        try:
            os.environ["SMAUG_COMPUTE"] = "int8"
            self.assertEqual(_requested_compute(), "fp32")
            os.environ["SMAUG_COMPUTE"] = "bf16"
            self.assertEqual(_requested_compute(), "bf16")
            del os.environ["SMAUG_COMPUTE"]
            self.assertIsNone(_requested_compute())
        finally:
            if previous is None:
                os.environ.pop("SMAUG_COMPUTE", None)
            else:
                os.environ["SMAUG_COMPUTE"] = previous

    def test_smaug_int8_leaves_the_score_heads_alone(self):
        torch = require_torch(self)
        from torch import nn

        class Net(nn.Module):
            def __init__(self):
                super().__init__()
                self.encoder = nn.Linear(4, 4, bias=False)
                self.token_head = nn.Linear(4, 3, bias=False)
                self.window_head = nn.Linear(4, 2, bias=False)
                self.encoder.weight.data = self.encoder.weight.data.to(torch.bfloat16)
                self.token_head.weight.data = self.token_head.weight.data.to(
                    torch.bfloat16
                )

        model = Net()
        apply_smaug_compute(model, "int8")
        self.assertIsInstance(model.token_head, nn.Linear)
        self.assertIsInstance(model.window_head, nn.Linear)
        self.assertEqual(model.token_head.weight.dtype, torch.float32)
        self.assertNotIsInstance(model.encoder, nn.Linear)
        self.assertEqual(model.smaug_compute, "int8")
        activated = model.encoder(torch.randn(2, 4, dtype=torch.bfloat16))
        self.assertEqual(tuple(activated.shape), (2, 4))
        self.assertEqual(activated.dtype, torch.float32)
        probed = _probe_int8(torch.randn(4, 4))
        self.assertIn("quantized", type(probed).__module__)
        self.assertEqual(tuple(probed(torch.randn(2, 4)).shape), (2, 4))

    def test_smaug_fp32_compute_keeps_the_bf16_weights(self):
        torch = require_torch(self)
        from torch import nn

        class Net(nn.Module):
            def __init__(self):
                super().__init__()
                self.encoder = nn.Linear(4, 4, bias=False)
                self.token_head = nn.Linear(4, 3, bias=False)
                self.window_head = nn.Linear(4, 2, bias=False)
                self.encoder.weight.data = self.encoder.weight.data.to(torch.bfloat16)

        model = Net()
        apply_smaug_compute(model, "fp32")
        self.assertEqual(model.encoder.inner.weight.dtype, torch.bfloat16)
        self.assertIsInstance(model.token_head, nn.Linear)
        hidden = torch.randn(2, 4, dtype=torch.bfloat16)
        activated = model.encoder(hidden)
        expected = torch.nn.functional.linear(
            hidden.float(), model.encoder.inner.weight.float()
        )
        self.assertEqual(activated.dtype, torch.float32)
        self.assertTrue(torch.equal(activated, expected))
        self.assertEqual(model.smaug_compute, "fp32")

    def test_smaug_fp32_cache_matches_after_the_bf16_pages_drop(self):
        torch = require_torch(self)
        from torch import nn

        torch.manual_seed(0)
        layer = nn.Linear(1024, 2048, bias=False)
        layer.weight.data = torch.randn(2048, 1024, dtype=torch.bfloat16)
        expected_weight = layer.weight.detach().float().clone()
        hidden = torch.randn(3, 1024, dtype=torch.bfloat16)
        expected = torch.nn.functional.linear(hidden.float(), expected_weight)

        class Net(nn.Module):
            def __init__(self):
                super().__init__()
                self.encoder = layer
                self.token_head = nn.Linear(4, 3, bias=False)
                self.window_head = nn.Linear(4, 2, bias=False)

        model = Net()
        apply_smaug_compute(model, "fp32")
        with torch.inference_mode():
            first = model.encoder(hidden)
            second = model.encoder(hidden)
        self.assertTrue(torch.equal(first, expected))
        self.assertTrue(torch.equal(second, expected))
        flat = model.encoder.inner.weight.detach().float().reshape(-1)
        self.assertEqual(float(flat[2048:-2048].abs().sum()), 0.0)

    def test_smaug_fp32_pin_keeps_the_cast_for_the_next_call(self):
        torch = require_torch(self)
        from torch import nn

        from scorer import smaug as smaug_module

        torch.manual_seed(1)
        layer = nn.Linear(1024, 2048, bias=False)
        layer.weight.data = torch.randn(2048, 1024, dtype=torch.bfloat16)
        hidden = torch.randn(3, 1024, dtype=torch.bfloat16)
        expected = torch.nn.functional.linear(
            hidden.float(), layer.weight.detach().float()
        )

        class Net(nn.Module):
            def __init__(self):
                super().__init__()
                self.encoder = layer
                self.token_head = nn.Linear(4, 3, bias=False)
                self.window_head = nn.Linear(4, 2, bias=False)

        budget = smaug_module._FP32_CACHE_BUDGET
        smaug_module._FP32_CACHE_BUDGET = 0
        try:
            model = Net()
            apply_smaug_compute(model, "fp32")
            with torch.inference_mode():
                first = model.encoder(hidden)
                model.encoder.inner.weight.data.zero_()
                second = model.encoder(hidden)
        finally:
            smaug_module._FP32_CACHE_BUDGET = budget
        self.assertTrue(torch.equal(first, expected))
        self.assertTrue(torch.equal(second, expected))

    def test_smaug_kv_shared_tail_matches_the_full_window(self):
        torch = require_torch(self)
        from torch import nn
        from transformers.models.gemma4.configuration_gemma4 import Gemma4TextConfig
        from transformers.models.gemma4.modeling_gemma4 import Gemma4TextModel

        padding = torch.ones(2, 5)
        self.assertIs(_tail_attention_masks(nn.Linear(4, 4), padding, padding), padding)

        torch.manual_seed(0)
        config = Gemma4TextConfig(
            vocab_size=128,
            hidden_size=64,
            intermediate_size=128,
            num_hidden_layers=6,
            num_attention_heads=4,
            num_key_value_heads=2,
            head_dim=32,
            vocab_size_per_layer_input=128,
            hidden_size_per_layer_input=16,
            num_kv_shared_layers=2,
            max_position_embeddings=256,
            sliding_window=32,
            layer_types=[
                "sliding_attention",
                "full_attention",
                "sliding_attention",
                "full_attention",
                "sliding_attention",
                "full_attention",
            ],
            global_head_dim=32,
        )
        encoder = Gemma4TextModel(config).bfloat16().eval()
        tokens = torch.randint(3, 128, (2, 40))
        ones = torch.ones_like(tokens)
        tail = (tokens.shape[1] - 1) // 2
        with torch.inference_mode():
            full = encoder(input_ids=tokens, attention_mask=ones).last_hidden_state[
                :, -tail:
            ]
            kept = encoder(
                input_ids=tokens,
                attention_mask=_tail_attention_masks(encoder, tokens, ones),
                logits_to_keep=tail,
            ).last_hidden_state
        self.assertEqual(kept.shape[1], tail)
        self.assertEqual(float((full.float() - kept.float()).abs().max()), 0.0)
        masks = _tail_attention_masks(encoder, tokens, ones)
        with torch.inference_mode():
            manual = _encoder_hiddens(encoder, [(tokens, masks, tail)])
        self.assertIsNotNone(manual)
        self.assertEqual(float((kept.float() - manual[0].float()).abs().max()), 0.0)
        tokens_b = torch.randint(3, 128, (1, 28))
        ones_b = torch.ones_like(tokens_b)
        tail_b = (tokens_b.shape[1] - 1) // 2
        masks_b = _tail_attention_masks(encoder, tokens_b, ones_b)
        with torch.inference_mode():
            kept_b = encoder(
                input_ids=tokens_b,
                attention_mask=masks_b,
                logits_to_keep=tail_b,
            ).last_hidden_state
            both = _encoder_hiddens(
                encoder, [(tokens, masks, tail), (tokens_b, masks_b, tail_b)]
            )
        self.assertEqual(float((kept.float() - both[0].float()).abs().max()), 0.0)
        self.assertEqual(float((kept_b.float() - both[1].float()).abs().max()), 0.0)

    def test_smaug_page_windows_share_one_forward(self):
        import types

        torch = require_torch(self)

        module = types.ModuleType("fake_detector")

        def norm_text(text):
            return " ".join(str(text).split())

        def prepare(row, text=None):
            return {"row": row, "text": text}

        def decode_prepared(preps, params, with_marginals=True):
            return [
                {
                    "verdict": "Human",
                    "f_human": 1.0,
                    "f_assisted": 0.0,
                    "f_generated": 0.0,
                    "segments": [
                        {
                            "char_start": 0,
                            "char_end": len(prep["text"]),
                            "label": "human",
                            "confidence": 0.99,
                        }
                    ],
                }
                for prep in preps
            ]

        module.norm_text = norm_text
        module.decode_prepared = decode_prepared
        module.prepare = prepare
        module.LABELS = {
            "human": "human",
            "assisted": "ai_assisted",
            "generated": "ai_generated",
        }
        exec(
            "def analyze(self, text, tokenizer, batch_size=8):\n"
            "    raise AssertionError('one page is one forward')\n",
            module.__dict__,
        )

        calls = []

        class Model(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.config = types.SimpleNamespace(
                    window_tokens=32,
                    window_step=16,
                    max_tokens=1000,
                    num_share_buckets=15,
                    scoring_params={},
                )
                self.device = "cpu"
                self.anchor = torch.nn.Parameter(torch.zeros(1))

            def forward(self, input_ids, attention_mask):
                calls.append(tuple(input_ids.shape))
                batch, length = input_ids.shape
                return types.SimpleNamespace(
                    token_logits=torch.zeros(batch, length, 3),
                    window_logits=torch.zeros(batch, 15),
                )

        model = Model()
        model.analyze = types.MethodType(module.analyze, model)
        # MethodType uses the function's original globals, which is module.__dict__.
        forward = SmaugForward.__new__(SmaugForward)
        forward.model = model
        forward.tokenizer = type(
            "Tok",
            (),
            {
                "pad_token_id": 0,
                "__call__": lambda self, text, return_offsets_mapping=False: {
                    "input_ids": [1, 2, 3, 4],
                    "offset_mapping": [(0, 1), (1, 2), (2, 3), (3, 4)],
                },
            },
        )()
        forward.batch_size = 8
        passage = "word " * 60
        scored = forward.run_many([passage.strip(), passage.strip()])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 2)
        self.assertEqual(scored[0].ai, 0.0)
        self.assertEqual(scored[1].extra["verdict"], "Human")
        self.assertEqual(
            _window_units([1, 2, 3, 4, 5], step=8, stride=4), [(0, [1, 2, 3, 4, 5])]
        )

    def test_smaug_loader_trusts_the_published_checkpoint_only(self):
        import tempfile

        class First:
            def from_pretrained(self, model_id, **kwargs):
                self.model_id = model_id
                self.kwargs = kwargs
                return "loaded"

        published = "abacusai/Smaug-AI-Text-Detector-E4B"
        loader = First()
        self.assertEqual(_from_pretrained(loader, published), "loaded")
        self.assertEqual(loader.model_id, published)
        self.assertTrue(loader.kwargs["trust_remote_code"])
        self.assertIn("dtype", loader.kwargs)

        other = First()
        self.assertEqual(_from_pretrained(other, "someone/other-detector"), "loaded")
        self.assertNotIn("trust_remote_code", other.kwargs)

        with tempfile.TemporaryDirectory() as directory:
            local = First()
            self.assertEqual(_from_pretrained(local, directory), "loaded")
            self.assertTrue(local.kwargs["trust_remote_code"])

        previous_trust = os.environ.pop("SCORER_TRUST_REMOTE_CODE", None)
        previous_revision = os.environ.pop("SCORER_REVISION", None)
        try:
            os.environ["SCORER_TRUST_REMOTE_CODE"] = "1"
            os.environ["SCORER_REVISION"] = "abc123"
            opted = First()
            self.assertEqual(
                _from_pretrained(opted, "someone/other-detector"), "loaded"
            )
            self.assertTrue(opted.kwargs["trust_remote_code"])
            self.assertEqual(opted.kwargs["revision"], "abc123")
        finally:
            if previous_trust is None:
                os.environ.pop("SCORER_TRUST_REMOTE_CODE", None)
            else:
                os.environ["SCORER_TRUST_REMOTE_CODE"] = previous_trust
            if previous_revision is None:
                os.environ.pop("SCORER_REVISION", None)
            else:
                os.environ["SCORER_REVISION"] = previous_revision

        class Older:
            def __init__(self):
                self.calls = []

            def from_pretrained(self, model_id, **kwargs):
                self.calls.append(kwargs)
                extra = set(kwargs) - {"trust_remote_code"}
                if extra:
                    raise TypeError(
                        "unexpected keyword argument '%s'" % sorted(extra)[0]
                    )
                return "loaded"

        older = Older()
        self.assertEqual(_from_pretrained(older, published), "loaded")
        self.assertTrue(
            all(call.get("trust_remote_code") is True for call in older.calls)
        )
        self.assertEqual(set(older.calls[-1]), {"trust_remote_code"})

        class Broken:
            def from_pretrained(self, model_id, **kwargs):
                raise TypeError("model config is wrong")

        with self.assertRaises(TypeError):
            _from_pretrained(Broken(), "local-smaug")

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
        unique = "UNIQUE_PASSAGE_NOT_IN_LOGS " * 5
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
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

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
        passage = "UNIQUE_PASSAGE_SHOULD_NOT_EXPORT " * 4
        token = "UNIQUE_BEARER_SHOULD_NOT_EXPORT"
        try:
            endpoint = (
                "http://127.0.0.1:" + str(collector.server_address[1]) + "/v1/traces"
            )
            memory = InMemorySpanExporter()
            provider = TracerProvider(
                resource=Resource.create({"service.name": "ai-lens-scorer"})
            )
            provider.add_span_processor(SimpleSpanProcessor(memory))
            provider.add_span_processor(
                SimpleSpanProcessor(OTLPSpanExporter(endpoint=endpoint))
            )
            app = build_app(
                FixedForward(180, 0.0),
                token,
                "model.gguf",
                provider.get_tracer("ai-lens-scorer"),
            )
            server = app.serve("127.0.0.1", 0)
            try:
                status, payload = post(
                    server.server_address[1], {"text": passage}, token=token
                )
                self.assertEqual(status, 200)
                self.assertIn("ai", payload)
            finally:
                stop(server)
            provider.force_flush()
            spans = memory.get_finished_spans()
            names = sorted(span.name for span in spans)
            self.assertEqual(names, ["POST /score", "forward", "gate", "read"])
            parent = next(span for span in spans if span.name == "POST /score")
            child = next(span for span in spans if span.name == "forward")
            self.assertEqual(child.parent.span_id, parent.context.span_id)
            for name in ("read", "gate", "forward"):
                phase = next(span for span in spans if span.name == name)
                self.assertEqual(phase.parent.span_id, parent.context.span_id)
            self.assertEqual(parent.attributes["result"], "score")
            self.assertEqual(parent.attributes["token_count"], 180)
            self.assertEqual(parent.attributes["passage_count"], 1)
            self.assertEqual(parent.attributes["http.status_code"], 200)
            self.assertEqual(parent.attributes["http.route"], "/score")
            self.assertEqual(parent.attributes["model"], "model.gguf")
            self.assertEqual(parent.attributes["ai"], 0.5)
            self.assertEqual(parent.attributes["raw"], 0.0)
            self.assertEqual(parent.kind.name, "SERVER")
            gate = next(span for span in spans if span.name == "gate")
            self.assertIs(gate.attributes["accepted"], True)
            self.assertEqual(
                parent.resource.attributes["service.name"], "ai-lens-scorer"
            )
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

    def test_traceparent_is_the_parent_and_secrets_stay_out(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        app = build_app(
            FixedForward(90, 0.0),
            TOKEN,
            "model.gguf",
            provider.get_tracer("ai-lens-scorer"),
        )
        server = app.serve("127.0.0.1", 0)
        trace_id = "0af7651916cd43dd8448eb211c80319c"
        parent_id = "b7ad6b7169203331"
        try:
            status, _payload = post(
                server.server_address[1],
                {"text": PASSAGE},
                headers={"traceparent": "00-" + trace_id + "-" + parent_id + "-01"},
            )
            self.assertEqual(status, 200)
        finally:
            stop(server)
        spans = memory.get_finished_spans()
        parent = next(span for span in spans if span.name == "POST /score")
        self.assertEqual(format(parent.context.trace_id, "032x"), trace_id)
        self.assertEqual(format(parent.parent.span_id, "016x"), parent_id)
        rendered = json.dumps([dict(span.attributes) for span in spans], default=str)
        self.assertNotIn(TOKEN, rendered)
        self.assertNotIn(PASSAGE, rendered)

    def test_unauthorized_body_is_not_the_next_request(self):
        import socket

        forward = FixedForward(token_count=200, raw=0.0)
        server = build_app(forward, TOKEN, "stub.gguf").serve("127.0.0.1", 0)
        port = server.server_address[1]
        inner = json.dumps({"text": PASSAGE}).encode("utf-8")
        smuggle = (
            b"POST /score HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Length: " + str(len(inner)).encode("ascii") + b"\r\n"
            b"Authorization: Bearer " + TOKEN.encode("utf-8") + b"\r\n"
            b"\r\n" + inner
        )
        first = (
            b"POST /score HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Length: " + str(len(smuggle)).encode("ascii") + b"\r\n"
            b"Authorization: Bearer nope\r\n"
            b"Connection: keep-alive\r\n"
            b"\r\n" + smuggle
        )
        sock = socket.create_connection(("127.0.0.1", port), timeout=2)
        try:
            sock.sendall(first)
            raw = _read_response(sock)
            self.assertIn(b"401", raw.split(b"\r\n", 1)[0])
            self.assertNotIn(b'"ai"', raw)
            self.assertFalse(forward.entered.is_set())
            legit = json.dumps({"text": PASSAGE}).encode("utf-8")
            second = (
                b"POST /score HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Length: " + str(len(legit)).encode("ascii") + b"\r\n"
                b"Authorization: Bearer " + TOKEN.encode("utf-8") + b"\r\n"
                b"Connection: close\r\n"
                b"\r\n" + legit
            )
            sock.sendall(second)
            follow = _read_response(sock)
        finally:
            sock.close()
            stop(server)
        self.assertIn(b"200", follow.split(b"\r\n", 1)[0])
        self.assertIn(b'"ai"', follow)
        self.assertTrue(forward.entered.is_set())

    def test_listen_address_defaults_to_loopback(self):
        host = os.environ.pop("SCORER_HOST", None)
        port = os.environ.pop("SCORER_PORT", None)
        try:
            self.assertEqual(listen_address(), ("127.0.0.1", 8787))
            os.environ["SCORER_HOST"] = "0.0.0.0"
            os.environ["SCORER_PORT"] = "9000"
            self.assertEqual(listen_address(), ("0.0.0.0", 9000))
            os.environ["SCORER_PORT"] = "nope"
            with self.assertRaises(SystemExit):
                listen_address()
        finally:
            if host is None:
                os.environ.pop("SCORER_HOST", None)
            else:
                os.environ["SCORER_HOST"] = host
            if port is None:
                os.environ.pop("SCORER_PORT", None)
            else:
                os.environ["SCORER_PORT"] = port

    def test_span_attributes_drop_bearer_text(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        install(provider.get_tracer("ai-lens-scorer"))
        with span("probe", note="Bearer secret-token", headers="secret", token_count=3):
            pass
        rendered = json.dumps(
            [dict(item.attributes) for item in memory.get_finished_spans()], default=str
        )
        self.assertNotIn("secret-token", rendered)
        self.assertNotIn("Bearer", rendered)
        self.assertIn("token_count", rendered)

    def test_unauthorized_does_not_read_or_score(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        app = build_app(
            FixedForward(90, 0.0),
            TOKEN,
            "model.gguf",
            provider.get_tracer("ai-lens-scorer"),
        )
        server = app.serve("127.0.0.1", 0)
        try:
            status, _payload = post(
                server.server_address[1], {"text": PASSAGE}, token="nope"
            )
            self.assertEqual(status, 401)
        finally:
            stop(server)
        self.assertEqual(
            sorted(span.name for span in memory.get_finished_spans()), ["POST /score"]
        )

    def test_llama_phases_are_separate_spans(self):
        import numpy as np
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        tracer = provider.get_tracer("ai-lens-scorer")
        install(tracer)

        class FakeLLM:
            def tokenize(self, data, add_bos=True):
                return [1] * 80

            def reset(self):
                return None

            def eval(self, tokens):
                return None

        forward = LlamaForward.__new__(LlamaForward)
        forward.llm = FakeLLM()
        forward.llm.scores = np.zeros((80, 4), dtype=np.float32)
        forward.n_ctx = 2048
        forward._eval_lock = threading.Lock()
        forward._tokenize_lock = threading.Lock()
        with tracer.start_as_current_span("forward"):
            result = forward.run("word " * 40)
        self.assertEqual(result.token_count, 80)
        spans = memory.get_finished_spans()
        names = [span.name for span in spans if span.name != "forward"]
        self.assertEqual(names, ["tokenize", "eval", "curvature"])
        parent = next(span for span in spans if span.name == "forward")
        for name in names:
            phase = next(span for span in spans if span.name == name)
            self.assertEqual(phase.parent.span_id, parent.context.span_id)
            self.assertEqual(phase.attributes["token_count"], 80)
        rendered = json.dumps([dict(span.attributes) for span in spans], default=str)
        self.assertNotIn("word", rendered)

    def test_pool_wait_is_its_own_span(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        tracer = provider.get_tracer("ai-lens-scorer")
        install(tracer)

        class Member:
            model_name = "stub.gguf"

            def peek(self, text):
                return None

            def eval_passage(self, text):
                return ("pending",)

            def finish(self, pending):
                return ForwardResult(80, 0.2)

        pool = ForwardPool([Member()])
        with tracer.start_as_current_span("forward"):
            result = pool.run(PASSAGE)
        self.assertEqual(result.raw, 0.2)
        spans = memory.get_finished_spans()
        waiting = next(span for span in spans if span.name == "worker.wait")
        parent = next(span for span in spans if span.name == "forward")
        self.assertEqual(waiting.parent.span_id, parent.context.span_id)

    def test_mesmer_spans_split_tokenize_and_predict(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        tracer = provider.get_tracer("ai-lens-scorer")
        install(tracer)
        forward = MesmerForward.__new__(MesmerForward)

        class Tok:
            def encode(self, text, add_special_tokens=False):
                return type("Ids", (), {"ids": [1] * 80})()

        class Det:
            tok = Tok()

            def predict(self, texts):
                return [[0.25, 0.7, 0.05] for _ in texts]

        forward._normalize = lambda text: text
        forward.detector = Det()
        with tracer.start_as_current_span("forward"):
            scored = forward.run_many([PASSAGE, "short"])
        self.assertEqual(len(scored), 2)
        names = [
            span.name for span in memory.get_finished_spans() if span.name != "forward"
        ]
        self.assertEqual(names, ["tokenize", "predict"])
        rendered = json.dumps(
            [dict(span.attributes) for span in memory.get_finished_spans()], default=str
        )
        self.assertNotIn(PASSAGE, rendered)

    def test_smaug_predict_span_omits_the_passage(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        tracer = provider.get_tracer("ai-lens-scorer")
        install(tracer)

        class Model:
            def analyze(self, text, tokenizer, batch_size=8):
                if "short" in text:
                    return {
                        "short": True,
                        "tokens": 80,
                        "verdict": "AI",
                        "share": {
                            "human": 0.0,
                            "ai_assisted": 0.0,
                            "ai_generated": 1.0,
                        },
                        "text_scored": text,
                    }
                return {
                    "verdict": "Human",
                    "share": {"human": 1.0, "ai_assisted": 0.0, "ai_generated": 0.0},
                    "words": 80,
                    "tokens": 90,
                    "short": False,
                    "text_scored": text,
                }

        forward = SmaugForward.__new__(SmaugForward)
        forward.model = Model()
        forward.tokenizer = object()
        forward.batch_size = 8
        long = "council " * 60
        with tracer.start_as_current_span("forward"):
            scored = forward.run_many([long, "tiny", "short " * 60])
        self.assertEqual(len(scored), 3)
        self.assertEqual(scored[0].ai, 0.0)
        self.assertEqual(scored[0].extra["verdict"], "Human")
        self.assertLess(scored[1].token_count, MIN_SCORE_TOKENS)
        self.assertIsNone(scored[1].ai)
        self.assertEqual(scored[2].token_count, MIN_SCORE_TOKENS - 1)
        self.assertIsNone(scored[2].ai)
        names = [
            span.name for span in memory.get_finished_spans() if span.name != "forward"
        ]
        self.assertEqual(names, ["predict"])
        predict = next(
            span for span in memory.get_finished_spans() if span.name == "predict"
        )
        self.assertEqual(predict.attributes["passage_count"], 2)
        self.assertEqual(predict.attributes["token_count"], 90 + MIN_SCORE_TOKENS - 1)
        rendered = json.dumps(
            [dict(span.attributes) for span in memory.get_finished_spans()], default=str
        )
        self.assertNotIn("council", rendered)
        self.assertNotIn("text_scored", rendered)

    def test_span_attributes_drop_passage_and_token(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )
        from scorer.spans import span

        memory = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(memory))
        install(provider.get_tracer("ai-lens-scorer"))
        with span("probe", text=PASSAGE, token=TOKEN, token_count=12):
            pass
        recorded = memory.get_finished_spans()[0]
        self.assertEqual(recorded.attributes["token_count"], 12)
        self.assertNotIn("text", recorded.attributes)
        self.assertNotIn("token", recorded.attributes)

    def test_endpoint_env_exports_spans_without_secrets(self):
        posts = []
        headers_seen = []

        class Collector(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                posts.append(self.rfile.read(length))
                headers_seen.append(self.headers.get("Authorization"))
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
        endpoint = "http://127.0.0.1:" + str(collector.server_address[1])
        previous = {
            key: os.environ.get(key)
            for key in (
                "OTEL_EXPORTER_OTLP_ENDPOINT",
                "OTEL_EXPORTER_OTLP_HEADERS",
                "OTEL_METRIC_EXPORT_INTERVAL",
            )
        }
        os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
        os.environ["OTEL_EXPORTER_OTLP_HEADERS"] = "Authorization=Bearer%20otel-secret"
        os.environ["OTEL_METRIC_EXPORT_INTERVAL"] = "600000"
        try:
            tracer, _metrics = build_telemetry()
            app = build_app(FixedForward(120, 0.0), TOKEN, "model.gguf", tracer)
            server = app.serve("127.0.0.1", 0)
            try:
                status, _payload = post(server.server_address[1], {"text": PASSAGE})
                self.assertEqual(status, 200)
            finally:
                stop(server)
            self.assertTrue(flush())
            blob = b"".join(posts)
            self.assertIn(b"POST /score", blob)
            self.assertIn(b"gate", blob)
            self.assertIn(b"forward", blob)
            self.assertNotIn(PASSAGE.encode(), blob)
            self.assertNotIn(TOKEN.encode(), blob)
            self.assertIn("Bearer otel-secret", headers_seen)
        finally:
            shutdown()
            stop(collector)
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
