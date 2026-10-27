import asyncio
import json
import socket

from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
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

    def __init__(self, heard: str):
        self.heard = heard
        self.ready = True
        self.error = None
        self.started = False
        self.language = None

    async def load(self):
        pass

    def start(self):
        self.started = True

    async def stop(self, language, hint=""):
        self.language = language
        return self.heard


async def _start(voice=None):
    config = Config()
    config.server.port = _free_port()
    server = asyncio.create_task(serve(config, Dialogue(MockModel(), history_turns=4), voice))
    reader, writer = await _connect(config.server.port)

    def send(message: dict) -> None:
        writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    async def receive() -> dict:
        return json.loads(await asyncio.wait_for(reader.readline(), timeout=5))

    send({"type": "hello", "protocol": 1, "language_probe": {"caps_name": "Бутылочная крышка"}})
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
        assert reply["type"] == "npc_say" and reply["text"] == "mock: I heard you say: Где взять воды?"
        assert voice.started and voice.language == "ru"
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
    server = asyncio.create_task(serve(config, Dialogue(model, history_turns=4), FakeVoice("Как я выгляжу?"),
                                       None, FakeSight()))
    try:
        reader, writer = await _connect(config.server.port)
        player = {"name": "Курьер", "wearing": ["Комбинезон Убежища 21"], "weapon": "Винтовка", "weapon_out": True}
        for message in ({"type": "hello", "protocol": 1},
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


async def test_barter_in_the_game_menu_is_remembered_by_the_merchant():
    config = Config()
    config.server.port = _free_port()
    model = PromptRecorder()
    dialogue = Dialogue(model, history_turns=4)
    server = asyncio.create_task(serve(config, dialogue))
    try:
        reader, writer = await _connect(config.server.port)
        chet = {"ref_id": 0x104C79, "name": "Чет"}
        for message in ({"type": "hello", "protocol": 1},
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
    server = asyncio.create_task(serve(config, Dialogue(MockModel(), history_turns=4)))
    try:
        reader, writer = await _connect(config.server.port)

        def send(message: dict) -> None:
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

        send({"type": "hello", "protocol": 1, "language_probe": {"caps_name": "Крышка"}})
        send({"type": "player_say", "request_id": 7, "text": "Привет",
              "npc": {"ref_id": 42, "name": "Санни Смайлс", "kind": "npc"}})
        await writer.drain()

        reply = json.loads(await asyncio.wait_for(reader.readline(), timeout=5))
        assert reply == {"type": "npc_say", "request_id": 7, "ref_id": 42,
                         "speaker": "Санни Смайлс", "text": "mock: I heard you say: Привет"}
        writer.close()
    finally:
        server.cancel()
