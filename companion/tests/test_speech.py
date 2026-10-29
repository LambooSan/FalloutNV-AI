import numpy as np
import soundfile as sf

from fnvai.esm import FormIndex, FormInfo, form_key
from fnvai.speech import Speech, split_sentences
from fnvai.voices import VoiceLibrary


def test_split_sentences_merges_short_ones():
    # "Да." is too short alone, so it joins the next sentence; the short tail joins the last chunk.
    assert split_sentences("Да. Конечно, я научу тебя стрелять. Пошли!") == [
        "Да. Конечно, я научу тебя стрелять. Пошли!"]
    assert split_sentences("Привет.") == ["Привет."]
    long = "Первое предложение достаточно длинное. Второе тоже вполне себе длинное."
    assert split_sentences(long) == ["Первое предложение достаточно длинное.", "Второе тоже вполне себе длинное."]


def test_tts_text_loses_only_the_final_period():
    from fnvai.tts import prepare_text

    assert prepare_text("Динамит требует уважения.") == "Динамит требует уважения"
    assert prepare_text("Ну, я не знаю... ") == "Ну, я не знаю"
    assert prepare_text("Ты серьёзно?") == "Ты серьёзно?"
    assert prepare_text("Да. Пошли!") == "Да. Пошли!"


def _write_voice(folder, name, seconds, rate=44100):
    folder.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * rate)) / rate
    sf.write(folder / name, (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), rate, format="OGG")


def test_voice_reference_picks_dialogue_lines_of_useful_length(tmp_path):
    voice_dir = tmp_path / "Data" / "Sound" / "Voice" / "falloutnv.esm" / "MaleOld01"
    _write_voice(voice_dir, "vcg01_topic_00001_1.ogg", 6)
    _write_voice(voice_dir, "vcg01_topic_00002_1.ogg", 5)
    _write_voice(voice_dir, "generic_attack_00003_1.ogg", 6)   # combat bark: skipped
    _write_voice(voice_dir, "vcg01_topic_00004_1.ogg", 1)      # too short: skipped
    library = VoiceLibrary(tmp_path / "Data", tmp_path / "cache")

    reference = library.reference("MaleOld01")
    audio, rate = sf.read(reference)
    assert rate == 22050
    assert 11 < len(audio) / rate < 12  # 6 s + 5 s + two gaps
    assert library.reference("MaleOld01") == reference  # cached
    assert library.reference("FemaleAdult01Default") is None


class FakeEngine:
    def __init__(self):
        self.spoken = []

    def load(self):
        pass

    def synthesize(self, text, voice, language):
        self.spoken.append((text, voice.reference.name, language))
        return np.zeros(2400, dtype=np.float32)  # 0.1 s at 24 kHz


class FakePlayer:
    def __init__(self):
        self.generation = 0
        self.played = []

    def play(self, audio, generation, on_start=None, ref_id=None):
        self.played.append(generation)
        if on_start is not None:
            on_start(len(audio) / 24000)

    def stop(self):
        self.generation += 1


async def test_speech_uses_npc_voice_type_and_falls_back_by_gender(tmp_path):
    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleUniqueDocMitchell", "a_b_1_1.ogg", 6)
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "FemaleAdult01Default", "a_b_2_1.ogg", 6)
    index = FormIndex({form_key("FalloutNV.esm", 0x1234): FormInfo("VTYP", "MaleUniqueDocMitchell", "")})
    engine, player = FakeEngine(), FakePlayer()
    speech = Speech(engine, player)
    await speech.load()
    speech.attach_game(data, tmp_path / "cache")

    doc = {"name": "Док Митчелл", "female": False, "voice_key": {"mod": "FalloutNV.esm", "id": 0x1234}}
    await speech.say(doc, "Ну что, малыш, как самочувствие? Голова ещё поболит.", "ru", index)
    assert engine.spoken[0][1] == "maleuniquedocmitchell.wav" and engine.spoken[0][2] == "ru"

    sunny = {"name": "Санни", "female": True, "voice_key": {"mod": "FalloutNV.esm", "id": 0x9999}}  # unknown voice
    await speech.say(sunny, "Пошли, гекконы сами себя не перестреляют.", "ru", index)
    assert engine.spoken[-1][1] == "femaleadult01default.wav"
    assert player.played


async def test_game_is_told_how_long_the_npc_talks(tmp_path):
    import asyncio

    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleAdult01Default", "a_b_1_1.ogg", 6)
    sent = []

    async def send(message):
        sent.append(message)

    speech = Speech(FakeEngine(), FakePlayer())
    await speech.load()
    speech.attach_game(data, tmp_path / "cache", send)
    await speech.say({"ref_id": 77, "name": "Чет", "female": False},
                     "Первое предложение достаточно длинное. Второе тоже вполне себе длинное.", "ru", FormIndex())
    await asyncio.sleep(0.05)  # the callbacks hop threads via the event loop
    assert [m["ref_id"] for m in sent] == [77, 77]
    assert all(m["type"] == "npc_speech" and m["seconds"] > 0 for m in sent)


async def test_in_game_playback_hands_wav_clips_to_the_plugin(tmp_path):
    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleAdult01Default", "a_b_1_1.ogg", 6)
    sent = []

    async def send(message):
        sent.append(message)

    speech = Speech(FakeEngine(), FakePlayer(), in_game=True)
    await speech.load()
    speech.attach_game(data, tmp_path / "cache", send, game_audio=True)
    await speech.say({"ref_id": 77, "name": "Чет", "female": False},
                     "Первое предложение достаточно длинное. Второе тоже вполне себе длинное.", "ru", FormIndex())
    import asyncio
    await asyncio.sleep(0.05)
    clips = [m for m in sent if m["type"] == "npc_audio"]
    assert [m["ref_id"] for m in clips] == [77, 77]
    info = sf.info(clips[0]["path"])
    assert (info.samplerate, info.channels, info.subtype) == (24000, 1, "PCM_16")  # what the plugin reads

    speech.interrupt()
    await asyncio.sleep(0.05)
    assert sent[-1] == {"type": "npc_audio_stop"}


async def test_without_game_audio_voices_stay_local(tmp_path):
    player = FakePlayer()
    speech = Speech(FakeEngine(), player, in_game=True)
    await speech.load()

    async def send(message):
        pass

    speech.attach_game(tmp_path, tmp_path / "cache", send, game_audio=False)
    assert speech._player is player


async def test_speech_is_silent_until_the_game_is_attached():
    engine = FakeEngine()
    speech = Speech(engine, FakePlayer())
    await speech.load()
    await speech.say({"name": "x"}, "Привет, как дела у тебя сегодня?", "ru", FormIndex())
    assert engine.spoken == []
