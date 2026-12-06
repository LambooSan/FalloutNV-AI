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
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import numpy as np

from .esm import FormIndex
from .remote import encode_wav
from .stress import Stresser, strip_marks
from .tts import OUTPUT_RATE, Voice
from .voices import VoiceLibrary

log = logging.getLogger(__name__)

RETRY_FIRST, RETRY_MOST = 5, 60  # seconds between attempts to reach a speech server that is down
LOADING = "still loading"        # Speech.error until the engine's first load is done
LOAD_WAIT = 90                   # how long an NPC line waits for an engine that is still loading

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


_SILENCE = 0.01       # samples quieter than this count as silence
_KEEP_SILENCE = 0.12  # seconds of it kept around the speech in each clip
_MARGIN = 1.15        # held speech must outlast the rest's synthesis by this much


_CLIP_SECONDS = 2.5   # a streamed reply goes to the player in clips about this long
_CUT_WINDOW = 0.6     # ...cut at the quietest moment of their last this-many seconds, not mid-word
_CUT_FRAME = int(0.02 * OUTPUT_RATE)


def _cut_quietly(audio: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(clip, rest): cut where the end of `audio` is quietest, between words if there is a gap."""
    window = int(_CUT_WINDOW * OUTPUT_RATE)
    start = max(len(audio) - window, 0)
    best, quietest = len(audio), np.inf
    for at in range(start, len(audio) - _CUT_FRAME + 1, _CUT_FRAME):
        level = float(np.abs(audio[at:at + _CUT_FRAME]).mean())
        if level < quietest:
            best, quietest = at + _CUT_FRAME // 2, level
    return audio[:best], audio[best:]


def _trim_start(audio: np.ndarray, rate: int = OUTPUT_RATE) -> np.ndarray:
    loud = np.flatnonzero(np.abs(audio) > _SILENCE)
    return audio[max(loud[0] - int(_KEEP_SILENCE * rate), 0):] if loud.size else audio


def _trim_end(audio: np.ndarray, rate: int = OUTPUT_RATE) -> np.ndarray:
    loud = np.flatnonzero(np.abs(audio) > _SILENCE)
    return audio[:loud[-1] + int(_KEEP_SILENCE * rate) + 1] if loud.size else audio


def trim_silence(audio: np.ndarray, rate: int = OUTPUT_RATE) -> np.ndarray:
    """Engines pad clips with silence (the QwenTTS adapter adds an ending pause): between two sentences of
    one reply it adds up to an odd gap."""
    loud = np.flatnonzero(np.abs(audio) > _SILENCE)
    if loud.size == 0:
        return audio
    keep = int(_KEEP_SILENCE * rate)
    return audio[max(loud[0] - keep, 0): loud[-1] + keep + 1]


class Pace:
    """How fast an engine works, learned as it goes: seconds of synthesis per second of speech, and
    seconds of speech per character of text."""

    def __init__(self):
        self.work: float | None = None
        self.per_char: float | None = None

    def learn(self, chars: int, work_seconds: float, speech_seconds: float) -> None:
        if chars <= 0 or speech_seconds <= 0:
            return
        work, per_char = work_seconds / speech_seconds, speech_seconds / chars
        self.work = work if self.work is None else (self.work + work) / 2
        self.per_char = per_char if self.per_char is None else (self.per_char + per_char) / 2

    def synthesis_seconds(self, chars: int) -> float:
        """How long synthesizing this much text will take; 0 until something was learned."""
        return (self.work or 0) * (self.per_char or 0) * chars


class Player:
    """Plays clips one after another on a background thread."""

    def __init__(self, device: str | int | None = None, volume: float = 1.0):
        self._device = device or None
        self._volume = volume
        self._queue: queue.Queue[tuple[int, np.ndarray, Callable | None]] = queue.Queue()
        self._generation = 0  # bumped by stop(); clips queued before it are dropped
        self._thread = threading.Thread(target=self._run, name="speech-player", daemon=True)
        self._thread.start()

    def play(self, audio: np.ndarray, generation: int, on_start: Callable[[float], None] | None = None,
             ref_id: int | None = None) -> None:
        """Queues a clip; `on_start(seconds)` is called (on the player thread) as it starts playing."""
        self._queue.put((generation, audio, on_start))

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def volume(self) -> float:
        return self._volume

    @volume.setter
    def volume(self, value: float) -> None:
        self._volume = value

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


class GamePlayer:
    """Hands clips to the game plugin, which plays them at the speaking NPC: positioned, fading with
    distance, at the game's voice volume, paused with the game. Clips go through a small ring of WAV
    files in the cache; the plugin reads each one the moment it's announced."""

    SLOTS = 32
    in_game = True  # the game starts the NPC's gestures itself when a clip starts

    def __init__(self, folder: Path | None, send: Callable[[dict], Awaitable[None]], volume: float = 1.0):
        """`folder` None: the game is on another computer (fnvai relay), so each clip travels in the
        message itself and the relay writes it where its plugin reads it."""
        self._folder = folder
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
        self._send = send
        self._volume = volume
        self._slot = 0
        self._generation = 0

    @property
    def generation(self) -> int:
        return self._generation

    def play(self, audio: np.ndarray, generation: int, on_start: Callable[[float], None] | None = None,
             ref_id: int | None = None) -> None:
        import soundfile as sf

        if generation != self._generation or ref_id is None:
            return
        message = {"type": "npc_audio", "ref_id": ref_id, "volume": self._volume}
        if self._folder is None:
            message["wav"] = encode_wav(audio, OUTPUT_RATE)
        else:
            path = self._folder / f"clip{self._slot % self.SLOTS:02d}.wav"
            self._slot += 1
            sf.write(path, np.clip(audio, -1, 1), OUTPUT_RATE, subtype="PCM_16")
            message["path"] = str(path)
        asyncio.get_running_loop().create_task(self._send(message))

    def stop(self) -> None:
        self._generation += 1
        asyncio.get_running_loop().create_task(self._send({"type": "npc_audio_stop"}))


class Speech:
    def __init__(self, engine, player: Player, in_game: bool = True, stress: Stresser | None = None,
                 stress_mark: str = "auto"):
        """`in_game`: play voices through the game plugin when it can, instead of `player`. `stress` marks
        Russian stress before synthesis, written as `stress_mark` ("auto": as the engine reads it)."""
        self._engine = engine
        self._stress = stress
        self._stress_mark = getattr(engine, "stress_mark", "none") if stress_mark == "auto" else stress_mark
        self._local = player
        self._player: Player | GamePlayer = player
        self._in_game = in_game
        self._library: VoiceLibrary | None = None
        self._library_dir: Path | None = None
        self.error: str | None = LOADING
        # Tells the game an NPC is talking (so it can look at the player and gesture).
        self._send: Callable[[dict], Awaitable[None]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pace = Pace()
        self._loading = asyncio.Lock()
        self._attempted = asyncio.Event()
        self._closed = False

    @property
    def engine(self):
        return self._engine

    @property
    def local_player(self) -> Player:
        """This computer's sound output (voices go to the game instead when it can play them)."""
        return self._local

    async def load(self) -> None:
        """Loads the engine. One that talks to a server (`remote`) keeps trying while the server is down,
        with growing pauses, until it answers or this Speech is closed."""
        delay = RETRY_FIRST
        while not self._closed:
            if await self._try_load():
                return
            if not getattr(self._engine, "remote", False):
                return
            log.warning("speech: trying the server again in %ds", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MOST)

    async def _try_load(self) -> bool:
        async with self._loading:
            if self.error is None:
                return True  # another attempt got there first
            try:
                await asyncio.to_thread(self._engine.load)
            except Exception as error:
                self.error = str(error)
                log.error("speech unavailable: %s", error)
                return False
            else:
                self.error = None
                return True
            finally:
                self._attempted.set()  # lines waiting for the first load go on, voiced or not

    def close(self) -> None:
        """This Speech is replaced (config.yaml saved): stop trying to reach its server."""
        self._closed = True

    async def take_over(self, old: "Speech") -> None:
        """This Speech got `old`'s engine (only how voices play changed): it is ready when that engine is,
        without loading it a second time."""
        if old.error == LOADING:
            await old._attempted.wait()
        self.error = old.error
        self._attempted.set()
        if self.error is not None and getattr(self._engine, "remote", False):
            await self.load()  # keep trying the server, as the old one would have

    def attach_library(self, data_dir: Path, cache_dir: Path) -> None:
        """The game's voice files, which voices are cloned from: in `data_dir` on this computer."""
        if self._library is None or self._library_dir != data_dir:
            self._library = VoiceLibrary(data_dir, cache_dir)
            self._library_dir = data_dir

    def player_for(self, send: Callable[[dict], Awaitable[None]], game_audio: bool, cache_dir: Path,
                   remote: bool = False) -> "Player | GamePlayer | None":
        """Where one game's NPC voices play: in that game when its plugin can, else this computer's sound
        output if the game is here. None: nowhere (a game elsewhere that can't play them)."""
        volume = getattr(self._local, "_volume", 1.0)
        if self._in_game and game_audio:
            return GamePlayer(None if remote else cache_dir / "speech", send, volume)
        return None if remote else self._local

    def attach_game(self, data_dir: Path, cache_dir: Path,
                    send: Callable[[dict], Awaitable[None]] | None = None, game_audio: bool = False) -> None:
        """`game_audio`: the plugin can play voices in the game itself."""
        self.attach_library(data_dir, cache_dir)
        self._send = send
        self._loop = asyncio.get_running_loop()
        if self._in_game and game_audio and send is not None:
            self._player = GamePlayer(cache_dir / "speech", send, getattr(self._local, "_volume", 1.0))
            log.info("NPC voices play in the game, positioned at the speaker")
        else:
            self._player = self._local
            log.info("NPC voices play through this computer's sound output%s",
                     "" if not self._in_game else " (the game plugin can't play audio)")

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

    @property
    def single_reference(self) -> bool:
        """Most engines clone from a few lines joined; Qwen3-TTS from one short line (and its words)."""
        return getattr(self._engine, "reference", "") == "single"

    def reference_for(self, voice: str, female: bool, library: VoiceLibrary | None = None) -> Path | None:
        """The clip `voice` is cloned from, cut from the game's lines the first time (blocking)."""
        library = library or self._library
        if library is None:
            raise RuntimeError("the game's voice files are not known yet")
        build = library.single if self.single_reference else library.reference
        reference = build(voice)
        if reference is None and voice != FALLBACK_VOICES[female]:
            log.info("voice %s has no usable lines in the game's files: %s stands in", voice, FALLBACK_VOICES[female])
            reference = build(FALLBACK_VOICES[female])
        return reference

    async def _reference(self, voice: str, female: bool) -> Path | None:
        return await asyncio.to_thread(self.reference_for, voice, female)

    def sample(self, voice: str, female: bool, text: str, language: str,
               library: VoiceLibrary | None = None) -> np.ndarray:
        """A test line in `voice` for the settings panel (blocking: call from a worker thread)."""
        if self.error is not None:
            raise RuntimeError(f"озвучка не готова: {self.error}")
        reference = self.reference_for(voice, female, library) if getattr(self._engine, "clones", True) else None
        if getattr(self._engine, "clones", True) and reference is None:
            raise RuntimeError(f"в файлах игры нет реплик голоса {voice}")
        text = self.stressed(text, language)
        chunks =[text.strip()] if getattr(self._engine, "whole_reply", False) else split_sentences(text)
        clips = [trim_silence(self._engine.synthesize(chunk, Voice(voice, female, reference), language))
                 for chunk in chunks if chunk]
        if not clips:
            raise ValueError("нечего произносить")
        gap = np.zeros(int(OUTPUT_RATE * 0.25), dtype=np.float32)
        return np.concatenate([part for clip in clips for part in (clip, gap)][:-1])

    def stressed(self, text: str, language: str) -> str:
        """`text` with Russian stress marked for the engine (blocking: the model may load on first use)."""
        if self._stress is None or self._stress_mark == "none":
            return strip_marks(text)  # the dialogue model's own marks, for an engine that doesn't read them
        try:
            marked = self._stress.apply(text, language, self._stress_mark)
        except Exception as error:
            log.warning("stress marks failed: %s", error)
            return strip_marks(text)
        if marked != text:
            log.info("voice reads: %s", marked)
        return marked

    def interrupt(self, player: "Player | GamePlayer | None" = None) -> None:
        """The player started talking: NPCs stop mid-sentence (in that player's game, `player`)."""
        (player or self._player).stop()

    async def say(self, npc: dict, text: str, language: str, index: FormIndex,
                  player: "Player | GamePlayer | None" = None) -> None:
        """`player`: where this game's voices play (player_for); this computer's game by default."""
        player = player or self._player
        if self.error == LOADING:
            # A model still loading (Qwen3-TTS takes half a minute): the line waits for it rather than being lost.
            log.info("voice: waiting for the speech engine to finish loading")
            try:
                await asyncio.wait_for(self._attempted.wait(), LOAD_WAIT)
            except asyncio.TimeoutError:
                pass
        elif self.error is not None and getattr(self._engine, "remote", False) and self._library is not None:
            await self._try_load()  # the server may be back: don't make the NPC wait for the next retry
        if not self.ready:
            log.warning("voice: %s says nothing: %s", npc.get("name"),
                        self.error or "the game's voice files are not known yet")
            return
        voice_type, female = self.voice_for(npc, index), bool(npc.get("female"))
        # Which voice each line goes out in: a voice that seems to jump is told apart from here, the model
        # (one voice type, one reference clip) or the input (another voice type, or the stand-in).
        known = index.get(npc.get("voice_key"))
        log.info("voice of %s: %s%s", npc.get("name"), voice_type,
                 "" if known and known.type == "VTYP" else
                 f" (stand-in: the game gave {'no voice' if not npc.get('voice_key') else npc.get('voice_key')})")
        reference = None
        if getattr(self._engine, "clones", True):
            reference = await self._reference(voice_type, female)
            if reference is None:
                log.warning("no voice for %s (%s)", npc.get("name"), voice_type)
                return
        voice = Voice(voice_type, female, reference)
        generation = player.generation
        text = await asyncio.to_thread(self.stressed, text, language)
        # In-game playback starts the NPC's gestures itself, exactly when the clip starts.
        on_start = None
        if "ref_id" in npc and not getattr(player, "in_game", False):
            on_start = self._speaking_callback(npc["ref_id"])
        def play(clips: list[np.ndarray]) -> None:
            for clip in clips:
                player.play(clip, generation, on_start, npc.get("ref_id"))

        if getattr(self._engine, "streams", False):
            await self._say_streamed(text, voice, language, generation, play, player)
            return
        # The first sentence plays while the next ones are synthesized. An engine slower than speech would
        # leave a silence mid-reply, so the start waits until the speech held covers the rest's synthesis.
        # Engines that find the voice anew on every call (Qwen3-TTS) get the whole reply at once: sentence
        # by sentence, an NPC could change voice mid-reply.
        chunks = [text.strip()] if getattr(self._engine, "whole_reply", False) else split_sentences(text)
        held: list[np.ndarray] = []
        playing = False

        for i, chunk in enumerate(chunks):
            if player.generation != generation:
                return  # interrupted: don't keep synthesizing
            try:
                started = time.perf_counter()
                audio = await asyncio.to_thread(self._engine.synthesize, chunk, voice, language)
                work = time.perf_counter() - started
            except Exception:
                log.exception("speech synthesis failed for %r", chunk)
                play(held)  # what is ready still gets said
                return
            audio = trim_silence(audio)
            log.info("voice: %.1fs for %.1fs of speech", work, len(audio) / OUTPUT_RATE)
            self._pace.learn(len(chunk), work, len(audio) / OUTPUT_RATE)
            if playing:
                play([audio])
                continue
            held.append(audio)
            rest = sum(len(c) for c in chunks[i + 1:])
            ahead = sum(len(a) for a in held) / OUTPUT_RATE
            if ahead >= self._pace.synthesis_seconds(rest) * _MARGIN:
                play(held)
                held, playing = [], True
            else:
                log.info("voice: holding %.1fs of speech until the rest is ready (synthesis at %.1fx speech time)",
                         ahead, self._pace.work)

    async def _say_streamed(self, text: str, voice: Voice, language: str, generation: int,
                            play: Callable[[list[np.ndarray]], None], player) -> None:
        """One generation for the whole reply (one voice throughout), played in clips of a few seconds as it
        comes. As with sentences, playing starts once the speech in hand outlasts what is left to make."""
        loop = asyncio.get_running_loop()
        pieces: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()
        _END = object()

        def produce() -> None:
            try:
                for piece in self._engine.stream(text, voice, language, stop):
                    loop.call_soon_threadsafe(pieces.put_nowait, piece)
            except Exception as error:
                loop.call_soon_threadsafe(pieces.put_nowait, error)
            finally:
                loop.call_soon_threadsafe(pieces.put_nowait, _END)

        started = time.perf_counter()
        producing = asyncio.ensure_future(asyncio.to_thread(produce))
        buffer = np.zeros(0, dtype=np.float32)
        held: list[np.ndarray] = []
        made = 0.0  # seconds of speech so far
        first, playing = True, False
        expected = (self._pace.per_char or 0) * len(text)  # seconds of speech this reply will be, roughly

        def ready_to_play() -> bool:
            if playing:
                return True
            if not expected or not made:
                return False  # nothing learned yet: say it whole
            rate = (time.perf_counter() - started) / made  # seconds of work per second of speech
            ahead = sum(len(c) for c in held) / OUTPUT_RATE
            return ahead >= max(expected - made, 0) * rate * _MARGIN

        try:
            while True:
                piece = await pieces.get()
                if piece is _END:
                    break
                if isinstance(piece, Exception):
                    log.error("speech synthesis failed for %r: %s", text, piece)
                    break
                if player.generation != generation:
                    stop.set()  # interrupted: the player started talking
                    return
                buffer = np.concatenate([buffer, piece])
                made += len(piece) / OUTPUT_RATE
                if len(buffer) < _CLIP_SECONDS * OUTPUT_RATE:
                    continue
                clip, buffer = _cut_quietly(buffer)
                if first:
                    clip, first = _trim_start(clip), False
                held.append(clip)
                if ready_to_play():
                    play(held)
                    held, playing = [], True
            if player.generation != generation:
                return
            if len(buffer):
                held.append(trim_silence(buffer) if first else _trim_end(buffer))
            play(held)
            work = time.perf_counter() - started
            if made:
                log.info("voice: %.1fs for %.1fs of speech, in one go", work, made)
                self._pace.learn(len(text), work, made)
        finally:
            stop.set()
            await producing
