"""Faster-Whisper speech-to-text backend (local, CTranslate2-based)."""

from __future__ import annotations

import importlib.util
import logging
import os
import tempfile
from typing import List, Optional

from ultron.core.registry import SpeechRegistry
from ultron.speech._stubs import Segment, SpeechBackend, TranscriptionResult

# Heavy imports (faster_whisper pulls in CTranslate2 + transformers, ~6s) are
# deferred until a model is actually loaded. Keeping the module-level names
# lets tests and callers patch ``WhisperModel`` / ``ctranslate2`` as before.
_UNLOADED = object()
WhisperModel = _UNLOADED  # type: ignore[assignment]
ctranslate2 = _UNLOADED  # type: ignore[assignment]

logger = logging.getLogger(__name__)


def _load_whisper_model_cls():
    """Return ``faster_whisper.WhisperModel``, importing it on first use."""
    global WhisperModel
    if WhisperModel is _UNLOADED:
        try:
            from faster_whisper import WhisperModel as _WhisperModel
        except ImportError:
            WhisperModel = None  # type: ignore[assignment]
        else:
            WhisperModel = _WhisperModel
    return WhisperModel


def _load_ctranslate2():
    """Return the ``ctranslate2`` module, importing it on first use."""
    global ctranslate2
    if ctranslate2 is _UNLOADED:
        try:
            import ctranslate2 as _ctranslate2
        except ImportError:
            ctranslate2 = None  # type: ignore[assignment]
        else:
            ctranslate2 = _ctranslate2
    return ctranslate2


def _faster_whisper_installed() -> bool:
    """Cheap availability probe that never imports the heavy package."""
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        return False


@SpeechRegistry.register("faster-whisper")
class FasterWhisperBackend(SpeechBackend):
    """Local speech-to-text using Faster-Whisper (CTranslate2)."""

    backend_id = "faster-whisper"

    def __init__(
        self,
        model_size: str = "base",
        device: str = "auto",
        compute_type: str = "float16",
    ) -> None:
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        self._model: Optional[WhisperModel] = None
        self._last_error: Optional[str] = None

    def _resolve_compute_type(self) -> str:
        """Pick a CTranslate2 compute type supported by the configured device."""
        ctranslate2_mod = _load_ctranslate2()
        if ctranslate2_mod is None:
            return self._compute_type

        try:
            supported = set(ctranslate2_mod.get_supported_compute_types(self._device))
        except Exception as exc:
            logger.debug(
                "Could not inspect CTranslate2 compute types for %s: %s",
                self._device,
                exc,
            )
            return self._compute_type

        if self._compute_type in supported:
            return self._compute_type

        preferences = (
            ("int8", "float32", "int8_float32", "int16")
            if self._compute_type == "float16"
            else ("float32", "int8", "int8_float32", "int16")
        )
        fallback = next((value for value in preferences if value in supported), None)
        if fallback is None:
            return self._compute_type

        logger.warning(
            "CTranslate2 compute_type=%r is not supported on device=%r; "
            "using %r instead",
            self._compute_type,
            self._device,
            fallback,
        )
        return fallback

    def _ensure_model(self) -> WhisperModel:
        """Lazy-load the Whisper model on first use."""
        if self._model is None:
            model_cls = _load_whisper_model_cls()
            if model_cls is None:
                self._last_error = (
                    "faster-whisper is not installed. "
                    "Install with: uv sync --extra desktop"
                )
                raise ImportError(self._last_error)
            compute_type = self._resolve_compute_type()
            self._model = model_cls(
                self._model_size,
                device=self._device,
                compute_type=compute_type,
            )
        self._last_error = None
        return self._model

    def warm(self) -> bool:
        """Load model weights ahead of the first transcription (call off the hot path)."""
        try:
            self._ensure_model()
            return True
        except Exception as exc:
            self._last_error = str(exc)
            logger.warning("Faster-Whisper warm-up failed: %s", exc)
            return False

    def transcribe(
        self,
        audio: bytes,
        *,
        format: str = "wav",
        language: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe audio bytes using Faster-Whisper."""
        try:
            model = self._ensure_model()

            # Write audio to a temp file (faster-whisper needs a file path).
            # delete=False + manual unlink: on Windows an open
            # NamedTemporaryFile holds an exclusive handle, so PyAV's reopen
            # of tmp.name inside model.transcribe() fails with EACCES.
            suffix = f".{format}" if not format.startswith(".") else format
            tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
            try:
                with tmp:
                    tmp.write(audio)

                kwargs = {}
                if language:
                    kwargs["language"] = language

                segments_iter, info = model.transcribe(tmp.name, **kwargs)
                segments_list = list(segments_iter)
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError as unlink_exc:
                    logger.debug(
                        "Could not remove temp audio file %s: %s",
                        tmp.name,
                        unlink_exc,
                    )
        except Exception as exc:
            self._last_error = str(exc)
            raise

        # Build result
        text = "".join(seg.text for seg in segments_list).strip()
        segments = [
            Segment(
                text=seg.text.strip(),
                start=seg.start,
                end=seg.end,
                confidence=None,
            )
            for seg in segments_list
        ]

        self._last_error = None
        return TranscriptionResult(
            text=text,
            language=getattr(info, "language", None),
            confidence=getattr(info, "language_probability", None),
            duration_seconds=getattr(info, "duration", 0.0),
            segments=segments,
        )

    def health(self) -> bool:
        """Cheap readiness probe: never imports the package or loads weights.

        Model loading happens lazily via :meth:`warm` (background after server
        start) or on the first :meth:`transcribe` call. Calling ``_ensure_model``
        here used to stall server startup for 90+ seconds while CTranslate2,
        transformers and Whisper weights loaded.
        """
        if self._model is not None:
            self._last_error = None
            return True
        if WhisperModel is None:
            # Either the import already failed or a test/caller patched it out.
            hint = "faster-whisper is not installed. Install with: uv sync --extra desktop"
            self._last_error = hint
            return False
        if WhisperModel is _UNLOADED and not _faster_whisper_installed():
            self._last_error = (
                "faster-whisper is not installed. Install with: uv sync --extra desktop"
            )
            return False
        return True

    def last_error(self) -> Optional[str]:
        """Return the last model load or transcription error, if any."""
        return self._last_error

    def supported_formats(self) -> List[str]:
        """Supported audio formats (same as ffmpeg/Whisper)."""
        return ["wav", "mp3", "m4a", "ogg", "flac", "webm"]
