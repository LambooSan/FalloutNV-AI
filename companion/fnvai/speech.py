"""NPC speech: picks the voice, synthesizes sentence by sentence and plays it.

The first sentence starts playing while the next one is still being
synthesized, so the delay before an NPC starts talking is one sentence long,
not the whole reply. For now audio plays through the companion's sound output;
positional playback inside the game comes later.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import re
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

import numpy as np

from .esm import FormIndex
from .tts import OUTPUT_RATE
from .voices import VoiceLibrary

log = logging.getLogger(__name__)

# Voice types used when an NPC's own voice has no usable lines (or is unknown).
FALLBACK_VOICES = {True: "FemaleAdult01Default", False: "MaleAdult01Default"}

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def split_sentences(text: str, min_chars: int = 25) -> list[str]:
    """Sentence chunks for synthesis; very short sentences are merged into the next one
    (XTTS sounds odd on two-word inputs and each call has fixed overhead)."""
    chunks: list[str] = []
    pending = ""
    for sentence in _SENTENCE_END.split(text.strip()):
        pending = f"{pending} {sentence}".strip()
        if len(pending) >= min_chars:
            chunks.append(pending)
            pending = ""
    if pending:
        if chunks and len(pending) < min_chars:
            chunks[-1] = f"{chunks[-1]} {pending}"
        else:
            chunks.append(pending)
    return chunks


class Player:
    """Plays clips one after another on a background thread."""

    def __init__(self, device: str | int | None = None, volume: float = 1.0):
        self._device = device or None
        self._volume = volume
        self._queue: queue.Queue[tuple[int, np.ndarray, Callable | None]] = queue.Queue()
        self._generation = 0  # bumped by stop(); clips queued before it are dropped
        self._thread = threading.Thread(target=self._run, name="speech-player", daemon=True)
        self._thread.start()

    def play(self, audio: np.ndarray, generation: int, on_start: Callable[[float], None] | None = None) -> None:
        """Queues a clip; `on_start(seconds)` is called (on the player thread) as it starts playing."""
        self._queue.put((generation, audio, on_start))

    @property
    def generation(self) -> int:
        return self._generation

    def stop(self) -> None:
        """Cuts off whatever is playing and drops everything queued."""
        import sounddevice as sd

        self._generation += 1
        sd.stop()

    def _run(self) -> None:
        import sounddevice as sd

        while True:
            generation, audio, on_start = self._queue.get()
            if generation != self._generation:
                continue
            if on_start is not None:
                on_start(len(audio) / OUTPUT_RATE)
            sd.play(np.clip(audio * self._volume, -1, 1), OUTPUT_RATE, device=self._device)
            sd.wait()


class Speech:
    def __init__(self, engine, player: Player):
        self._engine = engine
        self._player = player
        self._library: VoiceLibrary | None = None
        self.error: str | None = "still loading"
        # Tells the game an NPC is talking (so it can look at the player and gesture).
        self._send: Callable[[dict], Awaitable[None]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    async def load(self) -> None:
        try:
            await asyncio.to_thread(self._engine.load)
            self.error = None
        except Exception as error:
            self.error = str(error)
            log.error("speech unavailable: %s", error)

    def attach_game(self, data_dir: Path, cache_dir: Path,
                    send: Callable[[dict], Awaitable[None]] | None = None) -> None:
        self._library = VoiceLibrary(data_dir, cache_dir)
        self._send = send
        self._loop = asyncio.get_running_loop()

    def _speaking_callback(self, ref_id: int) -> Callable[[float], None] | None:
        if self._send is None or self._loop is None:
            return None
        send, loop = self._send, self._loop

        def started(seconds: float) -> None:  # runs on the player thread
            message = {"type": "npc_speech", "ref_id": ref_id, "seconds": round(seconds, 2)}
            loop.call_soon_threadsafe(lambda: loop.create_task(send(message)))

        return started

    @property
    def ready(self) -> bool:
        return self.error is None and self._library is not None

    def voice_for(self, npc: dict, index: FormIndex) -> str:
        info = index.get(npc.get("voice_key"))
        return info.edid if info and info.type == "VTYP" else FALLBACK_VOICES[bool(npc.get("female"))]

    async def _reference(self, voice: str, female: bool) -> Path | None:
        reference = await asyncio.to_thread(self._library.reference, voice)
        if reference is None and voice != FALLBACK_VOICES[female]:
            reference = await asyncio.to_thread(self._library.reference, FALLBACK_VOICES[female])
        return reference

    def interrupt(self) -> None:
        """The player started talking: NPCs stop mid-sentence."""
        self._player.stop()

    async def say(self, npc: dict, text: str, language: str, index: FormIndex) -> None:
        if not self.ready:
            return
        voice = self.voice_for(npc, index)
        reference = await self._reference(voice, bool(npc.get("female")))
        if reference is None:
            log.warning("no voice for %s (%s)", npc.get("name"), voice)
            return
        generation = self._player.generation
        on_start = self._speaking_callback(npc["ref_id"]) if "ref_id" in npc else None
        for chunk in split_sentences(text):
            if self._player.generation != generation:
                return  # interrupted: don't keep synthesizing
            try:
                audio = await asyncio.to_thread(self._engine.synthesize, chunk, reference, language)
            except Exception:
                log.exception("speech synthesis failed for %r", chunk)
                return
            self._player.play(audio, generation, on_start)
