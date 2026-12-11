import logging
import os
import sys
import time

logger = logging.getLogger("ai-lens-scorer")

# One MLP projection is 9216 x 2560. A page of the Scotty post is 4 groups, about 400 tokens
# each once they are padded, so the GEMM sees M=1600. The other projections in Mesmer 4B
# (24 gated-delta layers, 8 attention layers, 32 MLPs) add up to this many of those.
PAGE_M, PAGE_K, PAGE_N = 1600, 2560, 9216
PAGE_PROJECTIONS = (
    32 * 3
    + 24 * (8192 + 4096 + 32 + 32 + 4096) / 9216
    + 8 * (8192 + 1024 + 1024 + 4096) / 9216
)
# A 256-row probe can pick bf16 on a CPU where that kernel is only cheap for a
# small multiply. The Scotty page's projection is the shape that decides.
_FP32_FASTER = None

# Long enough that the startup forward packs the same GEMMs a paragraph uses.
WARMUP_TEXT = (
    "The council met on Tuesday and stayed through the evening vote. "
    "Members read the minutes, debated the budget, and recorded the tally. "
) * 12


# A thread count has to be this much faster than the current winner before it replaces it.
# Eight threads on four cores made the page projection about thirty times slower.
THREAD_GAIN = 1.15
_CHOSEN_THREADS = None


def usable_cpus():
    """CPUs this process is allowed to run on. That can be fewer than os.cpu_count()."""
    try:
        allowed = os.sched_getaffinity(0)
    except (AttributeError, OSError):
        allowed = None
    if allowed:
        return max(1, len(allowed))
    return max(1, os.cpu_count() or 1)


def thread_candidates(cores):
    """Powers of two up to the allowed CPUs, plus the allowed count itself."""
    cores = max(1, int(cores))
    counts = []
    count = 1
    while count < cores:
        counts.append(count)
        count *= 2
    counts.append(cores)
    return counts


def fastest_thread_count(samples):
    """Pick the count with the fastest page projection.

    samples is (thread count, seconds). A smaller count replaces the leader only
    when it is clearly faster, so a noisy tie stays with more threads.
    """
    ordered = sorted((int(count), float(seconds)) for count, seconds in samples)
    best_count, best_seconds = ordered[-1]
    for count, seconds in ordered:
        if seconds * THREAD_GAIN < best_seconds:
            best_count, best_seconds = count, seconds
    return best_count


def measure_page_seconds(count):
    """Seconds for one fp32 page projection at this thread count. Includes a warmup."""
    import torch
    import torch.nn.functional as F

    torch.set_num_threads(int(count))
    generator = torch.Generator().manual_seed(0)
    activations = torch.randn(PAGE_M, PAGE_K, generator=generator)
    weight = torch.randn(PAGE_N, PAGE_K, generator=generator)

    def run():
        return F.linear(activations, weight)

    run()
    best = None
    for _ in range(2):
        started = time.perf_counter()
        run()
        sample = time.perf_counter() - started
        best = sample if best is None else min(best, sample)
    return best


def configure_threads():
    """Use the thread count that finishes a page projection fastest.

    os.cpu_count() counts hyperthreads. On a 4-core CPU, 8 threads made this
    projection about thirty times slower than 4.
    """
    global _CHOSEN_THREADS
    import torch

    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    mkldnn = getattr(torch.backends, "mkldnn", None)
    if mkldnn is not None:
        mkldnn.enabled = True
    if _CHOSEN_THREADS is None:
        samples = [
            (count, measure_page_seconds(count))
            for count in thread_candidates(usable_cpus())
        ]
        _CHOSEN_THREADS = fastest_thread_count(samples)
        logger.info(
            "Mesmer thread probe %s chosen %s",
            " ".join(
                "%s=%.0fms" % (count, seconds * 1000) for count, seconds in samples
            ),
            _CHOSEN_THREADS,
        )
    torch.set_num_threads(_CHOSEN_THREADS)
    return _CHOSEN_THREADS


def dequant_rows(weight, scale, rows=16384):
    """int8 row-scaled weight to bf16. Same blocks the detector uses on every forward."""
    import torch

    scale = scale.float()
    if weight.shape[0] <= rows:
        return (weight.float() * scale[:, None]).to(torch.bfloat16)
    out = torch.empty(weight.shape, dtype=torch.bfloat16, device=weight.device)
    for start in range(0, weight.shape[0], rows):
        stop = start + rows
        out[start:stop] = (weight[start:stop].float() * scale[start:stop, None]).to(
            torch.bfloat16
        )
    return out


def linear_expansion_bytes(root):
    """Extra bytes if each int8 weight is replaced by bf16 and the int8 copy is dropped."""
    import torch

    extra = 0
    for module in root.modules():
        scale = getattr(module, "scale", None)
        weight = getattr(module, "weight", None)
        if scale is None or weight is None or weight.dtype != torch.int8:
            continue
        extra += weight.numel()
    return extra


