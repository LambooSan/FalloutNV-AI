"""Text-to-speech with voice cloning (XTTS-v2 via coqui-tts).

The XTTS-v2 weights are released under the Coqui Public Model License
(non-commercial use). They are only downloaded when the user has accepted it
by setting tts.accept_coqui_license: true in config.yaml.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

OUTPUT_RATE = 24000
_MODEL = "tts_models/multilingual/multi-dataset/xtts_v2"


def prepare_text(text: str) -> str:
    """XTTS on Russian often trails a sentence-final period with a made-up word ("требует уважения.
    Пончине"): 2 of 3 runs in our test, 0 of 12 without it. Clips are one sentence each, so dropping
    the final period costs no intonation. Question and exclamation marks stay."""
    return text.strip().rstrip(".").rstrip()


def _load_reference(audiopath, sampling_rate):
    """Replacement for TTS.tts.models.xtts.load_audio.

    The original reads files with torchaudio.load, which since PyTorch 2.9 goes through
    torchcodec and needs FFmpeg's shared DLLs installed system-wide on Windows. Our
    references are plain WAVs, so soundfile reads them without any of that.
    """
    import soundfile as sf
    import torch
    import torchaudio

    audio, rate = sf.read(str(audiopath), dtype="float32", always_2d=True)
    tensor = torch.from_numpy(audio.mean(axis=1)).unsqueeze(0)  # (1, samples), mono
    if rate != sampling_rate:
        tensor = torchaudio.functional.resample(tensor, rate, sampling_rate)
    return tensor.clip_(-1, 1)


class XttsEngine:
    def __init__(self, device: str = "cuda", accept_license: bool = False, temperature: float = 0.7):
        self._device = device
        self._accept_license = accept_license
        self._temperature = temperature
        self._model = None
        self._latents: dict[Path, tuple] = {}
        self._lock = threading.Lock()  # one synthesis at a time: the model is not re-entrant

    def load(self) -> None:
        """Slow (seconds; minutes on the first run while ~1.8 GB downloads): call from a worker thread."""
        if not self._accept_license:
            raise RuntimeError("XTTS-v2 is under the Coqui Public Model License (non-commercial). "
                               "Read https://coqui.ai/cpml and set tts.accept_coqui_license: true to use it.")
        os.environ["COQUI_TOS_AGREED"] = "1"  # the user accepted it in config.yaml
        import TTS.tts.models.xtts as xtts_module
        from TTS.api import TTS

        xtts_module.load_audio = _load_reference

        started = time.perf_counter()
        self._model = TTS(_MODEL).to(self._device).synthesizer.tts_model
        self._warm_up()
        log.info("XTTS-v2 ready on %s in %.1fs", self._device, time.perf_counter() - started)

    def _warm_up(self) -> None:
        # The first synthesis compiles GPU kernels (close to a minute on new GPUs); do it now on
        # a throwaway voice rather than on the first NPC line.
        import tempfile

        import soundfile as sf

        noise = np.random.default_rng(0).normal(0, 0.05, 22050 * 3).astype(np.float32)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "warmup.wav"
            sf.write(path, noise, 22050)
            gpt_latent, speaker_embedding = self._model.get_conditioning_latents(audio_path=[str(path)])
        self._model.inference("Проверка связи, раз, два, три.", "ru", gpt_latent, speaker_embedding,
                              enable_text_splitting=False)

    @property
    def ready(self) -> bool:
        return self._model is not None

    def _conditioning(self, reference: Path) -> tuple:
        # Computing the speaker latents takes about a second; each voice type does it once.
        if reference not in self._latents:
            self._latents[reference] = self._model.get_conditioning_latents(audio_path=[str(reference)])
        return self._latents[reference]

    def synthesize(self, text: str, reference: Path, language: str) -> np.ndarray:
        """Blocking: call from a worker thread. Returns mono float32 at OUTPUT_RATE."""
        with self._lock:
            gpt_latent, speaker_embedding = self._conditioning(reference)
            result = self._model.inference(
                prepare_text(text), language, gpt_latent, speaker_embedding,
                temperature=self._temperature, enable_text_splitting=False)
        wav = result["wav"]
        return wav.cpu().numpy() if hasattr(wav, "cpu") else np.asarray(wav, dtype=np.float32)
