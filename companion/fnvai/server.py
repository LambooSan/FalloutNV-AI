"""TCP server the game plugin connects to.

Wire format: newline-delimited JSON, one UTF-8 object per line, both ways.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from . import PROTOCOL_VERSION
from .actions import Actions
from .config import Config
from .conversation import build_scene, mentioned_in
from .dialogue import Dialogue
from .esm import FormIndex
from .language import detect_language
from .lore import parse_quest_states
from .model_loader import ModelLoader
from .speech import Speech
from .vision import Sight
from .voice import VoiceInput
from .web import Status

log = logging.getLogger(__name__)

CACHE_DIR = Path(__file__).resolve().parents[1] / "cache"

NOTICES = {
    "not_heard": {"ru": "Не расслышал, повторите", "en": "Didn't catch that"},
    "voice_unavailable": {"ru": "Голосовой ввод недоступен, см. окно компаньона",
                          "en": "Voice input unavailable, see the companion window"},
    "mute": {"ru": "{name} не умеет говорить", "en": "{name} can't talk"},
    "nobody": {"ru": "Рядом некому ответить", "en": "Nobody around to answer"},
    "player_lacks_caps": {"ru": "Не хватает крышек", "en": "Not enough caps"},
}

# What NPCs are told after the game carried out (or refused) their action.
_DEAL_DONE = {
    "sell": "Deal done: {player} paid {amount} caps and received {item} x{count}.",
    "give_item": "{player} received {item} x{count} from you.",
    "give_caps": "You handed {player} {amount} caps.",
    "take_caps": "{player} paid you {amount} caps.",
    "make_peace": "The fight is over: you and everyone around stopped attacking {player}.",
}
_DEAL_FAILED = {
    "player_lacks_caps": "The deal fell through: {player} doesn't have {amount} caps.",
    "npc_has_no_caps": "You found you have no caps to give.",
    "skipped": "That didn't happen, because the step before it fell through.",
}


class GameSession:
    """State for one connected game."""

    def __init__(self, config: Config, dialogue: Dialogue, voice: VoiceInput | None,
                 writer: asyncio.StreamWriter, speech: Speech | None = None, sight: Sight | None = None,
                 actions: Actions | None = None, loaders: list[ModelLoader] | None = None,
                 status: Status | None = None):
        self._loaders = loaders or []
        self._status = status
        self._config = config
        self._dialogue = dialogue
        self._voice = voice
        self._speech = speech
        self._sight = sight
        self._actions = actions
        self._looking: asyncio.Task | None = None  # vision started at push-to-talk, used by the reply
        # ref -> [(Choice, player name)] in the order sent; the plugin reports each one back in order
        self._pending_actions: dict[int, list[tuple]] = {}
        self._partner: tuple[int, float] | None = None  # (ref, time) of the last NPC the player talked to
        self._player_name = "Courier"
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self._push_to_talk: dict | None = None  # the ptt_start message while the key is held
        self.language = detect_language(None, config.language)

    async def send(self, message: dict) -> None:
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._writer.write(data)
            await self._writer.drain()

    async def handle(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "hello":
            await self._on_hello(message)
        elif kind == "game_loaded":
            self._dialogue.forget_all()
            if self._actions is not None:
                self._actions.forget_all()
            log.info("save loaded, player: %s", (message.get("player") or {}).get("name"))
        elif kind == "player_say":
            await self._on_player_say(message)
        elif kind == "ptt_start":
            await self._on_ptt_start(message)
        elif kind == "ptt_stop":
            await self._on_ptt_stop()
        elif kind == "action_result":
            await self._on_action_result(message)
        elif kind == "barter_done":
            self._on_barter_done(message)
        else:
            log.warning("unknown message type: %r", kind)

    async def notice(self, key: str, **values) -> None:
        texts = NOTICES[key]
        await self.send({"type": "notice", "text": texts.get(self.language, texts["en"]).format(**values)})

    async def _on_hello(self, message: dict) -> None:
        if message.get("protocol") != PROTOCOL_VERSION:
            log.warning("plugin speaks protocol %s, companion %s", message.get("protocol"), PROTOCOL_VERSION)
        probe = message.get("language_probe") or {}
        self.language = detect_language(probe, self._config.language)
        log.info("game connected: plugin v%s, language %s (probe %s)",
                 message.get("plugin_version"), self.language, probe)
        if self._status is not None:
            self._status.game_connected(message, self.language)

        lore = self._dialogue.lore
        data_dir = message.get("data_dir")
        if self._speech is not None and data_dir:
            self._speech.attach_game(Path(data_dir), CACHE_DIR, self.send, bool(message.get("audio")))
        if lore is not None and data_dir:
            encoding = f"cp{probe.get('code_page', 1252)}"
            try:
                lore.index = await asyncio.to_thread(FormIndex.build, Path(data_dir), encoding, CACHE_DIR)
                log.info("form index: %d forms from %s", len(lore.index), data_dir)
            except Exception:
                log.exception("could not index the game's master files; lore names stay in English")
                return
            # Ask the plugin to report progress of the quests that lore depends on.
            await self.send({"type": "watch_quests", "quests": lore.watched_quests()})

    async def _on_player_say(self, message: dict) -> None:
        await self._respond(message, (message.get("text") or "").strip())

    async def _on_ptt_start(self, message: dict) -> None:
        if self._speech is not None:
            self._speech.interrupt()  # NPCs stop talking when the player starts
        if self._voice is None or not self._voice.ready:
            log.warning("push-to-talk pressed but voice input is unavailable: %s",
                        self._voice.error if self._voice else "disabled in config")
            await self.notice("voice_unavailable")
            return
        self._push_to_talk = message
        self._voice.start()
        if self._sight is not None:
            # Grab the frame now, while the player looks at the scene, and describe it while they talk.
            self._looking = asyncio.create_task(self._sight.look(message))
        log.info("listening (talking to %s)", (message.get("npc") or {}).get("name"))

    async def _on_ptt_stop(self) -> None:
        message, self._push_to_talk = self._push_to_talk, None
        if message is None:
            return
        npc = message.get("npc") or {}
        lore = self._dialogue.lore
        words = lore.speech_vocabulary(npc, self.language) if lore else [npc.get("name") or ""]
        # People standing around are likely to be named ("Труди, ..."): prime their names too.
        words = [a.get("name") or "" for a in message.get("nearby") or []][:6] + words
        words = list(dict.fromkeys(w for w in words if w))
        hint = ", ".join(words) + "." if words else ""
        looking, self._looking = self._looking, None
        text = await self._voice.stop(self.language, hint=hint)
        if not text:
            if looking is not None:
                looking.cancel()
            await self.notice("not_heard")
            return
        await self.send({"type": "player_said", "request_id": message.get("request_id"), "text": text})
        await self._respond(message, text, looking)

    async def _what_is_seen(self, looking: asyncio.Task | None) -> str | None:
        if looking is None:
            return None
        try:
            return await asyncio.wait_for(looking, timeout=self._sight.wait_seconds)
        except asyncio.TimeoutError:
            log.info("vision took too long; answering without it")
            return None

    def _can_talk(self, actor: dict) -> bool:
        return not self._dialogue.context_for(actor).mute

    async def _respond(self, message: dict, text: str, looking: asyncio.Task | None = None) -> None:
        """Answers `text`; `message` carries npc (crosshair target, may be null), nearby, player, quests.
        `looking` is a vision task started at push-to-talk; typed lines start one here."""
        if not text:
            return
        if looking is None and self._sight is not None:
            looking = asyncio.create_task(self._sight.look(message))
        conversation = self._config.conversation
        partner = None
        if self._partner and time.monotonic() - self._partner[1] <= conversation.keep_partner_seconds:
            partner = self._partner[0]
        scene = build_scene(message, text, conversation, self._can_talk, partner)
        if scene.target is None:
            if looking is not None:
                looking.cancel()
            log.info("nobody to answer %r; nearby: %s", text, ", ".join(
                f"{a.get('name')} {a.get('distance')}u{' sees' if a.get('sees_player') else ''}"
                f"{' fighting' if a.get('in_combat') else ''}" for a in message.get("nearby") or []) or "none")
            crosshair = message.get("npc") or {}
            if crosshair.get("ref_id"):  # looking at a dog and nobody else around to answer
                await self.notice("mute", name=crosshair.get("name") or "?")
            else:
                await self.notice("nobody")
            return
        npc, player = scene.target, message.get("player")
        if self._actions is not None and self._actions.state(npc["ref_id"]):
            npc = {**npc, "with_player": self._actions.state(npc["ref_id"])}
        self._partner = (npc["ref_id"], time.monotonic())
        self._player_name = (player or {}).get("name") or self._player_name
        quests = parse_quest_states(message.get("quests"))
        log.info("player -> %s: %s (heard by %s)", npc.get("name"), text,
                 ", ".join(a.get("name") or "?" for a in scene.audience[1:]) or "nobody else")
        sight = await self._what_is_seen(looking)
        for loader in self._loaders:  # the server may have unloaded the model after idling
            await loader.ensure()
        try:
            answer = await self._dialogue.reply(npc, player, text, self.language, quests, scene.audience, sight)
        except Exception as error:  # the game must always get an answer
            log.exception("dialogue failed")
            await self.send({"type": "error", "request_id": message.get("request_id"), "text": str(error)})
            return
        # A fight is on if anyone around is in combat. "fighting_player" (their combat target is the player)
        # is more precise but the game doesn't always report it, so plain combat counts too.
        around = list({a["ref_id"]: a for a in [npc] + (message.get("nearby") or []) if a.get("ref_id")}.values())
        fighters = [a for a in around if a.get("fighting_player") or a.get("in_combat")]
        fight = bool(fighters)
        if fight:
            log.info("fight on: %s", ", ".join(
                f"{a.get('name')}{' (targets player)' if a.get('fighting_player') else ''}" for a in fighters))
        acting = asyncio.create_task(self._act(npc, player, fight))  # decided while the reply is voiced
        await self._deliver(message, npc, answer)
        await acting

        # Someone standing nearby who was just named may want to chime in.
        if not self._config.conversation.interjections:
            return
        candidates = scene.mentioned + [a for a in mentioned_in(answer, scene) if a not in scene.mentioned]
        for bystander in candidates[:1]:
            try:
                line = await self._dialogue.interject(bystander, player, self.language, quests, scene.audience, sight)
            except Exception:
                log.exception("interjection failed")
                return
            if line:
                await self._deliver(message, bystander, line)
            else:
                log.info("%s stays quiet", bystander.get("name"))

    async def _act(self, npc: dict, player: dict | None, fight: bool = False) -> None:
        if self._actions is None:
            return
        player_name = (player or {}).get("name") or "Courier"
        try:
            context = self._dialogue.context_for(npc)
            choices = await self._actions.decide(npc, context.merchant, context.goods, player_name,
                                                 self._dialogue.recent_lines(npc), fight)
        except Exception:
            log.exception("choosing an action failed")
            return
        if not choices:
            return
        log.info("%s does: %s", npc.get("name"), ", then ".join(c.describe() for c in choices))
        self._pending_actions.setdefault(npc["ref_id"], []).extend((c, player_name) for c in choices)
        await self.send({"type": "npc_actions", "ref_id": npc["ref_id"], "actions": [
            {"action": c.action, "item": c.item.key if c.item else None, "count": c.count, "amount": c.amount}
            for c in choices]})

    async def _on_action_result(self, message: dict) -> None:
        ref = message.get("ref_id")
        pending = self._pending_actions.get(ref)
        if not pending:
            return
        choice, player_name = pending.pop(0)
        values = {"player": player_name, "amount": choice.amount, "count": choice.count,
                  "item": choice.item.name if choice.item else ""}
        if message.get("ok"):
            template = _DEAL_DONE.get(choice.action)
        else:
            reason = message.get("reason") or "failed"
            log.info("%s could not %s: %s", ref, choice.describe(), reason)
            if reason in NOTICES:
                await self.notice(reason)
            template = _DEAL_FAILED.get(reason)
        if template:
            self._dialogue.note(ref, template.format(**values))

    def _on_barter_done(self, message: dict) -> None:
        """The game's barter menu closed: tell the merchant what the player bought or sold there."""
        ref = message.get("ref_id") or (self._partner[0] if self._partner else 0)
        if not ref:
            return
        change = int(message.get("caps_change") or 0)
        player = self._player_name
        if change < 0:
            note = f"{player} bought goods from you for {-change} caps."
        elif change > 0:
            note = f"{player} sold you goods for {change} caps."
        else:
            note = f"{player} looked through your wares but no caps changed hands."
        log.info("barter with %s: %s", ref, note)
        self._dialogue.note(ref, note)

    async def _deliver(self, message: dict, npc: dict, text: str) -> None:
        """Subtitles now, voice as it gets synthesized."""
        log.info("%s: %s", npc.get("name"), text)
        await self.send({
            "type": "npc_say",
            "request_id": message.get("request_id"),
            "ref_id": npc["ref_id"],
            "speaker": npc.get("name") or "?",
            "text": text,
        })
        if self._speech is not None:
            index = self._dialogue.lore.index if self._dialogue.lore else FormIndex()
            await self._speech.say(npc, text, self.language, index)


