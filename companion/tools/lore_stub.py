"""Writes starter entries for lore/npcs/*.yaml from the game's own data.

    python tools/lore_stub.py --data-dir D:/Game/FNVEE/Data --near Примм
    python tools/lore_stub.py --data-dir D:/Game/FNVEE/Data --name Ринго
    python tools/lore_stub.py --data-dir D:/Game/FNVEE/Data --edid Primm --out lore/npcs/primm.yaml

Each entry gets the NPC's EditorID as its key, a comment with what the game knows
(localized name, sex, race, voice type, factions, where they stand) and [...]
gaps for you to write. NPCs that already have an entry are skipped, and so are
crowds sharing one name ("Житель Гудспрингс") unless you pass --generic.
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fnvai.esm import DEFAULT_MASTERS, FormIndex, NpcRecord, read_npcs  # noqa: E402
from fnvai.lore import Lore  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]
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


def places(index: FormIndex, npc: NpcRecord) -> list[str]:
    found = []
    for cell in npc.cell_keys:
        info = index._forms.get(cell)
        if info and info.name:
            found.append(info.name)
    found += [f"у «{describe(index, marker)}»" for marker in npc.near_marker_keys]
    return list(dict.fromkeys(found))


def guess_region(lore: Lore, index: FormIndex, npc: NpcRecord) -> str | None:
    cell_edids = [index._forms[c].edid.lower() for c in npc.cell_keys if c in index._forms]
    marker_names = " ".join(describe(index, m) for m in npc.near_marker_keys).lower()
    for region in lore._regions.values():
        if any(e.startswith(p) for e in cell_edids for p in region.cell_prefixes):
            return region.id
        if region.id.lower() in marker_names or any(p in marker_names for p in region.cell_prefixes if len(p) > 3):
            return region.id
    return None


def stub(lore: Lore, index: FormIndex, npc: NpcRecord) -> str:
    factions = [(index._forms.get(k), rank) for k, rank in npc.faction_keys]
    faction_text = ", ".join(f.edid for f, _ in factions if f and meaningful_faction(f.edid)) or "нет"
    merchant = any(f and any(h in f.edid.lower() for h in MERCHANT_HINTS) for f, _ in factions)
    region = guess_region(lore, index, npc)
    lines = [
        f"# {npc.name or npc.edid} — {'женщина' if npc.female else 'мужчина'}, {describe(index, npc.race_key)}"
        f" · голос {describe(index, npc.voice_key) if npc.voice_key else '—'}",
        f"# Где: {', '.join(places(index, npc)) or 'не размещён (появляется скриптом или в уровневом списке)'}",
        f"# Фракции: {faction_text}",
    ]
    if npc.template_key:
        lines.append(f"# Шаблон: {describe(index, npc.template_key)} (часть черт берётся оттуда)")
    lines.append(f"{npc.edid}:")
    lines.append(f"  region: {region}" if region else "  # region: [ID региона из lore/regions]")
    lines += ["  bio: >-", "    [Who they are, what they do here, what they know and care about.]",
              "  speech: [How they talk.]"]
    if merchant:
        lines.append("  merchant: true  # судя по фракциям, торгует — проверьте")
    return "\n".join(lines)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True, help="the game's Data folder")
    parser.add_argument("--code-page", default="cp1251", help="cp1251 for Cyrillic localizations, cp1252 otherwise")
    parser.add_argument("--near", help="part of a place name: a map marker, an interior, a cell EditorID")
    parser.add_argument("--name", help="part of the NPC's name in your localization")
    parser.add_argument("--edid", help="start of the NPC's EditorID")
    parser.add_argument("--generic", action="store_true", help="include crowds sharing one name, and corpses")
    parser.add_argument("--out", type=Path, help="append the entries to this YAML file instead of printing")
    args = parser.parse_args()
    if not (args.near or args.name or args.edid):
        parser.error("say which NPCs: --near, --name or --edid")

    index = FormIndex.build(args.data_dir, args.code_page, COMPANION_DIR / "cache")
    lore = Lore(COMPANION_DIR / "lore", index)
    npcs: list[NpcRecord] = []
    for master in DEFAULT_MASTERS:
        if (args.data_dir / master).exists():
            npcs += read_npcs(args.data_dir / master, args.code_page)

    name_counts = collections.Counter(n.name for n in npcs if n.name)
    chosen = []
    for npc in npcs:
        if not npc.name:
            continue  # templates and test actors without a name
        if not args.generic and npc.name.lower().startswith(CORPSE_PREFIXES):
            continue  # set-dressing bodies have nothing to say
        if args.edid and not npc.edid.lower().startswith(args.edid.lower()):
            continue
        if args.name and args.name.lower() not in npc.name.lower():
            continue
        if args.near:
            needle = args.near.lower()
            where = " ".join(places(index, npc)).lower() + " " + " ".join(
                index._forms[c].edid.lower() for c in npc.cell_keys if c in index._forms)
            if needle not in where:
                continue
        chosen.append(npc)

    existing = {key.lower() for key in lore._npcs}
    fresh = [n for n in chosen if n.edid.lower() not in existing]
    crowd = [n for n in fresh if name_counts[n.name] >= 3]
    if not args.generic:
        fresh = [n for n in fresh if name_counts[n.name] < 3]

    text = "\n\n".join(stub(lore, index, npc) for npc in sorted(fresh, key=lambda n: n.name)) + "\n"
    print(f"# {len(chosen)} found, {len(chosen) - len([n for n in chosen if n.edid.lower() not in existing])} "
          f"already in lore, {len(fresh)} stubs"
          + (f", {len(crowd)} crowd NPCs left out (--generic)" if crowd and not args.generic else ""), file=sys.stderr)
    if not fresh:
        return 0
    if args.out:
        prefix = "" if args.out.exists() else (
            "# yaml-language-server: $schema=../schema/npcs.schema.json\n"
            "# Character bios keyed by EditorID. Format: docs/lore-format.md\n\n")
        with open(args.out, "a", encoding="utf-8") as file:
            file.write(prefix + text)
        print(f"# appended to {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
