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


class PacedEngine:
    """Synthesizes `work` seconds (simulated) per second of speech; each clip padded with silence."""
    clones = False

    def __init__(self, work):
        self.work, self.done = work, []

    def synthesize(self, text, voice, language):
        from fnvai.tts import OUTPUT_RATE

        speech = 0.06 * len(text)
        self.done.append((text, self.work * speech))
        pad = np.zeros(int(0.5 * OUTPUT_RATE), dtype=np.float32)
        return np.concatenate([pad, 0.3 * np.ones(int(speech * OUTPUT_RATE), dtype=np.float32), pad])


class RecordingPlayer:
    """Notes when each clip was handed over (by the simulated clock) and how long it is."""
    generation = 0

    def __init__(self, clock):
        self.clock, self.played = clock, []

    def play(self, audio, generation, on_start=None, ref_id=None):
        from fnvai.tts import OUTPUT_RATE

        self.played.append((self.clock[0], len(audio) / OUTPUT_RATE))

    def stop(self):
        pass


async def _speak(work, monkeypatch):
    import fnvai.speech as speech_module

    clock = [0.0]
    engine = PacedEngine(work)
    real = engine.synthesize

    def timed(text, voice, language):
        audio = real(text, voice, language)
        clock[0] += engine.done[-1][1]
        return audio

    engine.synthesize = timed
    monkeypatch.setattr(speech_module.time, "perf_counter", lambda: clock[0])
    player = RecordingPlayer(clock)
    speech = Speech(engine, player)
    speech.error, speech._library = None, object()
    text = "Первое предложение достаточно длинное. Второе тоже вполне себе длинное. И третье, чтобы наверняка."
    await speech.say({"name": "Труди", "female": True}, text, "ru", FormIndex())
    return player.played


def _gaps(played):
    """Silences between clips: each starts when the one before ends, or when it is ready if later."""
    gaps, ends = [], played[0][0]
    for ready, seconds in played:
        gaps.append(max(ready - ends, 0))
        ends = max(ends, ready) + seconds
    return gaps[1:]


async def test_a_slow_engine_holds_the_start_so_a_reply_has_no_gap_mid_way(monkeypatch):
    played = await _speak(work=1.5, monkeypatch=monkeypatch)
    assert played[0][0] > 3.0  # held: the first sentence alone took ~3.4 s to synthesize
    assert _gaps(played) == [0, 0]


async def test_a_fast_engine_starts_at_once_and_clips_lose_their_padding(monkeypatch):
    played = await _speak(work=0.3, monkeypatch=monkeypatch)
    first = 0.06 * len("Первое предложение достаточно длинное.")
    assert played[0][0] == 0.3 * first  # straight after the first sentence
    assert played[0][1] < first + 0.3   # 0.5 s of padding each side cut to 0.12 s
    assert _gaps(played) == [0, 0]


class FlakyServer(FakeEngine):
    """A speech server that is down for the first `down` attempts to reach it."""
    remote = True

    def __init__(self, down):
        super().__init__()
        self.down, self.attempts = down, 0

    def load(self):
        self.attempts += 1
        if self.attempts <= self.down:
            raise ConnectionError("[WinError 10061] connection refused")


async def test_a_speech_server_that_was_down_is_reached_once_it_is_up(monkeypatch):
    import fnvai.speech as speech_module

    monkeypatch.setattr(speech_module, "RETRY_FIRST", 0)
    engine = FlakyServer(down=2)
    speech = Speech(engine, FakePlayer())
    await speech.load()
    assert engine.attempts == 3 and speech.error is None


async def test_an_npc_line_tries_the_server_straight_away(tmp_path, monkeypatch):
    import asyncio

    import fnvai.speech as speech_module

    monkeypatch.setattr(speech_module, "RETRY_FIRST", 0.3)
    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleAdult01Default", "a_b_1_1.ogg", 6)
    engine = FlakyServer(down=1)
    speech = Speech(engine, FakePlayer())
    retrying = asyncio.create_task(speech.load())  # fails, then waits before the next try
    await asyncio.sleep(0.05)
    assert speech.error and "10061" in speech.error
    speech.attach_game(data, tmp_path / "cache")
    await speech.say({"name": "Чет", "female": False}, "Кредита не даю.", "ru", FormIndex())
    assert engine.spoken and speech.error is None and engine.attempts == 2
    await asyncio.wait_for(retrying, 2)  # the waiting retry sees it's done and stops
    assert engine.attempts == 2


