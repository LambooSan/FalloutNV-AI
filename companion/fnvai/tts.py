"""Text-to-speech engines. `tts.engine` in config.yaml picks one:

    xtts               XTTS-v2 inside the companion: clones every NPC's voice from the game (GPU, ~2 GB)
    xtts_server        the same model in a separate xtts-api-server (another PC, or to keep it out of this process)
    qwen               Qwen3-TTS inside the companion (pip install faster-qwen3-tts): livelier cloned voices (GPU)
    qwen_server        Qwen3-TTS in the QwenTTS Adapter (qwentts.cpp): livelier cloned voices, GGUF on CPU or GPU
    silero             Silero TTS: Russian with stress marks and ё placed for you; a few preset voices
    edge               Microsoft Edge read-aloud voices over the internet; free, no key
    openai_compatible  /v1/audio/speech: OpenAI, Kokoro-FastAPI, openedai-speech, LocalAI, ...
    elevenlabs         ElevenLabs: preset voices, or clones of the game's voices (paid plans)

Cloning engines get a reference clip cut from the game's voice acting for the NPC's voice type
(Qwen3-TTS: one short line and its words).
Preset engines map voice types to their own voices: `voices:` in the engine's settings, either one
name per voice type or a list per sex, from which each voice type gets a fixed pick.

The XTTS-v2 weights are released under the Coqui Public Model License (non-commercial use). They are
only downloaded when the user has accepted it by setting tts.accept_coqui_license: true in config.yaml.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf

log = logging.getLogger(__name__)

OUTPUT_RATE = 24000
_MODEL = "tts_models/multilingual/multi-dataset/xtts_v2"
CACHE_DIR = Path(__file__).resolve().parents[1] / "cache" / "tts"


@dataclass(frozen=True)
class Voice:
    """Who speaks: the game's voice type, and for cloning engines a reference clip of it."""
    type: str
    female: bool
    reference: Path | None = None


def prepare_text(text: str) -> str:
    """XTTS on Russian often trails a sentence-final period with a made-up word ("требует уважения.
    Пончине"): 2 of 3 runs in our test, 0 of 12 without it. Clips are one sentence each, so dropping
    the final period costs no intonation. Question and exclamation marks stay."""
    return text.strip().rstrip(".").rstrip()


def to_output(audio: np.ndarray, rate: int) -> np.ndarray:
    """Mono float32 at OUTPUT_RATE, whatever an engine produced."""
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if rate != OUTPUT_RATE:
        duration = audio.size / rate
        points = np.linspace(0, duration, int(duration * OUTPUT_RATE), endpoint=False)
        audio = np.interp(points, np.arange(audio.size) / rate, audio).astype(np.float32)
    return audio


def decode(data: bytes) -> np.ndarray:
    """WAV, MP3, OGG or FLAC bytes from a server."""
    audio, rate = sf.read(io.BytesIO(data), dtype="float32")
    return to_output(audio, rate)


def pick_voice(voices: dict, voice: Voice) -> str:
    """The engine's voice for a game voice type: an exact `voices[type]`, else a fixed pick from the
    `male` / `female` list, so each voice type always sounds the same and neighbours differ."""
    for key, value in voices.items():
        if key.lower() == voice.type.lower() and value:
            return value
    pool = voices.get("female" if voice.female else "male") or []
    if isinstance(pool, str):
        return pool
    if not pool:
        raise RuntimeError(f"no {'female' if voice.female else 'male'} voices configured for this engine")
    return pool[zlib.crc32(voice.type.lower().encode()) % len(pool)]


def numbers_to_words(text: str, language: str) -> str:
    """Silero reads digits as nothing: "23 крышки" -> "двадцать три крышки"."""
    try:
        from num2words import num2words
    except ImportError:
        return text
    return re.sub(r"\d+", lambda m: num2words(int(m.group()), lang=language), text)


def _api_key(env: str, engine: str) -> str:
    key = os.environ.get(env, "") if env else ""
    if not key:
        raise RuntimeError(f"{engine}: set the API key in the environment variable {env or '(api_key_env is empty)'}")
    return key


# --- XTTS-v2 in this process -------------------------------------------------------------------

