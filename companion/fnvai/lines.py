"""What each NPC says in the game itself, read out of the master files, for their prompts.

Every dialogue line (INFO) carries its words (NAM1, already in the game's language), the topic it is
filed under, the player's line it answers (RNAM) and conditions; "GetIsID SomeNPC == 1" names who says
it. That ties three quarters of the game's 23 000 lines to one NPC, from ten lines for most to hundreds
for Doc Mitchell. Three uses:

- how they talk: a few of their own lines, to keep the voice (prompts: "## Your own words");
- where their story stands: lines whose quest conditions hold right now, above all a quest stage the
  game is at (Barton Thorn's "Sorry I lied... now I'll deal with you" is GetStage VES02DialogueGeckoman
  == 70: the ambush), so the model says what the game would, when the game would;
- what they said on the matter: lines sharing words with what the player just said.

Conditions on quests are checked against what the plugin reports (stage, stages done, objectives):
a line whose conditions fail, or can't be told (a quest variable, a quest not reported), is left out of
the last two, so no NPC tells of what hasn't happened yet. The quests an NPC's lines depend on are
watched as soon as they are near (server.GameSession._watch_line_quests).

Built once from the ESMs and cached as JSON beside the quest book; nothing of the game's text is kept
anywhere else.
"""

from __future__ import annotations

import json
import logging
import mmap
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from .esm import DEFAULT_MASTERS, form_key
from .lore import QuestState, QuestStates
from .quests import _COMPRESSED, _HEADER_SIZE, _RECORD_HEADER, _speaker, _subrecords, _text

log = logging.getLogger(__name__)

_CACHE_VERSION = 1

# Condition functions on a quest (their index in the game's function table; checked on the game's data:
# 420/421 come as "Displayed == 1 and Completed == 0" in reminders).
GET_QUEST_RUNNING = 56
GET_STAGE = 58
GET_STAGE_DONE = 59
GET_QUEST_VARIABLE = 79   # a quest script's variable: not something the companion can see
GET_OBJECTIVE_COMPLETED = 420
GET_OBJECTIVE_DISPLAYED = 421
GET_QUEST_COMPLETED = 546
QUEST_FUNCTIONS = {GET_QUEST_RUNNING, GET_STAGE, GET_STAGE_DONE, GET_QUEST_VARIABLE, GET_OBJECTIVE_COMPLETED,
                   GET_OBJECTIVE_DISPLAYED, GET_QUEST_COMPLETED}
_OPS = {0: lambda a, b: a == b, 1: lambda a, b: a != b, 2: lambda a, b: a > b, 3: lambda a, b: a >= b,
        4: lambda a, b: a < b, 5: lambda a, b: a <= b}

_MIN_STYLE, _MAX_STYLE = 25, 220  # characters: a line long enough to show a voice, short enough to quote


@dataclass
class GameLinesConfig:
    """How much of each NPC's own lines from the game goes into their prompt (0 = none of that kind)."""
    style: int = 4    # lines that show how they talk
    now: int = 2      # what they'd say at this point of their story (quest stages)
    about: int = 3    # their lines on what the player just said


@dataclass(frozen=True)
class Condition:
    """One condition on a quest: `function`(quest, arg) `op` value; `alt`: OR with the next one."""
    function: int
    quest: str
    arg: int
    op: int
    value: float
    alt: bool = False


@dataclass(frozen=True)
class GameLine:
    text: str
    topic: str = ""   # the dialogue topic (GREETING, or the player's choice it answers)
    prompt: str = ""  # the player's line it answers, if any
    conditions: tuple[Condition, ...] = field(default_factory=tuple)


def _condition(raw: bytes, key_of) -> Condition | None:
    """A quest condition out of a CTDA, or None for anything else (the speaker, chance, factions...)."""
    if len(raw) < 24:
        return None
    function = struct.unpack_from("<H", raw, 8)[0]
    if function not in QUEST_FUNCTIONS or raw[0] & 0x04:  # 0x04: compared to a global, not a number
        return None
    return Condition(function, key_of(struct.unpack_from("<I", raw, 12)[0]), struct.unpack_from("<I", raw, 16)[0],
                     raw[0] >> 5, struct.unpack_from("<f", raw, 4)[0], bool(raw[0] & 0x01))


