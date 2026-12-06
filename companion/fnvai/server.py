"""TCP server the game plugin connects to.

Wire format: newline-delimited JSON, one UTF-8 object per line, both ways.
"""

from __future__ import annotations

import asyncio
import json
import re
import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path

from . import PROTOCOL_VERSION, mood
from .config import load_config
from .actions import YOURSELF, Choice, carried_items
from .conversation import addressed_in, build_scene, hears
from .dialogue import PLAYER_REF, Surroundings
from .esm import FormIndex, form_key
from .initiative import ACTING, Initiative
from .language import detect_language
from .lines import LineBook
from .llm import describe_failure, log_failure
from .lore import CustomAction, parse_quest_states
from .npcs import Catalog
from .party import Chorus, Nearby, host_ref, run_shared, split_players, world_of
from .condition import FIRE_NEAR, travels_with_player
from .memory import QuestNews
from .quests import QuestBook, changes
from .remote import MAX_LINE, decode_image, decode_pcm, is_loopback, token_matches
from .rumors import game_hours
from .stress import strip_marks
from .runtime import Runtime
from .voice import Loudness

log = logging.getLogger(__name__)

CACHE_DIR = Path(__file__).resolve().parents[1] / "cache"

def _caps_ru(count: int) -> str:
    """"крышку", "крышки" or "крышек" after a number, as Russian wants it (the English text has none)."""
    if count % 10 == 1 and count % 100 != 11:
        return "крышку"
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return "крышки"
    return "крышек"


def in_party(actor: dict, following: set[int]) -> bool:
    """The player's teammates (Boone, ED-E) and whoever follows them: the player's company, not an audience
    that carries gossip back to town."""
    return bool(actor.get("teammate")) or actor.get("ref_id") in following


def outside_party(npc: dict, audience: list[dict], following: set[int]) -> list[dict]:
    """Who else heard `npc`'s exchange with the player and could tell others: not the player's party. None
    of them, and the talk was in private."""
    return [a for a in audience if a.get("ref_id") and a.get("ref_id") != npc.get("ref_id")
            and not in_party(a, following)]


# How a spoken line was said, when it stood out from the player's usual level (voice.Loudness). NPCs
# hear words, not volume, otherwise: the dialogue prompt tells them the player speaks normally.
# How a spoken line was said, written before it. The ordinary voice is said outright too: a rule in the
# system prompt alone didn't stop the model from hearing shouting in harsh words.
TONES = {"loud": "(raising their voice) ", "quiet": "(under their breath) ", "": "(said in an ordinary voice) "}

NOTICES = {
    "not_heard": {"ru": "Не расслышал, повторите", "en": "Didn't catch that"},
    "voice_unavailable": {"ru": "Голосовой ввод недоступен, см. окно компаньона",
                          "en": "Voice input unavailable, see the companion window"},
    "mute": {"ru": "{name} не умеет говорить", "en": "{name} can't talk"},
    "nobody": {"ru": "Рядом некому ответить", "en": "Nobody around to answer"},
    "busy": {"ru": "{name} занят разговором с {who}", "en": "{name} is talking with {who}"},
    "old_plugin": {"ru": "FNVAI: обновите FNVAI.dll (плагин {plugin}, компаньон {companion})",
                   "en": "FNVAI: update FNVAI.dll (plugin {plugin}, companion {companion})"},
    "old_companion": {"ru": "FNVAI: обновите компаньон (плагин {plugin}, компаньон {companion})",
                      "en": "FNVAI: update the companion (plugin {plugin}, companion {companion})"},
    "player_lacks_caps": {"ru": "Не хватает крышек", "en": "Not enough caps"},
    "npc_short_of_caps": {"ru": "{name} отдаёт только {count} {caps}: больше нет",
                          "en": "{name} hands over only {count} caps: that's all they have"},
    "player_lacks_item": {"ru": "У вас этого нет", "en": "You don't have that"},
    "player_wears_item": {"ru": "Это надето на вас: снимите, если хотите отдать",
                          "en": "You're wearing that: take it off to hand it over"},
}

# What NPCs are told after the game carried out (or refused) their action.
_DEAL_DONE = {
    "sell": "Deal done: {player} paid {amount} caps and received {item} x{count}.",
    "give_item": "{player} received {item} x{count} from you.",
    "give_caps": "You handed {player} {amount} caps.",
    "give_caps_short": "You promised {player} {promised} caps but had only {amount}: you handed over all you had.",
    "take_item": "{player} handed you {item} x{count}; you have it now.",
    "return_item": "You gave {player} back their {item} x{count}.",
    "eat_item": "You ate the {item}.",
    "drink_item": "You drank the {item}.",
    "treat": "You used your {item} on {target}.",
    "sleep": "You lay down to sleep.",
    "teach_bedroll": "You showed {player} how to make a bedroll: they have the recipe now and can make one at "
                     "a workbench.",
    "campfire": "You got a campfire going and sat down by it to rest; {player} can cook on it.",
    "lead": "You set off to lead {player} to {target}: you walk ahead, and wait if they fall behind.",
    "take_caps": "{player} paid you {amount} caps.",
    "make_peace": "The fight is over: you and everyone around stopped attacking {player}, and your people "
                  "no longer hold it against them.",
    "vouch": "You spoke well of {player}: your people think better of them now.",
    "forgive": "You put in a word: your people hold less against {player} now.",
    "denounce": "You told your people what {player} did: they think worse of them now.",
}
_CUSTOM_DONE = "{player} paid {amount} caps, and {count} x {drink} were poured and drunk."
_ROUND_MAX = 12  # drinkers in one round, the player included

_DEAL_FAILED = {
    "player_lacks_caps": "The deal fell through: {player} doesn't have {amount} caps.",
    "npc_has_no_caps": "You found you have no caps to give.",
    "player_lacks_item": "{player} didn't have {item} after all.",
    "player_wears_item": "{player} is wearing their {item}, so it stayed with them: nothing changed hands.",
    "npc_lacks_item": "You had no {item} to eat or drink.",
    "npc_lacks_return": "You no longer had {item} to give back.",
    "skipped": "That didn't happen, because the step before it fell through.",
    "no_reputation": "Your word carries no weight with any group here.",
    "no_such_place": "You couldn't lead {player} to {target} from here after all.",
    "already_known": "{player} already knew how to make it: nothing to teach.",
    "no_camping_esp": "You couldn't show {player} after all.",
    "indoors": "You can't make a campfire in here: it has to be outside.",
    "fire_burning": "A campfire already burns right here, so you didn't make another one.",
    "no_campfire": "You couldn't get a fire going after all.",
}


SLEEP_HOURS = 7.0    # a companion in bed gets up by themselves after this many game hours
RESTED_HOURS = 4.0   # sleeping this long heals them up
REST_STOP_HOURS = 2.0  # so does waiting this long at a rest stop
_PROMISE_HOURS = 1.0  # "keep it quiet" covers what this NPC alone heard this long before (this conversation)


# The player hands something over without naming it: "Забирай", "держи", "ваша порция подана".
_HANDING = re.compile(r"забира|держи|бери\b|берите|возьми|угоща|подан|аппетит|кушай|ешь\b|пей\b|выпей|\bна\b|"
                      r"\bhere\b|\btake it|\benjoy", re.IGNORECASE)


_MAX_AID_HINTS = 15  # Whisper's prompt is short: the people's names come first


def _aid_names(inventory: list | None) -> list[str]:
    """Short names of the food, drink and medicine in the player's inventory, for speech recognition."""
    names = [str(item.get("name") or "") for item in inventory or []
             if isinstance(item, dict) and item.get("kind") == "aid" and int(item.get("count") or 0) > 0]
    return [n for n in dict.fromkeys(names) if n and len(n) <= 24][:_MAX_AID_HINTS]


@dataclass(frozen=True)
class _Step:
    """One step the plugin was asked to take; it reports every one back, in order."""
    choice: object                  # the actions.Choice it is part of
    player: str
    done: str | None = None         # a lore action's "what everyone remembers"; None for built-in ones
    last: bool = True               # the last step of its action
    witnesses: tuple[int, ...] = ()  # who remembers a lore action that went through