def _load_reference(audiopath, sampling_rate):
    """Replacement for TTS.tts.models.xtts.load_audio.

    The original reads files with torchaudio.load, which since PyTorch 2.9 goes through
    torchcodec and needs FFmpeg's shared DLLs installed system-wide on Windows. Our
    references are plain WAVs, so soundfile reads them without any of that.
    """
    import torch
    import torchaudio

    audio, rate = sf.read(str(audiopath), dtype="float32", always_2d=True)
    tensor = torch.from_numpy(audio.mean(axis=1)).unsqueeze(0)  # (1, samples), mono
    if rate != sampling_rate:
        tensor = torchaudio.functional.resample(tensor, rate, sampling_rate)
    return tensor.clip_(-1, 1)


class XttsEngine:
    clones = True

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

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        """Blocking: call from a worker thread. Returns mono float32 at OUTPUT_RATE."""
        with self._lock:
            gpt_latent, speaker_embedding = self._conditioning(voice.reference)
            result = self._model.inference(
                prepare_text(text), language, gpt_latent, speaker_embedding,
                temperature=self._temperature, enable_text_splitting=False)
        wav = result["wav"]
        return wav.cpu().numpy() if hasattr(wav, "cpu") else np.asarray(wav, dtype=np.float32)


# --- XTTS-v2 in xtts-api-server ----------------------------------------------------------------

class XttsServerEngine:
    """https://github.com/daswer123/xtts-api-server: `python -m xtts_api_server`. The reference clip goes
    as a file path, so the server must see this computer's disk (same PC, or a shared folder)."""
    clones = True
    remote = True  # Speech keeps trying to reach it while it is down

    def __init__(self, base_url: str = "http://localhost:8020", timeout_seconds: float = 60):
        self._base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout_seconds)
        self.ready = False

    def load(self) -> None:
        response = self._client.get(self._base_url + "/languages")
        response.raise_for_status()
        self.ready = True
        log.info("XTTS server ready at %s", self._base_url)

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        response = self._client.post(self._base_url + "/tts_to_audio/", json={
            "text": prepare_text(text), "speaker_wav": str(voice.reference.resolve()), "language": language})
        response.raise_for_status()
        return decode(response.content)


# --- Qwen3-TTS ---------------------------------------------------------------------------------

class _HearsReferences:
    """Qwen3-TTS clones from one short line plus its exact words, and does much worse with wrong words. The
    words are heard once per voice type (by the companion's own Whisper when it has one loaded, else by a
    small one of its own) and kept in a .txt next to the clip."""
    clones = True
    reference = "single"  # see VoiceLibrary.single
    # Qwen3-TTS: the stressed vowel in capitals ("водЫ"), see stress.py. A combining acute ("воды́") it reads
    # as an extra sound: "у́тро" came out "уйотра", "Гудспри́нгс" "Гуцприюнгс".
    stress_mark = "upper"

    def __init__(self, whisper_model: str = "small", whisper_device: str = "cpu"):
        self._whisper = (whisper_model, whisper_device)
        self._own_recognizer = None
        self.transcriber = None  # the companion's speech recognizer, when voice input is on

    def _recognizer(self):
        if self.transcriber is not None and self.transcriber.ready:
            return self.transcriber
        if self._own_recognizer is None:
            from .stt import SpeechRecognizer

            model, device = self._whisper
            self._own_recognizer = SpeechRecognizer(model, device, "int8_float16" if device == "cuda" else "int8")
            self._own_recognizer.load()
        return self._own_recognizer

    def words(self, reference: Path) -> str:
        """What is said in the reference clip: heard once, then kept in a .txt next to it."""
        kept = reference.with_suffix(".txt")
        if kept.exists():
            return kept.read_text(encoding="utf-8").strip()
        from .audio import to_16k

        audio, rate = sf.read(reference, dtype="float32")
        text = self._recognizer().transcribe(to_16k(audio, rate), None)
        if not text:
            raise RuntimeError(f"could not make out the words of {reference.name}; Qwen3-TTS needs them to clone")
        kept.write_text(text, encoding="utf-8")
        log.info("words of %s: %s", reference.name, text)
        return text

    def forget(self, reference: Path) -> None:
        """The words of `reference` were corrected: clone it again next time."""


QWEN_LANGUAGES = {"ru": "Russian", "en": "English", "de": "German", "fr": "French", "es": "Spanish",
                  "it": "Italian", "pt": "Portuguese", "ja": "Japanese", "ko": "Korean", "zh": "Chinese"}