def read_lines(path: Path, encoding: str) -> dict[str, list[GameLine]]:
    """Every line of one master file that one NPC says, by that NPC's form key."""
    found: dict[str, list[GameLine]] = {}
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        _, size, _, _, _, _ = _RECORD_HEADER.unpack_from(data, 0)
        header = data[_HEADER_SIZE:_HEADER_SIZE + size]
        owners = [_text(v, "latin-1").lower() for k, v in _subrecords(header) if k == b"MAST"] + [path.name.lower()]

        def key_of(form_id: int) -> str:
            return form_key(owners[min(form_id >> 24, len(owners) - 1)], form_id)

        topic = ""
        offset = _HEADER_SIZE + size
        while offset < len(data):
            kind = data[offset:offset + 4]
            if kind == b"GRUP":
                offset += _HEADER_SIZE
                continue
            _, size, flags, _, _, _ = _RECORD_HEADER.unpack_from(data, offset)
            body = data[offset + _HEADER_SIZE:offset + _HEADER_SIZE + size]
            offset += _HEADER_SIZE + size
            if kind not in (b"DIAL", b"INFO"):
                continue
            if flags & _COMPRESSED:
                body = zlib.decompress(body[4:])
            if kind == b"DIAL":  # the topic; its lines follow in the group after it
                topic = next((_text(v, encoding) for k, v in _subrecords(body) if k == b"FULL"), "")
                continue
            words, prompt, speakers, conditions = [], "", [], []
            for sub, value in _subrecords(body):
                if sub == b"NAM1":
                    words.append(_text(value, encoding).strip())
                elif sub == b"RNAM":
                    prompt = _text(value, encoding).strip()
                elif sub == b"CTDA":
                    who = _speaker(value)
                    if who is not None:
                        speakers.append(key_of(who))
                    elif (condition := _condition(value, key_of)) is not None:
                        conditions.append(condition)
            text = " ".join(w for w in words if w)
            if not text or not speakers:
                continue
            line = GameLine(text, topic, prompt, tuple(conditions))
            for who in speakers:
                found.setdefault(who, []).append(line)
    return found


def holds(line: GameLine, states: QuestStates) -> bool | None:
    """Whether the line's quest conditions hold now: True, False, or None when that can't be told (a quest
    script's variable, a quest the plugin doesn't report). OR binds the way the game reads it: a condition
    flagged OR joins the next one, and the groups are ANDed."""
    result: bool | None = True
    group: bool | None = False
    for i, condition in enumerate(line.conditions):
        value = _check(condition, states)
        group = True if group is True or value is True else (None if group is None or value is None else False)
        if condition.alt and i + 1 < len(line.conditions):
            continue  # this OR the next
        result = False if result is False or group is False else (None if result is None or group is None else True)
        group = False
    return result


def _check(condition: Condition, states: QuestStates) -> bool | None:
    if condition.function == GET_QUEST_VARIABLE:
        return None
    state: QuestState | None = states.get(condition.quest)
    if state is None:
        return None  # not reported: not watched (yet), or never started
    if condition.function == GET_STAGE:
        if state.stage is not None:
            actual = state.stage
        else:  # an older plugin: the latest stage done
            actual = max(state.done, default=0)
    elif condition.function == GET_STAGE_DONE:
        actual = 1 if condition.arg in state.done else 0
    elif condition.function == GET_QUEST_COMPLETED:
        actual = 1 if state.completed else 0
    elif condition.function == GET_QUEST_RUNNING:
        actual = 1 if state.running else 0
    else:  # objectives: known for quests in the player's Pip-Boy only
        if not state.objectives and not state.running and not state.completed:
            return None
        status = state.objectives.get(condition.arg, 0)
        actual = 1 if status & (2 if condition.function == GET_OBJECTIVE_COMPLETED else 1) else 0
    compare = _OPS.get(condition.op)
    return compare(actual, condition.value) if compare else None


