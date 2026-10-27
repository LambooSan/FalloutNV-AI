"""Microphone capture for push-to-talk."""

from __future__ import annotations

import logging
import threading
from collections import deque

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000  # what Whisper expects
_BLOCK_SECONDS = 0.05


def to_16k(audio: np.ndarray, rate: int) -> np.ndarray:
    if rate == SAMPLE_RATE or audio.size == 0:
        return audio
    if rate % SAMPLE_RATE == 0:
        # Integer ratio (48 kHz, 32 kHz): average each group of samples, a cheap low-pass + decimate.
        factor = rate // SAMPLE_RATE
        usable = audio.size - audio.size % factor
        return audio[:usable].reshape(-1, factor).mean(axis=1)
    duration = audio.size / rate
    target = np.linspace(0, duration, int(duration * SAMPLE_RATE), endpoint=False)
    return np.interp(target, np.arange(audio.size) / rate, audio).astype(np.float32)


class Recorder:
    """Keeps the microphone stream open and buffers audio only while recording.

    The stream stays open so pressing the key loses no time opening the device,
    and a short pre-roll keeps the first syllable that was spoken a moment
    before the key registered. Nothing is stored outside an active recording
    except that pre-roll, and nothing ever leaves memory.
    """

    def __init__(self, device: str | int | None = None, preroll_seconds: float = 0.3):
        self._device = device
        self._preroll: deque[np.ndarray] = deque(maxlen=max(1, int(preroll_seconds / _BLOCK_SECONDS)))
        self._chunks: list[np.ndarray] = []
        self._recording = False
        self._lock = threading.Lock()
        self._stream = None
        self.rate = SAMPLE_RATE

    def open(self) -> None:
        import sounddevice as sd

        device = _resolve_device(sd, self._device)
        info = sd.query_devices(device, "input")
        self.rate = int(info["default_samplerate"])
        self._stream = sd.InputStream(
            device=device, channels=1, samplerate=self.rate, dtype="float32",
            blocksize=int(self.rate * _BLOCK_SECONDS), callback=self._on_audio,
        )
        self._stream.start()
        log.info("microphone: %s (%d Hz)", info["name"], self.rate)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def _on_audio(self, indata, frames, time, status) -> None:  # runs on the audio thread
        chunk = indata[:, 0].copy()
        with self._lock:
            (self._chunks if self._recording else self._preroll).append(chunk)

    def start(self) -> None:
        with self._lock:
            self._chunks = list(self._preroll)
            self._recording = True

    def stop(self) -> np.ndarray:
        """Returns the recording as 16 kHz mono float32."""
        with self._lock:
            self._recording = False
            chunks, self._chunks = self._chunks, []
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        return to_16k(audio, self.rate)


def _resolve_device(sd, wanted: str | int | None):
    """None/"" = system default; an int = device index; a string = part of the device name."""
    if wanted is None or wanted == "":
        return None
    if isinstance(wanted, int) or str(wanted).isdigit():
        return int(wanted)
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] > 0 and str(wanted).lower() in device["name"].lower():
            return index
    raise ValueError(f"no microphone matching {wanted!r}")
