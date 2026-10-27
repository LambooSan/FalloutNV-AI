"""Speech-to-text with faster-whisper."""

from __future__ import annotations

import glob
import logging
import os
import sys
import time

import numpy as np

from .audio import SAMPLE_RATE

log = logging.getLogger(__name__)

# Whisper was trained on subtitled video, so on silence or noise it tends to
# "hear" subtitle credits. Short transcripts containing these are dropped.
_HALLUCINATION_MARKERS = (
    "продолжение следует", "субтитр", "dimatorzok", "спасибо за просмотр", "подписывайтесь",
    "редактор", "корректор", "thanks for watching", "thank you for watching", "amara.org",
    "subtitles by",
)


def _enable_pip_cuda_libraries() -> None:
    """cuBLAS/cuDNN come from the nvidia-* pip wheels; Windows must be told where their DLLs are."""
    for directory in glob.glob(os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "*", "bin")):
        os.add_dll_directory(directory)
        os.environ["PATH"] = directory + os.pathsep + os.environ["PATH"]


def is_hallucination(text: str) -> bool:
    lowered = text.lower()
    return len(lowered) < 100 and any(marker in lowered for marker in _HALLUCINATION_MARKERS)


class SpeechRecognizer:
    def __init__(self, model: str, device: str, compute_type: str):
        self._model_name = model
        self._device = device
        self._compute_type = compute_type
        self._model = None

    def load(self) -> None:
        """Slow (seconds): call from a worker thread."""
        if self._device == "cuda":
            _enable_pip_cuda_libraries()
        from faster_whisper import WhisperModel

        started = time.perf_counter()
        self._model = WhisperModel(self._model_name, device=self._device, compute_type=self._compute_type)
        # The first real decode compiles GPU kernels (tens of seconds on new GPUs); do it now rather
        # than on the player's first line. Low noise with VAD off, so the model actually runs.
        noise = np.random.default_rng(0).normal(0, 0.01, SAMPLE_RATE * 3).astype(np.float32)
        list(self._model.transcribe(noise, language="ru", beam_size=5, vad_filter=False)[0])
        log.info("speech recognition ready: %s on %s/%s in %.1fs",
                 self._model_name, self._device, self._compute_type, time.perf_counter() - started)

    @property
    def ready(self) -> bool:
        return self._model is not None

    def transcribe(self, audio: np.ndarray, language: str, hint: str = "") -> str:
        """Blocking: call from a worker thread. `hint` primes spelling of names."""
        segments, _ = self._model.transcribe(
            audio,
            language=language,
            beam_size=5,
            vad_filter=True,
            condition_on_previous_text=False,
            without_timestamps=True,
            initial_prompt=hint or None,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return "" if is_hallucination(text) else text
