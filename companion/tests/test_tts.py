import io
import json

import httpx
import numpy as np
import pytest
import soundfile as sf

from fnvai.config import TtsConfig
from fnvai.esm import FormIndex
from fnvai.speech import Speech
from fnvai.tts import (ENGINES, OUTPUT_RATE, ElevenLabsEngine, OpenAISpeechEngine, Voice, XttsServerEngine, create_engine,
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


def tone_wav(rate=24000, seconds=0.5):
    buffer = io.BytesIO()
    sf.write(buffer, 0.3 * np.sin(np.linspace(0, 440 * 2 * np.pi * seconds, int(rate * seconds))).astype(np.float32),
             rate, format="WAV")
    return buffer.getvalue()


class FakeRecognizer:
    ready = True

    def __init__(self, words):
        self.words, self.heard = words, 0

    def transcribe(self, audio, language, hint=""):
        self.heard += 1
        return self.words


def test_qwen_adapter_gets_each_voice_once_with_the_words_of_its_clip(tmp_path):
    from fnvai.tts import QwenServerEngine

    reference = tmp_path / "fnv_maleuniquedocmitchell.wav"
    sf.write(reference, np.zeros(24000 * 4, dtype=np.float32), 24000)
    calls = []

    def handler(request):
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True}) if request.url.path == "/voices/api/save" else \
            httpx.Response(200, content=tone_wav())

    engine = serve(QwenServerEngine("http://127.0.0.1:7861"), handler)
    engine.transcriber = FakeRecognizer("Ну что, малыш, как самочувствие?")
    voice = Voice("MaleUniqueDocMitchell", False, reference)
    for _ in range(2):
        audio = engine.synthesize("Привет, Курьер.", voice, "ru")
    assert audio.size and float(np.abs(audio).max()) > 0.1
    assert [path for path, _ in calls] == ["/voices/api/save", "/tts_to_audio/", "/tts_to_audio/"]
    assert calls[0][1] == {"key": "fnv_maleuniquedocmitchell", "ref_audio": str(reference.resolve()),
                           "ref_text": "Ну что, малыш, как самочувствие?", "db_type": "custom"}
    assert calls[1][1] == {"text": "Привет, Курьер.", "speaker_wav": "fnv_maleuniquedocmitchell", "language": "ru"}
    assert reference.with_suffix(".txt").read_text(encoding="utf-8") == "Ну что, малыш, как самочувствие?"
    assert engine.transcriber.heard == 1  # the words are kept next to the clip


def test_a_restarted_qwen_adapter_gets_our_voices_again(tmp_path):
    from fnvai.tts import QwenServerEngine

    reference = tmp_path / "fnv_maleadult01default.wav"
    sf.write(reference, np.zeros(24000, dtype=np.float32), 24000)
    reference.with_suffix(".txt").write_text("Слова.", encoding="utf-8")
    known, calls = set(), []

    def adapter(request):
        body = json.loads(request.content)
        calls.append(request.url.path)
        if request.url.path == "/voices/api/save":
            known.add(body["key"])
            return httpx.Response(200, json={"success": True})
        # an unknown voice comes back as silence
        return httpx.Response(200, content=tone_wav() if body["speaker_wav"] in known else wav_bytes(24000, 0.5))

    engine = serve(QwenServerEngine(), adapter)
    voice = Voice("MaleAdult01Default", False, reference)
    engine.synthesize("Раз.", voice, "ru")
    known.clear()  # the adapter was restarted
    audio = engine.synthesize("Два.", voice, "ru")
    assert float(np.abs(audio).max()) > 0.1
    assert calls == ["/voices/api/save", "/tts_to_audio/", "/tts_to_audio/", "/voices/api/save", "/tts_to_audio/"]
    assert QwenServerEngine.remote and XttsServerEngine.remote


def test_qwen_adapter_silence_is_an_error_not_a_mute_npc(tmp_path):
    from fnvai.tts import QwenServerEngine

    reference = tmp_path / "fnv_femaleadult01default.wav"
    sf.write(reference, np.zeros(24000 * 4, dtype=np.float32), 24000)
    reference.with_suffix(".txt").write_text("Слова.", encoding="utf-8")
    engine = serve(QwenServerEngine(), lambda request: httpx.Response(200, json={}) if "voices" in request.url.path
                   else httpx.Response(200, content=wav_bytes(24000, 0.5)))
    with pytest.raises(RuntimeError, match="silence"):
        engine.synthesize("Привет.", Voice("FemaleAdult01Default", True, reference), "ru")


