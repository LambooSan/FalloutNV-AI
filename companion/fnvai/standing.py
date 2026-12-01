"""Where the player stands with an NPC's people: reputation and grudges, from the NPC's factions.

The plugin reports, per faction, the reputation it feeds (fame, infamy and their 0..3 levels) and
the crime flags the game keeps against the player ("attacked", "murdered" a member; "enemy" from
quest scripts). Members of a faction with a grudge attack the player on sight.
"""

from __future__ import annotations

# The game's reputation names, by infamy level (rows) and fame level (columns).
TITLES = [
    ["Neutral", "Accepted", "Liked", "Idolized"],
    ["Shunned", "Mixed", "Smiling Troublemaker", "Good-Natured Rascal"],
    ["Hated", "Sneering Punk", "Unpredictable", "Dark Hero"],
    ["Vilified", "Merciful Thug", "Soft-Hearted Devil", "Wild Child"],
]


def reputation(npc: dict) -> dict | None:
    """The reputation of the NPC's first faction that has one; the plugin changes this one."""
    return next((f["reputation"] for f in npc.get("factions") or [] if f.get("reputation")), None)


def grudges(npc: dict) -> set[str]:
    return {g for f in npc.get("factions") or [] for g in f.get("grudge") or []}


def title(rep: dict) -> str:
    def level(key: str) -> int:
        try:
            return max(0, min(int(rep.get(key) or 0), 3))
        except (TypeError, ValueError):
            return 0

    return TITLES[level("infamy_level")][level("fame_level")]


def describe(npc: dict, player_name: str) -> list[str]:
    """Lines for the NPC's prompt."""
    lines = []
    rep = reputation(npc)
    if rep:
        lines.append(f"Among {rep.get('name') or 'your people'}, {player_name} is {title(rep)} "
                     f"(fame {rep.get('fame', 0):g}, infamy {rep.get('infamy', 0):g}).")
    held = grudges(npc)
    if "murdered" in held:
        lines.append(f"{player_name} killed one of your people. Your people attack them on sight.")
    elif "attacked" in held:
        lines.append(f"{player_name} attacked one of your people. Your people attack them on sight.")
    if "enemy" in held:
        lines.append(f"Your people consider {player_name} an enemy.")
    if held & {"murdered", "attacked"}:
        lines.append(f"You can settle this: if {player_name} pays, apologizes or otherwise gives a reason you'd "
                     "accept, say plainly that it's over, and your people really stop hunting them.")
    return lines
