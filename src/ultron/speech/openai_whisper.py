"""OpenAI Whisper API speech-to-text backend (cloud)."""

from __future__ import annotations

import io
import os
from typing import List, Optional

from ultron.core.registry import SpeechRegistry
from ultron.speech._stubs import SpeechBackend, TranscriptionResult

# ``openai`` costs ~3s to import; defer it until the cloud backend is
# actually constructed. The module-level name stays patchable for tests.
_UNLOADED = object()
OpenAI = _UNLOADED  # type: ignore[assignment]


def _load_openai_cls():
    global OpenAI
    if OpenAI is _UNLOADED:
        try:
            from openai import OpenAI as _OpenAI
        except ImportError:
            OpenAI = None  # type: ignore[assignment]
        else:
            OpenAI = _OpenAI
    return OpenAI


@SpeechRegistry.register("openai")
class OpenAIWhisperBackend(SpeechBackend):
    """Cloud speech-to-text using OpenAI Whisper API."""

    backend_id = "openai"

    def __init__(self, api_key: Optional[str] = None) -> None:
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self._client: Optional[OpenAI] = None
        client_cls = _load_openai_cls() if self._api_key else None
        if self._api_key and client_cls is not None:
            self._client = client_cls(api_key=self._api_key)

    def transcribe(
        self,
        audio: bytes,
        *,
        format: str = "wav",
        language: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe audio using OpenAI's Whisper API."""
        if self._client is None:
            raise RuntimeError("OpenAI client not initialized (missing API key?)")

        ext = format if not format.startswith(".") else format[1:]
        audio_file = io.BytesIO(audio)
        audio_file.name = f"audio.{ext}"

        kwargs: dict = {"model": "whisper-1", "file": audio_file}
        if language:
            kwargs["language"] = language
        kwargs["response_format"] = "verbose_json"

        response = self._client.audio.transcriptions.create(**kwargs)

        return TranscriptionResult(
            text=getattr(response, "text", str(response)),
            language=getattr(response, "language", None),
            confidence=None,
            duration_seconds=getattr(response, "duration", 0.0),
            segments=[],
        )

    def health(self) -> bool:
        return self._client is not None and bool(self._api_key)

    def supported_formats(self) -> List[str]:
        return ["mp3", "mp4", "mpeg", "mpga", "m4a", "wav", "webm"]