QWEN_INSTALL = "qwen: install it with  .venv\\Scripts\\python -m pip install faster-qwen3-tts"


_GUARD_SECONDS = 3.0  # how much of a reply's opening QwenEngine's guard hears before it plays
_GUARD_LEAST = 1.5    # less than this tells too little of a voice to judge it


class QwenEngine(_HearsReferences):
    """Qwen3-TTS inside the companion. Two ways to run it:

    faster  faster-qwen3-tts (MIT; `pip install faster-qwen3-tts`): the same model with every decoding step
            replayed as a CUDA graph. Each step is hundreds of tiny GPU calls, so the plain package spends
            most of its time launching them: about 5x slower, and slower than speech itself on a GPU the
            game is also drawing on. CUDA only.
    plain   the official package (`pip install qwen-tts`, Apache-2.0); works on the CPU too.

    Needs a Base (cloning) model: Qwen/Qwen3-TTS-12Hz-1.7B-Base (best) or Qwen/Qwen3-TTS-12Hz-0.6B-Base
    (lighter and faster), downloaded from Hugging Face on first start, or a local folder holding one. Each
    voice type's clone prompt is built once from its reference line and kept for the session."""

    # A reply is one generation, not one per sentence: each new generation finds the voice anew from the
    # reference and can land on a different one, so an NPC changed voice mid-reply.
    whole_reply = True

    def __init__(self, model: str = "Qwen/Qwen3-TTS-12Hz-1.7B-Base", device: str = "cuda", dtype: str = "",
                 attention: str = "", whisper_model: str = "small", whisper_device: str = "cpu",
                 temperature: float | None = 0.7, top_p: float | None = None, max_new_tokens: int = 2048,
                 backend: str = "auto", clone: str = "icl", guard: float = 0.965):
        """`dtype`: "" picks bfloat16 on the GPU, float32 on the CPU. `attention`: "" lets transformers
        choose (sdpa); flash_attention_2 saves VRAM if flash-attn is installed (hard to build on Windows).
        `temperature`: sampling; the model's own 0.9 wanders off the voice more (None keeps it). `top_p`:
        None keeps the model's default. `backend`: auto (faster when it is installed and the device is
        cuda), faster or plain. `clone`: icl continues the reference clip itself, so a reply keeps the
        game actor's manner; xvec copies only the timbre (the speaker embedding) and reads flat, like a
        puppet. icl can let a reply's opening run off: an excited first sentence came out half an octave
        high and not quite the same voice. `guard` catches that: the first seconds must sound this much
        like the reference (speaker-embedding cosine; the same voice scores 0.97-0.99, the run-off
        openings 0.95), or the reply is drawn again, and at last read in xvec. 0 turns it off."""
        super().__init__(whisper_model, whisper_device)
        if clone not in ("xvec", "icl"):
            raise ValueError(f"tts.qwen.clone: xvec or icl, not {clone!r}")
        self._xvec = clone == "xvec"
        self._guard = guard
        self._voiceprints: dict[Path, np.ndarray] = {}  # each reference's speaker embedding, for the guard
        if backend not in ("auto", "faster", "plain"):
            raise ValueError(f"tts.qwen.backend: auto, faster or plain, not {backend!r}")
        self._model_name = model
        self._device = device
        self._dtype = dtype or ("bfloat16" if device.startswith("cuda") else "float32")
        self._attention = attention
        self._backend = backend
        self._generation: dict = {"max_new_tokens": max_new_tokens}
        if temperature is not None:
            self._generation["temperature"] = temperature
        if top_p is not None:
            self._generation["top_p"] = top_p
        self._model = None
        self.faster = False  # which backend load() picked
        self._languages: dict[str, str] = {}
        self._prompts: dict[Path, object] = {}
        self._lock = threading.Lock()  # one synthesis at a time: the model is not re-entrant

    def _faster(self):
        """faster-qwen3-tts's model class, if this backend should and can be used."""
        if self._backend == "plain":
            return None
        if not self._device.startswith("cuda"):
            if self._backend == "faster":
                raise RuntimeError("tts.qwen.backend faster needs device: cuda")
            return None
        try:
            from faster_qwen3_tts import FasterQwen3TTS
        except ImportError:
            if self._backend == "faster":
                raise RuntimeError(QWEN_INSTALL) from None
            return None
        return FasterQwen3TTS

    def load(self) -> None:
        """Slow (seconds; minutes on the first run while the model downloads): call from a worker thread."""
        try:
            import torch
        except ImportError:
            raise RuntimeError(QWEN_INSTALL) from None
        started = time.perf_counter()
        try:
            self._load(torch)
        except AttributeError as error:  # the model's tokenizer subclasses transformers' Mimi, which changes
            import transformers
            raise RuntimeError(
                f"{error}: Qwen3-TTS doesn't work with transformers {transformers.__version__}; install the tested "
                "one:  .venv\\Scripts\\python -m pip install transformers==5.15.1 tokenizers==0.22.2") from error
        log.info("Qwen3-TTS %s ready on %s in %.1fs (%s)", self._model_name, self._device,
                 time.perf_counter() - started, "CUDA graphs" if self.faster else
                 "plain qwen-tts: slow; pip install faster-qwen3-tts for ~5x" if self._device.startswith("cuda")
                 else "plain qwen-tts")

    def _load(self, torch) -> None:
        faster = self._faster()
        if faster is not None:
            model = faster.from_pretrained(self._model_name, device=self._device, dtype=getattr(torch, self._dtype),
                                           attn_implementation=self._attention or "sdpa")
            model.warmup()  # captures the CUDA graphs now, not on the first NPC line
            base = model.model
        else:
            try:
                from qwen_tts import Qwen3TTSModel
            except ImportError:
                raise RuntimeError(QWEN_INSTALL) from None
            options = {"device_map": self._device, "dtype": getattr(torch, self._dtype)}
            if self._attention:
                options["attn_implementation"] = self._attention
            model = base = Qwen3TTSModel.from_pretrained(self._model_name, **options)
        try:
            self._languages = {str(name).lower(): str(name) for name in base.get_supported_languages() or ()}
        except Exception:  # a package without the list: our own names are the model's
            self._languages = {}
        self._model, self.faster = model, faster is not None

    @property
    def ready(self) -> bool:
        return self._model is not None

    def language(self, code: str) -> str:
        """The model's name for a language code: "ru" -> "Russian"; "Auto" for one it does not know."""
        name = QWEN_LANGUAGES.get(code.lower(), "")
        if self._languages:
            return self._languages.get(name.lower()) or self._languages.get("auto", "Auto")
        return name or "Auto"

    def forget(self, reference: Path) -> None:
        with self._lock:
            self._prompts.pop((reference, False), None)
            self._prompts.pop((reference, True), None)
            self._voiceprints.pop(reference, None)

    def _prompt(self, reference: Path, xvec: bool):
        # Building the clone prompt encodes the clip; each voice type does it once (per way of cloning).
        if (reference, xvec) not in self._prompts:
            self._prompts[(reference, xvec)] = self._model.create_voice_clone_prompt(
                ref_audio=str(reference.resolve()), ref_text=self._ref_text(reference, xvec),
                x_vector_only_mode=xvec)
        return self._prompts[(reference, xvec)]

    def _ref_text(self, reference: Path, xvec: bool) -> str:
        # Only icl needs the clip's words; xvec doesn't hear them, so no Whisper for it.
        return "" if xvec else self.words(reference)

    def _tries(self) -> list[tuple[int, bool]]:
        """(draw, xvec) for each go at a reply: with the guard, icl twice and then xvec."""
        if self._xvec:
            return [(0, True)]
        if self._guard <= 0:
            return [(0, False)]
        return [(0, False), (1, False), (0, True)]

    def _generate(self, text: str, voice: Voice, language: str, xvec: bool, streaming: bool):
        options = {"text": text.strip(), "language": self.language(language), **self._generation}
        if self.faster:
            # It keeps each clip's prompt itself, keyed by the clip and its words: corrected words make
            # a new one.
            options.update(ref_audio=str(voice.reference.resolve()), ref_text=self._ref_text(voice.reference, xvec))
            if xvec:
                options["xvec_only"] = True
        else:
            options["voice_clone_prompt"] = self._prompt(voice.reference, xvec)
        if streaming:
            return self._model.generate_voice_clone_streaming(chunk_size=12, **options)
        return self._model.generate_voice_clone(**options)

    def _speaker(self):
        """qwen_tts's inner model, which has the speaker encoder."""
        wrapper = self._model.model if self.faster else self._model
        return wrapper.model

    def _voiceprint(self, audio: np.ndarray) -> np.ndarray:
        """The speaker embedding of mono OUTPUT_RATE (24 kHz) audio, unit length."""
        found = self._speaker().extract_speaker_embedding(audio=np.ascontiguousarray(audio, dtype=np.float32),
                                                         sr=OUTPUT_RATE)
        found = found.float().cpu().numpy().ravel() if hasattr(found, "cpu") else np.asarray(found).ravel()
        return found / (np.linalg.norm(found) or 1.0)

    def _sounds_like(self, opening: np.ndarray, voice: Voice) -> float:
        """How much the start of a reply sounds like the voice's reference clip (cosine, 1 = the same)."""
        if voice.reference not in self._voiceprints:
            clip, rate = sf.read(voice.reference, dtype="float32")
            self._voiceprints[voice.reference] = self._voiceprint(to_output(clip, rate))
        return float(self._voiceprint(opening) @ self._voiceprints[voice.reference])

    def _steady(self, opening: np.ndarray, voice: Voice, tries: list, at: int) -> bool:
        """Whether this opening may play: the voice's own, or the last go anyway."""
        if self._guard <= 0 or tries[at][1] or at == len(tries) - 1 or opening.size < _GUARD_LEAST * OUTPUT_RATE:
            return True
        likeness = self._sounds_like(opening, voice)
        if likeness >= self._guard:
            return True
        log.info("voice of %s ran off at the start (%.3f like it): drawing it again%s", voice.type, likeness,
                 " as its timbre only" if tries[at + 1][1] else "")
        return False

    @staticmethod
    def _same_draw(voice: Voice, draw: int = 0) -> None:
        """Each voice type always samples from the same random start: with a fresh one per line the
        cloned voice drifts (older, younger, another accent) from one reply to the next."""
        import torch
        torch.manual_seed(zlib.crc32(voice.type.lower().encode()) + draw)

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        """Blocking: call from a worker thread. Returns mono float32 at OUTPUT_RATE."""
        with self._lock:
            tries = self._tries()
            for at, (draw, xvec) in enumerate(tries):
                self._same_draw(voice, draw)
                wavs, rate = self._generate(text, voice, language, xvec, streaming=False)
                wav = wavs[0]
                wav = to_output(wav.float().cpu().numpy() if hasattr(wav, "cpu") else np.asarray(wav, np.float32), rate)
                if self._steady(wav[:int(_GUARD_SECONDS * OUTPUT_RATE)], voice, tries, at):
                    return wav
        return wav

    @property
    def streams(self) -> bool:
        return self.faster

    def stream(self, text: str, voice: Voice, language: str, stop: threading.Event | None = None):
        """The whole reply in one generation, as it comes: about a second of speech per piece (faster
        backend only). Blocking: iterate it on a worker thread. `stop` ends it early."""
        with self._lock:
            tries = self._tries()
            for at, (draw, xvec) in enumerate(tries):
                self._same_draw(voice, draw)
                pieces = self._generate(text, voice, language, xvec, streaming=True)
                # The opening is held back until the guard has heard it: what plays can't be taken back.
                held, checked = [], self._guard <= 0 or xvec
                for audio, rate, _ in pieces:
                    if stop is not None and stop.is_set():
                        pieces.close()
                        return
                    audio = to_output(audio.float().cpu().numpy() if hasattr(audio, "cpu")
                                      else np.asarray(audio, dtype=np.float32), rate)
                    if checked:
                        yield audio
                        continue
                    held.append(audio)
                    if sum(a.size for a in held) < _GUARD_SECONDS * OUTPUT_RATE:
                        continue
                    opening = np.concatenate(held)
                    if not self._steady(opening, voice, tries, at):
                        pieces.close()
                        break
                    checked, held = True, []
                    yield opening
                else:
                    if held:  # a short reply, all of it heard before it plays
                        opening = np.concatenate(held)
                        if not self._steady(opening, voice, tries, at):
                            continue
                        yield opening
                    return