async def serve(config: Config, dialogue: Dialogue, voice: VoiceInput | None = None,
                speech: Speech | None = None, sight: Sight | None = None, actions: Actions | None = None,
                loaders: list[ModelLoader] | None = None, status: Status | None = None) -> None:
    sessions: set[GameSession] = set()

    async def reload_lore() -> str:
        lore = dialogue.lore
        if lore is None:
            return "lore is off"
        lore.reload()
        for session in sessions:  # quests the new lore depends on
            await session.send({"type": "watch_quests", "quests": lore.watched_quests()})
        return f"{len(lore._npcs)} NPC, {len(lore._regions)} регионов"

    if status is not None:
        loop = asyncio.get_running_loop()
        status.reload_lore = lambda: asyncio.run_coroutine_threadsafe(reload_lore(), loop).result(timeout=30)

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log.info("connection from %s", peer)
        session = GameSession(config, dialogue, voice, writer, speech, sight, actions, loaders, status)
        sessions.add(session)
        tasks: set[asyncio.Task] = set()
        try:
            while line := await reader.readline():
                try:
                    message = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    log.warning("bad line from game: %r", line[:200])
                    continue
                # Each message gets its own task so a slow model call never blocks the next line.
                task = asyncio.create_task(session.handle(message))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except ConnectionError:
            pass
        finally:
            for task in tasks:
                task.cancel()
            sessions.discard(session)
            if status is not None and not sessions:
                status.game_disconnected()
            writer.close()
            log.info("connection from %s closed", peer)

    server = await asyncio.start_server(on_connect, config.server.host, config.server.port)
    log.info("listening on %s:%s", config.server.host, config.server.port)
    # Models load in the background: text replies work while they warm up.
    for loader in loaders or []:
        asyncio.create_task(loader.ensure(force=True))
    if voice is not None:
        asyncio.create_task(voice.load())
    if speech is not None:
        asyncio.create_task(speech.load())
    async with server:
        await server.serve_forever()
