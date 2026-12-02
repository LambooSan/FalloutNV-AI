"""`python -m fnvai relay`: a friend's game talking to a companion on another computer.

The plugin connects to 127.0.0.1 as always; the relay stands there in the companion's place and passes
every line on to the real one (the host's computer or a VPS), adding what only this computer has:

- the session token and "relay" in the hello, so the server knows what to expect;
- push-to-talk audio from this computer's microphone, in ptt_stop;
- a frame of this computer's game window, in ptt_start, if the server looks at the game (vision);
- NPC voice clips the server sends inside npc_audio, written where the plugin reads them.

No models run here: speech recognition, the language models and voices are all on the server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path

from .remote import MAX_LINE, RELAY_PROTOCOL, decode_wav, encode_image, encode_pcm

log = logging.getLogger(__name__)

CLIP_DIR = Path(__file__).resolve().parents[1] / "cache" / "relay"
CLIP_SLOTS = 32  # as GamePlayer: the plugin reads each clip the moment it's announced


class Relay:
    def __init__(self, server_host: str, server_port: int, token: str, recorder=None, grabber=None,
                 clip_dir: Path = CLIP_DIR):
        """`recorder`: this computer's microphone (audio.Recorder, opened); `grabber`: its screen
        (vision.FrameGrabber). Either may be None: the player then can't talk, or NPCs can't see."""
        self.server = (server_host, server_port)
        self.token = token
        self._recorder = recorder
        self._grabber = grabber
        self._clip_dir = clip_dir
        self._slot = 0
        self.want_frame = False  # the server looks at the game (relay_setup)

    # --- one game -----------------------------------------------------------------------------------

    async def on_game(self, game_reader: asyncio.StreamReader, game_writer: asyncio.StreamWriter) -> None:
        try:
            server_reader, server_writer = await asyncio.open_connection(*self.server, limit=MAX_LINE)
        except OSError as error:
            log.warning("companion at %s:%s unreachable (%s); the game will try again", *self.server, error)
            game_writer.close()
            return
        log.info("game connected; relaying to %s:%s", *self.server)
        up = asyncio.create_task(self._pump(game_reader, server_writer, self.to_server))
        down = asyncio.create_task(self._pump(server_reader, game_writer, self.to_game))
        try:
            await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (up, down):
                task.cancel()
            for writer in (server_writer, game_writer):
                writer.close()
            log.info("game disconnected")

    @staticmethod
    async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, transform) -> None:
        while line := await reader.readline():
            try:
                message = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            message = await transform(message)
            if message is None:
                continue
            writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()

    # --- what passes ------------------------------------------------------------------------------

    async def to_server(self, message: dict) -> dict | None:
        kind = message.get("type")
        if kind == "hello":
            message["token"] = self.token
            message["relay"] = {"protocol": RELAY_PROTOCOL}
        elif kind == "ptt_start":
            if self._recorder is not None:
                self._recorder.start()  # first: the player is already talking
            if self.want_frame and self._grabber is not None and message.get("window"):
                image = await self._grabber.grab(int(message["window"]))
                if image is not None:
                    message["frame"] = await asyncio.to_thread(encode_image, image)
        elif kind == "ptt_stop":
            if self._recorder is not None:
                message["audio"] = encode_pcm(self._recorder.stop())
        return message

    async def to_game(self, message: dict) -> dict | None:
        kind = message.get("type")
        if kind == "relay_setup":
            self.want_frame = bool(message.get("vision"))
            return None
        if kind == "npc_audio" and "wav" in message:
            data = decode_wav(message.pop("wav"))
            if data is None:
                return None
            self._clip_dir.mkdir(parents=True, exist_ok=True)
            path = self._clip_dir / f"clip{self._slot % CLIP_SLOTS:02d}.wav"
            self._slot += 1
            await asyncio.to_thread(path.write_bytes, data)
            message["path"] = str(path)
        elif kind == "error" and message.get("fatal"):
            log.error("the companion refused this game: %s", message.get("text"))
            return {"type": "notice", "text": f"FNVAI: {message.get('text')}"}
        return message


def _server_address(text: str, default_port: int) -> tuple[str, int]:
    host, _, port = text.rpartition(":") if text.count(":") == 1 else (text, "", "")
    return (host or text), int(port) if port else default_port


async def run(args) -> None:
    recorder = None
    if not args.no_voice:
        from .audio import Recorder

        recorder = Recorder(args.mic or None)
        try:
            recorder.open()
        except Exception as error:
            log.error("no microphone (%s): NPCs won't hear you, only console AISay lines", error)
            recorder = None
    grabber = None
    if not args.no_vision:
        from .vision import FrameGrabber

        grabber = FrameGrabber()
    host, port = _server_address(args.server, 8765)
    relay = Relay(host, port, args.token, recorder, grabber)
    server = await asyncio.start_server(relay.on_game, "127.0.0.1", args.port, limit=MAX_LINE)
    log.info("relay: waiting for the game on 127.0.0.1:%s, companion at %s:%s", args.port, host, port)
    try:
        async with server:
            await server.serve_forever()
    finally:
        if recorder is not None:
            recorder.close()


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="fnvai relay",
                                     description="Connect this computer's game to a companion on another computer")
    parser.add_argument("--server", required=True, help="the companion's address, host[:port] (port 8765 if left out)")
    parser.add_argument("--token", required=True, help="the session token (server.token in the server's config.yaml)")
    parser.add_argument("--port", type=int, default=8765, help="where the game connects: Port in FNVAI.ini (8765)")
    parser.add_argument("--mic", default="", help="microphone: part of its name or its index (system default if left out)")
    parser.add_argument("--no-voice", action="store_true", help="don't record: talk with the console's AISay only")
    parser.add_argument("--no-vision", action="store_true", help="never send frames of the game")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("dxcam").setLevel(logging.ERROR)
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
