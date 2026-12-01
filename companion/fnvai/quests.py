"""Which NPCs have a part in which of the player's quests, read out of the game's master files.

The game knows what the player is doing: the plugin reports each quest's stages and the objectives
the Pip-Boy shows. What it doesn't say is whose business a quest is. That is in the dialogue: a line
(INFO) carries the speaker as a condition (GetIsID SomeNPC) and a result script that moves the quest
on ("SetStage VMS19 10", "SetObjectiveDisplayed VMS19 20 1"). So the King, whose line starts
"G.I. Blues", gave the player that job, and Orris, Pacer or Julie Farkas, whose lines move it along,
have a part in it.

Built once from the ESMs (a few seconds) and cached as JSON, like the FormIndex.
"""

from __future__ import annotations

import json
import logging
import mmap
import re
import struct
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .esm import DEFAULT_MASTERS, form_key
from .lore import QuestState, QuestStates

log = logging.getLogger(__name__)

_RECORD_HEADER = struct.Struct("<4sIII4xHH")
_SUBRECORD_HEADER = struct.Struct("<4sH")
_HEADER_SIZE = 24
_COMPRESSED = 0x00040000
_CACHE_VERSION = 2
_GET_IS_ID = 72  # condition function: the speaker is this NPC

# Quest stage flags (QSDT): the stage ends the quest.
STAGE_COMPLETES = 0x01
STAGE_FAILS = 0x02

# Objective status, as the plugin reports it from the player's quest objective list.
OBJECTIVE_SHOWN = 0x01
OBJECTIVE_DONE = 0x02


@dataclass
class QuestInfo:
    edid: str
    name: str                                                     # localized, as the Pip-Boy shows it
    objectives: dict[int, str] = field(default_factory=dict)      # objective id -> text (localized)
    stages: dict[int, tuple[int, str]] = field(default_factory=dict)  # stage -> (flags, journal note, English)
    givers: list[str] = field(default_factory=list)    # NPC keys whose line starts the quest
    involved: list[str] = field(default_factory=list)  # NPC keys whose lines belong to it or move it on


@dataclass
class _Line:
    """One dialogue line (INFO): who may say it, what quest it is filed under, its result script."""
    speakers: list[str]
    quests: list[str]  # QSTI keys
    script: str


def _subrecords(body: bytes):
    offset = 0
    while offset + 6 <= len(body):
        kind, size = _SUBRECORD_HEADER.unpack_from(body, offset)
        offset += 6
        if kind == b"XXXX":
            size = struct.unpack_from("<I", body, offset)[0]
            offset += 4
            kind, _ = _SUBRECORD_HEADER.unpack_from(body, offset)
            offset += 6
        yield kind, body[offset:offset + size]
        offset += size


def _text(raw: bytes, encoding: str) -> str:
    return raw.split(b"\0", 1)[0].decode(encoding, errors="replace").strip()


def _speaker(condition: bytes) -> int | None:
    """The NPC form ID of a "GetIsID NPC == 1" condition on the speaker, else None."""
    if len(condition) < 24:
        return None
    op = condition[0] >> 5
    value = struct.unpack_from("<f", condition, 4)[0]
    function = struct.unpack_from("<H", condition, 8)[0]
    run_on = struct.unpack_from("<I", condition, 20)[0]
    if function != _GET_IS_ID or run_on != 0 or not (op == 0 and value == 1.0):
        return None
    return struct.unpack_from("<I", condition, 12)[0]


