"""Checks the lore library (companion/lore) against the game's files.

    python tools/lore_check.py --data-dir D:/Game/FNVEE/Data

ERR  = will not work: unknown NPC, quest, item or region; a condition the companion can't read.
WARN = works, but probably not as meant: a {placeholder} with no localized name, unfilled [...]
       left by lore_stub.py, a creature without `speaks: true`.
Exit code 1 when there are errors.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fnvai.esm import ITEM_TYPES, FormIndex  # noqa: E402
from fnvai.lore import _CONDITION, _PLACEHOLDER  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]
LORE = COMPANION_DIR / "lore"
NPC_FIELDS = {"region", "bio", "speech", "speaks", "merchant", "goods"}
_GAP = re.compile(r"\[[A-ZА-Я][^\]]*\]")  # "[Who they are...]" left by lore_stub.py


class Report:
    def __init__(self):
        self.errors = 0
        self.warnings = 0

    def err(self, where: str, text: str) -> None:
        self.errors += 1
        print(f"ERR  {where}: {text}")

    def warn(self, where: str, text: str) -> None:
        self.warnings += 1
        print(f"WARN {where}: {text}")


def texts(value) -> list[tuple[str, list[str]]]:
    """(text, conditions) for a string or a list of strings / {text, if} parts."""
    if value is None:
        return []
    if isinstance(value, str):
        return [(value, [])]
    found = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            found.append((item, []))
        elif isinstance(item, dict):
            conditions = item.get("if") or []
            found.append((str(item.get("text", "")), [conditions] if isinstance(conditions, str) else list(conditions)))
    return found


def check_text(report: Report, index: FormIndex, aliases: dict, where: str, value) -> None:
    for text, conditions in texts(value):
        for key in _PLACEHOLDER.findall(text):
            if key in aliases:
                info = index.by_ref(aliases[key])
                if info is None:
                    report.err(where, f"{{{key}}}: names:{key} points to {aliases[key]}, which is not in the game")
                elif not info.name:
                    report.warn(where, f"{{{key}}}: {aliases[key]} has no name in this localization")
                continue
            info = index.by_edid(key)
            if info is None:
                report.warn(where, f"{{{key}}}: no such EditorID; it will read as plain English words")
            elif not info.name:
                report.warn(where, f"{{{key}}}: {info.type} {key} has no localized name; add an alias in world.yaml names:")
        for gap in _GAP.findall(text):
            report.warn(where, f"unfilled {gap[:40]}")
        for condition in conditions:
            match = _CONDITION.match(str(condition))
            if not match:
                report.err(where, f"condition {condition!r}: expected QUEST.done(N), QUEST.completed or QUEST.running")
                continue
            quest = index.by_edid(match.group(2))
            if quest is None or quest.type != "QUST":
                report.err(where, f"condition {condition!r}: no quest {match.group(2)} in the game")


def load(path: Path, report: Report) -> dict:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        report.err(path.name, f"not valid YAML: {error}")
        return {}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True, help="the game's Data folder")
    parser.add_argument("--code-page", default="cp1251")
    parser.add_argument("--lore-dir", type=Path, default=LORE, help="lore folder to check (default: companion/lore)")
    args = parser.parse_args()
    lore = args.lore_dir

    report = Report()
    index = FormIndex.build(args.data_dir, args.code_page, COMPANION_DIR / "cache")
    world = load(lore / "world.yaml", report)
    aliases = world.get("names") or {}
    for alias, ref in aliases.items():
        if index.by_ref(str(ref)) is None:
            report.err("world.yaml names", f"{alias}: {ref} is not in the game")
    check_text(report, index, aliases, "world.yaml facts", world.get("facts"))

    for edid in load(lore / "factions.yaml", report):
        info = index.by_edid(edid)
        if info is None or info.type != "FACT":
            report.err("factions.yaml", f"{edid}: no such faction")

    regions = {}
    for path in sorted((lore / "regions").glob("*.yaml")):
        raw = load(path, report)
        regions[raw.get("id")] = path.name
        check_text(report, index, aliases, f"{path.name} facts", raw.get("facts"))

    npc_count = 0
    seen: dict[str, str] = {}
    for path in sorted((lore / "npcs").glob("*.yaml")):
        for edid, entry in load(path, report).items():
            npc_count += 1
            where = f"{path.name} {edid}"
            if edid.lower() in seen:
                report.err(where, f"also defined in {seen[edid.lower()]}; the later one wins")
            seen[edid.lower()] = path.name
            entry = entry or {}
            info = index.by_edid(edid)
            if info is None or info.type not in ("NPC_", "CREA"):
                report.err(where, "no NPC or creature with this EditorID in the game")
            elif info.type == "CREA" and not entry.get("speaks"):
                report.warn(where, "a creature: mute unless you add speaks: true")
            for field in set(entry) - NPC_FIELDS:
                report.err(where, f"unknown field {field!r} (known: {', '.join(sorted(NPC_FIELDS))})")
            if entry.get("region") and entry["region"] not in regions:
                report.err(where, f"region {entry['region']!r} has no file in lore/regions")
            if not entry.get("bio"):
                report.warn(where, "no bio")
            check_text(report, index, aliases, where, entry.get("bio"))
            check_text(report, index, aliases, where, entry.get("speech"))
            for good in entry.get("goods") or []:
                item = index.by_edid(str(good.get("item", "")))
                if item is None or item.type not in ITEM_TYPES:
                    report.err(where, f"goods: {good.get('item')!r} is not an inventory item in the game")

    print(f"\n{npc_count} NPCs, {len(regions)} regions: {report.errors} errors, {report.warnings} warnings")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