def _custom_steps(choice, action: CustomAction, npc: dict, audience: list[dict],
                  player: str) -> list[tuple[dict, _Step]]:
    """A lore action as plugin steps: the player pays for every drink, then each drinker drinks."""
    drinkers = [PLAYER_REF]
    if action.everyone:
        drinkers += [a["ref_id"] for a in audience if a.get("ref_id")][:_ROUND_MAX - 1]
    drink = choice.item
    choice = replace(choice, count=len(drinkers), amount=drink.price * len(drinkers))
    witnesses = tuple(a["ref_id"] for a in audience if a.get("ref_id")) or (npc["ref_id"],)
    done = action.done or _CUSTOM_DONE
    steps = []
    if choice.amount:
        steps.append(({"action": "take_caps", "amount": choice.amount}, _Step(choice, player, done, False)))
    for i, target in enumerate(drinkers):
        steps.append(({"action": "consume", "target": target, "item": drink.key, "give": True, "idle": "drink"},
                      _Step(choice, player, done, i == len(drinkers) - 1, witnesses)))
    return steps


class GameSession:
    """State for one connected game."""

    def __init__(self, runtime: Runtime, writer: asyncio.StreamWriter, remote: bool = False):
        """`remote`: the connection comes from another computer (it must give the token)."""
        self._runtime = runtime  # the parts below are read from it: saving config.yaml may swap them
        self._probe: dict | None = None  # the game's language probe, from its hello
        self.coop: dict = {}  # New Vegas Co-op in this game: see _on_coop
        self.remote = remote
        # The game talks through fnvai relay: its microphone, window and speakers are on its computer, so
        # audio and frames come in the messages and voice clips go out in them (remote.py).
        self.relayed = False
        self._game_audio = False  # the plugin plays NPC voices in the game itself
        self._loudness = Loudness(runtime.config.voice.loud_db)  # this player's usual level
        self._voices: tuple | None = None  # (Speech, where this game's NPC voices play), see _voice_player
        self._near = Nearby()  # NPCs this game reported near its player lately, to hear others' talks
        self._warned_no_host = False
        self._generic: frozenset[str] = frozenset()  # names many NPCs share: "Житель Гудспрингс"
        self._quests_before = None  # the last quest report, to see what moved on with companions around
        self._looking: asyncio.Task | None = None  # vision started at push-to-talk, used by the reply
        # ref -> steps in the order sent; the plugin reports each one back in order
        self._pending_actions: dict[int, list[_Step]] = {}
        self._partner: tuple[int, float] | None = None  # (ref, time) of the last NPC the player talked to
        self._player_name = "Courier"
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self._push_to_talk: dict | None = None  # the ptt_start message while the key is held
        self._seen_alive: dict[int, str] = {}  # ref -> name of NPCs seen alive this session
        self._known_dead: set[int] = set()  # a game of its own; in co-op the world's set (_dead)
        self.protocol = 0  # the plugin's protocol version, from its hello
        self.camp: list[dict] | None = None  # campfires and bedrolls this game's plugin placed (its "camp")
        self._camp_sent: list[dict] | None = None  # a friend's game: the host's camp as last passed on to it
        self.character = ""  # this game's player character, if its word on the world counts (see _world)
        self._fights: set[int] = set()  # NPCs (host's ids) attacking this player, as last reported
        self._line_quests: dict[str, None] = {}  # quests NPCs' own lines depend on, watched (oldest first)
        self._initiative = Initiative(runtime.config.initiative)
        self._talking = 0  # replies and openings under way
        self._last_line = float("-inf")  # when someone last spoke or the player pressed push-to-talk
        self._looked_around = False  # the plugin sent a look_around (older plugins never do)
        self.language = detect_language(None, runtime.config.language)

    _config = property(lambda self: self._runtime.config)
    _dialogue = property(lambda self: self._runtime.dialogue)
    _voice = property(lambda self: self._runtime.voice)
    _speech = property(lambda self: self._runtime.speech)
    _sight = property(lambda self: self._runtime.sight)
    _actions = property(lambda self: self._runtime.actions)
    _loaders = property(lambda self: self._runtime.loaders)
    _status = property(lambda self: self._runtime.status)

    def reconfigure(self) -> None:
        """config.yaml was saved: the language setting and when NPCs speak up may have changed."""
        self.language = detect_language(self._probe, self._config.language)
        self._initiative.config = self._config.initiative
        self._loudness.threshold_db = self._config.voice.loud_db

    def _voice_player(self):
        """Where this game's NPC voices play; made anew when config.yaml brought another Speech."""
        speech = self._speech
        if speech is None:
            return None
        if self._voices is None or self._voices[0] is not speech:
            player = speech.player_for(self.send, self._game_audio, CACHE_DIR, remote=self.relayed)
            if player is None:
                log.warning("this game can't play NPC voices and is on another computer: subtitles only")
            self._voices = (speech, player)
        return self._voices[1]

    @property
    def authority(self) -> bool:
        """This game's word on the world counts (ARCHITECTURE.md): its own world, or the co-op host's.
        A friend's game mirrors the host's: what it reports of NPCs, quests and saves is only a copy."""
        return self.coop.get("role") != "friend"

    def _dead(self) -> set[int]:
        """NPCs known dead: this game's own, or in co-op the world's (one death, one notice, whoever saw it)."""
        world = self.world
        return self._runtime.dead.setdefault(world, set()) if world else self._known_dead

    MAX_LINE_QUESTS = 200  # quests watched for NPCs' own lines, the latest met

    def watch_list(self) -> list[dict]:
        """The quests the plugin reports on: what lore depends on, and what the lines of NPCs met lately
        depend on (lines.LineBook: the stage Barton Thorn's ambush is at)."""
        lore = self._dialogue.lore
        keys = [dict(k) for k in (lore.watched_quests() if lore is not None else [])]
        seen = {(k["mod"], k["id"]) for k in keys}
        for quest in self._line_quests:
            mod, _, local_id = quest.rpartition(":")
            if (mod, int(local_id, 16)) not in seen:
                keys.append({"mod": mod, "id": int(local_id, 16)})
        return keys

    async def _watch_line_quests(self, message: dict) -> None:
        """NPCs near enough to talk to: the quests their lines depend on are watched from now on, so their
        conditions can be checked by the time they are spoken to."""
        lore = self._dialogue.lore
        book = lore.line_book if lore is not None else None
        if book is None:
            return
        radius = self._config.conversation.hearing_radius
        new: list[str] = []
        for actor in [message.get("npc")] + list(message.get("nearby") or []):
            key = actor.get("base_key") if isinstance(actor, dict) else None
            if not key or not key.get("mod") or actor.get("distance", 0) > radius:
                continue
            for quest in sorted(book.quests_of(form_key(key["mod"], int(key["id"])))):
                if quest not in self._line_quests:
                    self._line_quests[quest] = None
                    new.append(quest)
        if not new:
            return
        while len(self._line_quests) > self.MAX_LINE_QUESTS:
            self._line_quests.pop(next(iter(self._line_quests)))
        log.info("watching %d more quests NPCs nearby speak by", len(new))
        await self.send({"type": "watch_quests", "quests": self.watch_list()})

    def _notice_fights(self, message: dict) -> None:
        """An NPC turning on this player, or leaving off, goes into their memory as it happens, between
        the lines said before and after. A small model reads its own history over a line in the prompt:
        after denying a setup three times, Barton Thorn kept denying it with his gun out, though the prompt
        said he was shooting. With "[You opened fire on them]" in his history, denying no longer fits."""
        player = message.get("player") or {}
        name = player.get("name") or self._player_name
        now: dict[tuple, dict] = {}
        for actor in [message.get("npc")] + list(message.get("nearby") or []):
            if isinstance(actor, dict) and actor.get("ref_id") and actor.get("kind") == "npc":
                now[(host_ref(actor) or actor["ref_id"])] = actor
        started = [a for key, a in now.items() if a.get("fighting_player") and key not in self._fights]
        ended = [a for key, a in now.items() if key in self._fights and not a.get("in_combat")]
        if not started and not ended:
            return
        self._dialogue._now(player, self.language)  # into the right world's memory
        for actor in started:
            self._fights.add(host_ref(actor) or actor["ref_id"])
            log.info("%s turned on %s", actor.get("name"), name)
            self._dialogue.note(actor["ref_id"], f"You attacked {name}: you drew your weapon on them and opened fire.")
        for actor in ended:
            self._fights.discard(host_ref(actor) or actor["ref_id"])
            log.info("%s's fight with %s is over", actor.get("name"), name)
            self._dialogue.note(actor["ref_id"], f"The fight with {name} is over: nobody is shooting now.")

    def _reconcile_escorts(self, message: dict) -> None:
        """Who follows, waits or sleeps is the game's to say (the plugin keeps them on those packages and in
        the save): its report on each actor ("escort") replaces what the companion thought."""
        if self._actions is None or not self.authority:
            return
        hours = game_hours(message.get("player") or {})
        for actor in [message.get("npc")] + list(message.get("nearby") or []):
            if not isinstance(actor, dict) or not actor.get("ref_id") or "escort" not in actor:
                continue  # an older plugin doesn't say: the companion's own idea stands
            ref, escort = host_ref(actor) or actor["ref_id"], actor["escort"]
            following, staying = ref in self._actions.following, ref in self._actions.staying
            if escort == "follow" and not following:
                self._actions.following.add(ref)
                self._actions.staying.discard(ref)
            elif escort in ("stay", "sleep") and not staying:
                self._actions.staying.add(ref)
                self._actions.following.discard(ref)
            elif escort is None and (following or staying) and not actor.get("in_combat"):
                self._actions.following.discard(ref)
                self._actions.staying.discard(ref)
            if escort == "sleep" and ref not in self._actions.asleep and hours is not None:
                self._actions.fell_asleep(ref, hours, (following, staying))

    @property
    def world(self) -> str | None:
        """The co-op session this game shares with other connected games; None: its own world."""
        return world_of(self.coop)

    def _floor_key(self, npc: dict) -> tuple:
        return (self.world or id(self), host_ref(npc) or npc.get("ref_id"))

    def _listeners(self, npc: dict) -> list[tuple["GameSession", int]]:
        """Other players' games where `npc` stands within earshot: (that game, the NPC's id there)."""
        world, ref = self.world, host_ref(npc)
        if world is None or ref is None:
            return []
        radius = self._config.conversation.hearing_radius
        found = []
        for other in list(self._runtime.sessions):
            if other is self or other.world != world:
                continue
            local = other._near.local(ref, radius)
            if local is not None:
                found.append((other, local))
        return found

    def _world(self, message: dict) -> None:
        """In co-op the world is the host's: NPCs keep one memory of everyone who spoke to them, filed under
        the host's *character* (as in the host's own single-player game, so memories carry over both ways),
        and a friend's loading a save rewinds nothing. "shared" tells the memory holds others' lines too.
        Co-op's own player names ("Player", a Steam name) only tell sessions apart, never name the world."""
        player = message.get("player")
        if not isinstance(player, dict):
            return
        if self.authority and player.get("name"):
            self.character = player["name"]  # whose world this game is: theirs, or the co-op host's
        if self.coop.get("role") not in ("host", "friend") or not self.coop.get("api"):
            return
        player["shared"] = True
        if self.coop.get("role") == "friend":
            player["world"] = self._host_character()

    def _host_character(self) -> str:
        """The host's character, as the host's game reports it here; else co-op's name for the host."""
        host = next((s for s in list(self._runtime.sessions) if s is not self and s.world == self.world
                     and s.coop.get("role") == "host" and s.character), None)
        if host is not None:
            return host.character
        return next((p.get("name") for p in self.coop.get("players") or [] if p.get("id") == 0), None) or "Courier"

    async def send(self, message: dict) -> None:
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._writer.write(data)
            await self._writer.drain()

    def _mark_generic(self, message: dict) -> None:
        """Flags actors with a generic name, so that naming their town or faction doesn't call them."""
        if not self._generic:
            return
        for actor in [message.get("npc")] + list(message.get("nearby") or []):
            if isinstance(actor, dict) and actor.get("name") in self._generic:
                actor["generic"] = True

    async def handle(self, message: dict) -> None:
        kind = message.get("type")
        player = message.get("player")
        if isinstance(player, dict) and isinstance(player.get("name"), str):
            player["name"] = player["name"].strip()  # a character named " Name" is Name, in lines and keys alike
        # Other co-op players' characters are people, not NPCs: out of the actors before anything reads them.
        split_players(message, self.coop, self._config.conversation.hearing_radius)
        self._world(message)
        self._reconcile_escorts(message)
        if kind != "game_loaded":
            self._notice_fights(message)
            await self._watch_line_quests(message)
        if kind == "game_loaded":
            self._near.forget()
            self._fights.clear()
            self._camp_sent = None  # a friend's game: its save has its own copies; the host's list goes again
        else:
            self._near.note(message)
        self._mark_generic(message)
        self._mark_awake(message)
        if kind != "game_loaded" and "quests" in message:
            self._watch_quests(message)
        if self._status is not None:
            self._status.saw(message)  # who is around, for the panel's Characters page
        if kind == "hello":
            await self._on_hello(message)
        elif kind == "game_loaded" and self.coop.get("role") == "friend":
            # The host's save, as co-op loads it for everyone: the host's game rewinds what needs it.
            self._seen_alive.clear()
            self._quests_before = None
            self._known_dead.clear()
            self._initiative.forget_all()
            log.info("save loaded in a friend's co-op game, player: %s", (message.get("player") or {}).get("name"))
        elif kind == "game_loaded":
            player = message.get("player") or {}
            self._dialogue.load_game(player)
            self._seen_alive.clear()
            self._quests_before = None  # this save's quests are its own starting point
            self._dead().clear()
            if self._actions is not None:
                self._actions.forget_all()
                # Who follows or waits in this save: the plugin keeps it in the save, and leads them.
                hours_now = game_hours(player)
                for escorted in message.get("escorted") or []:
                    ref = escorted.get("ref_id")
                    if ref:
                        (self._actions.staying if escorted.get("stay") else self._actions.following).add(ref)
                        if escorted.get("sleep") and hours_now is not None:
                            # Asleep in this save: they get up a night's sleep from now, and follow again.
                            self._actions.fell_asleep(ref, hours_now, (True, False))
            self._initiative.forget_all()
            hours = game_hours(player)
            if self._dialogue.rumors is not None and player.get("name") and hours is not None:
                self._dialogue.rumors.rewind(player["name"], hours)
            log.info("save loaded, player: %s", player.get("name"))
        elif kind == "player_say":
            await self._on_player_say(message)
        elif kind == "ptt_start":
            await self._on_ptt_start(message)
        elif kind == "ptt_stop":
            await self._on_ptt_stop(message)
        elif kind == "action_result":
            await self._on_action_result(message)
        elif kind == "barter_done":
            self._on_barter_done(message)
        elif kind == "exchange_done":
            self._on_exchange_done(message)
        elif kind == "lead_done":
            self._on_lead_done(message)
        elif kind == "camp":
            await self._on_camp(message)
        elif kind == "bedroll_laid":
            self._on_bedroll_laid(message)
        elif kind == "no_bedroll":
            self._on_no_bedroll(message)
        elif kind == "look_around":
            await self._on_look_around(message)
        elif kind == "coop":
            self._on_coop(message.get("state"))
        else:
            log.warning("unknown message type: %r", kind)

    def _on_coop(self, state) -> None:
        """New Vegas Co-op in this game, from the hello and whenever its session changes:
        {"loaded", "api", "role": "none" | "host" | "friend", "me", "players": [{"id", "name"}]}."""
        state = state if isinstance(state, dict) else {"loaded": bool(state)}
        before, self.coop = self.coop, state
        if not state.get("loaded") or state == before:
            return
        if not state.get("api"):
            if not before:
                log.warning("New Vegas Co-op is loaded without the API FNVAI needs (the official build, or an "
                            "older fork): in a session only the host should talk to NPCs, a friend's NPCs are "
                            "copies the host's game moves")
            return
        players = ", ".join(f"{p.get('name')} ({p.get('id')})" for p in state.get("players") or [])
        log.info("co-op: %s%s", state.get("role"), f", players: {players}" if players else "")

    async def notice(self, key: str, **values) -> None:
        texts = NOTICES[key]
        await self.send({"type": "notice", "text": texts.get(self.language, texts["en"]).format(**values)})

    async def _on_hello(self, message: dict) -> None:
        self.protocol = message.get("protocol") if isinstance(message.get("protocol"), int) else 0
        if self.protocol != PROTOCOL_VERSION:
            log.warning("plugin speaks protocol %s, companion %s: update the %s", self.protocol, PROTOCOL_VERSION,
                        "plugin (FNVAI.dll)" if self.protocol < PROTOCOL_VERSION else "companion")
            await self.notice("old_plugin" if self.protocol < PROTOCOL_VERSION else "old_companion",
                              plugin=self.protocol, companion=PROTOCOL_VERSION)
        probe = message.get("language_probe") or {}
        self._probe = probe
        self.language = detect_language(probe, self._config.language)
        log.info("game connected: plugin v%s, language %s (probe %s)",
                 message.get("plugin_version"), self.language, probe)
        self._on_coop(message.get("coop"))
        if self._status is not None:
            self._status.game_connected(message, self.language)

        lore = self._dialogue.lore
        self.relayed = bool(message.get("relay"))
        self._game_audio = bool(message.get("audio"))
        self._voices = None
        if self.relayed:
            log.info("this game talks through fnvai relay (%s): audio and frames come over the network",
                     "another computer" if self.remote else "this computer")
            # What the relay should send along: a frame at push-to-talk only if anyone will look at it.
            await self.send({"type": "relay_setup", "vision": self._sight is not None})
            # Its data_dir is on its own computer: voices and names come from a game folder here.
            data_dir = self._runtime.game_data_dir()
            if data_dir is None:
                log.warning("no game Data folder on this computer yet (server.data_dir in config.yaml, or a game "
                            "here connecting): NPCs stay silent and names in English until then")
            elif self._speech is not None:
                self._speech.attach_library(data_dir, CACHE_DIR)
            if lore is not None and len(lore.index):
                data_dir = None  # names and quests already read from the game here
        else:
            data_dir = message.get("data_dir")
            if data_dir:
                self._runtime.attach_game(Path(data_dir), self.send, self._game_audio)
        if lore is not None and data_dir:
            encoding = f"cp{probe.get('code_page', 1252)}"
            try:
                lore.index = await asyncio.to_thread(FormIndex.build, Path(data_dir), encoding, CACHE_DIR)
                log.info("form index: %d forms from %s", len(lore.index), data_dir)
            except Exception:
                log.exception("could not index the game's master files; lore names stay in English")
                return
            try:
                lore.quest_book = await asyncio.to_thread(QuestBook.build, Path(data_dir), encoding, CACHE_DIR)
                log.info("quest book: %d quests", len(lore.quest_book))
            except Exception:
                log.exception("could not read quests from the game's master files; NPCs won't know of them")
            try:
                lore.line_book = await asyncio.to_thread(LineBook.build, Path(data_dir), encoding, CACHE_DIR)
                log.info("NPCs' own lines from the game: %d", len(lore.line_book))
            except Exception:
                log.exception("could not read dialogue from the game's master files; NPCs won't quote themselves")
            try:
                catalog = await asyncio.to_thread(Catalog.build, Path(data_dir), encoding, CACHE_DIR, lore.index)
                self._generic = catalog.generic_names()
                log.info("generic NPC names: %d (called only by the whole name)", len(self._generic))
            except Exception:
                log.exception("could not read NPCs from the game's master files; a place in a line may call its residents")
            # Ask the plugin to report progress of the quests that lore depends on.
            await self.send({"type": "watch_quests", "quests": self.watch_list()})

    async def _on_player_say(self, message: dict) -> None:
        await self._respond(message, (message.get("text") or "").strip())

    async def _on_ptt_start(self, message: dict) -> None:
        self._last_line = time.monotonic()
        # The frame a relay captured: decoded now, not kept in the held message.
        frame = decode_image(message.pop("frame", None)) if self.relayed else None
        if self._speech is not None and (player := self._voice_player()) is not None:
            self._speech.interrupt(player)  # NPCs stop talking when the player starts
        # A relay records on its own computer: only Whisper is needed here.
        usable = self._voice is not None and (self._voice.ready if self.relayed else self._voice.mic_ready)
        if not usable:
            log.warning("push-to-talk pressed but voice input is unavailable: %s",
                        (self._voice.error or self._voice.mic_error) if self._voice else "disabled in config")
            await self.notice("voice_unavailable")
            return
        self._push_to_talk = message
        if not self.relayed:
            self._voice.start()
        if self._sight is not None and (frame is not None or not self.relayed):
            # Grab the frame now, while the player looks at the scene, and describe it while they talk.
            self._looking = asyncio.create_task(self._sight.look(message, frame))
        log.info("listening (talking to %s)", (message.get("npc") or {}).get("name"))

    async def _on_ptt_stop(self, stop: dict | None = None) -> None:
        message, self._push_to_talk = self._push_to_talk, None
        if message is None:
            return
        audio = None
        if self.relayed:
            audio = decode_pcm((stop or {}).get("audio"))
            if audio is None:
                log.warning("push-to-talk from the relay came without audio")
        npc = message.get("npc") or {}
        lore = self._dialogue.lore
        words = lore.speech_vocabulary(npc, self.language) if lore else [npc.get("name") or ""]
        # People standing around are likely to be named ("Труди, ..."): prime their names too.
        words = [a.get("name") or "" for a in message.get("nearby") or []][:6] + words
        # And the food, drink and medicine the player carries, likely handed over: "ИРП" heard as "РП"
        # found no ration, and the NPC took whatever another word looked like.
        words += _aid_names(message.get("inventory"))
        words = list(dict.fromkeys(w for w in words if w))
        hint = ", ".join(words) + "." if words else ""
        looking, self._looking = self._looking, None
        if self.relayed:
            text, tone = await self._voice.hear(audio, self.language, hint, self._loudness) \
                if audio is not None else ("", "")
        else:
            text = await self._voice.stop(self.language, hint=hint)
            tone = self._voice.tone
        if not text:
            if looking is not None:
                looking.cancel()
            await self.notice("not_heard")
            return
        await self.send({"type": "player_said", "request_id": message.get("request_id"), "text": text})
        await self._respond(message, TONES.get(tone, TONES[""]) + text, looking)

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

    def _notice_deaths(self, message: dict) -> list[str]:
        """Someone seen alive earlier this session now lies dead nearby: everyone around learns of it
        (it stays in their memory after the body is gone), and word spreads. Returns their names."""
        living = [a for a in [message.get("npc") or {}] + (message.get("nearby") or []) if a.get("ref_id")]
        for actor in living:
            if actor.get("kind") == "npc" and actor.get("name"):
                self._seen_alive[actor["ref_id"]] = actor["name"]
            if host_ref(actor) in self._dead():  # got back up (resurrected, or only knocked out)
                self._dead().discard(host_ref(actor))
                name = actor.get("name") or "?"
                log.info("%s is alive again", name)
                if self._dialogue.rumors is not None:
                    self._dialogue.rumors.revived((message.get("player") or {}).get("name") or self._player_name,
                                                  name)
                self._dialogue.note_all([a["ref_id"] for a in living if a["ref_id"] != actor["ref_id"]],
                                        f"{name} is alive after all: they got back up and stand here.")
        fresh = [b for b in message.get("bodies") or []
                 if b.get("ref_id") in self._seen_alive and host_ref(b) not in self._dead()]
        player = message.get("player") or {}
        hours = game_hours(player)
        if self._dialogue.rumors is not None and hours is not None:
            for body in fresh:  # the dead tell no tales: not about this fight, nor anything they saw before
                self._dialogue.rumors.witness_died(body["ref_id"], hours)
        following = self._actions.following if self._actions is not None else set()
        witnesses = [a for a in living if not in_party(a, following)]
        for body in fresh:
            self._dead().add(host_ref(body))
            name = self._seen_alive[body["ref_id"]]
            log.info("%s is dead", name)
            self._dialogue.note_all([a["ref_id"] for a in living], f"{name} was killed here.")
            if self._dialogue.rumors is not None and hours is not None and living:
                regions = self._dialogue.context_for(living[0]).regions
                place = ((living[0].get("location") or {}).get("cell") or "").strip()
                self._dialogue.rumors.add_death(player.get("name") or self._player_name, name, hours, witnesses,
                                                regions, place, at=living[0])
        return [self._seen_alive[b["ref_id"]] for b in fresh]

    async def _respond(self, message: dict, text: str, looking: asyncio.Task | None = None) -> None:
        """Answers `text`; `message` carries npc (crosshair target, may be null), nearby, player, quests.
        `looking` is a vision task started at push-to-talk; typed lines start one here."""
        if not text:
            return
        self._talking += 1
        try:
            await self._answer(message, text, looking)
        finally:
            self._talking -= 1
            self._last_line = time.monotonic()

    async def _answer(self, message: dict, text: str, looking: asyncio.Task | None) -> None:
        if looking is None and self._sight is not None and not self.relayed:  # a relay's window isn't here
            looking = asyncio.create_task(self._sight.look(message))
        self._notice_deaths(message)
        around = Surroundings.of(message)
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
        key = host_ref(npc) or npc["ref_id"]  # the companion's notes on an NPC go by the host's id
        # An older plugin doesn't report "escort" (_reconcile_escorts): guessed from the package they run.
        guess = self._actions is not None and self.authority and "escort" not in npc
        if guess and npc.get("follows_player") and key not in self._actions.following:
            log.info("%s follows the player in the game: counted as following", npc.get("name"))
            self._actions.following.add(key)
            self._actions.staying.discard(key)
        elif (guess and "follows_player" in npc and not npc["follows_player"]
              and not npc.get("in_combat") and key in self._actions.following):
            # Another mod's package took them away (the plugin gives ours back only to those it was told
            # to lead): not following any more, so asking them along again works.
            log.info("%s no longer follows the player in the game: counted as not following", npc.get("name"))
            self._actions.following.discard(key)
        if self._actions is not None and self._actions.state(key):
            npc = {**npc, "with_player": self._actions.state(key)}
        self._partner = (npc["ref_id"], time.monotonic())
        self._player_name = (player or {}).get("name") or self._player_name
        quests = parse_quest_states(message.get("quests"))
        log.info("player -> %s: %s (heard by %s)", npc.get("name"), text,
                 ", ".join(a.get("name") or "?" for a in scene.audience[1:]) or "nobody else")
        if npc.get("sleeping"):  # spoken to in bed: they wake up and get to their feet while answering
            log.info("%s wakes up", npc.get("name"))
            await self.send({"type": "npc_wake", "ref_id": npc["ref_id"]})
        if self.world is None:  # a game of its own: nobody else to wait for
            await self._answer_on_the_floor(message, text, looking, npc, player, scene, quests, around)
            return
        # Co-op: another player talking with them first, this line waits its turn.
        floor, key = self._runtime.floor, self._floor_key(npc)
        busy_with = floor.holder(key)
        if not await floor.take(key, self._player_name):
            log.info("%s is still talking with %s: %s's line dropped", npc.get("name"), floor.holder(key),
                     self._player_name)
            if looking is not None:
                looking.cancel()
            await self.notice("busy", name=npc.get("name") or "?", who=floor.holder(key) or "?")
            return
        if busy_with:
            log.info("%s was talking with %s; now %s's turn", npc.get("name"), busy_with, self._player_name)
        try:
            await self._answer_on_the_floor(message, text, looking, npc, player, scene, quests, around)
        finally:
            floor.give_back(key)

    async def _answer_on_the_floor(self, message: dict, text: str, looking, npc: dict, player, scene,
                                   quests, around) -> None:
        sight = await self._what_is_seen(looking)
        for loader in self._loaders:  # the server may have unloaded the model after idling
            await loader.ensure()
        try:
            answer = await self._dialogue.reply(npc, player, text, self.language, quests, scene.audience, sight,
                                                around)
        except Exception as error:  # the game must always get an answer
            log_failure(log, "dialogue failed", error)
            await self.send({"type": "error", "request_id": message.get("request_id"),
                             "text": describe_failure(error) or str(error)})
            return
        # A fight is on if anyone around is in combat. "fighting_player" (their combat target is the player)
        # is more precise but the game doesn't always report it, so plain combat counts too.
        everyone = list({a["ref_id"]: a for a in [npc] + (message.get("nearby") or []) if a.get("ref_id")}.values())
        fighters = [a for a in everyone if a.get("fighting_player") or a.get("in_combat")]
        fight = bool(fighters)
        if fight:
            log.info("fight on: %s", ", ".join(
                f"{a.get('name')}{' (targets player)' if a.get('fighting_player') else ''}"
                f" [procedure {a.get('ai_procedure')}, health {a.get('health')}]" for a in fighters))
        if mood.fear(npc):
            log.info("%s is %s", npc.get("name"), mood.fear(npc))
        attackers = [a.get("name") for a in fighters if a.get("fighting_player") and a["ref_id"] != npc["ref_id"]]
        acting = asyncio.create_task(self._act(npc, player, fight, scene.audience,  # decided while voiced
                                               message.get("inventory"), attackers,
                                               self._within_reach(npc, message),
                                               places=self._places_for(npc, message)))
        await self._deliver(message, npc, answer)
        await acting

        # Someone standing nearby who was just named may want to chime in, and whoever they speak to
        # (by name, or "мама" to their mother) may answer back, for a few turns.
        if not self._config.conversation.interjections:
            return
        audience = [a for a in scene.audience if not a.get("sleeping") or a is npc]
        speaker, line, by = npc, answer, None
        candidates = scene.mentioned + [a for a in self._addressed(answer, audience, npc) if a not in scene.mentioned]
        for _ in range(self._config.conversation.npc_exchanges):
            bystander = next((a for a in candidates if a["ref_id"] != speaker["ref_id"]), None)
            if bystander is None:
                return
            by = speaker if speaker is not npc or bystander not in scene.mentioned else None
            try:
                said = await self._dialogue.interject(bystander, player, self.language, quests, audience,
                                                      sight, around, by=by)
            except Exception as error:
                log_failure(log, "interjection failed", error)
                return
            if not said:
                log.info("%s stays quiet", bystander.get("name"))
                return
            await self._deliver(message, bystander, said)
            speaker, line = bystander, said
            candidates = self._addressed(line, audience, speaker)

    def _within_reach(self, npc: dict, message: dict) -> list[dict]:
        """Whom a companion could patch up besides the player and themselves: whoever stands close by and
        isn't fighting, animals too ("подлечи Шайен"), the closest first."""
        everyone = [a for a in message.get("nearby") or [] if a.get("ref_id")]
        names = [a.get("name") for a in everyone]
        return [a for a in everyone if a["ref_id"] != npc["ref_id"] and a.get("name")
                and names.count(a.get("name")) == 1 and not a.get("in_combat")
                and a.get("distance", 1e9) <= self._config.conversation.talk_radius][:6]

    def _addressed(self, line: str, audience: list[dict], speaker: dict) -> list[dict]:
        """Who among `audience` `speaker`'s line speaks to or about: by name, or as family."""
        return addressed_in(strip_marks(line), audience, speaker, self._dialogue.kin(speaker, audience))

    async def _act(self, npc: dict, player: dict | None, fight: bool = False,
                   audience: list[dict] | None = None, inventory: list | None = None,
                   attackers: list[str] | None = None, around_me: list[dict] | None = None,
                   only: set[str] | None = None, places: dict[str, int] | None = None) -> None:
        """`audience`: who heard the exchange (npc first); they are the witnesses of any rumour.
        `inventory`: what the player carries (from the plugin), for things handed over.
        `attackers`: names of others around who are fighting the player. `around_me`: others close by
        a companion could patch up."""
        if self._actions is None:
            return
        player_name = (player or {}).get("name") or "Courier"
        party = self._actions.following if self._actions is not None else set()
        outsiders = outside_party(npc, audience or [npc], party)
        alone = not outsiders  # only this NPC heard it
        try:
            context = self._dialogue.context_for(npc)
            decision = await self._actions.decide(npc, context.merchant, context.goods, player_name,
                                                  self._dialogue.recent_lines(npc), fight, context.actions,
                                                  self._carried(inventory, npc, player_name),
                                                  attackers, alone, (player or {}).get("female"),
                                                  [a["name"] for a in around_me or []], only, list(places or {}),
                                                  self._campfire_possible(player),
                                                  self._teachable(context, player))
        except Exception as error:
            log_failure(log, "choosing an action failed", error)
            return
        patients = {YOURSELF: npc["ref_id"], **{a["name"]: a["ref_id"] for a in around_me or []}}
        hours = game_hours(player)
        if decision.secret in ("kept", "kept_all") and self._dialogue.rumors is not None and hours is not None:
            # "Don't tell anyone" - "I won't": the promise covers what was said a line or two before it too.
            self._dialogue.rumors.hush(player_name, npc["ref_id"], hours,
                                       None if decision.secret == "kept_all" else _PROMISE_HOURS)
        if decision.rumor and self._dialogue.rumors is not None and hours is not None:
            if in_party(npc, party) and alone:
                log.info("no rumour: only %s heard it, and they travel with %s", npc.get("name"), player_name)
            else:
                self._dialogue.rumors.add(player_name, decision.rumor, hours, [npc] + outsiders, context.regions,
                                          secret=decision.secret)
        choices = decision.choices
        if not choices:
            return
        log.info("%s does: %s", npc.get("name"), ", then ".join(c.describe() for c in choices))
        own = {a.id: a for a in context.actions}
        steps: list[tuple[dict, _Step]] = []
        ref = npc["ref_id"]
        key = host_ref(npc) or ref  # their sleep and rests are noted by the host's id (ARCHITECTURE.md)
        if hours is not None and self._actions is not None:
            for c in choices:
                rested = False
                if c.action == "sleep":
                    self._actions.fell_asleep(key, hours)
                    self._actions.resting.pop(key, None)
                    self._actions.by_fire.pop(key, None)  # a night's sleep counts from waking, not the fire
                elif c.action in ("follow", "lead", "stay", "stop", "attack") and key in self._actions.asleep:
                    rested = self._actions.woke_up(key, hours) >= RESTED_HOURS  # woken and told what to do
                elif c.action in ("follow", "lead", "stop", "attack") and key in self._actions.resting:
                    rested = hours - self._actions.resting.pop(key) >= REST_STOP_HOURS  # end of a rest stop
                if c.action in ("follow", "lead", "stop", "attack"):
                    self._actions.left_fire(key, hours)
                if c.action in ("stay", "campfire"):
                    self._actions.resting[key] = hours
                    if c.action == "campfire" or self._fire_near(player):
                        self._actions.by_fire[key] = hours
                if rested:
                    steps.append(({"action": "rest_up"}, _Step(Choice("rest_up"), player_name)))
        for c in choices:
            if c.action in own:
                steps += _custom_steps(c, own[c.action], npc, audience or [npc], player_name)
            elif c.action in ("eat_item", "drink_item"):
                steps.append(({"action": "consume", "target": npc["ref_id"], "item": c.item.key,
                               "idle": "eat" if c.action == "eat_item" else "drink"}, _Step(c, player_name)))
            elif c.action == "lead":
                steps.append(({"action": "lead", "place_ref": (places or {}).get(c.target, 0), "place": c.target},
                              _Step(c, player_name)))
            elif c.action == "treat":
                # From the companion's own pack, used up with its usual effect on whoever it was meant for.
                target = patients.get(c.target, PLAYER_REF) if c.target else PLAYER_REF
                steps.append(({"action": "consume", "target": target, "item": c.item.key, "from_npc": True},
                              _Step(c, player_name)))
            else:
                steps.append(({"action": c.action, "item": c.item.key if c.item else None, "count": c.count,
                               "amount": c.amount}, _Step(c, player_name)))
        self._pending_actions.setdefault(npc["ref_id"], []).extend(step for _, step in steps)
        host = self._host_session()
        if host is None:
            await self.send({"type": "npc_actions", "ref_id": npc["ref_id"], "actions": [m for m, _ in steps]})
            return
        await self._act_in_both_games(host, npc, [m for m, _ in steps])

    def _host_session(self) -> "GameSession | None":
        """In a friend's co-op game: the host's game, connected here too, where the NPCs really live."""
        if self.coop.get("role") != "friend" or self.world is None:
            return None
        host = next((s for s in list(self._runtime.sessions)
                     if s is not self and s.world == self.world and s.coop.get("role") == "host"), None)
        if host is not None and min(host.protocol, self.protocol) < 2:
            if not self._warned_no_host:
                log.warning("co-op: the host's or %s's FNVAI.dll is older than protocol 2: what NPCs do for %s "
                            "happens in their game only", self._player_name, self._player_name)
            self._warned_no_host = True
            return None
        if host is None and not self._warned_no_host:
            self._warned_no_host = True
            log.warning("co-op: the host's game isn't connected to this companion, so what NPCs do for %s happens "
                        "in their game only, and the host's game may undo it", self._player_name)
        return host

    async def _act_in_both_games(self, host: "GameSession", npc: dict, actions: list[dict]) -> None:
        """A friend's NPC: each step runs in the host's game, the friend's, or half in each (party.py), in
        order, stopping at the first that fails; the NPC hears how it went as in one game."""
        errands, ref, there = self._runtime.errands, npc["ref_id"], host_ref(npc) or npc["ref_id"]
        me = self.coop.get("me", 0)

        def in_hosts_game(action: dict):
            return errands.run(host, there, action)

        def in_friends_game(action: dict):
            return errands.run(self, ref, action)

        ok = True
        for action in actions:
            if ok:
                result = await run_shared(action, in_hosts_game, in_friends_game, me, self._near.host_of)
                log.info("%s for %s: %s %s%s", npc.get("name"), self._player_name, action.get("action"),
                         "done" if result.get("ok") else "failed", "" if result.get("ok") else f" ({result.get('reason')})")
            else:
                result = {"ok": False, "reason": "skipped"}
            ok = bool(result.get("ok"))
            await self._on_action_result({"ref_id": ref, "action": action.get("action"), "ok": ok,
                                          "reason": result.get("reason") or "",
                                          **({"count": result["count"]} if "count" in result else {})})

    def _carried(self, inventory: list | None, npc: dict, player_name: str) -> list:
        """What of the player's the NPC may take: named in the player's last lines. "Забирай" names nothing:
        then whatever was talked of a little earlier, the NPC's own "давай тогда вермишель" too."""
        found = carried_items(inventory, self._offered(npc, player_name))
        if found:
            return found
        lines = self._dialogue.recent_lines(npc, 8)
        mine = [line[len(player_name) + 2:] for line in lines if line.startswith(player_name + ": ")]
        if not mine or not _HANDING.search(mine[-1]):
            return []
        # The latest line that names something: of a list offered earlier, the one the NPC picked.
        name = npc.get("name") or ""
        for line in reversed(lines[-6:]):
            for speaker in (player_name, name):
                if speaker and line.startswith(speaker + ": "):
                    found = carried_items(inventory, line[len(speaker) + 2:])
                    if found:
                        return found
        return []

    def _offered(self, npc: dict, player_name: str) -> str:
        """The player's last two lines to this NPC: where they name what they hand over ("Держи ИРП").
        Not the NPC's words ("ты мастер угощать" is no "Замочный мастер"), nor notes of what was handed
        over already."""
        said = [line[len(player_name) + 2:] for line in self._dialogue.recent_lines(npc, 8)
                if line.startswith(player_name + ": ")]
        return " ".join(said[-2:])

    async def _on_action_result(self, message: dict) -> None:
        if "step_id" in message:  # one a co-op step waits for (_act_in_both_games), maybe a friend's
            self._runtime.errands.answer(message)
            return
        ref = message.get("ref_id")
        pending = self._pending_actions.get(ref)
        if not pending:
            return
        step = pending.pop(0)
        choice = step.choice
        values = {"player": step.player, "amount": choice.amount, "count": choice.count,
                  "item": choice.item.name if choice.item else "", "drink": choice.item.name if choice.item else "",
                  "target": "yourself" if choice.target == YOURSELF else choice.target or step.player}
        if message.get("ok"):
            if step.done is not None:  # a lore action: everyone around remembers it once it is all done
                if step.last:
                    log.info("%s: %s went through", ref, choice.describe())
                    self._dialogue.note_all(step.witnesses, step.done.format(**values))
                return
            template = _DEAL_DONE.get(choice.action)
            given = message.get("count")
            if choice.action == "give_caps" and isinstance(given, int) and 0 < given < choice.amount:
                # They promised more than they carry: the game handed over what they had, and so they know.
                values.update(promised=choice.amount, amount=given)
                template = _DEAL_DONE["give_caps_short"]
                log.info("%s promised %d caps but had only %d", ref, choice.amount, given)
                await self.notice("npc_short_of_caps", name=self._seen_alive.get(ref, "?"), count=given,
                                  caps=_caps_ru(given))
            if self._actions is not None and choice.item is not None:
                if choice.action == "take_item":
                    self._actions.handed(ref, choice.item.name, choice.item.key, choice.count, choice.item.kind)
                elif choice.action == "return_item":
                    self._actions.returned(ref, choice.item.name, choice.count)
        else:
            reason = message.get("reason") or "failed"
            if step.done is not None and reason == "skipped":
                return  # the step that failed already said why
            log.info("%s could not %s: %s", ref, choice.describe(), reason)
            if self._actions is not None:
                self._actions.failed(ref, choice.action)
            if reason in NOTICES:
                await self.notice(reason)
            template = _DEAL_FAILED.get(reason)
        if template:
            self._dialogue.note(ref, template.format(**values))

    async def _on_camp(self, message: dict) -> None:
        """The campfires and bedrolls this game's plugin placed. In co-op the host's are passed on to the
        friends' games, whose plugins put copies of them in the same spots (ARCHITECTURE.md)."""
        self.camp = [o for o in message.get("objects") or [] if isinstance(o, dict)]
        if self.coop.get("role") != "host" or self.world is None:
            return
        for session in list(self._runtime.sessions):
            if session is not self and session.world == self.world and session.coop.get("role") == "friend":
                await session._sync_camp()

    async def _sync_camp(self) -> None:
        """A friend's game gets the host's camp, when it has changed since it last got it."""
        if self.coop.get("role") != "friend" or self.world is None:
            return
        host = next((s for s in list(self._runtime.sessions)
                     if s is not self and s.world == self.world and s.coop.get("role") == "host"), None)
        if host is None or host.camp is None or host.camp == self._camp_sent:
            return
        self._camp_sent = host.camp
        log.info("co-op: %d campfire(s) and bedroll(s) of the host's passed on to %s's game", len(host.camp),
                 self._player_name)
        await self.send({"type": "camp_sync", "objects": host.camp})

    def _on_bedroll_laid(self, message: dict) -> None:
        """Told to sleep where no bed was, an NPC rolled out a bedroll on the ground and lay down on it."""
        ref = message.get("ref_id")
        if not ref:
            return
        log.info("%s found no bed: sleeps on a bedroll", self._seen_alive.get(ref, ref))
        whose = f"{self._player_name}'s bedroll (you have none of your own)" if message.get("players") else "your bedroll"
        self._dialogue.note(ref, f"There was no bed here, so you rolled out {whose} on the ground and lay down "
                                 "on it.")

    def _on_no_bedroll(self, message: dict) -> None:
        """Told to sleep with no bed around and no bedroll to roll out: the NPC sat down to rest instead."""
        ref = message.get("ref_id")
        if not ref:
            return
        log.info("%s found no bed and has no bedroll: rests sitting", self._seen_alive.get(ref, ref))
        if self._actions is not None:
            self._actions.asleep.pop(ref, None)  # not in bed: nobody to wake later
        self._dialogue.note(ref, "There was no bed here and you have no bedroll, so you couldn't lie down: you sat "
                                 "down to rest instead. A bedroll is made at a workbench from hides; someone who "
                                 "knows how could teach it.")

    def _on_lead_done(self, message: dict) -> None:
        """An NPC who led the player somewhere got there: they follow the player from now on."""
        ref, place = message.get("ref_id"), message.get("place") or "the place"
        if not ref:
            return
        log.info("%s led %s to %s", self._seen_alive.get(ref, ref), self._player_name, place)
        self._dialogue.note(ref, f"You led {self._player_name} to {place}: you are there now, and you stay "
                                 f"with {self._player_name}, following them.")

    def _places_for(self, npc: dict, message: dict) -> dict[str, int]:
        """Where `npc` could lead the player: doors and map markers the plugin found around (by name), and
        the people standing nearby. Not in a friend's co-op game: the escort would follow the host."""
        if self.coop.get("role") == "friend":
            return {}
        if "places" not in message:
            # A plugin from before `lead` sends no places at all (a newer one sends [] when there are none):
            # it would answer unknown_action, and the model would ask for the same lead line after line.
            return {}
        places = {p["name"]: p["ref_id"] for p in message.get("places") or []
                  if p.get("name") and p.get("ref_id")}
        names = [a.get("name") for a in message.get("nearby") or []]
        for actor in message.get("nearby") or []:
            name = actor.get("name")
            if (name and actor.get("ref_id") and actor["ref_id"] != npc["ref_id"] and names.count(name) == 1
                    and actor.get("kind", "npc") == "npc" and name not in places):
                places[name] = actor["ref_id"]
        return places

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

    def _on_exchange_done(self, message: dict) -> None:
        """The exchange screen our "share" action opened has closed: the NPC remembers what changed hands."""
        ref = message.get("ref_id")
        if not ref:
            return
        player = self._player_name

        def listed(items) -> str:
            return ", ".join(f"{i.get('name') or '?'}" + (f" x{i['count']}" if i.get("count", 1) > 1 else "")
                             for i in items or [])

        if not message.get("opened"):
            note = f"You were going to let {player} hand you things, but it didn't come to that."
        else:
            if self._actions is not None:  # what they may ask back for
                for item in message.get("given") or []:
                    if item.get("name") and item.get("key"):
                        self._actions.handed(ref, item["name"], item["key"], int(item.get("count") or 1),
                                             item.get("kind") or "")
                for item in message.get("taken") or []:
                    if item.get("name"):
                        self._actions.returned(ref, item["name"], int(item.get("count") or 1))
            given, taken = listed(message.get("given")), listed(message.get("taken"))
            parts = []
            if given:
                parts.append(f"{player} gave you {given}; any armour you put on, any weapon you hold.")
            if taken:
                parts.append(f"{player} took {taken} from you.")
            note = " ".join(parts) or f"{player} looked through your pack, but nothing changed hands."
        log.info("exchange with %s: %s", ref, note)
        self._dialogue.note(ref, note)

    async def _wake_sleepers(self, message: dict) -> None:
        """Companions in bed get up by themselves: after a night's sleep (rested and healed), or when a fight
        breaks out. Then they go back to what they did before (follow, wait). Only those the player is near:
        someone left asleep elsewhere gets up once the player is back."""
        if self._actions is None or not self._actions.asleep or not self.authority:
            return  # a friend's game: the host's wakes them (the NPC lives there)
        hours = game_hours(message.get("player") or {})
        if hours is None:
            return
        around = {a["ref_id"]: a for a in message.get("nearby") or [] if a.get("ref_id")}
        fight = any(a.get("in_combat") or a.get("fighting_player") for a in around.values())
        for ref, (start, (following, staying)) in list(self._actions.asleep.items()):
            npc = around.get(ref)
            if npc is None or not (fight or hours - start >= SLEEP_HOURS):
                continue
            slept = self._actions.woke_up(ref, hours)
            order = "follow" if following else "stay" if staying else "stop"
            actions = [{"action": order}]
            if slept >= RESTED_HOURS:
                actions.append({"action": "rest_up"})
            log.info("%s gets up (%s, slept %.1f h): %s", npc.get("name"), "a fight" if fight else "slept enough",
                     slept, order)
            self._dialogue.note(ref, "You woke up and got out of bed: " + (
                "a fight broke out." if fight else f"you slept {round(slept)} hours and feel rested."))
            await self.send({"type": "npc_actions", "ref_id": ref, "actions": actions})

    def _watch_quests(self, message: dict) -> None:
        """Companions with the player see their quests move on: started, objectives, journal, done.
        Only that much they know of them; what happened before they joined, they weren't there for."""
        if not self.authority:
            return  # a friend's quests mirror the host's: their news is the host's game's to tell
        now = parse_quest_states(message.get("quests"))
        before, self._quests_before = self._quests_before, now
        if before is None:
            return
        moved = changes(before, now)
        if not moved:
            return
        hours = game_hours(message.get("player") or {})
        staying = self._actions.staying if self._actions is not None else set()
        along = {a["ref_id"]: a for a in [message.get("npc")] + list(message.get("nearby") or [])
                 if isinstance(a, dict) and a.get("ref_id") and travels_with_player(a)
                 and a["ref_id"] not in staying and not a.get("dead")}
        if not along:
            return
        news = [QuestNews(key, what, number, hours) for key, what, number in moved]
        memory = self._dialogue.memory
        for ref, companion in along.items():
            memory.note(ref, companion.get("name"), None)
            memory.add_quest_news(ref, news)
        log.info("quests moved on (%d) with %s along", len(news), ", ".join(a.get("name") or "?" for a in along.values()))

    def _mark_awake(self, message: dict) -> None:
        """How long companions have been up, for their tiredness (condition.own_issues), less what resting
        by a campfire took off it; and who sits by one ("by_fire")."""
        if self._actions is None or not (self._actions.woke or self._actions.by_fire):
            return
        hours = game_hours(message.get("player") or {})
        if hours is None:
            return
        for actor in [message.get("npc")] + list(message.get("nearby") or []):
            if not isinstance(actor, dict) or not actor.get("ref_id"):
                continue
            ref = actor["ref_id"]
            key = host_ref(actor) or ref
            if key in self._actions.by_fire:
                actor["by_fire"] = True
            if key in self._actions.woke:
                actor["awake_hours"] = max(0.0, hours - self._actions.woke[key] - self._actions.fire_rest(key, hours))

    @staticmethod
    def _teachable(context, player: dict | None) -> list[str]:
        """The recipes this NPC knows and could teach the player now: the game has them (the player's report
        carries "recipes", FNVAI_Camping.esp), and the player doesn't know them yet."""
        player = player or {}
        if "recipes" not in player:
            return []
        return [r for r in context.teaches if r not in (player.get("recipes") or [])]

    @staticmethod
    def _fire_near(player: dict | None) -> bool:
        """A campfire burns where the player is (the plugin reports the nearest one it lit)."""
        near = (player or {}).get("campfire")
        return isinstance(near, (int, float)) and near <= FIRE_NEAR

    def _campfire_possible(self, player: dict | None) -> bool:
        """Whether a companion could light a campfire here: outdoors, none burning close by already, and a
        plugin that can (its report then carries "campfire", the nearest fire's distance or null). In a friend's
        co-op game the fire is lit in the host's, and the friend's shows a copy of it (camp_sync)."""
        player = player or {}
        if "campfire" not in player:
            return False
        if (player.get("location") or {}).get("interior"):
            return False
        return not self._fire_near(player)

    async def _on_look_around(self, message: dict) -> None:
        """While nobody talks: someone near may speak to the player first (see initiative.py)."""
        if not self._looked_around:
            self._looked_around = True
            log.info("the plugin looks around: NPCs may speak up (initiative %s)",
                     "on" if self._config.initiative.enabled else "off in config")
        deaths = self._notice_deaths(message)
        await self._sync_camp()
        await self._wake_sleepers(message)
        now = time.monotonic()
        if self._talking or self._push_to_talk is not None or not self._initiative.ready(now, self._last_line):
            return
        player = message.get("player") or {}
        player_name = player.get("name") or self._player_name
        hours = game_hours(player)
        quests = parse_quest_states(message.get("quests"))
        dialogue = self._dialogue

        def rumors(npc: dict) -> list[str]:
            if dialogue.rumors is None:
                return []
            return dialogue.rumors.known_by(npc, player_name, hours, dialogue.context_for(npc).regions)

        opening = self._initiative.choose(
            message, now, self._can_talk, lambda npc: dialogue.acquaintance(npc, player), rumors,
            lambda npc: bool(dialogue.context_for(npc).bio), deaths)
        if opening is None:
            return
        npc = opening.npc
        floor, key = self._runtime.floor, self._floor_key(npc)
        if self.world is not None and floor.spoke_lately(key):
            return  # co-op: they just spoke in someone's game; not a second opening right away
        if not await floor.take_now(key, player_name):
            return
        try:
            await self._speak_up(message, opening, npc, player, player_name, quests)
        finally:
            floor.give_back(key)

    async def _speak_up(self, message: dict, opening, npc: dict, player: dict, player_name: str, quests) -> None:
        dialogue = self._dialogue
        talkers = [a for a in message.get("nearby") or [] if a.get("ref_id") and self._can_talk(a)]
        audience = [npc] + [a for a in talkers if a["ref_id"] != npc["ref_id"] and hears(a, self._config.conversation)]
        log.info("%s may speak up: %s", npc.get("name"), opening.reason)
        self._talking += 1
        try:
            for loader in self._loaders:
                await loader.ensure()
            line = await dialogue.greet(npc, player, opening.reason, self.language, quests, audience,
                                        Surroundings.of(message))
            if line is None:
                log.info("%s stays quiet", npc.get("name"))
                return
            self._partner = (npc["ref_id"], time.monotonic())  # push-to-talk now answers them
            self._player_name = player_name
            acting = None
            if opening.kind in ACTING:
                # A companion who brought up a wound or the hour may also do what they said: use a stimpak on
                # you or on themselves, sit down, turn in. Decided while the line is voiced.
                acting = asyncio.create_task(self._act(npc, player, False, audience, message.get("inventory"),
                                                       [], self._within_reach(npc, message),
                                                       only=ACTING[opening.kind]))
            await self._deliver(message, npc, line)
            if acting is not None:
                await acting
        except Exception as error:
            log_failure(log, "speaking up failed", error)
        finally:
            self._talking -= 1
            self._last_line = time.monotonic()

    async def _deliver(self, message: dict, npc: dict, text: str) -> None:
        """Subtitles now, voice as it gets synthesized. `text` may carry the model's stress marks
        ("вод+ы"): the voice gets them, the subtitles and the log don't."""
        shown = strip_marks(text)
        log.info("%s: %s", npc.get("name"), shown)
        await self.send({
            "type": "npc_say",
            "request_id": message.get("request_id"),
            "ref_id": npc["ref_id"],
            "speaker": npc.get("name") or "?",
            "text": shown,
        })
        listeners = self._listeners(npc)
        for other, local in listeners:  # co-op: the others near the NPC hear it too, at their copy of them
            await other.send({"type": "npc_say", "ref_id": local, "speaker": npc.get("name") or "?", "text": shown})
        if listeners:
            log.info("%s is heard in %d other player's game(s) too", npc.get("name"), len(listeners))
        if self._speech is not None and (player := self._voice_player()) is not None:
            index = self._dialogue.lore.index if self._dialogue.lore else FormIndex()
            others = [(voices, local) for other, local in listeners
                      if getattr(voices := other._voice_player(), "in_game", False)]
            await self._speech.say(npc, text, self.language, index, Chorus(player, others) if others else player)


