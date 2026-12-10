import logging
import os

logger = logging.getLogger("ai-lens-scorer")

# Long enough that the startup forward packs the same GEMMs a paragraph uses.
WARMUP_TEXT = (
    "The council met on Tuesday and stayed through the evening vote. "
    "Members read the minutes, debated the budget, and recorded the tally. "
) * 12


def configure_threads():
    """One Mesmer copy should use every core. A worker split leaves a paragraph on one core."""
    import torch

    cores = max(1, os.cpu_count() or 1)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    torch.set_num_threads(cores)
    mkldnn = getattr(torch.backends, "mkldnn", None)
    if mkldnn is not None:
        mkldnn.enabled = True
    return cores


def dequant_rows(weight, scale, rows=16384):
    """int8 row-scaled weight to bf16. Same blocks the detector uses on every forward."""
    import torch

    scale = scale.float()
    if weight.shape[0] <= rows:
        return (weight.float() * scale[:, None]).to(torch.bfloat16)
    out = torch.empty(weight.shape, dtype=torch.bfloat16, device=weight.device)
    for start in range(0, weight.shape[0], rows):
        stop = start + rows
        out[start:stop] = (weight[start:stop].float() * scale[start:stop, None]).to(torch.bfloat16)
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


def available_ram():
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


def prepare_mesmer(detector, int8):
    import gc

    threads = configure_threads()
    frozen = 0
    if int8:
        backbone = getattr(detector, "backbone", None)
        if backbone is not None:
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
    detector.predict([WARMUP_TEXT])
    return threads, frozen
