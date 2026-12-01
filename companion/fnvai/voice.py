"""Push-to-talk voice input: microphone + speech recognition."""

from __future__ import annotations

import asyncio
import logging
import statistics
from collections import deque

import numpy as np

from .audio import SAMPLE_RATE, Recorder
from .config import VoiceConfig
from .stt import SpeechRecognizer

log = logging.getLogger(__name__)

MIN_SECONDS = 0.3  # shorter presses are accidental clicks
_FRAME = SAMPLE_RATE * 30 // 1000  # 30 ms
_SPEECH_RANGE_DB = 20  # frames this close to the loudest one are speech; the rest pauses and room noise
_USUAL_LINES = 3  # lines heard before the usual level means anything


def speech_level(audio: np.ndarray) -> float | None:
    """How loud the speech in a recording is, in dB (0 = full scale), pauses left out."""
    frames = audio.size // _FRAME
    if frames == 0:
        return None
    rms = np.sqrt((audio[:frames * _FRAME].reshape(frames, _FRAME).astype(np.float64) ** 2).mean(axis=1))
    db = 20 * np.log10(rms + 1e-9)
    return float(db[db >= db.max() - _SPEECH_RANGE_DB].mean())


class Loudness:
    """Tells a shouted line from an ordinary one by the player's own usual level, so it works whatever
    the microphone's gain."""

    def __init__(self, threshold_db: float, remember: int = 30):
        self.threshold_db = threshold_db
        self._levels: deque[float] = deque(maxlen=remember)

    @property
    def usual(self) -> float | None:
        return statistics.median(self._levels) if len(self._levels) >= _USUAL_LINES else None

    def judge(self, level: float | None) -> str:
        """"loud", "quiet" or ""; the line then counts towards the usual level."""
        if level is None:
            return ""
        usual = self.usual
        self._levels.append(level)
        if usual is None or self.threshold_db <= 0:
            return ""
        if level >= usual + self.threshold_db:
            return "loud"
        if level <= usual - self.threshold_db:
            return "quiet"
        return ""


class VoiceInput:
    def __init__(self, config: VoiceConfig):
        self._recorder = Recorder(config.input_device or None)
        self._recognizer = SpeechRecognizer(config.stt_model, config.stt_device, config.stt_compute_type)
        self.error: str | None = "still loading"
        self.loudness = Loudness(config.loud_db)
        self.tone = ""  # how the last line was said: "loud", "quiet" or ""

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

    @property
    def recognizer(self) -> SpeechRecognizer:
        """Whisper, for others that need words heard (the Qwen3-TTS engine, for its reference clips)."""
        return self._recognizer

    def start(self) -> None:
        self._recorder.start()

    async def stop(self, language: str, hint: str = "") -> str:
        """Stops recording and returns what was said ("" for nothing intelligible)."""
        audio = self._recorder.stop()
        seconds = audio.size / SAMPLE_RATE
        self.tone = ""
        if seconds < MIN_SECONDS:
            return ""
        text = await asyncio.to_thread(self._recognizer.transcribe, audio, language, hint)
        level, usual = speech_level(audio), self.loudness.usual
        if text:
            self.tone = self.loudness.judge(level)
        log.info("heard %.1fs of speech%s: %r", seconds,
                 f" ({level:.0f} dB, usual {usual:.0f}{', ' + self.tone if self.tone else ''})"
                 if level is not None and usual is not None else "", text)
        return text

    def close(self) -> None:
        self._recorder.close()
