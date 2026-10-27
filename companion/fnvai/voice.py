"""Push-to-talk voice input: microphone + speech recognition."""

from __future__ import annotations

import asyncio
import logging

from .audio import SAMPLE_RATE, Recorder
from .config import VoiceConfig
from .stt import SpeechRecognizer

log = logging.getLogger(__name__)

MIN_SECONDS = 0.3  # shorter presses are accidental clicks


class VoiceInput:
    def __init__(self, config: VoiceConfig):
        self._recorder = Recorder(config.input_device or None)
        self._recognizer = SpeechRecognizer(config.stt_model, config.stt_device, config.stt_compute_type)
        self.error: str | None = "still loading"

    async def load(self) -> None:
        try:
            self._recorder.open()
            await asyncio.to_thread(self._recognizer.load)
            self.error = None
        except Exception as error:
            self.error = str(error)
            log.exception("voice input unavailable")

    @property
    def ready(self) -> bool:
        return self.error is None

    def start(self) -> None:
        self._recorder.start()

    async def stop(self, language: str, hint: str = "") -> str:
        """Stops recording and returns what was said ("" for nothing intelligible)."""
        audio = self._recorder.stop()
        seconds = audio.size / SAMPLE_RATE
        if seconds < MIN_SECONDS:
            return ""
        text = await asyncio.to_thread(self._recognizer.transcribe, audio, language, hint)
        log.info("heard %.1fs of speech: %r", seconds, text)
        return text

    def close(self) -> None:
        self._recorder.close()
