"""Text-to-speech engines. `tts.engine` in config.yaml picks one:

    xtts               XTTS-v2 inside the companion: clones every NPC's voice from the game (GPU, ~2 GB)
    xtts_server        the same model in a separate xtts-api-server (another PC, or to keep it out of this process)
    silero             Silero TTS: Russian with stress marks and ё placed for you; a few preset voices
    edge               Microsoft Edge read-aloud voices over the internet; free, no key
    openai_compatible  /v1/audio/speech: OpenAI, Kokoro-FastAPI, openedai-speech, LocalAI, ...
    elevenlabs         ElevenLabs: preset voices, or clones of the game's voices (paid plans)

Cloning engines get a reference clip cut from the game's voice acting for the NPC's voice type.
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

    def __init__(self, device: str = "cpu", voices: dict | None = None, sample_rate: int = OUTPUT_RATE):
        self._device = device
        self._voices = voices or {}
        self._rate = sample_rate
        self._models: dict[str, object] = {}
        self._lock = threading.Lock()
        self.ready = False

    def _model(self, language: str):
        if language not in self._models:
            if language not in SILERO_MODELS:
                raise RuntimeError(f"silero: no model for language {language!r} (have: {', '.join(SILERO_MODELS)})")
            import torch

            url = SILERO_MODELS[language][0]
            path = CACHE_DIR / "silero" / url.rsplit("/", 1)[1]
            if not path.exists():
                log.info("downloading %s", url)
                path.parent.mkdir(parents=True, exist_ok=True)
                with httpx.stream("GET", url, follow_redirects=True, timeout=120) as response:
                    response.raise_for_status()
                    with open(path.with_suffix(".part"), "wb") as file:
                        for chunk in response.iter_bytes():
                            file.write(chunk)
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


ENGINES = ("xtts", "xtts_server", "silero", "edge", "openai_compatible", "elevenlabs")


def create_engine(config):
    """The engine `config.engine` names (a TtsConfig)."""
    if config.engine == "xtts":
        return XttsEngine(config.device, config.accept_coqui_license, config.temperature)
    if config.engine == "xtts_server":
        return XttsServerEngine(**config.xtts_server)
    if config.engine == "silero":
        return SileroEngine(**{"device": config.device, **config.silero})
    if config.engine == "edge":
        return EdgeEngine(**config.edge)
    if config.engine == "openai_compatible":
        return OpenAISpeechEngine(**config.openai_compatible)
    if config.engine == "elevenlabs":
        return ElevenLabsEngine(**config.elevenlabs)
    raise ValueError(f"tts.engine: unknown {config.engine!r} (one of: {', '.join(ENGINES)})")
