import asyncio
import json
import socket

from fnvai import PROTOCOL_VERSION
from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.runtime import Runtime
from fnvai.server import serve


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _connect(port: int):
    for _ in range(50):
        try:
            return await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.05)
    raise RuntimeError("companion did not start")


class FakeVoice:
    """Stands in for microphone + Whisper: always 'hears' the same phrase."""

    def __init__(self, heard: str, tone: str = ""):
        self.heard = heard
        self.ready = True
        self.mic_ready = True
        self.error = None
        self.mic_error = None
        self.started = False
        self.language = None
        self.tone = tone  # how loudly it was said: "loud", "quiet" or ""
        self.audio = None  # what a relay sent, for hear()

    async def load(self):
        pass

    def start(self):
        self.started = True

    async def stop(self, language, hint=""):
        self.language, self.hint = language, hint
        return self.heard

    async def hear(self, audio, language, hint="", loudness=None):
        self.language, self.audio = language, audio
        return self.heard, self.tone


async def _start(voice=None):
    config = Config()
    config.server.port = _free_port()
    server = asyncio.create_task(serve(Runtime(config, Dialogue(MockModel(), history_turns=4), voice)))
    reader, writer = await _connect(config.server.port)

    def send(message: dict) -> None:
        writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    async def receive() -> dict:
        return json.loads(await asyncio.wait_for(reader.readline(), timeout=5))

    send({"type": "hello", "protocol": PROTOCOL_VERSION, "language_probe": {"caps_name": "Бутылочная крышка"}})
    return server, writer, send, receive


async def test_push_to_talk_round_trip():
    voice = FakeVoice("Где взять воды?")
    server, writer, send, receive = await _start(voice)
    try:
        send({"type": "ptt_start", "request_id": 3, "npc": {"ref_id": 42, "name": "Санни Смайлс"}})
        send({"type": "ptt_stop"})
        await writer.drain()

        assert await receive() == {"type": "player_said", "request_id": 3, "text": "Где взять воды?"}
        reply = await receive()
        assert reply["type"] == "npc_say"
        assert reply["text"] == "mock: I heard you say: (said in an ordinary voice) Где взять воды?"
        assert voice.started and voice.language == "ru"
        writer.close()
    finally:
        server.cancel()


async def test_speech_recognition_is_primed_with_the_food_and_medicine_the_player_carries():
    """"ИРП" was heard as "РП": the names of what may be handed over are worth priming."""
    voice = FakeVoice("Возьми ИРП.")
    server, writer, send, receive = await _start(voice)
    try:
        send({"type": "ptt_start", "request_id": 3, "npc": {"ref_id": 42, "name": "Санни Смайлс"},
              "inventory": [{"key": "a", "name": "ИРП", "count": 2, "kind": "aid"},
                            {"key": "b", "name": "Спок", "count": 0, "kind": "aid"},
                            {"key": "c", "name": "Винтовка охотника", "count": 1, "kind": "weapon"}]})
        send({"type": "ptt_stop"})
        await writer.drain()
        assert (await receive())["text"] == "Возьми ИРП."
        assert "ИРП" in voice.hint and "Спок" not in voice.hint and "Винтовка" not in voice.hint
        writer.close()
    finally:
        server.cancel()


async def test_a_shouted_line_reaches_the_npc_as_shouted_and_the_game_as_said():
    server, writer, send, receive = await _start(FakeVoice("Где вода?!", tone="loud"))
    try:
        send({"type": "ptt_start", "request_id": 3, "npc": {"ref_id": 42, "name": "Санни Смайлс"}})
        send({"type": "ptt_stop"})
        await writer.drain()
        assert (await receive())["text"] == "Где вода?!"  # the game's console shows the words only
        assert (await receive())["text"] == "mock: I heard you say: (raising their voice) Где вода?!"
        writer.close()
    finally:
        server.cancel()


async def test_push_to_talk_nothing_heard():
    server, writer, send, receive = await _start(FakeVoice(""))
    try:
        send({"type": "ptt_start", "request_id": 1, "npc": {"ref_id": 42, "name": "Санни"}})
        send({"type": "ptt_stop"})
        await writer.drain()
        assert await receive() == {"type": "notice", "text": "Не расслышал, повторите"}
        writer.close()
    finally:
        server.cancel()