class FakeQwenModel:
    """The calls QwenEngine makes on qwen_tts.Qwen3TTSModel."""

    def __init__(self):
        self.prompts, self.generated = [], []

    def get_supported_languages(self):
        return ["Auto", "Chinese", "English", "Russian"]

    def create_voice_clone_prompt(self, ref_audio, ref_text, x_vector_only_mode):
        self.prompts.append((ref_audio, ref_text, x_vector_only_mode))
        return f"prompt:{ref_text}"

    def generate_voice_clone(self, text, language, voice_clone_prompt, **generation):
        self.generated.append((text, language, voice_clone_prompt, generation))
        rate = 12000
        return [np.sin(np.linspace(0, 400, rate // 2)).astype(np.float32)], rate


def test_qwen_in_process_builds_each_voice_once_and_names_the_language(tmp_path):
    from fnvai.tts import OUTPUT_RATE, QwenEngine

    reference = tmp_path / "fnv_maleuniquedocmitchell.wav"
    sf.write(reference, np.zeros(24000 * 4, dtype=np.float32), 24000)
    engine = QwenEngine(temperature=0.8, clone="icl")
    engine._model = model = FakeQwenModel()
    engine._languages = {name.lower(): name for name in model.get_supported_languages()}
    engine.transcriber = FakeRecognizer("Ну что, малыш, как самочувствие?")
    voice = Voice("MaleUniqueDocMitchell", False, reference)
    for _ in range(2):
        audio = engine.synthesize(" Привет, Курьер. ", voice, "ru")
    assert audio.size == OUTPUT_RATE // 2 and float(np.abs(audio).max()) > 0.5  # 12 kHz made 24 kHz
    assert model.prompts == [(str(reference.resolve()), "Ну что, малыш, как самочувствие?", False)]
    assert model.generated[0] == ("Привет, Курьер.", "Russian", "prompt:Ну что, малыш, как самочувствие?",
                                  {"max_new_tokens": 2048, "temperature": 0.8})
    assert engine.transcriber.heard == 1
    assert engine.language("ja") == "Auto"  # this model has no Japanese


def test_qwen_in_process_without_the_package_says_how_to_install(monkeypatch):
    import sys

    from fnvai.tts import QwenEngine

    monkeypatch.setitem(sys.modules, "qwen_tts", None)
    monkeypatch.setitem(sys.modules, "faster_qwen3_tts", None)
    with pytest.raises(RuntimeError, match="pip install faster-qwen3-tts"):
        QwenEngine(device="cpu").load()
    with pytest.raises(RuntimeError, match="pip install faster-qwen3-tts"):
        QwenEngine(device="cuda", backend="faster").load()


class FakeFaster(FakeQwenModel):
    """faster_qwen3_tts.FasterQwen3TTS: CUDA graphs around the same model, which it keeps as .model."""
    loaded = []

    def __init__(self):
        super().__init__()
        self.model, self.warm = FakeQwenModel(), False

    @classmethod
    def from_pretrained(cls, name, **options):
        cls.loaded.append((name, options))
        return cls()

    def warmup(self):
        self.warm = True

    def generate_voice_clone(self, text, language, ref_audio, ref_text, **generation):
        self.generated.append((text, language, ref_audio, ref_text, generation))
        return [np.ones(OUTPUT_RATE // 4, dtype=np.float32) * 0.5], OUTPUT_RATE


def test_qwen_runs_with_cuda_graphs_when_faster_qwen3_tts_is_there(tmp_path, monkeypatch):
    import sys
    import types

    from fnvai.tts import QwenEngine

    monkeypatch.setitem(sys.modules, "faster_qwen3_tts", types.SimpleNamespace(FasterQwen3TTS=FakeFaster))
    reference = tmp_path / "fnv_femaleadult01default.wav"
    sf.write(reference, np.zeros(24000, dtype=np.float32), 24000)
    reference.with_suffix(".txt").write_text("Чем могу помочь?", encoding="utf-8")

    engine = QwenEngine(device="cuda", clone="icl")
    engine.load()
    assert engine.faster and engine._model.warm  # graphs captured at load, not on the first line
    assert FakeFaster.loaded[-1][1]["attn_implementation"] == "sdpa"
    audio = engine.synthesize("Привет.", Voice("FemaleAdult01Default", True, reference), "ru")
    assert audio.size == OUTPUT_RATE // 4
    assert engine._model.generated == [("Привет.", "Russian", str(reference.resolve()), "Чем могу помочь?",
                                        {"max_new_tokens": 2048, "temperature": 0.7})]
    assert engine.whole_reply and engine.streams  # one generation per reply: one voice throughout

    plain = QwenEngine(device="cuda", backend="plain")
    assert plain._faster() is None
    assert QwenEngine(device="cpu")._faster() is None  # CUDA graphs need a GPU
    with pytest.raises(ValueError):
        QwenEngine(backend="fastest")


def test_qwen_can_clone_only_the_timbre_and_needs_no_words_for_it(tmp_path, monkeypatch):
    import sys
    import types

    from fnvai.tts import QwenEngine

    monkeypatch.setitem(sys.modules, "faster_qwen3_tts", types.SimpleNamespace(FasterQwen3TTS=FakeFaster))
    reference = tmp_path / "fnv_femaleadult01default.wav"
    sf.write(reference, np.zeros(24000, dtype=np.float32), 24000)  # no .txt: nobody has heard its words
    voice = Voice("FemaleAdult01Default", True, reference)

    engine = QwenEngine(device="cuda", clone="xvec")
    engine.transcriber = FakeRecognizer("never asked")
    engine.load()
    engine.synthesize("Привет.", voice, "ru")
    assert engine._model.generated[-1][3:] == ("", {"xvec_only": True, "max_new_tokens": 2048, "temperature": 0.7})
    assert engine.transcriber.heard == 0

    plain = QwenEngine(device="cpu", backend="plain", clone="xvec")
    plain._model = model = FakeQwenModel()
    plain._languages = {name.lower(): name for name in model.get_supported_languages()}
    plain.synthesize("Привет.", voice, "ru")
    assert model.prompts == [(str(reference.resolve()), "", True)]
    with pytest.raises(ValueError):
        QwenEngine(clone="both")


class FakeSpeaker:
    """qwen_tts's inner model: the speaker encoder. The reference (silence) is [1, 0]; each reply's
    opening gets the next of `likeness` (its cosine to the reference)."""

    def __init__(self, likeness):
        self.likeness, self.heard = list(likeness), []

    def extract_speaker_embedding(self, audio, sr):
        assert sr == 24000
        if not np.any(audio):
            return np.array([1.0, 0.0])
        self.heard.append(audio.size / sr)
        cos = self.likeness.pop(0)
        return np.array([cos, np.sqrt(1 - cos * cos)])


class TalkativeFaster(FakeFaster):
    """Replies long enough for the guard to hear: 4 s, or four 1 s pieces when streamed."""
    likeness = ()

    def __init__(self):
        super().__init__()
        self.model.model = FakeSpeaker(type(self).likeness)

    def generate_voice_clone(self, text, language, ref_audio, ref_text, **generation):
        self.generated.append((text, language, ref_audio, ref_text, generation))
        return [np.ones(OUTPUT_RATE * 4, dtype=np.float32) * 0.5], OUTPUT_RATE

    def generate_voice_clone_streaming(self, text, language, ref_audio, ref_text, chunk_size, **generation):
        self.generated.append((text, language, ref_audio, ref_text, generation))
        for _ in range(4):
            yield np.ones(OUTPUT_RATE, dtype=np.float32) * 0.5, OUTPUT_RATE, {}


def _guarded_engine(tmp_path, monkeypatch, likeness):
    import sys
    import types

    from fnvai.tts import QwenEngine

    TalkativeFaster.likeness = likeness
    monkeypatch.setitem(sys.modules, "faster_qwen3_tts", types.SimpleNamespace(FasterQwen3TTS=TalkativeFaster))
    reference = tmp_path / "fnv_femaleadult01default.wav"
    sf.write(reference, np.zeros(24000, dtype=np.float32), 24000)
    reference.with_suffix(".txt").write_text("Чем могу помочь?", encoding="utf-8")
    engine = QwenEngine(device="cuda")
    engine.load()
    return engine, Voice("FemaleAdult01Default", True, reference)


def test_qwen_draws_a_reply_again_when_its_opening_runs_off_the_voice(tmp_path, monkeypatch):
    """icl keeps the actor's manner, but Sunny's "Ох, и ты туда же!" came out high and 0.95 like her."""
    engine, voice = _guarded_engine(tmp_path, monkeypatch, [0.95, 0.98])
    audio = engine.synthesize("Ох, и ты туда же!", voice, "ru")
    assert audio.size == OUTPUT_RATE * 4
    tries = engine._model.generated
    assert len(tries) == 2 and all(t[3] == "Чем могу помочь?" and "xvec_only" not in t[4] for t in tries)

    engine, voice = _guarded_engine(tmp_path, monkeypatch, [0.95, 0.93])
    engine.synthesize("Ох, и ты туда же!", voice, "ru")
    tries = engine._model.generated
    assert len(tries) == 3 and tries[-1][4].get("xvec_only")  # icl twice, then the timbre alone

    engine, voice = _guarded_engine(tmp_path, monkeypatch, [0.99])
    engine.synthesize("Ох, и ты туда же!", voice, "ru")
    assert len(engine._model.generated) == 1


def test_a_streamed_reply_plays_only_once_its_opening_sounds_like_the_voice(tmp_path, monkeypatch):
    engine, voice = _guarded_engine(tmp_path, monkeypatch, [0.95, 0.98])
    pieces = list(engine.stream("Ох, и ты туда же!", voice, "ru"))
    # The run-off opening never played; the second go's first 3 s came as one, then the rest as it came.
    assert [p.size / OUTPUT_RATE for p in pieces] == [3.0, 1.0]
    assert len(engine._model.generated) == 2
    assert engine._model.model.model.heard == [3.0, 3.0]

    engine, voice = _guarded_engine(tmp_path, monkeypatch, [])
    engine._guard = 0  # off: plays as it comes, nothing heard
    assert [p.size / OUTPUT_RATE for p in engine.stream("Да.", voice, "ru")] == [1.0] * 4


def test_qwen_in_process_takes_its_own_device_over_the_shared_one():
    from fnvai.tts import QwenEngine

    engine = create_engine(TtsConfig(engine="qwen", device="cuda", qwen={"device": "cpu", "model": "D:/qwen"}))
    assert isinstance(engine, QwenEngine) and engine.reference == "single" and engine.clones
    assert (engine._device, engine._dtype, engine._model_name) == ("cpu", "float32", "D:/qwen")
