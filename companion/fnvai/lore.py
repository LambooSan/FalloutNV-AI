"""What an NPC knows: their bio, their region, their factions and the wider world.

Lore lives in YAML under companion/lore/ and is keyed by editor IDs, which the
FormIndex resolves from the form keys the plugin sends. Text may contain
{EditorID} or {Alias} placeholders that become names in the player's
localization, so NPCs use the same names the player sees on screen.

Any text item (a fact, or a bio given as a list) can depend on quest progress:

    - text: "The geckos at the spring are gone."
      if: VCG02.done(50)                 # or a list: all must hold
    - text: "Geckos have moved in around the spring."
      if: not VCG02.done(50)

Conditions: QUEST.done(STAGE), QUEST.completed, QUEST.running, each optionally
prefixed with "not". QUEST is the quest's editor ID. A quest the game has not
reported counts as untouched (no stages done, not running, not completed).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .esm import ITEM_TYPES, FormIndex, form_key

log = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)\}")
_CAMEL_WORDS = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")  # "GSProspectorSaloon" -> "GS Prospector Saloon"
_CONDITION = re.compile(r"^\s*(not\s+)?([A-Za-z][A-Za-z0-9_]*)\.(?:done\((\d+)\)|(completed)|(running))\s*$")


@dataclass
class QuestState:
    done: set[int] = field(default_factory=set)
    completed: bool = False
    running: bool = False
    objectives: dict[int, int] = field(default_factory=dict)  # objective id -> status (1 shown, 2 done)
    stage: int | None = None  # the stage it is at now (GetStage); None from an older plugin


QuestStates = dict[str, QuestState]  # form key -> state


def parse_quest_states(raw: list | None) -> QuestStates:
    """Turns the plugin's "quests" list into states keyed like the FormIndex."""
    states: QuestStates = {}
    for item in raw or []:
        key = item.get("key") or {}
        if key.get("mod"):
            states[form_key(key["mod"], int(key["id"]))] = QuestState(
                set(item.get("done") or []), bool(item.get("completed")), bool(item.get("running")),
                {int(i): int(s) for i, s in item.get("objectives") or []},
                int(item["stage"]) if isinstance(item.get("stage"), (int, float)) else None)
    return states


# Camping recipes an NPC may teach (lore `teaches:`), each in FNVAI_Camping.esp, and what it is, for the NPC.
TEACHABLE = {
    "bedroll": "a bedroll, made at a workbench from two tanned gecko hides (or three coyote hides), a leather "
               "belt and duct tape",
}


@dataclass(frozen=True)
class Good:
    """Something an NPC can hand over or sell (lore `goods:`), resolved against the game's files."""
    edid: str
    key: dict  # {"mod", "id"} for the plugin
    name: str  # localized
    price: int  # caps per piece; 0 = they would only give it away
    max_count: int
    kind: str = ""  # for what the player carries: aid (food, drink, chems), misc, ammo, weapon, armor, book


@dataclass(frozen=True)
class CustomAction:
    """A deed of the lore's own (lore/actions.yaml), made of steps the game plugin allows: {player} pays
    for the drinks, then the player, or everyone around, drinks one."""
    id: str
    description: str             # for the actions model; {player} is filled in
    drinks: tuple[Good, ...]     # what can be poured; Good.price is per drink
    everyone: bool = False       # a round: everyone around who heard it drinks, the player too
    done: str = ""               # what everyone present remembers; {player}, {amount}, {drink}, {count}


@dataclass
class NpcContext:
    edid: str = ""
    bio: str = ""
    speech: str = ""
    mute: bool = False  # animals and other creatures that cannot talk
    merchant: bool = False  # may open the barter menu
    teaches: list[str] = field(default_factory=list)  # camping recipes they can teach (lore `teaches:`)
    goods: list[Good] = field(default_factory=list)
    actions: list[CustomAction] = field(default_factory=list)  # lore/actions.yaml ones this NPC offers
    faction_lines: list[str] = field(default_factory=list)
    region_facts: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)  # region ids, e.g. for who hears a rumour
    world_facts: list[str] = field(default_factory=list)
    glossary: dict[str, str] = field(default_factory=dict)  # English term -> localized term
    family: list[Relative] = field(default_factory=list)  # lore `family:`
    jobs: list[str] = field(default_factory=list)  # the player's quests this NPC has a part in