def room_to_expand(extra_bytes, available_bytes, margin=512 * 1024 * 1024):
    return available_bytes >= extra_bytes + margin


def read_meminfo(text):
    """Bytes by field. MemAvailable includes cache the kernel can reclaim."""
    info = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if not parts:
            continue
        try:
            info[key] = int(parts[0]) * 1024
        except ValueError:
            continue
    return info


def available_ram():
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            info = read_meminfo(handle.read())
    except OSError:
        info = {}
    available = info.get("MemAvailable")
    if available:
        return available
    page = os.sysconf("SC_PAGE_SIZE")
    return os.sysconf("SC_AVPHYS_PAGES") * page


def freeze_quantized_linears(root):
    """Expand int8 linears once. Later forwards reuse that bf16 tensor instead of rebuilding it."""
    import torch

    frozen = 0
    for module in root.modules():
        scale = getattr(module, "scale", None)
        weight = getattr(module, "weight", None)
        if scale is None or weight is None or weight.dtype != torch.int8:
            continue
        module.weight = dequant_rows(weight, scale)
        module.scale = None
        frozen += 1
    return frozen


def prefer_fp32(bf16_seconds, fp32_seconds):
    """True when fp32 is faster by enough that the probe is not noise."""
    return fp32_seconds * 1.5 < bf16_seconds


def measure_linear_pair():
    """Seconds for one page-sized bf16 linear and the same product in fp32.

    fp32 casts the stored bf16 weight on every call, matching the runtime path.
    """
    import torch
    import torch.nn.functional as F

    generator = torch.Generator().manual_seed(0)
    activations = torch.randn(PAGE_M, PAGE_K, dtype=torch.bfloat16, generator=generator)
    weight = torch.randn(PAGE_N, PAGE_K, dtype=torch.bfloat16, generator=generator)

    def best(fn):
        fn()
        elapsed = None
        for _ in range(3):
            started = time.perf_counter()
            fn()
            sample = time.perf_counter() - started
            elapsed = sample if elapsed is None else min(elapsed, sample)
        return elapsed

    def bf16():
        with torch.autocast(device_type="cpu", dtype=torch.bfloat16):
            return F.linear(activations, weight)

    def fp32():
        with torch.autocast(device_type="cpu", enabled=False):
            return F.linear(activations.float(), weight.float()).to(torch.bfloat16)

    return best(bf16), best(fp32)


def fp32_linear_is_faster():
    global _FP32_FASTER
    if _FP32_FASTER is None:
        bf16_seconds, fp32_seconds = measure_linear_pair()
        _FP32_FASTER = prefer_fp32(bf16_seconds, fp32_seconds)
        logger.info(
            "Mesmer linear probe m=%s n=%s bf16 %.1f ms fp32 %.1f ms compute %s",
            PAGE_M,
            PAGE_N,
            bf16_seconds * 1000,
            fp32_seconds * 1000,
            "fp32" if _FP32_FASTER else "bf16",
        )
    return _FP32_FASTER


def _fp32_candidates(root):
    import torch

    found = []
    for module in root.modules():
        weight = getattr(module, "weight", None)
        if weight is None or not hasattr(module, "scale") or weight.ndim != 2:
            continue
        if weight.dtype == torch.bfloat16 and module.scale is None:
            found.append(module)
        elif weight.dtype == torch.int8 and module.scale is not None:
            found.append(module)
    return found


def _fp32_linear(module, activations, original):
    import torch
    import torch.nn.functional as F

    weight = module.weight
    if (
        activations.dtype != torch.bfloat16
        or activations.device.type != "cpu"
        or weight.ndim != 2
    ):
        return original(activations)
    scale = module.scale
    if scale is None and weight.dtype == torch.bfloat16:
        decoded = weight
    elif scale is not None and weight.dtype == torch.int8:
        decoded = dequant_rows(weight, scale)
    else:
        return original(activations)
    with torch.autocast(device_type="cpu", enabled=False):
        return F.linear(activations.float(), decoded.float()).to(torch.bfloat16)


def install_fp32_linear(module):
    """Run this linear in fp32. The stored weight stays bf16 or int8, and the result is bf16."""
    if getattr(module, "_fp32_linear", False):
        return
    original = module.forward

    def forward(activations, _module=module, _original=original):
        return _fp32_linear(_module, activations, _original)

    module.forward = forward
    module._fp32_linear = True


def install_fp32_linears(root):
    count = 0
    for module in _fp32_candidates(root):
        install_fp32_linear(module)
        count += 1
    return count


def _uses_cuda(detector, modules):
    if str(getattr(detector, "device", "")).startswith("cuda"):
        return True
    return any(getattr(module.weight, "is_cuda", False) for module in modules)