async def test_push_to_talk_without_voice():
    server, writer, send, receive = await _start(None)
    try:
        send({"type": "ptt_start", "request_id": 1, "npc": {"ref_id": 42, "name": "Санни"}})
        send({"type": "ptt_stop"})
        await writer.drain()
        assert (await receive())["text"].startswith("Голосовой ввод недоступен")
        writer.close()
    finally:
        server.cancel()


class FakeSight:
    wait_seconds = 2

    async def look(self, message):
        return "A dusty saloon; a woman with a varmint rifle stands at the bar."


class PromptRecorder:
    def __init__(self):
        self.systems = []

    async def complete(self, messages):
        self.systems.append(messages[0]["content"])
        return "Ну и вид у тебя."


async def test_what_npcs_see_reaches_the_prompt():
    config = Config()
    config.server.port = _free_port()
    model = PromptRecorder()
    server = asyncio.create_task(serve(Runtime(config, Dialogue(model, history_turns=4), FakeVoice("Как я выгляжу?"),
                                               sight=FakeSight())))
    try:
        reader, writer = await _connect(config.server.port)
        player = {"name": "Курьер", "wearing": ["Комбинезон Убежища 21"], "weapon": "Винтовка", "weapon_out": True}
        for message in ({"type": "hello", "protocol": PROTOCOL_VERSION},
                        {"type": "ptt_start", "request_id": 1, "npc": {"ref_id": 42, "name": "Санни"},
                         "player": player, "window": 0},
                        {"type": "ptt_stop"}):
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        await writer.drain()
        await asyncio.wait_for(reader.readline(), timeout=5)  # player_said
        await asyncio.wait_for(reader.readline(), timeout=5)  # npc_say
        system = model.systems[-1]
        assert "## What you see right now" in system
        assert "a woman with a varmint rifle" in system
        assert "Курьер is wearing Комбинезон Убежища 21." in system
        assert "Курьер has a Винтовка drawn and ready." in system
        writer.close()
    finally:
        server.cancel()


async def test_gear_handed_over_in_the_exchange_screen_is_remembered():
    config = Config()
    config.server.port = _free_port()
    dialogue = Dialogue(PromptRecorder(), history_turns=4)
    server = asyncio.create_task(serve(Runtime(config, dialogue)))
    try:
        reader, writer = await _connect(config.server.port)
        sammy = {"ref_id": 0x10A0C2, "name": "Сэмми"}
        for message in ({"type": "hello", "protocol": PROTOCOL_VERSION},
                        {"type": "player_say", "request_id": 1, "text": "Держи броню, надевай.",
                         "npc": sammy, "player": {"name": "Курьер"}},
                        {"type": "exchange_done", "ref_id": 0x10A0C2, "opened": True,
                         "given": [{"name": "Кожаная броня", "count": 1}, {"name": "10-мм пистолет", "count": 1}],
                         "taken": [], "caps_change": 0}):
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
            await asyncio.sleep(0.1)
        await asyncio.wait_for(reader.readline(), timeout=5)  # npc_say
        assert dialogue.recent_lines(sammy)[-1] == (
            "[Курьер gave you Кожаная броня, 10-мм пистолет; any armour you put on, any weapon you hold.]")
        writer.close()
    finally:
        server.cancel()


async def test_barter_in_the_game_menu_is_remembered_by_the_merchant():
    config = Config()
    config.server.port = _free_port()
    model = PromptRecorder()
    dialogue = Dialogue(model, history_turns=4)
    server = asyncio.create_task(serve(Runtime(config, dialogue)))
    try:
        reader, writer = await _connect(config.server.port)
        chet = {"ref_id": 0x104C79, "name": "Чет"}
        for message in ({"type": "hello", "protocol": PROTOCOL_VERSION},
                        {"type": "player_say", "request_id": 1, "text": "Мир? Я у тебя что-нибудь куплю.",
                         "npc": chet, "player": {"name": "Курьер"}},
                        {"type": "barter_done", "ref_id": 0x104C79, "caps_change": -120}):
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
            await asyncio.sleep(0.1)
        await asyncio.wait_for(reader.readline(), timeout=5)  # npc_say
        assert dialogue.recent_lines(chet)[-1] == "[Курьер bought goods from you for 120 caps.]"
        writer.close()
    finally:
        server.cancel()