def read_quest_records(path: Path, encoding: str) -> tuple[dict[str, QuestInfo], list[_Line]]:
    """Quests the Pip-Boy shows (a name and objectives) and every dialogue line with a speaker, of one
    master file."""
    quests: dict[str, QuestInfo] = {}
    lines: list[_Line] = []
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        _, size, _, _, _, _ = _RECORD_HEADER.unpack_from(data, 0)
        header = data[_HEADER_SIZE:_HEADER_SIZE + size]
        owners = [_text(v, "latin-1").lower() for k, v in _subrecords(header) if k == b"MAST"] + [path.name.lower()]

        def key_of(form_id: int) -> str:
            return form_key(owners[min(form_id >> 24, len(owners) - 1)], form_id)

        offset = _HEADER_SIZE + size
        while offset < len(data):
            kind = data[offset:offset + 4]
            if kind == b"GRUP":
                offset += _HEADER_SIZE
                continue
            _, size, flags, form_id, _, _ = _RECORD_HEADER.unpack_from(data, offset)
            body = data[offset + _HEADER_SIZE:offset + _HEADER_SIZE + size]
            offset += _HEADER_SIZE + size
            if kind not in (b"QUST", b"INFO"):
                continue
            if flags & _COMPRESSED:
                body = zlib.decompress(body[4:])
            if kind == b"QUST":
                info = QuestInfo("", "")
                stage = objective = None
                for sub, value in _subrecords(body):
                    if sub == b"EDID":
                        info.edid = _text(value, "latin-1")
                    elif sub == b"FULL":
                        info.name = _text(value, encoding)
                    elif sub == b"INDX" and len(value) >= 2:
                        stage, objective = struct.unpack_from("<h", value)[0], None
                        info.stages.setdefault(stage, (0, ""))
                    elif sub == b"QSDT" and stage is not None and value:
                        info.stages[stage] = (info.stages[stage][0] | value[0], info.stages[stage][1])
                    elif sub == b"CNAM" and stage is not None and objective is None:
                        note = _text(value, encoding)
                        if note and not info.stages[stage][1]:
                            info.stages[stage] = (info.stages[stage][0], note)
                    elif sub == b"QOBJ" and len(value) >= 4:
                        stage, objective = None, struct.unpack_from("<i", value)[0]
                    elif sub == b"NNAM" and objective is not None:
                        info.objectives[objective] = _text(value, encoding)
                if info.edid and info.name and info.objectives:  # dialogue-only quests have none
                    if info.name.isupper():  # Russian titles are stored in capitals
                        info.name = info.name[0] + info.name[1:].lower()
                    quests[key_of(form_id)] = info
            else:
                speakers, filed, script = [], [], []
                for sub, value in _subrecords(body):
                    if sub == b"CTDA":
                        who = _speaker(value)
                        if who is not None:
                            speakers.append(key_of(who))
                    elif sub == b"QSTI" and len(value) >= 4:
                        filed.append(key_of(struct.unpack_from("<I", value)[0]))
                    elif sub == b"SCTX":
                        script.append(_text(value, "latin-1"))
                if speakers:
                    lines.append(_Line(speakers, filed, "\n".join(script)))
    return quests, lines


def link(quests: dict[str, QuestInfo], lines: list[_Line]) -> None:
    """Fills in givers and involved NPCs of `quests` from the dialogue `lines`."""
    by_edid = {q.edid.lower(): key for key, q in quests.items()}
    mention = re.compile(r"\b(" + "|".join(re.escape(e) for e in sorted(by_edid, key=len, reverse=True)) + r")\b",
                         re.IGNORECASE) if by_edid else None
    givers: dict[str, set[str]] = {key: set() for key in quests}
    involved: dict[str, set[str]] = {key: set() for key in quests}
    for line in lines:
        touched = {key for key in line.quests if key in quests}
        script = line.script.lower()
        if mention is not None and script:
            touched |= {by_edid[m.lower()] for m in mention.findall(script)}
        for key in touched:
            involved[key].update(line.speakers)
            edid = re.escape(quests[key].edid.lower())
            first_stage = min(quests[key].stages, default=None)
            first_objective = min(quests[key].objectives, default=None)
            starts = [rf"\bstartquest\s+{edid}\b"]
            if first_stage is not None:
                starts.append(rf"\bsetstage\s+{edid}\s+{first_stage}\b")
            if first_objective is not None:
                starts.append(rf"\bsetobjectivedisplayed\s+{edid}\s+{first_objective}\s+1\b")
            if re.search("|".join(starts), script):
                givers[key].update(line.speakers)
    for key, info in quests.items():
        info.givers = sorted(givers[key])
        info.involved = sorted(involved[key] - givers[key])