class QwenServerEngine(_HearsReferences):
    """The QwenTTS Adapter for SkyrimNet (https://github.com/Holastor/Qwentts-SkyrimNet-Backend, MIT), which
    runs Qwen3-TTS GGUF models with qwentts.cpp. Load its base (cloning) model there, not voicedesign.
    Each voice type goes into the adapter's voice list as fnv_<voice type>; the adapter reads the clip by
    path, so it must see this computer's disk."""
    remote = True  # Speech keeps trying to reach it while it is down
    whole_reply = True  # one generation per reply: per sentence, the voice drifted between them

    def __init__(self, base_url: str = "http://127.0.0.1:7861", timeout_seconds: float = 120,
                 whisper_model: str = "small", whisper_device: str = "cpu"):
        super().__init__(whisper_model, whisper_device)
        self._base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout_seconds)
        self._registered: set[str] = set()
        self._lock = threading.Lock()
        self.ready = False

    def load(self) -> None:
        response = self._client.get(self._base_url + "/settings/api/status")
        response.raise_for_status()
        self.ready = True
        log.info("QwenTTS adapter ready at %s", self._base_url)

    def forget(self, reference: Path) -> None:
        with self._lock:
            self._registered.discard(reference.stem)  # saved again, with the new words, on next use

    def _register(self, voice: Voice) -> str:
        key = voice.reference.stem  # fnv_<voice type>
        with self._lock:
            if key not in self._registered:
                response = self._client.post(self._base_url + "/voices/api/save", json={
                    "key": key, "ref_audio": str(voice.reference.resolve()), "ref_text": self.words(voice.reference),
                    "db_type": "custom"})
                response.raise_for_status()
                self._registered.add(key)
        return key

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        for attempt in (1, 2):
            key = self._register(voice)
            response = self._client.post(self._base_url + "/tts_to_audio/",
                                         json={"text": text.strip(), "speaker_wav": key, "language": language})
            response.raise_for_status()
            audio = decode(response.content)
            if audio.size and float(np.abs(audio).max()) >= 1e-3:
                return audio
            # Silence is how the adapter reports a failure; a restarted adapter has forgotten our voices.
            self.forget(voice.reference)
        raise RuntimeError(f"the QwenTTS adapter returned silence for {key}; see its console "
                           "(is the base model loaded, not voicedesign?)")