async def test_player_say_round_trip():
    config = Config()
    config.server.port = _free_port()
    server = asyncio.create_task(serve(Runtime(config, Dialogue(MockModel(), history_turns=4))))
    try:
        reader, writer = await _connect(config.server.port)

        def send(message: dict) -> None:
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

        send({"type": "hello", "protocol": PROTOCOL_VERSION, "language_probe": {"caps_name": "Крышка"}})
        send({"type": "player_say", "request_id": 7, "text": "Привет",
              "npc": {"ref_id": 42, "name": "Санни Смайлс", "kind": "npc"}})
        await writer.drain()

        reply = json.loads(await asyncio.wait_for(reader.readline(), timeout=5))
        assert reply == {"type": "npc_say", "request_id": 7, "ref_id": 42,
                         "speaker": "Санни Смайлс", "text": "mock: I heard you say: Привет"}
        writer.close()
    finally:
        server.cancel()


async def test_a_death_nearby_is_noticed_and_remembered():
    config = Config()
    config.server.port = _free_port()
    model = PromptRecorder()
    dialogue = Dialogue(model, history_turns=4)
    server = asyncio.create_task(serve(Runtime(config, dialogue)))
    try:
        reader, writer = await _connect(config.server.port)
        trudy = {"ref_id": 1, "name": "Труди", "kind": "npc", "distance": 100, "sees_player": True}
        sunny = {"ref_id": 2, "name": "Санни", "kind": "npc", "distance": 150, "sees_player": True}
        for message in ({"type": "hello", "protocol": PROTOCOL_VERSION},
                        {"type": "player_say", "request_id": 1, "text": "Привет", "npc": trudy,
                         "nearby": [trudy, sunny], "player": {"name": "Курьер"}},
                        {"type": "player_say", "request_id": 2, "text": "Что тут было?", "npc": trudy,
                         "nearby": [trudy], "bodies": [{"ref_id": 2, "name": "Санни", "kind": "npc"}],
                         "player": {"name": "Курьер"}}):
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
            await asyncio.sleep(0.1)
        await asyncio.wait_for(reader.readline(), timeout=5)
        await asyncio.wait_for(reader.readline(), timeout=5)
        assert "[Санни was killed here.]" in dialogue.recent_lines(trudy)
        assert "Lying dead nearby: Санни." in model.systems[-1]
        writer.close()
    finally:
        server.cancel()


def test_someone_counted_dead_who_gets_back_up_is_alive_again():
    from fnvai.server import GameSession

    dialogue = Dialogue(MockModel(), history_turns=8)
    session = GameSession(Runtime(Config(), dialogue), writer=None)
    kenny = {"ref_id": 1, "name": "Кенни", "kind": "npc"}
    mother = {"ref_id": 2, "name": "Миссис Уизерс", "kind": "npc"}
    session._notice_deaths({"npc": kenny, "nearby": [kenny, mother]})
    assert session._notice_deaths({"npc": kenny, "nearby": [kenny],
                                   "bodies": [{"ref_id": 2, "name": "Миссис Уизерс", "kind": "npc"}]}) \
        == ["Миссис Уизерс"]
    session._notice_deaths({"npc": kenny, "nearby": [kenny, mother]})
    assert dialogue.recent_lines(kenny)[-1] == \
        "[Миссис Уизерс is alive after all: they got back up and stand here.]"
    assert not any("alive after all" in line for line in dialogue.recent_lines(mother))
    assert 2 not in session._known_dead