@dataclass(frozen=True)
class Relative:
    edid: str
    name: str      # localized, as the game shows it
    relation: str  # who they are to the NPC: mother, son...


@dataclass
class Region:
    id: str
    cell_prefixes: list[str]
    facts: list


class Lore:
    def __init__(self, lore_dir: Path, index: FormIndex | None = None):
        self.index = index or FormIndex()
        self.quest_book = None  # QuestBook, once the game's files are read: who has a part in which quest
        self.line_book = None  # LineBook, likewise: what each NPC says in the game itself
        self.lore_dir = lore_dir
        self.reload()

    def reload(self) -> None:
        """Reads the lore files again (after editing them in the settings panel)."""
        lore_dir = self.lore_dir
        world = _load(lore_dir / "world.yaml")
        self._aliases: dict[str, str] = world.get("names") or {}
        self._world_facts: list = world.get("facts") or []
        self._glossary: dict[str, dict[str, str]] = world.get("glossary") or {}
        self._speech_words: dict[str, list[str]] = world.get("speech_words") or {}
        self._factions: dict[str, str] = {k.lower(): v for k, v in (_load(lore_dir / "factions.yaml") or {}).items()}
        self._regions: dict[str, Region] = {}
        for path in sorted((lore_dir / "regions").glob("*.yaml")):
            raw = _load(path)
            region = Region(raw["id"], [p.lower() for p in raw.get("cell_prefixes") or []], raw.get("facts") or [])
            self._regions[region.id] = region
        self._npcs: dict[str, dict] = {}
        for path in sorted((lore_dir / "npcs").glob("*.yaml")):
            for edid, entry in (_load(path) or {}).items():
                self._npcs[edid.lower()] = entry or {}
        self._actions: dict[str, dict] = _load(lore_dir / "actions.yaml") or {}
        self._bad_conditions: set[str] = set()
        log.info("lore: %d bios, %d regions, %d factions, %d world facts, %d quests in conditions",
                 len(self._npcs), len(self._regions), len(self._factions), len(self._world_facts),
                 len(self.quest_edids()))

    # --- names -------------------------------------------------------------------------------

    def resolve(self, text: str) -> str:
        """Replaces {EditorID} / {Alias} with the localized in-game name."""
        def name_for(match: re.Match) -> str:
            key = match.group(1)
            info = self.index.by_ref(self._aliases[key]) if key in self._aliases else self.index.by_edid(key)
            if info and info.name:
                return info.name
            # Unknown to this install (or index not built yet): readable English instead of a raw ID.
            return _CAMEL_WORDS.sub(" ", key)
        return _PLACEHOLDER.sub(name_for, text)

    def _name_of(self, edid: str) -> str:
        """The in-game name for an EditorID, even one {placeholders} can't hold ("1EFrankWeathers")."""
        info = self.index.by_edid(edid)
        return info.name if info and info.name else _CAMEL_WORDS.sub(" ", edid)

    def _edid(self, key: dict | None) -> str:
        info = self.index.get(key)
        return info.edid if info else ""

    # --- quest conditions --------------------------------------------------------------------

    def _holds(self, condition: str, quests: QuestStates) -> bool:
        match = _CONDITION.match(condition)
        if not match:
            if condition not in self._bad_conditions:
                self._bad_conditions.add(condition)
                log.warning("unreadable lore condition %r (expected e.g. 'VCG02.done(50)')", condition)
            return False
        negated, quest, stage, completed, running = match.groups()
        key = self.index.key_of(quest)
        state = quests.get(key, QuestState()) if key else QuestState()
        if stage is not None:
            value = int(stage) in state.done
        elif completed:
            value = state.completed
        else:
            value = state.running
        return value != bool(negated)

    def _texts(self, items, quests: QuestStates) -> list[str]:
        """Strings that apply now, from a string or a list of strings / {text, if} items."""
        if not items:
            return []
        if isinstance(items, str):
            items = [items]
        texts = []
        for item in items:
            if isinstance(item, str):
                texts.append(item)
                continue
            conditions = item.get("if") or []
            if isinstance(conditions, str):
                conditions = [conditions]
            if all(self._holds(c, quests) for c in conditions):
                texts.append(item.get("text", ""))
        return [self.resolve(t).strip() for t in texts if t and t.strip()]

    def quest_edids(self) -> set[str]:
        """Every quest some lore text depends on."""
        found: set[str] = set()

        def scan(items) -> None:
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict):
                    conditions = item.get("if") or []
                    for condition in [conditions] if isinstance(conditions, str) else conditions:
                        match = _CONDITION.match(condition)
                        if match:
                            found.add(match.group(2))

        scan(self._world_facts)
        for region in self._regions.values():
            scan(region.facts)
        for entry in self._npcs.values():
            scan(entry.get("bio"))
            scan(entry.get("speech"))
        return found

    def watched_quests(self) -> list[dict]:
        """Quest keys for the plugin, in its {"mod", "id"} format."""
        keys = []
        for edid in sorted(self.quest_edids()):
            key = self.index.key_of(edid)
            if key:
                mod, _, local_id = key.rpartition(":")
                keys.append({"mod": mod, "id": int(local_id, 16)})
            else:
                log.warning("quest %s from lore conditions is not in the game's master files", edid)
        return keys

    # --- per-NPC context ---------------------------------------------------------------------

    def _regions_for(self, npc: dict, home: str | None) -> list[Region]:
        found: list[Region] = []
        cell_edid = self._edid((npc.get("location") or {}).get("cell_key")).lower()
        if cell_edid:
            found += [r for r in self._regions.values() if any(cell_edid.startswith(p) for p in r.cell_prefixes)]
        if home and home in self._regions and self._regions[home] not in found:
            found.append(self._regions[home])
        return found

    def context_for(self, npc: dict, language: str = "en", quests: QuestStates | None = None) -> NpcContext:
        quests = quests or {}
        edid = self._edid(npc.get("base_key"))
        entry = self._npcs.get(edid.lower(), {})
        mute = npc.get("kind") == "creature" and not entry.get("speaks", False)

        factions = []
        for faction in npc.get("factions") or []:
            line = self._factions.get(self._edid(faction.get("key")).lower())
            if line and line not in factions:
                factions.append(line)

        regions = self._regions_for(npc, entry.get("region"))
        return NpcContext(
            edid=edid,
            bio=" ".join(self._texts(entry.get("bio"), quests)),
            speech=" ".join(self._texts(entry.get("speech"), quests)),
            mute=mute,
            merchant=bool(entry.get("merchant", False)),
            teaches=[str(r) for r in entry.get("teaches") or [] if str(r) in TEACHABLE],
            goods=self._goods(entry.get("goods")),
            actions=self._custom_actions(edid),
            faction_lines=[self.resolve(line) for line in factions],
            region_facts=[fact for region in regions for fact in self._texts(region.facts, quests)],
            regions=[region.id for region in regions],
            world_facts=self._texts(self._world_facts, quests),
            glossary=self._glossary.get(language) or {},
            family=[Relative(str(who), self._name_of(str(who)), str(relation).lower())
                    for who, relation in (entry.get("family") or {}).items() if who and relation],
            jobs=self._jobs(npc, quests),
        )

    def _jobs(self, npc: dict, quests: QuestStates) -> list[str]:
        key = npc.get("base_key") or {}
        if self.quest_book is None or not key.get("mod"):
            return []
        return self.quest_book.jobs_for(form_key(key["mod"], int(key["id"])), quests)

    def quests_seen(self, npc: dict, news: list, quests: QuestStates) -> list[str]:
        """A companion's view of the player's quests: what they were there for (memory's QuestNews)."""
        if self.quest_book is None or not news:
            return []
        key = npc.get("base_key") or {}
        npc_key = form_key(key["mod"], int(key["id"])) if key.get("mod") else ""
        return self.quest_book.seen_along(news, quests, npc_key)

    def kin(self, npc: dict, actors: list[dict]) -> list[tuple[dict, str]]:
        """Which of `actors` are `npc`'s family (lore `family:`), with who they are to them."""
        entry = self._npcs.get(self._edid(npc.get("base_key")).lower(), {})
        family = {str(k).lower(): str(v).lower() for k, v in (entry.get("family") or {}).items()}
        if not family:
            return []
        return [(a, family[self._edid(a.get("base_key")).lower()]) for a in actors
                if a.get("ref_id") != npc.get("ref_id") and self._edid(a.get("base_key")).lower() in family]

    def _custom_actions(self, edid: str) -> list[CustomAction]:
        """The actions of lore/actions.yaml whose `who:` names this NPC, with drinks this install has."""
        found = []
        for action_id, spec in self._actions.items():
            spec = spec or {}
            if edid.lower() not in {str(w).lower() for w in spec.get("who") or []}:
                continue
            drinks = tuple(g for g in self._goods([{"item": item, "price": price, "max": 1}
                                                   for item, price in (spec.get("drinks") or {}).items()])
                           if self.index.by_edid(g.edid).type == "ALCH")
            if not drinks:
                continue  # nothing to pour in this install
            found.append(CustomAction(action_id, str(spec.get("description") or "").strip(), drinks,
                                      bool(spec.get("everyone")), str(spec.get("done") or "").strip()))
        return found

    def _goods(self, items: list | None) -> list[Good]:
        goods = []
        for item in items or []:
            edid = str(item.get("item", ""))
            key = self.index.key_of(edid)
            info = self.index.by_edid(edid)
            if not key or info is None or info.type not in ITEM_TYPES:
                continue  # unknown to this install, or not an inventory item
            mod, _, local_id = key.rpartition(":")
            goods.append(Good(edid, {"mod": mod, "id": int(local_id, 16)}, info.name or edid,
                              int(item.get("price", 0)), int(item.get("max", 1))))
        return goods

    def speech_vocabulary(self, npc: dict, language: str, limit: int = 60) -> list[str]:
        """Words the player is likely to say to this NPC, to prime speech recognition:
        the NPC's name, names of people and places in their region, glossary terms."""
        words: list[str] = [npc.get("name") or ""]
        entry = self._npcs.get(self._edid(npc.get("base_key")).lower(), {})
        regions = self._regions_for(npc, entry.get("region"))
        region_ids = {r.id for r in regions}
        texts = [_raw_text(fact) for r in regions for fact in r.facts]
        for edid, e in self._npcs.items():
            if e.get("region") in region_ids:
                texts.append("{" + edid + "}")
                texts += [_raw_text(item) for item in (e.get("bio") if isinstance(e.get("bio"), list) else [e.get("bio", "")])]
        for text in texts:
            for key in _PLACEHOLDER.findall(text):
                words.append(self.resolve("{" + key + "}"))
        words += list((self._glossary.get(language) or {}).values())
        words += self._speech_words.get(language) or []

        unique: list[str] = []
        for word in words:
            word = word.strip()
            # Unresolved placeholders fall back to English ("GS Prospector Saloon"): useless to a Russian recognizer.
            if not word or word in unique or (language != "en" and word.isascii()):
                continue
            unique.append(word)
        return unique[:limit]


def _raw_text(item) -> str:
    return item if isinstance(item, str) else (item or {}).get("text", "")


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