# --- Silero ------------------------------------------------------------------------------------

SILERO_MODELS = {
    "ru": ("https://models.silero.ai/models/tts/ru/v4_ru.pt",
           {"male": ["aidar", "eugene"], "female": ["baya", "kseniya", "xenia"]}),
    "en": ("https://models.silero.ai/models/tts/en/v3_en.pt",
           {"male": ["en_0", "en_2", "en_29", "en_45"], "female": ["en_1", "en_10", "en_21", "en_53"]}),
}


class SileroEngine:
    """https://github.com/snakers4/silero-models (CC BY-NC-SA 4.0: non-commercial). Russian model v4
    marks stress and ё itself, which XTTS gets wrong. Light: a ~100 MB model, runs on the CPU too."""
    clones = False

    def __init__(self, device: str = "cpu", voices: dict | None = None, sample_rate: int = OUTPUT_RATE,
                 models: dict | None = None):
        """`models`: per language, a local .pt file or another URL instead of models.silero.ai."""
        self._device = device
        self._voices = voices or {}
        self._sources = models or {}
        self._rate = sample_rate
        self._models: dict[str, object] = {}
        self._lock = threading.Lock()
        self.ready = False

    def _model(self, language: str):
        if language not in self._models:
            if language not in SILERO_MODELS:
                raise RuntimeError(f"silero: no model for language {language!r} (have: {', '.join(SILERO_MODELS)})")
            import torch

            url = self._sources.get(language) or SILERO_MODELS[language][0]
            path = Path(url) if not url.startswith(("http://", "https://")) else CACHE_DIR / "silero" / url.rsplit("/", 1)[1]
            if not path.exists() and not url.startswith(("http://", "https://")):
                raise RuntimeError(f"silero: no model file {path}")
            if not path.exists():
                log.info("downloading %s", url)
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with httpx.stream("GET", url, follow_redirects=True, timeout=120) as response:
                        response.raise_for_status()
                        with open(path.with_suffix(".part"), "wb") as file:
                            for chunk in response.iter_bytes():
                                file.write(chunk)
                except httpx.HTTPError as error:
                    raise RuntimeError(
                        f"silero: could not download {url} ({error}). Download it in a browser and put it at "
                        f"{path}, or set tts.silero.models.{language} to a local file or another URL") from None
                path.with_suffix(".part").replace(path)
            model = torch.package.PackageImporter(str(path)).load_pickle("tts_models", "model")
            model.to(torch.device(self._device))
            self._models[language] = model
        return self._models[language]

    def load(self) -> None:
        started = time.perf_counter()
        self._model("ru")  # the others load on first use
        self.ready = True
        log.info("Silero ready on %s in %.1fs", self._device, time.perf_counter() - started)

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        language = language if language in SILERO_MODELS else "en"
        voices = self._voices.get(language) or SILERO_MODELS[language][1]
        options = {"put_accent": True, "put_yo": True} if language == "ru" else {}
        with self._lock:
            audio = self._model(language).apply_tts(
                text=numbers_to_words(text, language), speaker=pick_voice(voices, voice),
                sample_rate=self._rate, **options)
        return to_output(audio.numpy(), self._rate)