async def test_npc_speaks_up_on_look_around_and_stays_the_partner():
    voice = FakeVoice("И тебе привет.")
    server, writer, send, receive = await _start(voice)
    try:
        sunny = {"ref_id": 42, "name": "Санни Смайлс", "kind": "npc", "distance": 300, "sees_player": True}
        send({"type": "look_around", "nearby": [sunny], "player": {"name": "Курьер", "weapon_out": True,
                                                                     "weapon": "Varmint rifle"}})
        await writer.drain()
        greeting = await receive()
        assert greeting["type"] == "npc_say" and greeting["ref_id"] == 42

        # Nobody under the crosshair, Sunny out of sight: she just spoke, so she is the one who answers.
        send({"type": "ptt_start", "request_id": 7, "npc": None,
              "nearby": [{**sunny, "distance": 800, "sees_player": False}]})
        send({"type": "ptt_stop"})
        await writer.drain()
        assert (await receive())["type"] == "player_said"
        reply = await receive()
        assert reply["type"] == "npc_say" and reply["ref_id"] == 42
        writer.close()
    finally:
        server.cancel()


def test_a_round_for_everyone_is_paid_per_glass_then_drunk_and_remembered():
    from fnvai.actions import Choice
    from fnvai.lore import CustomAction, Good
    from fnvai.server import _custom_steps

    beer = Good("Beer", {"mod": "falloutnv.esm", "id": 0x015197}, "Пиво", 5, 1)
    round_ = CustomAction("buy_round", "Round.", (beer,), everyone=True, done="{player}: {count} x {drink}, {amount}")
    trudy, settler = {"ref_id": 7, "name": "Труди"}, {"ref_id": 8, "name": "Житель"}
    steps = _custom_steps(Choice("buy_round", beer, 1), round_, trudy, [trudy, settler], "Курьер")
    assert [m for m, _ in steps] == [
        {"action": "take_caps", "amount": 15},
        {"action": "consume", "target": 0x14, "item": beer.key, "give": True, "idle": "drink"},
        {"action": "consume", "target": 7, "item": beer.key, "give": True, "idle": "drink"},
        {"action": "consume", "target": 8, "item": beer.key, "give": True, "idle": "drink"}]
    assert [s.last for _, s in steps] == [False, False, False, True]
    assert steps[-1][1].witnesses == (7, 8)


async def test_lore_action_results_tell_everyone_once_and_a_failure_once():
    from fnvai.actions import Choice
    from fnvai.lore import CustomAction, Good
    from fnvai.server import GameSession, _custom_steps

    beer = Good("Beer", {"mod": "falloutnv.esm", "id": 0x015197}, "Пиво", 5, 1)
    round_ = CustomAction("buy_round", "Round.", (beer,), everyone=True, done="{player} угостил всех: {count} x {drink}")
    trudy, settler = {"ref_id": 7, "name": "Труди"}, {"ref_id": 8, "name": "Житель"}
    dialogue = Dialogue(MockModel(), history_turns=4)
    session = GameSession(Runtime(Config(), dialogue), writer=None)
    session.notice = lambda *a, **k: asyncio.sleep(0)

    session._pending_actions[7] = [s for _, s in _custom_steps(Choice("buy_round", beer, 1), round_, trudy,
                                                              [trudy, settler], "Курьер")]
    for _ in range(4):
        await session._on_action_result({"ref_id": 7, "ok": True})
    assert dialogue.recent_lines(settler) == ["[Курьер угостил всех: 3 x Пиво]"]

    session._pending_actions[7] = [s for _, s in _custom_steps(Choice("buy_round", beer, 1), round_, trudy,
                                                              [trudy, settler], "Курьер")]
    await session._on_action_result({"ref_id": 7, "ok": False, "reason": "player_lacks_caps"})
    for _ in range(3):
        await session._on_action_result({"ref_id": 7, "ok": False, "reason": "skipped"})
    assert dialogue.recent_lines(trudy)[-1] == "[The deal fell through: Курьер doesn't have 15 caps.]"
    assert len(dialogue.recent_lines(trudy)) == 2 and len(dialogue.recent_lines(settler)) == 1


