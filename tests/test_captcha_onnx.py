"""Unit tests for local ONNX captcha OCR and KLUERPClient integration (CAM-122)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from pydantic import SecretStr

from src.config import settings
from src.erp.client import KLUERPClient


def _make_logits(
    sequence: list[int],
    num_classes: int = 27,
    peak: float = 10.0,
    base: float = 0.0,
) -> np.ndarray:
    """Build a (1, T, C) float32 logits array picking the given class index per step."""
    logits = np.full((1, len(sequence), num_classes), base, dtype=np.float32)
    for t, cls_idx in enumerate(sequence):
        logits[0, t, cls_idx] = peak
    return logits


class TestCTCGreedyDecode:
    def test_removes_blanks_and_collapses_duplicates(self):
        from src.erp.captcha_onnx import ctc_greedy_decode

        # Alphabet: a=1, b=2, c=3, ..., z=26 with blank_idx=0
        # Sequence: blank, a, a, blank, b, b, b, a, c, c, blank -> "abac"
        seq = [0, 1, 1, 0, 2, 2, 2, 1, 3, 3, 0]
        logits = _make_logits(seq, num_classes=27)
        assert ctc_greedy_decode(logits, alphabet="abcdefghijklmnopqrstuvwxyz", blank_idx=0) == (
            "abac"
        )

    def test_respects_nonzero_blank_index(self):
        from src.erp.captcha_onnx import ctc_greedy_decode

        # Alphabet "abc", blank_idx=2 -> a=0, b=1, blank=2, c=3
        seq = [2, 0, 0, 2, 1, 2, 3, 3]
        logits = _make_logits(seq, num_classes=4)
        assert ctc_greedy_decode(logits, alphabet="abc", blank_idx=2) == "abc"

    def test_accepts_2d_logits(self):
        from src.erp.captcha_onnx import ctc_greedy_decode

        logits_2d = _make_logits([1, 0, 2, 0, 3, 0, 4], num_classes=27)[0]
        assert ctc_greedy_decode(logits_2d) == "abcd"

    def test_rejects_non_finite_logits(self):
        from src.erp.captcha_onnx import ctc_greedy_decode

        logits = _make_logits([1, 0, 2, 0, 3, 0, 4], num_classes=27)
        logits[0, 2, 5] = float("nan")
        assert ctc_greedy_decode(logits) is None

    def test_rejects_wrong_class_count(self):
        from src.erp.captcha_onnx import ctc_greedy_decode

        logits = _make_logits([1, 2, 3], num_classes=10)
        assert ctc_greedy_decode(logits, alphabet="abcdefghijklmnopqrstuvwxyz", blank_idx=0) is None

    def test_rejects_low_confidence_uniform_logits(self):
        from src.erp.captcha_onnx import ctc_greedy_decode

        # Barely above uniform over 27 classes (~0.04 prob)
        logits = _make_logits([1, 0, 2, 0, 3, 0, 4], num_classes=27, peak=0.05, base=0.0)
        assert ctc_greedy_decode(logits, min_confidence=0.25) is None


class TestPreprocessingContract:
    def test_alpha_channel_nchw_shape_dtype_and_normalization(self):
        from src.erp.captcha_onnx import preprocess_rgba_to_tensor

        # Match klu-erp-autofill/model/crnn.json: 120x50, NCHW [1, 1, 50, 120]
        rgba = np.zeros((50, 120, 4), dtype=np.uint8)
        # Put distinct RGB values so we prove alpha channel (index 3) is used.
        rgba[..., 0] = 10
        rgba[..., 1] = 20
        rgba[..., 2] = 30
        rgba[..., 3] = 255
        rgba[0, 0, 3] = 0
        rgba[10, 20, 3] = 128

        tensor = preprocess_rgba_to_tensor(rgba, width=120, height=50)
        assert tensor.shape == (1, 1, 50, 120)
        assert tensor.dtype == np.float32
        assert tensor[0, 0, 0, 0] == pytest.approx(0.0)
        assert tensor[0, 0, 10, 20] == pytest.approx(128.0 / 255.0)
        assert tensor[0, 0, 25, 60] == pytest.approx(1.0)

    def test_rejects_unexpected_rgba_shape(self):
        from src.erp.captcha_onnx import preprocess_rgba_to_tensor

        bad = np.zeros((50, 120, 3), dtype=np.uint8)
        with pytest.raises(ValueError, match="RGBA"):
            preprocess_rgba_to_tensor(bad, width=120, height=50)


class TestSolveCaptchaONNX:
    def test_returns_none_when_model_file_missing(self, tmp_path: Path):
        from src.erp.captcha_onnx import solve_captcha_onnx

        missing = tmp_path / "does_not_exist.onnx"
        assert solve_captcha_onnx(b"fake_png_bytes", model_path=missing) is None

    def test_returns_none_when_onnxruntime_unavailable(self, tmp_path: Path):
        from src.erp.captcha_onnx import solve_captcha_onnx

        model_file = tmp_path / "crnn.onnx"
        model_file.write_bytes(b"placeholder")
        with patch("src.erp.captcha_onnx._load_onnxruntime", return_value=None):
            assert solve_captcha_onnx(b"fake_png_bytes", model_path=model_file) is None

    def test_returns_none_for_invalid_length_and_returns_valid_code(self, tmp_path: Path):
        from src.erp.captcha_onnx import clear_session_cache, solve_captcha_onnx

        clear_session_cache()
        model_file = tmp_path / "crnn.onnx"
        model_file.write_bytes(b"placeholder")
        (tmp_path / "crnn.json").write_text(
            '{"alphabet":"abcdefghijklmnopqrstuvwxyz","img_w":120,"img_h":50,'
            '"model_kind":"crnn_ctc","blank_idx":0}',
            encoding="utf-8",
        )

        mock_input = MagicMock()
        mock_input.name = "input"
        mock_output = MagicMock()
        mock_output.name = "logits"

        fake_session = MagicMock()
        fake_session.get_inputs.return_value = [mock_input]
        fake_session.get_outputs.return_value = [mock_output]

        fake_ort = MagicMock()
        fake_ort.InferenceSession.return_value = fake_session
        fake_tensor = np.zeros((1, 1, 50, 120), dtype=np.float32)

        with (
            patch("src.erp.captcha_onnx._load_onnxruntime", return_value=fake_ort),
            patch("src.erp.captcha_onnx.preprocess_image_bytes", return_value=fake_tensor),
        ):
            # Too short (3 chars): "abc" -> None
            fake_session.run.return_value = [_make_logits([1, 0, 2, 0, 3], num_classes=27)]
            assert solve_captcha_onnx(b"png", model_path=model_file) is None

            # Too long (8 chars): "abcdefgh" -> None
            fake_session.run.return_value = [
                _make_logits([1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 6, 0, 7, 0, 8], num_classes=27)
            ]
            assert solve_captcha_onnx(b"png", model_path=model_file) is None

            # Valid (5 chars): "kluab"
            fake_session.run.return_value = [
                _make_logits([11, 0, 12, 12, 21, 0, 1, 0, 2], num_classes=27)
            ]
            assert solve_captcha_onnx(b"png", model_path=model_file) == "kluab"

        clear_session_cache()


class TestKLUERPClientONNXIntegration:
    @pytest.mark.asyncio
    async def test_solve_captcha_prefers_onnx_and_skips_gemini_budget(self, monkeypatch):
        client = KLUERPClient(username="test_user", password="test_password")
        monkeypatch.setattr(settings, "gemini_api_key", SecretStr("mock_key"))

        mock_genai_client = MagicMock()
        with (
            patch("src.erp.client.solve_captcha_onnx", return_value="abcde") as mock_onnx,
            patch.object(client, "_get_genai_client", return_value=mock_genai_client),
            patch(
                "src.erp.client.deduplicator.check_and_increment_llm_budget",
                return_value=True,
            ) as mock_budget,
        ):
            result = await client.solve_captcha(b"fake_png")

        assert result == "abcde"
        mock_onnx.assert_called_once_with(b"fake_png")
        mock_budget.assert_not_called()
        mock_genai_client.models.generate_content.assert_not_called()

    @pytest.mark.asyncio
    async def test_solve_captcha_falls_back_to_gemini_when_onnx_returns_none(self, monkeypatch):
        client = KLUERPClient(username="test_user", password="test_password")
        monkeypatch.setattr(settings, "gemini_api_key", SecretStr("mock_key"))
        monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

        mock_res = MagicMock()
        mock_res.text = "7k4m"
        mock_genai_client = MagicMock()
        mock_genai_client.models.generate_content.return_value = mock_res

        with (
            patch("src.erp.client.solve_captcha_onnx", return_value=None) as mock_onnx,
            patch.object(client, "_get_genai_client", return_value=mock_genai_client),
            patch(
                "src.erp.client.deduplicator.check_and_increment_llm_budget",
                return_value=True,
            ) as mock_budget,
        ):
            result = await client.solve_captcha(b"fake_png")

        assert result == "7k4m"
        mock_onnx.assert_called_once_with(b"fake_png")
        mock_budget.assert_called_once()
        mock_genai_client.models.generate_content.assert_called_once()


class TestEnsureOnnxModel:
    def test_skips_download_when_sha256_matches(self, tmp_path: Path):
        import hashlib

        import respx

        from src.erp.captcha_onnx import ensure_onnx_model

        payload = b"existing-valid-onnx-bytes"
        expected = hashlib.sha256(payload).hexdigest().upper()
        target = tmp_path / "crnn.onnx"
        target.write_bytes(payload)

        with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
            route = router.get("https://example.com/crnn.onnx").respond(200, content=b"new")
            result = ensure_onnx_model(
                target, url="https://example.com/crnn.onnx", expected_sha256=expected
            )

        assert result == target
        assert not route.called
        assert target.read_bytes() == payload

    def test_writes_atomically_when_download_sha256_matches(self, tmp_path: Path):
        import hashlib
        import os

        import respx

        from src.erp.captcha_onnx import ensure_onnx_model

        payload = b"downloaded-valid-onnx-model"
        expected = hashlib.sha256(payload).hexdigest().lower()
        target = tmp_path / "models" / "crnn.onnx"
        replace_calls: list[tuple[Path, Path]] = []
        orig_replace = os.replace

        def spy_replace(src, dst):
            replace_calls.append((Path(src), Path(dst)))
            return orig_replace(src, dst)

        with (
            respx.mock(assert_all_mocked=True) as router,
            patch("src.erp.captcha_onnx.os.replace", side_effect=spy_replace),
        ):
            route = router.get("https://example.com/crnn.onnx").respond(200, content=payload)
            result = ensure_onnx_model(
                target, url="https://example.com/crnn.onnx", expected_sha256=expected
            )

        assert route.called
        assert result == target
        assert target.read_bytes() == payload
        assert not target.with_suffix(".onnx.tmp").exists()
        assert replace_calls == [(target.with_suffix(".onnx.tmp"), target)]

    def test_returns_none_without_writing_target_on_sha256_mismatch(self, tmp_path: Path):
        import respx

        from src.erp.captcha_onnx import ensure_onnx_model

        target = tmp_path / "crnn.onnx"

        with respx.mock(assert_all_mocked=True) as router:
            route = router.get("https://example.com/crnn.onnx").respond(
                200, content=b"corrupted-payload"
            )
            result = ensure_onnx_model(
                target, url="https://example.com/crnn.onnx", expected_sha256="0" * 64
            )

        assert route.called
        assert result is None
        assert not target.exists()
        assert not target.with_suffix(".onnx.tmp").exists()