# Words that say nothing of what a line is about: "who shot me?" matched "are you trying to kill me?" on "me".
_FILLER = frozenset("""
меня тебя тебе себя себе мной тобой нами вами ними него неё нему ними этот этого этом этой эти этих тот того
тому том там тут здесь сейчас тоже только очень просто может можно нужно надо будет было были была если когда
чтобы потому почему какой какая какие который которая которые свой своя свои твой твоя твои мой моя мои наш
ваш всех всем всего всё все ещё уже даже вообще ничего что-то кто-то где-то зачем
this that these those with what when where which your yours have just only very then there here they them
their about would could should from into been were will want know
""".split())


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[\w-]+", text.lower()) if len(w) >= 4 and w not in _FILLER}


class LineBook:
    def __init__(self, npcs: dict[str, list[GameLine]] | None = None):
        self._npcs = npcs or {}

    def __len__(self) -> int:
        return sum(len(lines) for lines in self._npcs.values())

    def lines_of(self, npc_key: str) -> list[GameLine]:
        return self._npcs.get(npc_key, [])

    def quests_of(self, npc_key: str) -> set[str]:
        """The quests this NPC's lines depend on: to be watched while they are near."""
        return {c.quest for line in self.lines_of(npc_key) for c in line.conditions
                if c.function != GET_QUEST_VARIABLE}

    def style(self, npc_key: str, states: QuestStates, count: int) -> list[str]:
        """A few lines that show how they talk, spread over their lines. Only ones that may be said now:
        a line from later in their story would give it away (Barton Thorn's confession, before the ambush)."""
        lines = [line.text for line in self.lines_of(npc_key)
                 if _MIN_STYLE <= len(line.text) <= _MAX_STYLE and holds(line, states) is True]
        lines = list(dict.fromkeys(lines))
        if count <= 0 or not lines:
            return []
        step = max(len(lines) / count, 1)
        return [lines[int(i * step)] for i in range(min(count, len(lines)))]

    def now(self, npc_key: str, states: QuestStates, count: int) -> list[GameLine]:
        """What they would say in the game at this point of their story: lines whose quest conditions all
        hold, the most precise first (a stage the game is at, over a quest merely running)."""
        found = [line for line in self.lines_of(npc_key)
                 if line.conditions and holds(line, states) is True]

        def precision(line: GameLine) -> int:
            return max((2 if c.function == GET_STAGE and c.op == 0 else 1) for c in line.conditions)

        found.sort(key=precision, reverse=True)
        return list({line.text: line for line in found}.values())[:count]

    def about(self, npc_key: str, said: str, states: QuestStates, count: int,
              skip: set[str] = frozenset()) -> list[GameLine]:
        """Their lines on what the player just said (sharing words with it, or with the player's own line it
        answers), whose conditions hold or that have none."""
        wanted = _stems(said)
        if not wanted:
            return []
        scored = []
        for line in self.lines_of(npc_key):
            if line.text in skip or holds(line, states) is not True:
                continue
            score = len(wanted & _stems(f"{line.text} {line.prompt} {line.topic}"))
            if score:
                scored.append((score, line))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return list({line.text: line for _, line in scored}.values())[:count]

    @classmethod
    def build(cls, data_dir: Path, encoding: str, cache_dir: Path,
              masters: tuple[str, ...] = DEFAULT_MASTERS) -> "LineBook":
        files = [data_dir / name for name in masters if (data_dir / name).exists()]
        signature = [_CACHE_VERSION, encoding] + [[f.name, f.stat().st_size, int(f.stat().st_mtime)] for f in files]
        cache = cache_dir / "line_book.json"
        if cache.exists():
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                if cached.get("signature") == signature:
                    return cls({key: [_line(raw) for raw in lines] for key, lines in cached["npcs"].items()})
            except (OSError, ValueError, TypeError, KeyError):
                log.warning("line book cache unreadable, rebuilding")
        npcs: dict[str, list[GameLine]] = {}
        for file in files:
            for key, lines in read_lines(file, encoding).items():
                npcs.setdefault(key, []).extend(lines)
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"signature": signature, "npcs": {
            key: [[line.text, line.topic, line.prompt, [[c.function, c.quest, c.arg, c.op, c.value, c.alt]
                                                         for c in line.conditions]] for line in lines]
            for key, lines in npcs.items()}}, ensure_ascii=False), encoding="utf-8")
        return cls(npcs)