# --- Microsoft Edge read-aloud ---------------------------------------------------------------

EDGE_VOICES = {
    "ru": {"male": ["ru-RU-DmitryNeural"], "female": ["ru-RU-SvetlanaNeural", "ru-RU-DariyaNeural"]},
    "en": {"male": ["en-US-GuyNeural", "en-US-ChristopherNeural", "en-US-EricNeural", "en-US-RogerNeural"],
           "female": ["en-US-JennyNeural", "en-US-AriaNeural", "en-US-MichelleNeural"]},
}


class EdgeEngine:
    """Free online voices behind Edge's read-aloud (`pip install edge-tts`). Unofficial: Microsoft may
    change it. Few voices per language, so each voice type also gets its own pitch and pace."""
    clones = False

    def __init__(self, voices: dict | None = None, vary: bool = True):
        self._voices = voices or {}
        self._vary = vary
        self.ready = False

    def load(self) -> None:
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            raise RuntimeError("edge: install it with  .venv\\Scripts\\pip install edge-tts") from None
        self.ready = True
        log.info("Edge voices ready")

    def _style(self, voice: Voice) -> tuple[str, str]:
        if not self._vary:
            return "+0Hz", "+0%"
        seed = zlib.crc32(voice.type.lower().encode())
        pitch = (seed % 9 - 4) * 4  # -16..+16 Hz
        pace = 0
        if "old" in voice.type.lower():
            pitch, pace = pitch - 6, -8
        return f"{pitch:+d}Hz", f"{pace:+d}%"

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        import edge_tts

        voices = self._voices.get(language) or EDGE_VOICES.get(language) or EDGE_VOICES["en"]
        pitch, rate = self._style(voice)

        async def fetch() -> bytes:
            audio = bytearray()
            async for chunk in edge_tts.Communicate(text, pick_voice(voices, voice), rate=rate, pitch=pitch).stream():
                if chunk["type"] == "audio":
                    audio += chunk["data"]
            return bytes(audio)

        return decode(asyncio.run(fetch()))  # runs on a worker thread: its own event loop


