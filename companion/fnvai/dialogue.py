"""Turning player lines into NPC replies, with everyone nearby listening in.

Each NPC keeps a short memory of what it heard: its own lines, the player's,
and other NPCs' within earshot. When an NPC answers, that memory becomes the
chat history: its own lines are the assistant turns, everything else is
labelled with who said it to whom. Older lines live on as a gist (see memory.py).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from .condition import travels_with_player
from .conversation import addressed_in
from .esm import form_key
from .initiative import Acquaintance
from .language import language_name
from .lines import GameLinesConfig
from .llm import ChatModel, Message, log_failure
from .lore import Lore, NpcContext, QuestStates
from .memory import Heard, Memories, MemoryConfig, ago
from .prompts import build_system_prompt
from .rumors import Rumors, game_hours
from .stress import strip_marks

log = logging.getLogger(__name__)

# Quantized-model glitches, not something a character would say: a Latin fragment glued to a
# Cyrillic word ("вentу"), or letters from a script none of our languages use ("мы كتли").
_GLITCH = re.compile(
    r"[а-яё][a-z]|[a-z][а-яё]"
    r"|[^\W\d_A-Za-zÀ-ɏЀ-ӿ]",  # any letter outside Latin (incl. accented) and Cyrillic
    re.IGNORECASE)

PLAYER_REF = 0x14  # the player's reference ID in every Fallout game
GAME_REF = 0       # "speaker" of things that happened rather than were said
_STAY_QUIET = "-"
TIME_GAP_HOURS = 1    # a pause this long between lines is marked in the history ("[3 hours later]")
SCENE_HOURS = 2       # people heard this recently are expected to still be around

_SUMMARY = ("These are lines from the memory of {name}, a character in Fallout: New Vegas: what they heard "
            "or said, with [things that happened] in brackets. Sum them up in one or two short sentences of "
            "{language}, as {name}'s own recollection in the first person. Keep who did what, promises, "
            "threats, deals, caps and items, and how it ended; drop small talk. Reply with the summary only.")

# Stage directions models slip in despite the prompt ("*he goes down to the cellar*"). They are
# not speech: subtitles would show them and the voice would read them out.
# Brackets count as a direction where a sentence starts ("(sobs) Please..." / "...done. (turns away)");
# mid-sentence ones are speech: "the price (each) is 25".
_STAGE_DIRECTION = re.compile(r"\*[^*]*\*|\[[^\]]*\]|(?:^|(?<=[.!?…]))\s*\([^)]*\)", re.MULTILINE)


def strip_stage_directions(text: str) -> str:
    cleaned = _STAGE_DIRECTION.sub(" ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


_LABEL = re.compile(r"^\s*[(\[]\s*([^,()\[\]]+?)\s*,\s*(?:to|к|для)\s+[^()\[\]]*[)\]]", re.IGNORECASE)


def _speaks_as(answer: str, speaker: str) -> str:
    """The other person a reply is labelled as ("(Рейнджер Кадлоу, to LambooSan) ..."), or "" if none."""
    match = _LABEL.match(answer)
    if not match:
        return ""
    who = match.group(1).strip()
    return "" if who.lower() in (speaker.lower(), "you", "я") else who


# The same label further on, where a line starts: the model went on writing other people's lines.
_LATER_LABEL = re.compile(r"(?:^|(?<=[.!?…]))\s*[(\[]\s*([^,()\[\]]+?)\s*,\s*(?:to|к|для)\s+[^()\[\]]*[)\]]",
                          re.IGNORECASE | re.MULTILINE)


def _until_someone_else(answer: str, speaker: str) -> str:
    """The reply up to where it starts speaking for another person ("...Рексу. [Доктор Генри, to Санни
    Смайлс] Доктор, вы же..."): the rest is the model playing the others, not this NPC's line."""
    for match in _LATER_LABEL.finditer(answer):
        who = match.group(1).strip()
        if match.start() > 0 and who.lower() not in (speaker.lower(), "you", "я"):
            return answer[:match.start()].rstrip()
    return answer


def _quiet(answer: str) -> bool:
    """The model chose to say nothing: "-", "—", "-)", "(-)"..."""
    return not answer.strip(" .\"'()*-–—…")


