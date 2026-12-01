import copy
from dataclasses import replace

from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.runtime import Flags, Runtime
from fnvai.speech import Player, Speech


class FakeEngine:
    loads = 0

    def load(self):
        FakeEngine.loads += 1


class FakeSession:
    reconfigured = 0

    def reconfigure(self):
        FakeSession.reconfigured += 1


def _runtime() -> Runtime:
    config = Config()
    config.voice.enabled = False
    runtime = Runtime(Runtime.prepared(config, Flags(mock=True)), Dialogue(MockModel(), history_turns=4),
                      flags=Flags(mock=True))
    runtime.speech = Speech(FakeEngine(), Player())
    runtime.speech.error = None  # loaded
    runtime.sessions.add(FakeSession())
    return runtime


async def test_saving_applies_what_changed_and_says_what_needs_a_restart():
    runtime = _runtime()
    model = runtime.dialogue._model
    new = copy.deepcopy(runtime.config)
    new.models["dialogue"] = replace(new.models["dialogue"], temperature=0.1)
    new.conversation.talk_radius = 300
    new.history_turns = 3
    new.server.port = 9999

    summary = await runtime.apply(new)
    assert "модели" in summary and "разговор" in summary and "память" in summary
    assert "после перезапуска: порты игры и панели" in summary
    assert runtime.config is new and runtime.dialogue._model is not model
    assert runtime.dialogue.memory.limit == 9
    assert FakeSession.reconfigured == 1
    assert runtime.config.models["dialogue"].provider == "mock"  # --mock holds across reloads

    assert await runtime.apply(copy.deepcopy(new)) == "ничего не изменилось"


async def test_a_volume_change_keeps_the_loaded_voice_engine():
    runtime = _runtime()
    engine, player = runtime.speech.engine, runtime.speech.local_player
    new = copy.deepcopy(runtime.config)
    new.tts.volume = 0.5

    summary = await runtime.apply(new)
    assert summary == "применено: вывод голоса"
    assert runtime.speech.engine is engine and runtime.speech.ready is False  # waits for the game, not a load
    assert runtime.speech.error is None and FakeEngine.loads == 0
    assert runtime.speech.local_player is player and player.volume == 0.5

    off = copy.deepcopy(new)
    off.tts.enabled = False
    assert await runtime.apply(off) == "применено: озвучка выключена" and runtime.speech is None