class QuestBook:
    """Named quests, and for each NPC the quests they have a part in."""

    def __init__(self, quests: dict[str, QuestInfo] | None = None):
        self.quests = quests or {}
        self._of_npc: dict[str, list[str]] = {}
        for key, info in self.quests.items():
            for npc in info.givers + info.involved:
                self._of_npc.setdefault(npc, []).append(key)

    def __len__(self) -> int:
        return len(self.quests)

    def jobs_for(self, npc_key: str, states: QuestStates, limit: int = 4) -> list[str]:
        """Prompt lines about the quests the player has started that this NPC has a part in."""
        found = []
        for key in self._of_npc.get(npc_key, []):
            state = states.get(key)
            if state is None or not (state.running or state.completed or state.done or state.objectives):
                continue  # the player hasn't come across it
            found.append(self._describe(self.quests[key], state, npc_key in self.quests[key].givers))
        return found[-limit:]

    @staticmethod
    def _describe(info: QuestInfo, state: QuestState, gave: bool) -> str:
        failed = any(info.stages.get(s, (0, ""))[0] & STAGE_FAILS for s in state.done)
        ended = failed or state.completed or any(info.stages.get(s, (0, ""))[0] & STAGE_COMPLETES
                                                 for s in state.done)
        title = f"«{info.name}»"
        if not gave:
            # Only their own part: the player's objectives may be about checking up on this very NPC.
            if ended:
                return f"{title}: a job of the player's you had a part in. It is over."
            return f"{title}: the player is on this job, and you have a part in it."
        parts = [f"{title}: a job you gave the player."]
        if ended:
            parts.append("It has failed." if failed else "It is done.")
            ending = [info.stages[s][1] for s in sorted(state.done)
                      if info.stages.get(s, (0, ""))[0] & (STAGE_COMPLETES | STAGE_FAILS) and info.stages[s][1]]
            if ending:
                parts.append(f"How it ended (the player's journal, \"you\" = the player): {ending[-1]}")
            return " ".join(parts)
        parts.append("It is under way.")
        shown = [info.objectives[i] for i, status in sorted(state.objectives.items())
                 if status & OBJECTIVE_SHOWN and not status & OBJECTIVE_DONE and info.objectives.get(i)]
        done = [info.objectives[i] for i, status in sorted(state.objectives.items())
                if status & OBJECTIVE_DONE and info.objectives.get(i)]
        if done:
            parts.append("Already done (\"you\" = the player): " + " ".join(_sentence(t) for t in done[-3:]))
        if shown:
            parts.append("The player's current objectives (their Pip-Boy: \"you\" there is the player, helping you "
                         "with your own business, not the other way round): "
                         + " ".join(_sentence(t) for t in shown[-3:]))
        notes = [info.stages[s][1] for s in sorted(state.done) if info.stages.get(s, (0, ""))[1]]
        if notes:
            parts.append(f"Lately (the player's journal, \"you\" = the player): {notes[-1]}")
        return " ".join(parts)

    def seen_along(self, news: list, states: QuestStates, npc_key: str = "", limit: int = 5) -> list[str]:
        """Prompt lines for a companion: the player's quests as far as they saw them happen (`news`, the
        QuestNews of their memory). What came before they joined, they don't know. Quests this NPC gave
        are left to jobs_for."""
        by_quest: dict[str, list] = {}
        for item in news:
            by_quest.setdefault(item.key, []).append(item)
        latest = sorted(by_quest, key=lambda k: max((n.hours or 0) for n in by_quest[k]))
        found = []
        for key in latest:
            info = self.quests.get(key)
            if info is None or npc_key in info.givers:
                continue
            found.append(self._seen(info, by_quest[key], states.get(key)))
        return found[-limit:]

    @staticmethod
    def _seen(info: QuestInfo, news: list, state: QuestState | None) -> str:
        parts = [f"«{info.name}»:"]
        started = any(n.what == "started" for n in news)
        parts.append("you were there when the player took it on." if started
                     else "it was already under way when you joined; you saw only part of it.")
        stages = [n.id for n in news if n.what == "stage"]
        failed = any(info.stages.get(s, (0, ""))[0] & STAGE_FAILS for s in stages)
        ended = failed or any(n.what == "completed" for n in news) or any(
            info.stages.get(s, (0, ""))[0] & STAGE_COMPLETES for s in stages)
        done_ids = list(dict.fromkeys(n.id for n in news if n.what == "done"))
        done = [info.objectives[i] for i in done_ids if info.objectives.get(i)]
        if done:
            parts.append("Done while you were along: " + " ".join(_sentence(t) for t in done[-3:]))
        if ended:
            parts.append("It failed." if failed else "It is done.")
        else:
            current = state.objectives if state is not None else {}
            shown = [info.objectives[i] for i in dict.fromkeys(n.id for n in news if n.what == "objective")
                     if info.objectives.get(i) and current.get(i, 0) & OBJECTIVE_SHOWN
                     and not current.get(i, 0) & OBJECTIVE_DONE]
            if shown:
                parts.append("What's left, as far as you know: " + " ".join(_sentence(t) for t in shown[-3:]))
        notes = [info.stages[s][1] for s in stages if info.stages.get(s, (0, ""))[1]]
        if notes:
            parts.append(f"Lately (the player's journal, \"you\" = the player): {notes[-1]}")
        return " ".join(parts)

    @classmethod
    def build(cls, data_dir: Path, encoding: str, cache_dir: Path,
              masters: tuple[str, ...] = DEFAULT_MASTERS) -> "QuestBook":
        files = [data_dir / name for name in masters if (data_dir / name).exists()]
        signature = [_CACHE_VERSION, encoding] + [[f.name, f.stat().st_size, int(f.stat().st_mtime)] for f in files]
        cache = cache_dir / "quest_book.json"
        if cache.exists():
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                if cached.get("signature") == signature:
                    return cls({key: _info(raw) for key, raw in cached["quests"].items()})
            except (OSError, ValueError, TypeError, KeyError):
                log.warning("quest book cache unreadable, rebuilding")
        quests: dict[str, QuestInfo] = {}
        lines: list[_Line] = []
        for file in files:
            found, said = read_quest_records(file, encoding)
            quests.update(found)
            lines += said
        link(quests, lines)
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"signature": signature, "quests": {k: asdict(v) for k, v in quests.items()}},
                                    ensure_ascii=False), encoding="utf-8")
        return cls(quests)


def _info(raw: dict) -> QuestInfo:
    return QuestInfo(raw["edid"], raw["name"], {int(k): v for k, v in raw["objectives"].items()},
                     {int(k): (v[0], v[1]) for k, v in raw["stages"].items()}, raw["givers"], raw["involved"])


def changes(before: QuestStates, now: QuestStates) -> list[tuple[str, str, int]]:
    """What moved on in the player's quests between two reports: (quest key, what, objective or stage),
    `what` as in QuestNews. Going back (an earlier save) is not news."""
    found = []
    for key, state in now.items():
        old = before.get(key)
        if old is None:
            old = QuestState()
            if state.running or state.objectives or state.done:
                found.append((key, "started", 0))
        for objective, status in sorted(state.objectives.items()):
            was = old.objectives.get(objective, 0)
            if status & OBJECTIVE_SHOWN and not was & OBJECTIVE_SHOWN:
                found.append((key, "objective", objective))
            if status & OBJECTIVE_DONE and not was & OBJECTIVE_DONE:
                found.append((key, "done", objective))
        found += [(key, "stage", stage) for stage in sorted(state.done - old.done)]
        if state.completed and not old.completed:
            found.append((key, "completed", 0))
    return found


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."