async def serve(runtime: Runtime, config_path: Path | None = None) -> None:
    """`config_path`: config.yaml, read again when the settings panel saves it."""
    config, dialogue, status, sessions = runtime.config, runtime.dialogue, runtime.status, runtime.sessions

    async def reload_lore() -> str:
        lore = dialogue.lore
        if lore is None:
            return "lore is off"
        lore.reload()
        for session in sessions:  # quests the new lore depends on
            await session.send({"type": "watch_quests", "quests": session.watch_list()})
        return f"{len(lore._npcs)} NPC, {len(lore._regions)} регионов"

    if status is not None:
        loop = asyncio.get_running_loop()
        status.reload_lore = lambda: asyncio.run_coroutine_threadsafe(reload_lore(), loop).result(timeout=30)
        if config_path is not None:
            status.apply_config = lambda: asyncio.run_coroutine_threadsafe(
                runtime.apply(load_config(config_path)), loop).result(timeout=60)
        status.apply_keys = lambda: asyncio.run_coroutine_threadsafe(runtime.keys_saved(), loop).result(timeout=30)
        status.lore, status.memory, status.dialogue = dialogue.lore, dialogue.memory, dialogue

        async def call(work):
            return work()

        status.on_loop = lambda work: asyncio.run_coroutine_threadsafe(call(work), loop).result(timeout=30)

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        remote = not is_loopback(peer[0] if isinstance(peer, tuple) else None)
        log.info("connection from %s%s", peer, " (another computer)" if remote else "")
        session = GameSession(runtime, writer, remote=remote)
        sessions.add(session)
        tasks: set[asyncio.Task] = set()
        trusted = not remote  # one from another computer, once its hello gave the token
        try:
            while line := await reader.readline():
                try:
                    message = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    log.warning("bad line from game: %r", line[:200])
                    continue
                if not isinstance(message, dict):
                    continue
                token = message.pop("token", None)
                if not trusted:
                    if message.get("type") != "hello" or not token_matches(config.server.token, token):
                        log.warning("connection from %s refused: no valid session token", peer)
                        await session.send({"type": "error", "fatal": True, "text": "wrong or missing session token"})
                        break
                    trusted = True
                # Each message gets its own task so a slow model call never blocks the next line.
                task = asyncio.create_task(session.handle(message))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except ConnectionError:
            pass
        except ValueError:  # a line longer than MAX_LINE
            log.warning("connection from %s sent a line too long; closed", peer)
        finally:
            for task in tasks:
                task.cancel()
            sessions.discard(session)
            if status is not None and not sessions:
                status.game_disconnected()
            writer.close()
            log.info("connection from %s closed", peer)

    if not is_loopback(config.server.host) and not config.server.token:
        raise SystemExit(f"server.host is {config.server.host}: games from other computers could connect, so "
                         "config.yaml needs server.token (make one with: python -m fnvai token)")
    server = await asyncio.start_server(on_connect, config.server.host, config.server.port, limit=MAX_LINE)
    log.info("listening on %s:%s%s", config.server.host, config.server.port,
             "" if is_loopback(config.server.host) else " (other computers too, with the session token)")
    runtime.start()
    async with server:
        await server.serve_forever()
