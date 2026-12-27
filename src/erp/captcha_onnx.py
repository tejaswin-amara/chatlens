"""Local CRNN-CTC ONNX captcha solver matching klu-erp-autofill (Apache-2.0).

Model metadata contract (from ``tejaswin-amara/klu-erp-autofill/model/crnn.json``):
    - ``alphabet``: ``"abcdefghijklmnopqrstuvwxyz"``
    - ``img_w``: ``120``, ``img_h``: ``50``
    - ``model_kind``: ``"crnn_ctc"``
    - ``blank_idx``: ``0``

Preprocessing note (upstream ``AUDIT-007``):
    ``klu-erp-autofill/content.js`` extracts the **alpha channel** (index 3) of the
    RGBA pixel buffer normalized to ``[0.0, 1.0]`` as an NCHW ``float32`` tensor of
    shape ``[1, 1, img_h, img_w]``. This module preserves that exact contract until
    training-time preprocessing provenance proves otherwise.

All optional OCR dependencies (``onnxruntime``, ``PIL``, ``numpy``) are imported
lazily so importing this module never fails when the ``ocr`` extra is absent.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
from pathlib import Path
from threading import Lock
from typing import Any

import httpx

from src.config import settings
from src.utils.logging import get_logger

logger = get_logger(__name__)

DEFAULT_ALPHABET = "abcdefghijklmnopqrstuvwxyz"
DEFAULT_IMG_W = 120
DEFAULT_IMG_H = 50
DEFAULT_BLANK_IDX = 0
DEFAULT_MODEL_KIND = "crnn_ctc"
DEFAULT_MODEL_PATH = Path("data/models/crnn.onnx")
DEFAULT_MIN_CONFIDENCE = 0.25
MIN_CAPTCHA_LEN = 4
MAX_CAPTCHA_LEN = 7
PINNED_MODEL_URL = (
    "https://raw.githubusercontent.com/tejaswin-amara/klu-erp-autofill/main/model/crnn.onnx"
)
PINNED_MODEL_SHA256 = "AB44DA9B1D244C9406BC645D97025F253EDD4522015ED1B7C2A9BC41A15030AA"
_LOWER_ASCII_RE = re.compile(r"^[a-z]+$")


def ensure_onnx_model(
    model_path: Path | str | None = None,
    *,
    url: str = PINNED_MODEL_URL,
    expected_sha256: str = PINNED_MODEL_SHA256,
) -> Path | None:
    """Ensure ``crnn.onnx`` exists locally and matches the pinned SHA-256 checksum."""
    target = Path(model_path or settings.captcha_onnx_model_path or DEFAULT_MODEL_PATH)
    expected = expected_sha256.strip().upper()
    if target.is_file():
        digest = hashlib.sha256(target.read_bytes()).hexdigest().upper()
        if digest == expected:
            return target
        logger.warning("ONNX model checksum mismatch on disk; re-downloading")
        target.unlink(missing_ok=True)

    if not url.startswith("https://"):
        raise ValueError("ONNX model download URL must use HTTPS")

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(".onnx.tmp")
    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            if not str(resp.url).startswith("https://"):
                raise ValueError("ONNX model redirect downgraded off HTTPS")
            payload = resp.content
        actual = hashlib.sha256(payload).hexdigest().upper()
        if actual != expected:
            logger.error("Downloaded ONNX model SHA-256 mismatch", actual=actual)
            return None
        tmp_path.write_bytes(payload)
        os.replace(tmp_path, target)
        logger.info("Bootstrapped ONNX captcha model", path=str(target), bytes=len(payload))
        return target
    except Exception as exc:
        logger.warning("Failed to bootstrap ONNX captcha model", error=str(exc))
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return None


_SESSION_LOCK = Lock()
_SESSION_CACHE: dict[Path, tuple[Any, str, str, dict[str, Any]]] = {}


def _load_onnxruntime() -> Any | None:
    try:
        import onnxruntime as ort

        return ort
    except Exception:
        return None


def _load_pil_image() -> Any | None:
    try:
        from PIL import Image

        return Image
    except Exception:
        return None


def _load_numpy() -> Any | None:
    try:
        import numpy as np

        return np
    except Exception:
        return None


def clear_session_cache() -> None:
    """Clear cached ONNX InferenceSession instances (primarily for tests)."""
    with _SESSION_LOCK:
        _SESSION_CACHE.clear()


def _validate_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    alphabet = raw.get("alphabet")
    img_w = raw.get("img_w")
    img_h = raw.get("img_h")
    blank_idx = raw.get("blank_idx")
    model_kind = raw.get("model_kind")

    if not isinstance(img_w, int) or isinstance(img_w, bool) or not (0 < img_w <= 2048):
        raise ValueError("Invalid model img_w")
    if not isinstance(img_h, int) or isinstance(img_h, bool) or not (0 < img_h <= 2048):
        raise ValueError("Invalid model img_h")
    if not isinstance(alphabet, str) or not alphabet or len(set(alphabet)) != len(alphabet):
        raise ValueError("Invalid model alphabet")
    if (
        not isinstance(blank_idx, int)
        or isinstance(blank_idx, bool)
        or not (0 <= blank_idx <= len(alphabet))
    ):
        raise ValueError("Invalid model blank_idx")
    if model_kind != DEFAULT_MODEL_KIND:
        raise ValueError(f"Unsupported model_kind: {model_kind!r}")

    return {
        "alphabet": alphabet,
        "img_w": img_w,
        "img_h": img_h,
        "blank_idx": blank_idx,
        "model_kind": model_kind,
    }


def load_model_metadata(model_path: Path) -> dict[str, Any]:
    """Load and validate sibling ``<stem>.json`` metadata, or return verified defaults."""
    meta_path = model_path.with_suffix(".json")
    if meta_path.is_file():
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Model metadata JSON must be an object")
        return _validate_metadata(data)

    return {
        "alphabet": DEFAULT_ALPHABET,
        "img_w": DEFAULT_IMG_W,
        "img_h": DEFAULT_IMG_H,
        "blank_idx": DEFAULT_BLANK_IDX,
        "model_kind": DEFAULT_MODEL_KIND,
    }


def preprocess_rgba_to_tensor(
    rgba: Any,
    width: int = DEFAULT_IMG_W,
    height: int = DEFAULT_IMG_H,
) -> Any:
    """Convert an RGBA ``(height, width, 4)`` pixel buffer to ``(1, 1, height, width)`` float32.

    Matches ``klu-erp-autofill/content.js`` by reading the alpha channel (index 3)
    and normalizing by ``255.0``.
    """
    np = _load_numpy()
    if np is None:
        raise RuntimeError("numpy is required for captcha preprocessing")

    arr = np.asarray(rgba, dtype=np.float32)
    if arr.shape != (height, width, 4):
        raise ValueError(f"Expected RGBA buffer of shape ({height}, {width}, 4), got {arr.shape}")

    alpha = arr[..., 3] / 255.0
    return alpha.reshape(1, 1, height, width).astype(np.float32, copy=False)


def preprocess_image_bytes(
    image_bytes: bytes,
    width: int = DEFAULT_IMG_W,
    height: int = DEFAULT_IMG_H,
) -> Any | None:
    """Decode raw image bytes into the normalized NCHW float32 tensor expected by CRNN."""
    pil_image = _load_pil_image()
    np = _load_numpy()
    if pil_image is None or np is None:
        return None

    try:
        with pil_image.open(io.BytesIO(image_bytes)) as img:
            rgba = img.convert("RGBA").resize(
                (width, height),
                resample=pil_image.Resampling.BILINEAR,
            )
            return preprocess_rgba_to_tensor(np.asarray(rgba), width=width, height=height)
    except Exception as exc:
        logger.debug("Failed to preprocess captcha image bytes", error=str(exc))
        return None


def _softmax_max_prob(row: list[float], best_idx: int) -> float:
    max_val = max(row)
    exps = [math.exp(v - max_val) for v in row]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        return 0.0
    return exps[best_idx] / denom


def ctc_greedy_decode(
    logits: Any,
    alphabet: str = DEFAULT_ALPHABET,
    blank_idx: int = DEFAULT_BLANK_IDX,
    min_confidence: float = 0.0,
) -> str | None:
    """Run CTC greedy decoding on ``(T, C)`` or ``(1, T, C)`` logits.

    Returns the decoded lowercase string, or ``None`` if the tensor contract is
    invalid, contains non-finite values, or falls below ``min_confidence``.
    """
    if not alphabet or len(set(alphabet)) != len(alphabet):
        return None

    np = _load_numpy()
    if np is not None:
        arr = np.asarray(logits, dtype=np.float32)
        if arr.ndim == 3:
            if arr.shape[0] != 1:
                return None
            arr = arr[0]
        if arr.ndim != 2:
            return None
        time_steps, class_count = int(arr.shape[0]), int(arr.shape[1])
        if not np.all(np.isfinite(arr)):
            return None
        rows: list[list[float]] = arr.tolist()
    else:
        rows_raw = logits
        if (
            isinstance(rows_raw, (list, tuple))
            and len(rows_raw) == 1
            and isinstance(rows_raw[0], (list, tuple))
            and len(rows_raw[0]) > 0
            and isinstance(rows_raw[0][0], (list, tuple))
        ):
            rows_raw = rows_raw[0]
        if not isinstance(rows_raw, (list, tuple)) or not rows_raw:
            return None
        rows = []
        for row in rows_raw:
            if not isinstance(row, (list, tuple)) or not row:
                return None
            float_row = [float(v) for v in row]
            if not all(math.isfinite(v) for v in float_row):
                return None
            rows.append(float_row)
        time_steps = len(rows)
        class_count = len(rows[0])
        if any(len(r) != class_count for r in rows):
            return None

    if time_steps <= 0 or class_count != len(alphabet) + 1:
        return None
    if not (0 <= blank_idx < class_count):
        return None

    chars: list[str] = []
    confidences: list[float] = []
    prev_idx = -1

    for row in rows:
        best_idx = 0
        best_val = row[0]
        for cls_idx in range(1, class_count):
            val = row[cls_idx]
            if val > best_val:
                best_val = val
                best_idx = cls_idx

        if best_idx != blank_idx and best_idx != prev_idx:
            char_idx = best_idx - 1 if best_idx > blank_idx else best_idx
            chars.append(alphabet[char_idx])
            if min_confidence > 0.0:
                confidences.append(_softmax_max_prob(row, best_idx))
        prev_idx = best_idx

    if min_confidence > 0.0:
        if not confidences:
            return None
        mean_conf = sum(confidences) / len(confidences)
        if mean_conf < min_confidence:
            return None

    return "".join(chars)


def _get_session(model_path: Path) -> tuple[Any, str, str, dict[str, Any]] | None:
    resolved = model_path.resolve()
    with _SESSION_LOCK:
        cached = _SESSION_CACHE.get(resolved)
        if cached is not None:
            return cached

    ort = _load_onnxruntime()
    if ort is None or not resolved.is_file():
        return None

    try:
        meta = load_model_metadata(resolved)
        session = ort.InferenceSession(str(resolved), providers=["CPUExecutionProvider"])
        inputs = session.get_inputs()
        outputs = session.get_outputs()
        if len(inputs) != 1 or len(outputs) != 1:
            logger.warning("ONNX captcha model must expose exactly 1 input and 1 output")
            return None
        entry = (session, inputs[0].name, outputs[0].name, meta)
        with _SESSION_LOCK:
            _SESSION_CACHE[resolved] = entry
        return entry
    except Exception as exc:
        logger.debug("Failed to initialize ONNX captcha session", error=str(exc))
        return None


def solve_captcha_onnx(
    image_bytes: bytes,
    model_path: Path | str | None = None,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> str | None:
    """Solve a KLU ERP captcha locally via ONNX CRNN-CTC inference.

    Returns a cleaned 4-7 lowercase ASCII string on success, or ``None`` when
    dependencies/model are unavailable, output is low-confidence, or length is invalid.
    """
    if not image_bytes:
        return None

    path = Path(model_path or settings.captcha_onnx_model_path or DEFAULT_MODEL_PATH)
    loaded = _get_session(path)
    if loaded is None:
        return None

    session, input_name, output_name, meta = loaded
    tensor = preprocess_image_bytes(image_bytes, width=meta["img_w"], height=meta["img_h"])
    if tensor is None:
        return None

    try:
        outputs = session.run([output_name], {input_name: tensor})
        if not outputs:
            return None
        logits = outputs[0]
        np = _load_numpy()
        if np is None:
            return None
        arr = np.asarray(logits)
        if arr.ndim != 3 or arr.shape[0] != 1 or arr.shape[2] != len(meta["alphabet"]) + 1:
            return None
        time_steps = int(arr.shape[1])

        decoded = ctc_greedy_decode(
            arr,
            alphabet=meta["alphabet"],
            blank_idx=meta["blank_idx"],
            min_confidence=min_confidence,
        )
        if not decoded:
            return None

        cleaned = decoded.strip().lower()
        if not (MIN_CAPTCHA_LEN <= len(cleaned) <= MAX_CAPTCHA_LEN):
            return None
        if len(cleaned) > time_steps:
            return None
        if not _LOWER_ASCII_RE.match(cleaned):
            return None
        return cleaned
    except Exception as exc:
        logger.debug("ONNX captcha inference failed", error=str(exc))
        return None
