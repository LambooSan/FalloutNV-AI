import io
import json

import httpx
import numpy as np
import pytest
import soundfile as sf

from fnvai.config import TtsConfig
from fnvai.esm import FormIndex
from fnvai.speech import Speech
from fnvai.tts import (ENGINES, ElevenLabsEngine, OpenAISpeechEngine, Voice, XttsServerEngine, create_engine,
                       numbers_to_words, pick_voice)


def wav_bytes(rate=16000, seconds=0.5):
    buffer = io.BytesIO()
    sf.write(buffer, np.zeros(int(rate * seconds), dtype=np.float32), rate, format="WAV")
    return buffer.getvalue()


def serve(engine, handler):
    engine._client = httpx.Client(transport=httpx.MockTransport(handler))
    return engine


def test_each_voice_type_keeps_one_preset_voice_and_exact_names_win():
    voices = {"male": ["a", "b", "c"], "female": ["x", "y"], "MaleOld01": "grandpa"}
    picks = {pick_voice(voices, Voice(f"MaleAdult{n:02}", False)) for n in range(1, 12)}
    assert picks == {"a", "b", "c"}  # neighbours differ
    assert pick_voice(voices, Voice("MaleAdult03", False)) == pick_voice(voices, Voice("maleadult03", False))
    assert pick_voice(voices, Voice("maleold01", False)) == "grandpa"
    assert pick_voice(voices, Voice("FemaleAdult01Default", True)) in {"x", "y"}
    with pytest.raises(RuntimeError):
        pick_voice({"male": ["a"]}, Voice("FemaleOld01", True))


def test_digits_become_words_for_engines_that_skip_them():
    assert numbers_to_words("По 23 крышки", "ru") == "По двадцать три крышки"


def test_openai_compatible_server_gets_a_voice_and_returns_audio_at_output_rate(monkeypatch):
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, content=wav_bytes(16000, 0.5))

    monkeypatch.setenv("KOKORO_KEY", "secret")
    engine = serve(OpenAISpeechEngine("http://127.0.0.1:8880/v1", "KOKORO_KEY", "kokoro",
                                      {"male": ["am_adam"], "female": ["af_bella"]}), handler)
    engine.load()
    audio = engine.synthesize("Привет", Voice("FemaleAdult02", True), "ru")
    assert seen["url"] == "http://127.0.0.1:8880/v1/audio/speech" and seen["auth"] == "Bearer secret"
    assert seen["body"]["voice"] == "af_bella" and seen["body"]["model"] == "kokoro"
    assert audio.dtype == np.float32 and audio.size == 12000  # 0.5 s at 24 kHz


def test_xtts_server_gets_the_reference_clip_path(tmp_path):
    reference = tmp_path / "maleold01.wav"
    reference.write_bytes(wav_bytes())
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=wav_bytes(24000))

    engine = serve(XttsServerEngine("http://localhost:8020"), handler)
    engine.synthesize("Заходи в салун.", Voice("MaleOld01", False, reference), "ru")
    assert seen == {"text": "Заходи в салун", "speaker_wav": str(reference.resolve()), "language": "ru"}


def test_elevenlabs_clones_a_voice_type_once_and_reads_raw_pcm(tmp_path, monkeypatch):
    reference = tmp_path / "maleold01.wav"
    reference.write_bytes(wav_bytes())
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/voices/add"):
            return httpx.Response(200, json={"voice_id": "clone123"})
        assert request.url.params["output_format"] == "pcm_24000"
        return httpx.Response(200, content=np.zeros(2400, dtype="<i2").tobytes())

    monkeypatch.setenv("XI", "key")
    engine = serve(ElevenLabsEngine("XI", clone_game_voices=True), handler)
    engine._clones_file = tmp_path / "clones.json"
    engine.load()
    voice = Voice("MaleOld01", False, reference)
    for _ in range(2):
        audio = engine.synthesize("Привет", voice, "ru")
    assert calls == ["/v1/voices/add", "/v1/text-to-speech/clone123", "/v1/text-to-speech/clone123"]
    assert audio.size == 2400
    assert json.loads((tmp_path / "clones.json").read_text()) == {"MaleOld01": "clone123"}


def test_elevenlabs_without_voices_or_cloning_says_what_to_set(monkeypatch):
    monkeypatch.setenv("XI", "key")
    with pytest.raises(RuntimeError, match="voices"):
        ElevenLabsEngine("XI").load()


def test_every_engine_can_be_created_from_config():
    for name in ENGINES:
        assert create_engine(TtsConfig(engine=name)) is not None
    with pytest.raises(ValueError):
        create_engine(TtsConfig(engine="nope"))


class PresetEngine:
    clones = False

    def __init__(self):
        self.voices = []

    def load(self):
        pass

    def synthesize(self, text, voice, language):
        self.voices.append(voice)
        return np.zeros(2400, dtype=np.float32)


class FakePlayer:
    generation = 0

    def play(self, *args):
        pass

    def stop(self):
        pass


async def test_preset_engines_speak_without_a_reference_clip(tmp_path):
    engine = PresetEngine()
    speech = Speech(engine, FakePlayer())
    await speech.load()
    speech.attach_game(tmp_path, tmp_path / "cache")  # no voice files at all
    await speech.say({"name": "Чет", "female": False}, "Заходи, у меня всё есть.", "ru", FormIndex())
    assert engine.voices == [Voice("MaleAdult01Default", False, None)]
