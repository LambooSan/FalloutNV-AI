"""The game's own NPCs, read from its master files: who they are, how they sound, where they stand.

tools/lore_stub.py writes starter lore entries from them; the settings panel's Characters page shows
them next to each NPC's lore entry, and creates entries for NPCs the library doesn't have yet.
Reading every master takes a couple of seconds, so the catalog is cached like the FormIndex.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .esm import DEFAULT_MASTERS, FormIndex, NpcRecord, form_key, read_npcs

log = logging.getLogger(__name__)

_CACHE_VERSION = 1
MERCHANT_HINTS = ("vendor", "merchant", "trader", "caravan")
CORPSE_PREFIXES = ("труп", "corpse", "dead ")


def meaningful_faction(edid: str) -> bool:
    """Factions that say something about the person, not scripting helpers (dialogue groups, armor, idles)."""
    lowered = edid.lower()
    return not (lowered.endswith("dialoguefaction") or lowered.startswith("armor")
                or lowered in ("generalidlefaction", "smokerfaction"))


def describe(index: FormIndex, key: str) -> str:
    info = index._forms.get(key)
    if info is None:
        return key
    return info.name or info.edid


@dataclass
class GameNpc:
    """An NPC_ record as a bio author sees it: names instead of form keys."""
    edid: str
    key: str                     # form key, "falloutnv.esm:104E84"
    name: str                    # localized
    female: bool
    race: str = ""
    voice: str = ""              # voice type EditorID, e.g. MaleUniqueDocMitchell
    template: str = ""           # levelled / templated NPCs take traits from this one
    factions: list[str] = field(default_factory=list)  # EditorIDs of the meaningful ones
    faction_names: list[str] = field(default_factory=list)
    places: list[str] = field(default_factory=list)    # named cells, and "у «marker»" outdoors
    cells: list[str] = field(default_factory=list)     # cell EditorIDs, for the region
    refs: list[str] = field(default_factory=list)      # form keys of their placed references

    @classmethod
    def of(cls, record: NpcRecord, index: FormIndex) -> "GameNpc":
        factions = [index._forms.get(key) for key, _ in record.faction_keys]
        factions = [f for f in factions if f and meaningful_faction(f.edid)]
        voice = index._forms.get(record.voice_key)
        places = [index._forms[c].name for c in record.cell_keys if c in index._forms and index._forms[c].name]
        places += [f"у «{describe(index, marker)}»" for marker in record.near_marker_keys]
        return cls(
            edid=record.edid, key=record.key, name=record.name, female=record.female,
            race=describe(index, record.race_key) if record.race_key else "",
            voice=voice.edid if voice else "",
            template=describe(index, record.template_key) if record.template_key else "",
            factions=[f.edid for f in factions], faction_names=[f.name or f.edid for f in factions],
            places=list(dict.fromkeys(places)),
            cells=[index._forms[c].edid for c in record.cell_keys if c in index._forms],
            refs=list(record.ref_keys))

    @property
    def merchant_hint(self) -> bool:
        return any(h in f.lower() for f in self.factions for h in MERCHANT_HINTS)

    def region(self, lore) -> str | None:
        """The lore region this NPC most likely belongs to, from where the game places them."""
        cells = [c.lower() for c in self.cells]
        markers = " ".join(p for p in self.places if p.startswith("у «")).lower()
        for region in lore._regions.values():
            if any(c.startswith(p) for c in cells for p in region.cell_prefixes):
                return region.id
            if region.id.lower() in markers or any(p in markers for p in region.cell_prefixes if len(p) > 3):
                return region.id
        return None

    def comment(self) -> list[str]:
        """What the game knows about them, as comment lines above a lore entry."""
        lines = [f"{self.name or self.edid} — {'женщина' if self.female else 'мужчина'}, {self.race or '?'}"
                 f" · голос {self.voice or '—'}",
                 f"Где: {', '.join(self.places) or 'не размещён (появляется скриптом или в уровневом списке)'}",
                 f"Фракции: {', '.join(self.factions) or 'нет'}"]
        if self.template:
            lines.append(f"Шаблон: {self.template} (часть черт берётся оттуда)")
        return lines


def stub(lore, npc: GameNpc) -> str:
    """A starter lore entry with [...] gaps to fill, under comment lines saying what the game knows."""
    region = npc.region(lore)
    lines = [f"# {line}" for line in npc.comment()]
    lines.append(f"{npc.edid}:")
    lines.append(f"  region: {region}" if region else "  # region: [ID региона из lore/regions]")
    lines += ["  bio: >-", "    [Who they are, what they do here, what they know and care about.]",
              "  speech: [How they talk.]"]
    if npc.merchant_hint:
        lines.append("  merchant: true  # судя по фракциям, торгует — проверьте")
    return "\n".join(lines)


class Catalog:
    def __init__(self, npcs: list[GameNpc] | None = None, masters: tuple[str, ...] = DEFAULT_MASTERS):
        self.npcs = npcs or []
        self._masters = [m.lower() for m in masters]
        self._by_edid = {n.edid.lower(): n for n in self.npcs}
        self._by_ref = {ref: n for n in self.npcs for ref in n.refs}

    def __len__(self) -> int:
        return len(self.npcs)

    def by_edid(self, edid: str) -> GameNpc | None:
        return self._by_edid.get(edid.lower())

    def by_ref(self, ref_id: int) -> GameNpc | None:
        """Who a placed reference is. The top byte of a ref ID is its plugin's load order slot, which only
        the game knows for the DLCs; FalloutNV.esm is always first, the others are tried in turn."""
        if ref_id >> 24 == 0:
            return self._by_ref.get(form_key(self._masters[0], ref_id))
        found = {id(n): n for m in self._masters[1:] if (n := self._by_ref.get(form_key(m, ref_id)))}
        return next(iter(found.values())) if len(found) == 1 else None

    def generic_names(self) -> frozenset[str]:
        """Names several NPC records share: not a person's own name but what they are ("Житель Гудспрингс",
        "Боец НКР"), mostly a role and a place or faction."""
        counts: dict[str, int] = {}
        for npc in self.npcs:
            if npc.name:
                counts[npc.name] = counts.get(npc.name, 0) + 1
        return frozenset(name for name, count in counts.items() if count > 1)

    def search(self, needle: str, limit: int = 40) -> list[GameNpc]:
        needle = needle.strip().lower()
        if not needle:
            return []
        hits = [n for n in self.npcs if n.name and (needle in n.name.lower() or needle in n.edid.lower())]
        hits.sort(key=lambda n: (not n.name.lower().startswith(needle) and not n.edid.lower().startswith(needle),
                                 n.name.lower()))
        return hits[:limit]

    @classmethod
    def build(cls, data_dir: Path, encoding: str, cache_dir: Path, index: FormIndex,
              masters: tuple[str, ...] = DEFAULT_MASTERS) -> "Catalog":
        files = [data_dir / name for name in masters if (data_dir / name).exists()]
        signature = [_CACHE_VERSION, encoding] + [[f.name, f.stat().st_size, int(f.stat().st_mtime)] for f in files]
        cache = cache_dir / "npc_catalog.json"
        if cache.exists():
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                if cached.get("signature") == signature:
                    return cls([GameNpc(**n) for n in cached["npcs"]], masters)
            except (OSError, ValueError, TypeError):
                log.warning("NPC catalog cache unreadable, rebuilding")
        records: list[NpcRecord] = []
        for file in files:
            records += read_npcs(file, encoding)
        npcs = [GameNpc.of(record, index) for record in records]
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"signature": signature, "npcs": [asdict(n) for n in npcs]}, ensure_ascii=False),
                         encoding="utf-8")
        log.info("NPC catalog: %d NPCs from %d masters", len(npcs), len(files))
        return cls(npcs, masters)