# --- OpenAI-style /v1/audio/speech -------------------------------------------------------------

class OpenAISpeechEngine:
    """OpenAI, or any server with the same API (Kokoro-FastAPI, openedai-speech, LocalAI, ...)."""
    clones = False

    def __init__(self, base_url: str = "https://api.openai.com/v1", api_key_env: str = "OPENAI_API_KEY",
                 model: str = "gpt-4o-mini-tts", voices: dict | None = None, speed: float = 1.0,
                 instructions: str = "", timeout_seconds: float = 60):
        self._base_url = base_url.rstrip("/")
        self._api_key_env = api_key_env
        self._model = model
        self._voices = voices or {"male": ["onyx", "echo", "ash"], "female": ["nova", "shimmer", "coral"]}
        self._speed = speed
        self._instructions = instructions
        self._client = httpx.Client(timeout=timeout_seconds)
        self._headers: dict[str, str] = {}
        self.ready = False

    def load(self) -> None:
        if self._api_key_env:
            self._headers = {"Authorization": f"Bearer {_api_key(self._api_key_env, 'openai_compatible')}"}
        self.ready = True
        log.info("speech server %s, model %s", self._base_url, self._model)

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        body = {"model": self._model, "input": text, "voice": pick_voice(self._voices, voice),
                "response_format": "wav", "speed": self._speed}
        if self._instructions:
            body["instructions"] = self._instructions
        response = self._client.post(self._base_url + "/audio/speech", json=body, headers=self._headers)
        response.raise_for_status()
        return decode(response.content)