async def test_a_replaced_speech_stops_trying(monkeypatch):
    import asyncio

    import fnvai.speech as speech_module

    monkeypatch.setattr(speech_module, "RETRY_FIRST", 0)
    engine = FlakyServer(down=10**6)
    speech = Speech(engine, FakePlayer())
    retrying = asyncio.create_task(speech.load())
    await asyncio.sleep(0.05)
    speech.close()
    await asyncio.wait_for(retrying, 1)
    assert speech.error


class SlowToLoad(FakeEngine):
    def load(self):
        import time
        time.sleep(0.3)


async def test_a_line_said_while_the_model_loads_waits_for_it(tmp_path):
    import asyncio

    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleAdult01Default", "a_b_1_1.ogg", 6)
    engine = SlowToLoad()
    speech = Speech(engine, FakePlayer())
    speech.attach_game(data, tmp_path / "cache")
    loading = asyncio.create_task(speech.load())
    await speech.say({"name": "Аврелий", "female": False}, "Ты всё ещё здесь?", "ru", FormIndex())
    assert engine.spoken  # not dropped because the model wasn't ready yet
    await loading

    replaced = Speech(engine, FakePlayer())  # config.yaml saved while it loads: the model is not loaded twice
    other = Speech(SlowToLoad(), FakePlayer())
    loading = asyncio.create_task(other.load())
    await asyncio.sleep(0.05)
    await replaced.take_over(other)
    assert replaced.error is None and replaced._attempted.is_set()
    await loading


async def test_an_engine_on_this_computer_is_not_retried():
    engine = FlakyServer(down=1)
    engine.remote = False
    speech = Speech(engine, FakePlayer())
    await speech.load()
    assert engine.attempts == 1 and speech.error


class StreamingEngine(FakeEngine):
    """Like faster-qwen3-tts: the whole reply in one generation, a second of speech at a time."""
    streams = whole_reply = True

    def __init__(self, seconds=6):
        super().__init__()
        self.seconds = seconds
        self.streamed = []

    def stream(self, text, voice, language, stop=None):
        self.streamed.append(text)
        rate = 24000
        for s in range(self.seconds):
            if stop is not None and stop.is_set():
                return
            piece = np.full(rate, 0.3, dtype=np.float32)
            piece[: rate // 10] = 0  # a short gap between "words"
            yield piece


class ClipPlayer(FakePlayer):
    def __init__(self):
        super().__init__()
        self.clips = []

    def play(self, audio, generation, on_start=None, ref_id=None):
        super().play(audio, generation, on_start, ref_id)
        self.clips.append(len(audio) / 24000)


async def test_a_reply_is_one_generation_played_in_clips(tmp_path):
    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleAdult01Default", "a_b_1_1.ogg", 6)
    engine, player = StreamingEngine(seconds=6), ClipPlayer()
    speech = Speech(engine, player)
    await speech.load()
    speech.attach_game(data, tmp_path / "cache")
    reply = "Ты всё ещё здесь, дерзкий выскочка? Я ясно дал понять. Твоя жизнь висит на волоске."
    await speech.say({"name": "Аврелий", "female": False}, reply, "ru", FormIndex())
    assert engine.streamed == [reply] and not engine.spoken  # once, whole: not sentence by sentence
    assert len(player.clips) >= 2 and all(c <= 3.2 for c in player.clips)
    assert 5.5 < sum(player.clips) <= 6.0  # all of it, the trailing silence of the last clip trimmed


async def test_whole_reply_engines_get_the_reply_in_one_call(tmp_path):
    data = tmp_path / "Data"
    _write_voice(data / "Sound" / "Voice" / "falloutnv.esm" / "MaleAdult01Default", "a_b_1_1.ogg", 6)
    engine = FakeEngine()
    engine.whole_reply = True
    speech = Speech(engine, FakePlayer())
    await speech.load()
    speech.attach_game(data, tmp_path / "cache")
    reply = "Первое предложение, довольно длинное. Второе предложение, тоже не короткое."
    await speech.say({"name": "Чет", "female": False}, reply, "ru", FormIndex())
    assert [text for text, _, _ in engine.spoken] == [reply]
