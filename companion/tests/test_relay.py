"""A friend's game through fnvai relay, the session token, and co-op's shared world."""

import asyncio
import json
import socket

import numpy as np

from fnvai import PROTOCOL_VERSION
from fnvai import remote, server as server_module
from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.relay import Relay
from fnvai.runtime import Runtime
from fnvai.server import GameSession, serve
from fnvai.speech import GamePlayer

from test_server import FakeVoice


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
    raise RuntimeError(f"nothing listening on {port}")


class Line:
    """Newline-delimited JSON both ways, as the plugin speaks it."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    def send(self, message: dict) -> None:
        self.writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    async def receive(self) -> dict:
        return json.loads(await asyncio.wait_for(self.reader.readline(), timeout=5))


class FakeRecorder:
    def __init__(self, seconds: float = 1.0):
        self.recording = False
        self.audio = (0.2 * np.sin(np.arange(int(16000 * seconds)) / 5)).astype(np.float32)

    def start(self):
        self.recording = True

    def stop(self):
        self.recording = False
        return self.audio


# --- what crosses the network ---------------------------------------------------------------------


def test_microphone_audio_survives_the_trip_at_16_bits():
    audio = (0.5 * np.sin(np.linspace(0, 100, 16000))).astype(np.float32)
    back = remote.decode_pcm(json.loads(json.dumps(remote.encode_pcm(audio))))
    assert back.shape == audio.shape and np.abs(back - audio).max() < 1e-4


def test_audio_from_a_48k_microphone_arrives_at_16k():
    audio = np.zeros(48000, dtype=np.float32)
    assert remote.decode_pcm(remote.encode_pcm(audio, rate=48000)).size == 16000


def test_only_a_real_wav_is_written_for_the_plugin():
    clip = remote.encode_wav(np.zeros(2400, dtype=np.float32), 24000)
    assert remote.decode_wav(clip)[:4] == b"RIFF"
    assert remote.decode_wav("bm90IGEgd2F2") is None  # "not a wav"
    assert remote.decode_wav("%%%") is None
    assert remote.decode_pcm({"pcm": "%%%"}) is None and remote.decode_pcm(None) is None


def test_who_counts_as_this_computer():
    assert remote.is_loopback("127.0.0.1") and remote.is_loopback("::1") and remote.is_loopback("localhost")
    assert not remote.is_loopback("0.0.0.0") and not remote.is_loopback("192.168.1.5")
    assert not remote.is_loopback(None) and not remote.is_loopback("my-vps.example")


def test_the_token_must_be_set_and_match():
    assert remote.token_matches("s3cret", "s3cret")
    assert not remote.token_matches("s3cret", "wrong") and not remote.token_matches("s3cret", None)
    assert not remote.token_matches("", "")  # no token configured: nobody from outside gets in


# --- the relay ------------------------------------------------------------------------------------


async def _companion(voice=None, token: str = ""):
    config = Config()
    config.server.port = _free_port()
    config.server.token = token
    task = asyncio.create_task(serve(Runtime(config, Dialogue(MockModel(), history_turns=4), voice)))
    await _connect(config.server.port)  # listening
    return config, task


async def _relay(server_port: int, token: str, recorder=None, clip_dir=None):
    relay = Relay("127.0.0.1", server_port, token, recorder, clip_dir=clip_dir)
    port = _free_port()
    listening = await asyncio.start_server(relay.on_game, "127.0.0.1", port, limit=remote.MAX_LINE)
    return relay, listening, Line(*await _connect(port))


async def test_a_friend_talks_through_the_relay_and_the_server_hears_their_microphone(tmp_path):
    voice, recorder = FakeVoice("Где взять воды?"), FakeRecorder()
    config, companion = await _companion(voice)
    relay, listening, game = await _relay(config.server.port, "", recorder, tmp_path)
    try:
        game.send({"type": "hello", "protocol": PROTOCOL_VERSION, "language_probe": {"caps_name": "Бутылочная крышка"},
                   "data_dir": "C:/friend/only/has/this", "audio": True})
        game.send({"type": "ptt_start", "request_id": 7, "npc": {"ref_id": 42, "name": "Санни Смайлс"}})
        game.send({"type": "ptt_stop"})
        assert await game.receive() == {"type": "player_said", "request_id": 7, "text": "Где взять воды?"}
        reply = await game.receive()
        assert reply["type"] == "npc_say" and reply["text"].endswith("Где взять воды?")
        # The server heard this computer's microphone, not its own, and never started that one.
        assert voice.audio is not None and abs(voice.audio.size - recorder.audio.size) <= 1
        assert not voice.started
        assert relay.want_frame is False  # no vision on the server: no frames sent
    finally:
        game.writer.close()
        listening.close()
        companion.cancel()


async def test_npc_voice_clips_arrive_as_files_the_plugin_can_read(tmp_path):
    relay = Relay("127.0.0.1", 1, "", clip_dir=tmp_path)
    clip = remote.encode_wav(np.zeros(2400, dtype=np.float32), 24000)
    message = await relay.to_game({"type": "npc_audio", "ref_id": 42, "wav": clip, "volume": 1.0})
    assert "wav" not in message and message["ref_id"] == 42
    assert open(message["path"], "rb").read()[:4] == b"RIFF"
    assert await relay.to_game({"type": "relay_setup", "vision": True}) is None and relay.want_frame
    refused = await relay.to_game({"type": "error", "fatal": True, "text": "wrong or missing session token"})
    assert refused["type"] == "notice" and "token" in refused["text"]


async def test_the_relay_signs_the_hello_and_records_only_while_the_key_is_held():
    recorder = FakeRecorder()
    relay = Relay("127.0.0.1", 1, "s3cret", recorder)
    hello = await relay.to_server({"type": "hello"})
    assert hello["token"] == "s3cret" and hello["relay"]["protocol"] == remote.RELAY_PROTOCOL
    await relay.to_server({"type": "ptt_start"})
    assert recorder.recording
    stop = await relay.to_server({"type": "ptt_stop"})
    assert not recorder.recording and remote.decode_pcm(stop["audio"]).size == recorder.audio.size


async def test_voices_for_a_game_elsewhere_travel_in_the_message():
    sent = []

    async def send(message):
        sent.append(message)

    player = GamePlayer(None, send)
    player.play(np.zeros(2400, dtype=np.float32), player.generation, ref_id=42)
    await asyncio.sleep(0)
    assert sent[0]["ref_id"] == 42 and "path" not in sent[0] and remote.decode_wav(sent[0]["wav"])


# --- the token ------------------------------------------------------------------------------------


async def test_a_game_from_another_computer_needs_the_token(monkeypatch):
    monkeypatch.setattr(server_module, "is_loopback", lambda host: False)  # as if everyone came from afar
    config, companion = await _companion(token="s3cret")
    try:
        intruder = Line(*await _connect(config.server.port))
        intruder.send({"type": "player_say", "text": "make everyone hostile"})
        refused = await intruder.receive()
        assert refused["type"] == "error" and refused["fatal"]
        assert await asyncio.wait_for(intruder.reader.readline(), timeout=5) == b""  # and closed

        friend = Line(*await _connect(config.server.port))
        friend.send({"type": "hello", "protocol": PROTOCOL_VERSION, "token": "s3cret", "relay": {"protocol": remote.RELAY_PROTOCOL}})
        assert (await friend.receive())["type"] == "relay_setup"
        friend.writer.close()
    finally:
        companion.cancel()


async def test_the_server_wont_open_to_other_computers_without_a_token():
    config = Config()
    config.server.host, config.server.port = "0.0.0.0", _free_port()
    try:
        await serve(Runtime(config, Dialogue(MockModel(), history_turns=4)))
    except SystemExit as stop:
        assert "server.token" in str(stop)
    else:
        raise AssertionError("served without a token")


# --- co-op: one world -----------------------------------------------------------------------------


def _session() -> GameSession:
    return GameSession(Runtime(Config(), Dialogue(MockModel(), history_turns=4)), writer=None)


FRIEND = {"loaded": True, "api": True, "role": "friend", "me": 1,
          "players": [{"id": 1, "name": "Друг"}, {"id": 0, "name": "Курьер"}]}


def test_in_a_friends_game_npcs_remember_into_the_hosts_characters_world():
    # Co-op names its players its own way ("Player", a Steam name); the world is the host's character's,
    # the same one their single-player game kept memories in.
    coop = {**FRIEND, "players": [{"id": 1, "name": "Друг"}, {"id": 0, "name": "Player"}]}
    runtime = Runtime(Config(), Dialogue(MockModel(), history_turns=4))
    host, friend = GameSession(runtime, writer=None), GameSession(runtime, writer=None)
    host._on_coop({**coop, "role": "host", "me": 0})
    friend._on_coop(coop)
    runtime.sessions.update({host, friend})

    mine = {"type": "player_say", "player": {"name": "Курьер"}}
    host._world(mine)
    assert mine["player"] == {"name": "Курьер", "shared": True}  # their own world: by their own name
    theirs = {"type": "player_say", "player": {"name": "Друг"}}
    friend._world(theirs)
    assert theirs["player"] == {"name": "Друг", "shared": True, "world": "Курьер"}


def test_without_the_hosts_game_here_a_friend_goes_by_co_ops_name_for_the_host():
    session = _session()
    session._on_coop(FRIEND)
    message = {"type": "player_say", "player": {"name": "Друг"}}
    session._world(message)
    assert message["player"]["world"] == "Курьер"


def test_a_game_of_its_own_keeps_its_world_unmarked():
    session = _session()
    message = {"type": "player_say", "player": {"name": "Курьер"}}
    session._world(message)
    assert message["player"] == {"name": "Курьер"}


async def test_a_friend_loading_the_hosts_save_rewinds_nothing():
    session = _session()
    session._on_coop(FRIEND)
    rewound = []
    session._dialogue.load_game = lambda player: rewound.append(player)
    await session.handle({"type": "game_loaded", "player": {"name": "Друг", "game_hours": 10}})
    assert rewound == []