# --- ElevenLabs --------------------------------------------------------------------------------

class ElevenLabsEngine:
    """https://elevenlabs.io. `clone_game_voices: true` makes an instant voice clone of each game voice
    type the first time an NPC with it speaks (needs a paid plan; the game's lines are uploaded to
    ElevenLabs). Otherwise `voices:` maps to voice IDs from your ElevenLabs voice library."""

    def __init__(self, api_key_env: str = "ELEVENLABS_API_KEY", model: str = "eleven_multilingual_v2",
                 voices: dict | None = None, clone_game_voices: bool = False,
                 base_url: str = "https://api.elevenlabs.io/v1", timeout_seconds: float = 60):
        self._api_key_env = api_key_env
        self._model = model
        self._voices = voices or {}
        self.clones = clone_game_voices
        self._base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout_seconds)
        self._headers: dict[str, str] = {}
        self._clones_file = CACHE_DIR / "elevenlabs_voices.json"
        self._clone_ids: dict[str, str] = {}
        self._lock = threading.Lock()
        self.ready = False

    def load(self) -> None:
        self._headers = {"xi-api-key": _api_key(self._api_key_env, "elevenlabs")}
        if not self.clones and not (self._voices.get("male") and self._voices.get("female")):
            raise RuntimeError("elevenlabs: list voice IDs under tts.elevenlabs.voices (male, female) "
                               "or set clone_game_voices: true")
        if self._clones_file.exists():
            self._clone_ids = json.loads(self._clones_file.read_text(encoding="utf-8"))
        self.ready = True
        log.info("ElevenLabs ready, model %s%s", self._model, ", cloning game voices" if self.clones else "")

    def _clone(self, voice: Voice) -> str:
        with self._lock:
            if voice.type not in self._clone_ids:
                with open(voice.reference, "rb") as file:
                    response = self._client.post(
                        self._base_url + "/voices/add", headers=self._headers,
                        data={"name": f"FNVAI {voice.type}", "description": "Fallout: New Vegas voice type"},
                        files={"files": (f"{voice.type}.wav", file, "audio/wav")})
                response.raise_for_status()
                self._clone_ids[voice.type] = response.json()["voice_id"]
                self._clones_file.parent.mkdir(parents=True, exist_ok=True)
                self._clones_file.write_text(json.dumps(self._clone_ids, indent=1), encoding="utf-8")
                log.info("ElevenLabs: cloned voice type %s", voice.type)
            return self._clone_ids[voice.type]

    def synthesize(self, text: str, voice: Voice, language: str) -> np.ndarray:
        voice_id = self._clone(voice) if self.clones else pick_voice(self._voices, voice)
        response = self._client.post(
            f"{self._base_url}/text-to-speech/{voice_id}", params={"output_format": "pcm_24000"},
            headers=self._headers, json={"text": text, "model_id": self._model})
        response.raise_for_status()
        return np.frombuffer(response.content, dtype="<i2").astype(np.float32) / 32768


ENGINES = ("xtts", "xtts_server", "qwen", "qwen_server", "silero", "edge", "openai_compatible", "elevenlabs")


def create_engine(config):
    """The engine `config.engine` names (a TtsConfig)."""
    if config.engine == "xtts":
        return XttsEngine(config.device, config.accept_coqui_license, config.temperature)
    if config.engine == "xtts_server":
        return XttsServerEngine(**config.xtts_server)
    if config.engine == "qwen":
        return QwenEngine(**{"device": config.device, **config.qwen})
    if config.engine == "qwen_server":
        return QwenServerEngine(**config.qwen_server)
    if config.engine == "silero":
        return SileroEngine(**{"device": config.device, **config.silero})
    if config.engine == "edge":
        return EdgeEngine(**config.edge)
    if config.engine == "openai_compatible":
        return OpenAISpeechEngine(**config.openai_compatible)
    if config.engine == "elevenlabs":
        return ElevenLabsEngine(**config.elevenlabs)
    raise ValueError(f"tts.engine: unknown {config.engine!r} (one of: {', '.join(ENGINES)})")