def test_only_the_players_own_words_name_what_they_hand_over():
    from fnvai.actions import carried_items
    from fnvai.server import GameSession

    dialogue = Dialogue(MockModel(), history_turns=8)
    session = GameSession(Runtime(Config(), dialogue), writer=None)
    sunny, player = {"ref_id": 5, "name": "Санни Смайлс"}, {"name": "LambooSan"}
    dialogue.note(5, "LambooSan handed you ИРП x1; you have it now.")
    for heard in (dialogue._heard(5, "Санни Смайлс", "LambooSan", "Ты просто мастер по части угощений!"),
                  dialogue._heard(0x14, "LambooSan", "Санни Смайлс", "Да ладно, в чём проблема?"),
                  dialogue._heard(5, "Санни Смайлс", "LambooSan", "У нас есть вкусная еда.")):
        dialogue._remember(5, heard)
    inventory = [{"key": {"mod": "FalloutNV.esm", "id": 1}, "name": "Замочный мастер", "count": 1, "kind": "aid"},
                 {"key": {"mod": "FalloutNV.esm", "id": 2}, "name": "ИРП", "count": 3, "kind": "aid"}]
    offered = session._offered(sunny, player["name"])
    assert offered == "Да ладно, в чём проблема?"
    assert carried_items(inventory, offered) == []  # no magazine for "мастер", no second MRE from the note


