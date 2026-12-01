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

from fnvai.esm import FormIndex  # noqa: E402
from fnvai.lore import Lore  # noqa: E402
from fnvai.npcs import CORPSE_PREFIXES, Catalog, stub  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]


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
    npcs = Catalog.build(args.data_dir, args.code_page, COMPANION_DIR / "cache", index).npcs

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
            where = " ".join(npc.places).lower() + " " + " ".join(c.lower() for c in npc.cells)
            if needle not in where:
                continue
        chosen.append(npc)

    existing = {key.lower() for key in lore._npcs}
    fresh = [n for n in chosen if n.edid.lower() not in existing]
    crowd = [n for n in fresh if name_counts[n.name] >= 3]
    if not args.generic:
        fresh = [n for n in fresh if name_counts[n.name] < 3]

    text = "\n\n".join(stub(lore, npc) for npc in sorted(fresh, key=lambda n: n.name)) + "\n"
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
