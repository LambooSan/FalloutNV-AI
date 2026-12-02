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
    """Whisper, and this computer's microphone for a game on this computer. A friend's game records its
    own (fnvai relay) and sends the audio: hearing it needs Whisper only, so a server without a
    microphone (a VPS) still hears its players."""

    def __init__(self, config: VoiceConfig):
        self._recorder = Recorder(config.input_device or None)
        self._recognizer = SpeechRecognizer(config.stt_model, config.stt_device, config.stt_compute_type)
        self.error: str | None = "still loading"      # Whisper
        self.mic_error: str | None = "still loading"  # this computer's microphone
        self.loudness = Loudness(config.loud_db)
        self.tone = ""  # how the last line was said: "loud", "quiet" or ""

    async def load(self) -> None:
        try:
            self._recorder.open()
            self.mic_error = None
        except Exception as error:
            self.mic_error = str(error)
            log.warning("no microphone on this computer (%s): only players talking through fnvai relay "
                        "can be heard", error)
        try:
            await asyncio.to_thread(self._recognizer.load)
            self.error = None
        except Exception as error:
            self.error = str(error)
            log.exception("voice input unavailable")

    @property
    def ready(self) -> bool:
        """Lines recorded elsewhere can be heard."""
        return self.error is None

    @property
    def mic_ready(self) -> bool:
        """This computer's microphone records too."""
        return self.error is None and self.mic_error is None

    @property
    def recognizer(self) -> SpeechRecognizer:
        """Whisper, for others that need words heard (the Qwen3-TTS engine, for its reference clips)."""
        return self._recognizer

    def start(self) -> None:
        self._recorder.start()

    async def stop(self, language: str, hint: str = "") -> str:
        """Stops recording and returns what was said ("" for nothing intelligible)."""
        text, self.tone = await self.hear(self._recorder.stop(), language, hint, self.loudness)
        return text

    async def hear(self, audio: np.ndarray, language: str, hint: str = "",
                   loudness: Loudness | None = None) -> tuple[str, str]:
        """What was said in 16 kHz `audio` ("" for nothing intelligible) and how ("loud", "quiet" or ""),
        judged by `loudness`: each player's own usual level, as microphones differ."""
        seconds = audio.size / SAMPLE_RATE
        if seconds < MIN_SECONDS:
            return "", ""
        text = await asyncio.to_thread(self._recognizer.transcribe, audio, language, hint)
        loudness = loudness or self.loudness
        level, usual, tone = speech_level(audio), loudness.usual, ""
        if text:
            tone = loudness.judge(level)
        log.info("heard %.1fs of speech%s: %r", seconds,
                 f" ({level:.0f} dB, usual {usual:.0f}{', ' + tone if tone else ''})"
                 if level is not None and usual is not None else "", text)
        return text, tone

    def close(self) -> None:
        self._recorder.close()
