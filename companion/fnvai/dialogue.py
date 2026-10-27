"""Turning player lines into NPC replies, with everyone nearby listening in.

Each NPC keeps a short memory of what it heard: its own lines, the player's,
and other NPCs' within earshot. When an NPC answers, that memory becomes the
chat history: its own lines are the assistant turns, everything else is
labelled with who said it to whom.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict, deque
from dataclasses import dataclass

from .llm import ChatModel, Message
from .lore import Lore, NpcContext, QuestStates
from .prompts import build_system_prompt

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

# Stage directions models slip in despite the prompt ("*he goes down to the cellar*"). They are
# not speech: subtitles would show them and the voice would read them out.
_STAGE_DIRECTION = re.compile(r"\*[^*]*\*|\[[^\]]*\]|^\s*\([^)]*\)\s*$", re.MULTILINE)


def strip_stage_directions(text: str) -> str:
    cleaned = _STAGE_DIRECTION.sub(" ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


@dataclass(frozen=True)
class Heard:
    speaker_ref: int
    speaker: str
    addressee: str
    text: str


def _name(actor: dict | None, fallback: str) -> str:
    return (actor or {}).get("name") or fallback


class Dialogue:
    def __init__(self, model: ChatModel, history_turns: int, lore: Lore | None = None):
        self._model = model
        self.lore = lore
        self._memory: dict[int, deque[Heard]] = defaultdict(lambda: deque(maxlen=history_turns * 3))

    def context_for(self, npc: dict, language: str = "en", quests: QuestStates | None = None) -> NpcContext:
        return self.lore.context_for(npc, language, quests) if self.lore else NpcContext()

    def _record(self, audience: list[dict], heard: Heard) -> None:
        for listener in audience:
            self._memory[listener["ref_id"]].append(heard)

    def _messages(self, npc: dict, system: str, closing: str | None = None) -> list[Message]:
        """Memory as alternating user/assistant turns (Gemma and others reject two in a row)."""
        me = npc["ref_id"]
        turns: list[tuple[str, str]] = []
        for heard in self._memory[me]:
            if heard.speaker_ref == GAME_REF:
                role, content = "user", f"[{heard.text}]"
            elif heard.speaker_ref == me:
                role, content = "assistant", heard.text
            elif heard.speaker_ref == PLAYER_REF and heard.addressee == npc.get("name"):
                role, content = "user", heard.text  # plain one-to-one talk needs no label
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

    async def _complete(self, messages: list[Message]) -> str:
        answer = await self._model.complete(messages)
        if _GLITCH.search(answer):
            log.warning("garbled reply, asking again: %r", answer)
            answer = await self._model.complete(messages)
        spoken = strip_stage_directions(answer)
        if spoken != answer.strip():
            log.info("dropped stage directions from %r", answer)
        if not spoken:  # the whole reply was narration
            spoken = strip_stage_directions(await self._model.complete(messages)) or "..."
        return spoken

    def _system(self, npc: dict, player: dict | None, language: str, quests: QuestStates | None,
                audience: list[dict], sight: str | None) -> str:
        others = [a.get("name") or "?" for a in audience if a["ref_id"] != npc["ref_id"]]
        fighting = [a.get("name") or "?" for a in audience
                    if a["ref_id"] != npc["ref_id"] and (a.get("fighting_player") or a.get("in_combat"))]
        return build_system_prompt(npc, player, language, self.context_for(npc, language, quests), others, sight,
                                   fighting)

    async def reply(self, npc: dict, player: dict | None, text: str, language: str,
                    quests: QuestStates | None = None, audience: list[dict] | None = None,
                    sight: str | None = None) -> str:
        """The player says `text` to `npc`; everyone in `audience` (npc included) hears both lines.
        `sight` describes what can be seen right now (from the vision model)."""
        audience = audience or [npc]
        player_name = _name(player, "Courier")
        self._record(audience, Heard(PLAYER_REF, player_name, _name(npc, "?"), text))
        answer = await self._complete(
            self._messages(npc, self._system(npc, player, language, quests, audience, sight)))
        self._record(audience, Heard(npc["ref_id"], _name(npc, "?"), player_name, answer))
        return answer

    async def interject(self, npc: dict, player: dict | None, language: str,
                        quests: QuestStates | None = None, audience: list[dict] | None = None,
                        sight: str | None = None) -> str | None:
        """A bystander who was just mentioned may chime in. None if they choose to stay quiet."""
        audience = audience or [npc]
        closing = (f"(You, {_name(npc, '?')}, overheard this and were mentioned. If you want to say something "
                   f"now, reply with one or two short sentences to whoever you like. If you would rather stay "
                   f"quiet, reply with just: {_STAY_QUIET})")
        answer = (await self._complete(
            self._messages(npc, self._system(npc, player, language, quests, audience, sight), closing))).strip()
        if not answer or answer.strip(" .\"'") in ("", _STAY_QUIET, "—"):
            return None
        self._record(audience, Heard(npc["ref_id"], _name(npc, "?"), _name(player, "Courier"), answer))
        return answer

    def note(self, npc_ref: int, text: str) -> None:
        """Something that happened (not said) that this NPC should know, e.g. a deal that fell through."""
        self._memory[npc_ref].append(Heard(GAME_REF, "", "", text))

    def recent_lines(self, npc: dict, count: int = 8) -> list[str]:
        """The last lines this NPC heard or said, as "Name: text", for deciding what they do."""
        lines = []
        for heard in list(self._memory[npc["ref_id"]])[-count:]:
            lines.append(f"[{heard.text}]" if heard.speaker_ref == GAME_REF else f"{heard.speaker}: {heard.text}")
        return lines

    def forget_all(self) -> None:
        """Called when a save is loaded: in-RAM memory belongs to the old timeline."""
        self._memory.clear()