def _name(actor: dict | None, fallback: str) -> str:
    return (actor or {}).get("name") or fallback


@dataclass(frozen=True)
class Surroundings:
    """Who is around right now, so NPCs don't talk about the dead or the departed as if they stood here."""
    present: frozenset[int]                          # ref IDs of the living actors nearby
    bodies: tuple[dict, ...] = ()                     # dead actors nearby (ref_id, name, kind)
    places: tuple[str, ...] = ()                      # doors and landmarks around, an NPC could lead to

    @classmethod
    def of(cls, message: dict) -> "Surroundings":
        actors = [message.get("npc") or {}] + (message.get("nearby") or [])
        return cls(frozenset(a["ref_id"] for a in actors if a.get("ref_id")),
                   tuple(b for b in message.get("bodies") or [] if b.get("ref_id")),
                   tuple(p["name"] for p in message.get("places") or [] if p.get("name")))


def _counted(names: list[str]) -> list[str]:
    """["Гекон", "Гекон", "Труди"] -> ["Гекон x2", "Труди"]"""
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    return [f"{name} x{count}" if count > 1 else name for name, count in counts.items()]


class Dialogue:
    def __init__(self, model: ChatModel, history_turns: int, lore: Lore | None = None,
                 memory: Memories | None = None):
        self._model = model
        self.lore = lore
        # In RAM and without gists unless given one: tests and --mock don't need more.
        self.memory = memory or Memories(history_turns * 3, config=MemoryConfig(keep=False, summarize=False))
        self.game_lines = GameLinesConfig()  # how much of NPCs' own lines from the game (config.yaml)
        self.rumors: Rumors | None = None  # what NPCs heard about the player from others
        self._language = "en"
        self._summaries: set[asyncio.Task] = set()

    def use(self, model: ChatModel) -> None:
        """Another model from now on (config.yaml was saved); memories stay."""
        self._model = model

    def context_for(self, npc: dict, language: str = "en", quests: QuestStates | None = None) -> NpcContext:
        return self.lore.context_for(npc, language, quests) if self.lore else NpcContext()

    def kin(self, npc: dict, actors: list[dict]) -> list[tuple[dict, str]]:
        """`npc`'s relatives among `actors`, with who they are to them (lore `family:`)."""
        return self.lore.kin(npc, actors) if self.lore else []

    def _now(self, player: dict | None, language: str) -> None:
        # Memories belong to a world: the player's own, or in a friend's co-op game the host's ("world").
        self.memory.use((player or {}).get("world") or _name(player, "Courier"), game_hours(player))
        self._language = language

    def _heard(self, speaker_ref: int, speaker: str, addressee: str, text: str) -> Heard:
        # Stress marks are for the voice only: kept out of what everyone remembers, so the model doesn't
        # pick them up from its own past lines everywhere.
        return Heard(speaker_ref, speaker, addressee, strip_marks(text), self.memory.hours)

    def _record(self, audience: list[dict], heard: Heard) -> None:
        for listener in audience:
            edid = self.lore._edid(listener.get("base_key")) if self.lore else ""
            self.memory.note(listener["ref_id"], listener.get("name"), edid)
            self._remember(listener["ref_id"], heard, listener.get("name"))

    def _remember(self, ref: int, heard: Heard, name: str | None = None) -> None:
        dropped = self.memory.add(ref, heard)
        if dropped and self.memory.config.summarize:
            task = asyncio.create_task(self._summarize(ref, name, dropped))
            self._summaries.add(task)
            task.add_done_callback(self._summaries.discard)

    async def _summarize(self, ref: int, name: str | None, lines: list[Heard]) -> None:
        """Lines pushed out of the history live on as a gist."""
        name = name or next((h.speaker for h in lines if h.speaker_ref == ref and h.speaker), "this character")
        text = "\n".join(f"[{h.text}]" if h.speaker_ref == GAME_REF else f"{h.speaker} (to {h.addressee}): {h.text}"
                         for h in lines)
        try:
            gist = strip_stage_directions(await self._model.complete([
                {"role": "system", "content": _SUMMARY.format(name=name, language=language_name(self._language))},
                {"role": "user", "content": text}]))
        except Exception as error:
            log_failure(log, f"could not sum up {name}'s memories; they are forgotten", error)
            return
        if gist:
            log.info("%s remembers: %s", name, gist)
            self.memory.add_gist(ref, gist, lines[-1].hours)

    def _messages(self, npc: dict, system: str, closing: str | None = None) -> list[Message]:
        """Memory as alternating user/assistant turns (Gemma and others reject two in a row)."""
        me = npc["ref_id"]
        turns: list[tuple[str, str]] = []
        previous: float | None = None
        for heard in self.memory.lines(me):
            if previous is not None and heard.hours is not None and heard.hours - previous >= TIME_GAP_HOURS:
                gap = ("user", f"[{ago(heard.hours - previous)} later]")
                if turns and turns[-1][0] == "user":
                    turns[-1] = ("user", f"{turns[-1][1]}\n{gap[1]}")
                else:
                    turns.append(gap)
            if heard.hours is not None:
                previous = heard.hours
            if heard.speaker_ref == GAME_REF:
                role, content = "user", f"[{heard.text}]"
            elif heard.speaker_ref == me:
                role, content = "assistant", heard.text
            elif heard.speaker_ref == PLAYER_REF and heard.addressee == npc.get("name"):
                # Labelled too: unmarked, a line was taken for whoever else spoke last ("Да, мамочка?" to the
                # player, with the mother standing by).
                role, content = "user", f"[{heard.speaker}, to you] {heard.text}"
            else:
                role, content = "user", f"[{heard.speaker}, to {heard.addressee}] {heard.text}"
            if turns and turns[-1][0] == role:
                turns[-1] = (role, f"{turns[-1][1]}\n{content}")
            else:
                turns.append((role, content))
        if closing:
            if turns and turns[-1][0] == "user":
                turns[-1] = ("user", f"{turns[-1][1]}\n{closing}")
            else:
                turns.append(("user", closing))
        if turns and turns[0][0] == "assistant":
            turns.insert(0, ("user", "(The conversation continues.)"))
        return [{"role": "system", "content": system}] + [{"role": r, "content": c} for r, c in turns]

    async def _complete(self, messages: list[Message], speaker: str = "", may_stay_quiet: bool = False) -> str:
        """`speaker`: the NPC whose line this is. A reply labelled as someone else's ("(Рейнджер Кадлоу, to
        LambooSan) Не бойся...", from Санни's prompt) is that model speaking for another person: asked again,
        and if it does it twice, the NPC says nothing (`may_stay_quiet`) or just "..."."""
        answer = await self._model.complete(messages)
        if _GLITCH.search(answer):
            log.warning("garbled reply, asking again: %r", answer)
            answer = await self._model.complete(messages)
        if speaker and _speaks_as(answer, speaker):
            log.warning("%s's reply speaks as %s, asking again: %r", speaker, _speaks_as(answer, speaker), answer)
            answer = await self._model.complete(messages)
            if _speaks_as(answer, speaker):
                log.warning("%s's reply speaks for someone else again: dropped", speaker)
                return _STAY_QUIET if may_stay_quiet else "..."
        if speaker:
            cut = _until_someone_else(answer, speaker)
            if cut != answer:
                log.warning("%s's reply goes on speaking for others: cut to %r", speaker, cut)
                answer = cut
        spoken = strip_stage_directions(answer)
        if spoken != answer.strip():
            log.info("dropped stage directions from %r", answer)
        if not spoken:  # the whole reply was narration
            spoken = strip_stage_directions(await self._model.complete(messages)) or "..."
        return spoken

    def _absent(self, npc: dict, around: Surroundings) -> tuple[list[str], list[str]]:
        """People this NPC heard talking earlier: (now lying dead here, no longer around)."""
        me, dead_refs, now = npc["ref_id"], {b["ref_id"] for b in around.bodies}, self.memory.hours
        lines = [h for h in self.memory.lines(me) if h.speaker_ref not in (me, PLAYER_REF, GAME_REF) and h.speaker]
        died = list({h.speaker_ref: h.speaker for h in lines if h.speaker_ref in dead_refs}.values())
        # Only those heard lately: people from a talk days ago elsewhere aren't expected to be here.
        recent = {h.speaker_ref: h.speaker for h in lines
                  if now is None or h.hours is None or now - h.hours <= SCENE_HOURS}
        gone = [name for ref, name in recent.items() if ref not in dead_refs and ref not in around.present]
        return died, gone

    def _own_words(self, npc: dict, quests: QuestStates | None, said: str) -> dict:
        """This NPC's own lines from the game (lines.LineBook), as much as `game_lines` allows."""
        book = self.lore.line_book if self.lore is not None else None
        key = npc.get("base_key") or {}
        if book is None or not key.get("mod"):
            return {}
        npc_key, states, wanted = form_key(key["mod"], int(key["id"])), quests or {}, self.game_lines
        now = [line.text for line in book.now(npc_key, states, wanted.now)]
        about = [(line.prompt, line.text) for line in book.about(npc_key, said, states, wanted.about, set(now))]
        taken = set(now) | {text for _, text in about}
        style = [text for text in book.style(npc_key, states, wanted.style) if text not in taken]
        return {"now": now, "about": about, "style": style}

    def _system(self, npc: dict, player: dict | None, language: str, quests: QuestStates | None,
                audience: list[dict], sight: str | None, around: Surroundings | None = None,
                said: str = "") -> str:
        kin = {a["ref_id"]: relation for a, relation in self.kin(npc, audience)}
        player_name = _name(player, "the Courier")

        def who(a: dict) -> str:
            if a["ref_id"] in kin:
                return f" (your {kin[a['ref_id']]})"
            # Whose company they are: a ranger at her campfire took the player's companion for her own.
            if travels_with_player(a) and not travels_with_player(npc):
                return f" ({player_name}'s companion, travelling with them, not with you)"
            return ""

        others = [(a.get("name") or "?") + who(a) for a in audience if a["ref_id"] != npc["ref_id"]]
        fighting = [a.get("name") or "?" for a in audience
                    if a["ref_id"] != npc["ref_id"] and (a.get("fighting_player") or a.get("in_combat"))]
        context = self.context_for(npc, language, quests)
        rumors = []
        if self.rumors is not None:
            # What they heard of whoever stands before them: in co-op, each of the group here (their names
            # are in the rumours themselves), the one speaking first.
            for someone in [_name(player, "Courier")] + list((player or {}).get("fellows") or []):
                for heard in self.rumors.known_by(npc, someone, game_hours(player), context.regions):
                    if heard not in rumors:
                        rumors.append(heard)
            rumors = rumors[:self.rumors.config.max_known * 2 if (player or {}).get("fellows") else None]
        bodies, died, gone, places = [], [], [], []
        if around is not None:
            places = list(around.places)
            bodies = _counted([b.get("name") or "someone" for b in around.bodies])
            died, gone = self._absent(npc, around)
        along = []
        if self.lore is not None and travels_with_player(npc):
            along = self.lore.quests_seen(npc, self.memory.quest_news(npc["ref_id"]), quests or {})
        return build_system_prompt(npc, player, language, context, others, sight, fighting, rumors,
                                   bodies, died, gone, self.memory.gists(npc["ref_id"]), along,
                                   self._own_words(npc, quests, said), places)

    async def reply(self, npc: dict, player: dict | None, text: str, language: str,
                    quests: QuestStates | None = None, audience: list[dict] | None = None,
                    sight: str | None = None, around: Surroundings | None = None) -> str:
        """The player says `text` to `npc`; everyone in `audience` (npc included) hears both lines.
        `sight` describes what can be seen right now (from the vision model); `around`, who is here."""
        audience = audience or [npc]
        player_name = _name(player, "Courier")
        self._now(player, language)
        self._record(audience, self._heard(PLAYER_REF, player_name, _name(npc, "?"), text))
        answer = await self._complete(
            self._messages(npc, self._system(npc, player, language, quests, audience, sight, around, text)),
            _name(npc, ""))
        self._record(audience, self._heard(npc["ref_id"], _name(npc, "?"), player_name, answer))
        return answer

    async def interject(self, npc: dict, player: dict | None, language: str,
                        quests: QuestStates | None = None, audience: list[dict] | None = None,
                        sight: str | None = None, around: Surroundings | None = None,
                        by: dict | None = None) -> str | None:
        """A bystander who was just mentioned may chime in. None if they choose to stay quiet.
        `by`: another NPC who spoke to or about them; their answer goes to that one."""
        audience = audience or [npc]
        self._now(player, language)
        if by is not None:
            closing = (f"({_name(by, '?')} just said that to you or about you, {_name(npc, '?')}. Answer "
                       f"{_name(by, '?')} with one or two short sentences, the way you would in a real "
                       "conversation; you may turn to someone else too. Only if you truly would say nothing, "
                       f"reply with just: {_STAY_QUIET})")
        else:
            closing = (f"(You, {_name(npc, '?')}, overheard this and were mentioned. If you want to say something "
                       f"now, reply with one or two short sentences to whoever you like. If you would rather stay "
                       f"quiet, reply with just: {_STAY_QUIET})")
        answer = (await self._complete(
            self._messages(npc, self._system(npc, player, language, quests, audience, sight, around),
                           closing), _name(npc, ""), may_stay_quiet=True)).strip()
        if _quiet(answer):
            return None
        # To whoever they called last ("Труди, ты права. Береги себя, Санни!" ends up said to Санни), else
        # to whoever spoke to them.
        called = addressed_in(strip_marks(answer), audience, npc, self.kin(npc, audience))
        addressee = (_name(called[0], "?") if called else
                     _name(by, "?") if by is not None else _name(player, "Courier"))
        self._record(audience, self._heard(npc["ref_id"], _name(npc, "?"), addressee, answer))
        return answer

    async def greet(self, npc: dict, player: dict | None, reason: str, language: str,
                    quests: QuestStates | None = None, audience: list[dict] | None = None,
                    around: Surroundings | None = None) -> str | None:
        """Nobody is talking, and `npc` may speak to the player first because of `reason`.
        None if they choose to stay quiet."""
        audience = audience or [npc]
        player_name = _name(player, "Courier")
        self._now(player, language)
        closing = (f"(Nobody is talking to you right now. {reason} If you, {_name(npc, '?')}, would speak to "
                   f"{player_name} about it now, reply with one or two short sentences to them, the way you "
                   f"would start a conversation. If you would rather leave them be, reply with just: {_STAY_QUIET})")
        answer = (await self._complete(
            self._messages(npc, self._system(npc, player, language, quests, audience, None, around),
                           closing), _name(npc, ""), may_stay_quiet=True)).strip()
        if _quiet(answer):
            return None
        self._record(audience, self._heard(npc["ref_id"], _name(npc, "?"), player_name, answer))
        return answer

    def acquaintance(self, npc: dict, player: dict | None) -> Acquaintance:
        """Whether `npc` ever talked with the player or heard them, and when last (game hours). In co-op the
        world's memory holds every player's lines: only this player's own count (theirs, or said to them)."""
        self._now(player, self._language)
        me, name = npc["ref_id"], _name(player, "Courier")
        lines = [h for h in self.memory.lines(me)
                 if (h.speaker_ref == PLAYER_REF and h.speaker == name) or (h.speaker_ref == me and h.addressee == name)]
        gists = self.memory.gists(me)
        alone = not (player or {}).get("shared")  # their own world: every gist is about them
        met = bool(lines) or (bool(gists) if alone else any(name in g for g in gists))
        hours = [h.hours for h in lines if h.hours is not None]
        return Acquaintance(met, max(hours) if hours else None)

    def note_all(self, refs, text: str) -> None:
        for ref in refs:
            self.note(ref, text)

    def note(self, npc_ref: int, text: str) -> None:
        """Something that happened (not said) that this NPC should know, e.g. a deal that fell through."""
        self._remember(npc_ref, self._heard(GAME_REF, "", "", text))

    def recent_lines(self, npc: dict, count: int = 8) -> list[str]:
        """The last lines this NPC heard or said, as "Name: text", for deciding what they do."""
        lines = []
        for heard in self.memory.lines(npc["ref_id"])[-count:]:
            lines.append(f"[{heard.text}]" if heard.speaker_ref == GAME_REF else f"{heard.speaker}: {heard.text}")
        return lines

    def load_game(self, player: dict | None) -> None:
        """A save was loaded: memories from after its moment (or all of them, if not kept) are dropped."""
        self.memory.load_game(_name(player, "Courier"), game_hours(player))