def _delta_rule(detector):
    """The eager recurrence. A file-loaded detector is not always in sys.modules."""
    globals_ = getattr(getattr(type(detector), "__init__", None), "__globals__", {})
    rule = globals_.get("torch_chunk_gated_delta_rule")
    if rule is not None:
        return rule
    for name in ("mesmer_detector", type(detector).__module__):
        module = sys.modules.get(name)
        rule = getattr(module, "torch_chunk_gated_delta_rule", None) if module else None
        if rule is not None:
            return rule
    return None


# int8 weights expand toward the bf16 checkpoint. A card with less than this free
# cannot hold that plus the model already resident for the rest of the homelab.
GPU_FREE_FOR_MESMER = 10 * 1024**3


def gpu_free_bytes():
    """Free GPU bytes, or None when this process has no CUDA or ROCm device."""
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        free, _total = torch.cuda.mem_get_info()
    except (ImportError, RuntimeError):
        return None
    return int(free)


def choose_mesmer_device(requested, free_bytes, need=GPU_FREE_FOR_MESMER):
    """A requested device wins. Otherwise a crowded GPU leaves the whole model on CPU."""
    if requested:
        return requested
    if free_bytes is None or free_bytes >= need:
        return None
    return "cpu"


def _delta_kernels(detector):
    """Kernels whose recurrence we can run on CPU. fla keeps its own GPU kernel."""
    if getattr(detector, "kernels", "torch") == "fla":
        return []
    layers = getattr(getattr(detector, "backbone", None), "layers", None)
    found = []
    seen = set()
    for layer in layers or []:
        kernel = getattr(getattr(layer, "mixer", None), "k", None)
        if kernel is None or not hasattr(kernel, "delta") or id(kernel) in seen:
            continue
        seen.add(id(kernel))
        found.append(kernel)
    return found


def _cpu_value(value):
    import torch

    if torch.is_tensor(value) and value.device.type != "cpu":
        return value.detach().to("cpu")
    return value


def _restore_device(value, device):
    import torch

    if torch.is_tensor(value) and value.device != device:
        return value.to(device)
    return value


def call_on_cpu(rule, args, kwargs):
    """Run `rule` on CPU and return its tensors on the incoming device."""
    import torch

    device = args[0].device
    host_args = tuple(_cpu_value(value) for value in args)
    host_kwargs = {key: _cpu_value(value) for key, value in kwargs.items()}
    with torch.autocast(device_type="cpu", enabled=False):
        out, state = rule(*host_args, **host_kwargs)
    return _restore_device(out, device), _restore_device(state, device)


def install_fast_delta(detector):
    """Run the gated-delta recurrence on CPU.

    On a GPU the pure PyTorch kernel is a Python loop of small triangular solves,
    and a page takes minutes. The matrix multiplies stay on the GPU. fla is left
    alone. The original kernel is restored if this wrapper cannot run.
    """
    detector.fast_delta = False
    kernels = _delta_kernels(detector)
    rule = _delta_rule(detector) if kernels else None
    if not kernels or rule is None:
        return False

    def delta(*args, **kwargs):
        return call_on_cpu(rule, args, kwargs)

    detector._eager_deltas = [(kernel, kernel.delta) for kernel in kernels]
    for kernel in kernels:
        kernel.delta = delta
    detector.fast_delta = True
    return True


def restore_eager_delta(detector):
    for kernel, original in getattr(detector, "_eager_deltas", ()):
        kernel.delta = original
    detector.fast_delta = False


def prepare_mesmer(detector, int8):
    import gc

    threads = configure_threads()
    frozen = 0
    backbone = getattr(detector, "backbone", None)
    if int8 and backbone is not None:
        extra = linear_expansion_bytes(backbone)
        if extra and not room_to_expand(extra, available_ram()):
            logger.warning(
                "leaving Mesmer int8 weights packed; expanding them needs %s more bytes",
                extra,
            )
        else:
            try:
                frozen = freeze_quantized_linears(backbone)
            except RuntimeError as exc:
                if "memory" not in str(exc).lower():
                    raise
                logger.warning("stopped expanding Mesmer int8 weights: %s", exc)
            gc.collect()
    compute = "bf16"
    if backbone is not None:
        candidates = _fp32_candidates(backbone)
        if (
            candidates
            and not _uses_cuda(detector, candidates)
            and fp32_linear_is_faster()
        ):
            install_fp32_linears(backbone)
            compute = "fp32"
    detector.compute = compute
    hooked = install_fast_delta(detector)
    try:
        detector.predict([WARMUP_TEXT])
    except Exception:
        if not hooked:
            raise
        logger.warning(
            "mesmer recurrence on CPU failed; using the kernel that came with the model"
        )
        restore_eager_delta(detector)
        detector.predict([WARMUP_TEXT])
    return threads, frozen