def test_loudness_is_judged_against_the_players_usual_level():
    import numpy as np

    from fnvai.audio import SAMPLE_RATE
    from fnvai.voice import Loudness, speech_level

    def speech(amplitude, seconds=1.0):
        t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
        voiced = amplitude * np.sin(2 * np.pi * 200 * t)
        pause = np.zeros(SAMPLE_RATE // 2)  # pauses don't make a line quieter
        return np.concatenate([pause, voiced, pause, voiced]).astype(np.float32)

    assert abs(speech_level(speech(0.1)) - speech_level(speech(0.1, 3))) < 0.5
    assert abs(speech_level(speech(0.4)) - speech_level(speech(0.1)) - 12) < 0.5  # 4x louder: +12 dB

    ears = Loudness(8)
    assert [ears.judge(speech_level(speech(a))) for a in (0.1, 0.12, 0.09)] == ["", "", ""]  # learning
    assert ears.judge(speech_level(speech(0.11))) == ""
    assert ears.judge(speech_level(speech(0.4))) == "loud"
    assert ears.judge(speech_level(speech(0.03))) == "quiet"
    assert Loudness(0).judge(-10.0) == ""  # off


def test_the_players_party_is_no_audience_for_gossip():
    from fnvai.server import in_party, outside_party

    boone = {"ref_id": 1, "name": "Бун"}
    withers = {"ref_id": 2, "name": "Миссис Уизерс"}  # follows the player by our "follow" action
    ede = {"ref_id": 3, "name": "ED-E", "teammate": True}
    local = {"ref_id": 4, "name": "Наёмник"}
    assert outside_party(boone, [boone, withers, ede], {2}) == []  # only the party heard: private
    assert outside_party(boone, [boone, withers, local], {2}) == [local]
    assert in_party(ede, set()) and in_party(withers, {2}) and not in_party(local, {2})


async def test_a_loaded_save_brings_its_followers_back_to_the_companion():
    from fnvai.actions import Actions

    config = Config()
    config.server.port = _free_port()
    runtime = Runtime(config, Dialogue(PromptRecorder(), history_turns=4))
    runtime.actions = Actions(picker=None)
    runtime.actions.following.add(99)  # from before the load: gone
    server = asyncio.create_task(serve(runtime))
    try:
        reader, writer = await _connect(config.server.port)
        for message in ({"type": "hello", "protocol": PROTOCOL_VERSION},
                        {"type": "game_loaded", "player": {"name": "Курьер"},
                         "escorted": [{"ref_id": 7, "stay": False}, {"ref_id": 8, "stay": True}]}):
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
            await asyncio.sleep(0.1)
        assert runtime.actions.following == {7} and runtime.actions.staying == {8}
        writer.close()
    finally:
        server.cancel()


async def test_companions_remember_the_quest_progress_they_were_along_for():
    config = Config()
    config.server.port = _free_port()
    config.initiative.enabled = False
    runtime = Runtime(config, Dialogue(PromptRecorder(), history_turns=4))
    server = asyncio.create_task(serve(runtime))
    sunny = {"ref_id": 1, "name": "Санни", "teammate": True}
    trudy = {"ref_id": 2, "name": "Труди"}
    quest = {"key": {"mod": "FalloutNV.esm", "id": 0x10E196}}
    try:
        reader, writer = await _connect(config.server.port)
        for message in (
                {"type": "hello", "protocol": PROTOCOL_VERSION},
                {"type": "game_loaded", "player": {"name": "Курьер", "game_hours": 10.0}},
                # Taken on before Санни joined: the first report is where her knowledge starts.
                {"type": "look_around", "player": {"name": "Курьер", "game_hours": 10.0}, "nearby": [sunny, trudy],
                 "quests": [{**quest, "running": True, "done": [10], "objectives": [[10, 1]]}]},
                {"type": "look_around", "player": {"name": "Курьер", "game_hours": 11.0}, "nearby": [sunny, trudy],
                 "quests": [{**quest, "running": True, "done": [10], "objectives": [[10, 3], [20, 1]]}]}):
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
            await asyncio.sleep(0.1)
        memory = runtime.dialogue.memory
        assert [(n.what, n.id, n.hours) for n in memory.quest_news(1)] == [("done", 10, 11.0), ("objective", 20, 11.0)]
        assert memory.quest_news(2) == []  # Труди doesn't travel with the player
        writer.close()
    finally:
        server.cancel()


def test_an_item_handed_over_without_its_name_is_the_one_talked_of():
    from types import SimpleNamespace
    from fnvai.server import GameSession

    lines = ["Курьер: Есть ИРП, мясо койота, вермишель.", "Санни: Давай тогда вермишель!",
             "Курьер: Разделим порцию. Шутка.", "Санни: Ну и шуточки!", "Курьер: Как я могу её съесть? Забирай."]
    session = SimpleNamespace(_dialogue=SimpleNamespace(recent_lines=lambda npc, n=8: lines))
    session._offered = lambda npc, name: GameSession._offered(session, npc, name)
    inventory = [{"key": {"mod": "falloutnv.esm", "id": 0x01519D}, "name": "Вермишель", "count": 2, "kind": "aid"},
                 {"key": {"mod": "falloutnv.esm", "id": 1}, "name": "Мясо койота", "count": 1, "kind": "aid"}]
    sunny = {"ref_id": 1, "name": "Санни"}
    assert [g.name for g in GameSession._carried(session, inventory, sunny, "Курьер")] == ["Вермишель"]
    lines[-1] = "Курьер: Как я могу её съесть?"  # not handed over: nothing to take
    assert GameSession._carried(session, inventory, sunny, "Курьер") == []


def test_co_op_state_follows_the_session_and_an_old_plugin_hello():
    from fnvai.server import GameSession

    session = GameSession(Runtime(Config(), Dialogue(MockModel(), history_turns=8)), writer=None)
    session._on_coop(None)  # a plugin from before co-op support says nothing
    assert session.coop == {"loaded": False}
    session._on_coop(True)  # one that only knew NVCoop.dll was there
    assert session.coop == {"loaded": True}
    hosting = {"loaded": True, "api": True, "role": "host", "me": 0,
               "players": [{"id": 0, "name": "Курьер"}, {"id": 1, "name": "Друг"}]}
    session._on_coop(hosting)
    assert session.coop["role"] == "host" and len(session.coop["players"]) == 2


def test_a_campfire_can_be_lit_outdoors_with_none_burning_and_tiredness_counts_the_rest_by_it():
    from fnvai.server import GameSession

    session = GameSession(Runtime(Config(), Dialogue(MockModel(), history_turns=8)), writer=None)
    outside = {"name": "Курьер", "game_hours": 120.0, "location": {"interior": False}, "campfire": None}
    assert session._campfire_possible(outside)
    assert not session._campfire_possible({**outside, "campfire": 300.0})  # one burns right here
    assert session._campfire_possible({**outside, "campfire": 3000.0})  # that one is far off
    assert not session._campfire_possible({**outside, "location": {"interior": True}})
    assert not session._campfire_possible({k: v for k, v in outside.items() if k != "campfire"})  # old plugin
    session._on_coop({"loaded": True, "api": True, "role": "friend", "me": 1, "players": []})
    assert session._campfire_possible(outside)  # lit in the host's game, a copy shown in the friend's

    from fnvai.actions import Actions

    actions = session._runtime.actions = Actions(None)
    actions.woke[7], actions.by_fire[7] = 100.0, 116.0
    sunny = {"ref_id": 7, "name": "Санни", "kind": "npc"}
    session._mark_awake({"player": outside, "nearby": [sunny]})
    assert sunny["by_fire"] and sunny["awake_hours"] == 18.0  # 20 hours up, 4 of them by the fire


def test_an_npc_who_found_no_bed_knows_they_sleep_on_their_bedroll():
    from fnvai.server import GameSession

    session = GameSession(Runtime(Config(), Dialogue(MockModel(), history_turns=8)), writer=None)
    noted = []
    session._dialogue.note = lambda ref, text: noted.append((ref, text))
    session._on_bedroll_laid({"type": "bedroll_laid", "ref_id": 7})
    session._on_bedroll_laid({"type": "bedroll_laid"})  # no one named: nothing to tell
    assert len(noted) == 1 and noted[0][0] == 7 and "bedroll" in noted[0][1]


def test_teaching_needs_the_recipes_in_the_game_and_a_learner_who_lacks_them():
    from fnvai.lore import NpcContext
    from fnvai.server import GameSession

    hunter = NpcContext(teaches=["bedroll"])
    assert GameSession._teachable(hunter, {"recipes": []}) == ["bedroll"]
    assert GameSession._teachable(hunter, {"recipes": ["bedroll"]}) == []
    assert GameSession._teachable(hunter, {}) == []  # no FNVAI_Camping.esp, or an older plugin
    assert GameSession._teachable(NpcContext(), {"recipes": []}) == []


def test_with_no_bed_and_no_bedroll_an_npc_rests_sitting_and_knows_why():
    from fnvai.actions import Actions
    from fnvai.server import GameSession

    session = GameSession(Runtime(Config(), Dialogue(MockModel(), history_turns=8)), writer=None)
    actions = session._runtime.actions = Actions(None)
    actions.fell_asleep(7, 100.0)
    noted = []
    session._dialogue.note = lambda ref, text: noted.append((ref, text))
    session._on_no_bedroll({"type": "no_bedroll", "ref_id": 7})
    assert 7 not in actions.asleep and "no bedroll" in noted[0][1]
    session._on_bedroll_laid({"type": "bedroll_laid", "ref_id": 7, "players": True})
    assert "Курьер's bedroll" in noted[1][1] or "Courier's bedroll" in noted[1][1]


async def test_an_npc_who_promised_more_caps_than_they_had_knows_it_and_the_player_is_told():
    from fnvai.actions import Choice
    from fnvai.server import GameSession, _Step
    from test_authority import Sent

    dialogue = Dialogue(MockModel(), history_turns=8)
    session = GameSession(Runtime(Config(), dialogue), writer=Sent())
    session.language = "ru"
    session._seen_alive[7] = "Бартон Торн"
    noted = []
    dialogue.note = lambda ref, text: noted.append(text)
    session._pending_actions[7] = [_Step(Choice("give_caps", amount=250), "Курьер")]
    await session._on_action_result({"ref_id": 7, "action": "give_caps", "ok": True, "reason": "", "count": 2})
    assert noted == ["You promised Курьер 250 caps but had only 2: you handed over all you had."]
    assert session._writer.messages[0]["text"] == "Бартон Торн отдаёт только 2 крышки: больше нет"
    from fnvai.server import _caps_ru
    assert [_caps_ru(n) for n in (1, 2, 5, 11, 21, 112, 124)] == ["крышку", "крышки", "крышек", "крышек", "крышку", "крышек", "крышки"]


def test_the_deal_example_is_no_longer_an_english_phrase_to_copy():
    from fnvai.prompts import build_system_prompt

    prompt = build_system_prompt({"name": "Бартон Торн", "caps": 2}, {"name": "Курьер", "caps": 300}, "ru")
    assert "here you go" not in prompt and "in your own words and your own language" in prompt
    assert "You have 2 caps: you can't hand over more than that" in prompt