def _line(raw: list) -> GameLine:
    text, topic, prompt, conditions = raw
    return GameLine(text, topic, prompt, tuple(Condition(*c) for c in conditions))


# --- for the lore model ----------------------------------------------------------------------------
# Drafting an NPC's entry (characters.draft_messages), the lore model gets what they say in the game, each
# line with when it is said, in lore's own condition words: a bio part that holds only from some point of
# their quest can carry that very "if".

def lore_condition(condition: Condition, edid_of) -> str | None:
    """A quest condition as lore writes one ("VMS16.done(50)", "not VMS16.completed"), or None when lore
    has no words for it (a quest script's variable, an objective, a stage past or between)."""
    edid = edid_of(condition.quest)
    if not edid:
        return None
    function, op, value = condition.function, condition.op, condition.value
    if function == GET_STAGE:
        # Lore knows "this stage was reached": at a stage (==, >=) means reached; before it (<) means not yet.
        if op in (0, 3):
            return f"{edid}.done({int(value)})"
        if op == 4:
            return f"not {edid}.done({int(value)})"
        return None
    yes = (op == 0 and value == 1) or (op == 1 and value == 0)
    no = (op == 0 and value == 0) or (op == 1 and value == 1)
    if not (yes or no):
        return None
    word = {GET_STAGE_DONE: f"{edid}.done({condition.arg})", GET_QUEST_COMPLETED: f"{edid}.completed",
            GET_QUEST_RUNNING: f"{edid}.running"}.get(function)
    if word is None:
        return None
    return word if yes else f"not {word}"


def _when(line: GameLine, edid_of) -> str:
    if not line.conditions:
        return ""
    if any(c.alt for c in line.conditions):
        return "at some point of their story"
    words = [lore_condition(c, edid_of) for c in line.conditions]
    if any(w is None for w in words):
        return "at some point of their story"
    return "if: " + (words[0] if len(words) == 1 else "[" + ", ".join(words) + "]")


def for_lore(book: LineBook, npc_key: str, edid_of, budget: int = 4000) -> list[str]:
    """Their lines for the lore model, within `budget` characters: every line tied to a point of their
    story first, in the order of their quests' stages, then the rest spread over what they say."""
    def as_text(line: GameLine) -> str:
        said = line.text if len(line.text) <= 300 else line.text[:297] + "..."
        to = f' (to "{line.prompt}")' if line.prompt else ""
        when = _when(line, edid_of)
        return f'[{line.topic}]{to} "{said}"' + (f"  ({when})" if when else "")

    lines = list({line.text: line for line in book.lines_of(npc_key)}.values())
    story = sorted((line for line in lines if line.conditions),
                   key=lambda line: [(c.quest, c.value) for c in line.conditions])
    rest = [line for line in lines if not line.conditions]
    step = max(len(rest) / 40, 1)
    rest = [rest[int(i * step)] for i in range(min(40, len(rest)))]
    out, used = [], 0
    for line in story + rest:
        text = as_text(line)
        if used + len(text) > budget:
            continue
        out.append(text)
        used += len(text)
    return out


def for_region(book: LineBook, people: list[tuple[str, str]], edid_of, budget: int = 6000,
               each: int = 700) -> list[str]:
    """What the people of a region say, for the lore model to draw the region's common knowledge from:
    `people` are (name, form key), the most talkative first; each gets a share of `budget` characters."""
    out, used = [], 0
    for name, key in people:
        for line in for_lore(book, key, edid_of, budget=min(each, budget - used)):
            out.append(f"{name}: {line}")
            used += len(out[-1])
        if used >= budget - 100:
            break
    return out
