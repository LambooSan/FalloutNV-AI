"""How the player is doing, as the people around them see it.

The plugin reports the player's health, crippled limbs, rads, hardcore needs (thirst, hunger, sleep) and
what they are under (an addiction, a chem or a drink wearing off). Companions travelling with the player
notice all of it and may speak up about it, or patch them up from their own pack; anyone else sees only
what shows (a limp, blood, a sick face).
"""

from __future__ import annotations

from dataclasses import dataclass

# Hardcore needs and rads go 0..1000; the game's stages start at these.
_STAGES = ((800, 3), (600, 3), (400, 2), (200, 1))

_LIMBS = {
    "head": "took a bad blow to the head: dazed, the world swims before their eyes",
    "torso": "has a crippled torso: every breath hurts",
    "left_arm": "has a crippled left arm: they can hardly hold a weapon steady",
    "right_arm": "has a crippled right arm: they can hardly hold a weapon steady",
    "left_leg": "has a crippled left leg and limps",
    "right_leg": "has a crippled right leg and limps",
}

_NEEDS = {
    "rads": ("has taken some radiation", "has radiation sickness: weak and nauseous",
             "is badly irradiated: pale, sick, close to dying of it"),
    "thirst": ("is thirsty", "is badly dehydrated: cracked lips, a dry voice", "is dying of thirst"),
    "hunger": ("is hungry", "is starving: weak and short-tempered", "is wasting away from hunger"),
    "sleep": ("is tired", "is exhausted: red eyes, yawning, slow", "is about to drop from lack of sleep"),
}


@dataclass(frozen=True)
class Issue:
    key: str       # what it is ("limb:left_leg", "rads"): raised again only when it gets worse
    level: int     # 1 mild .. 3 serious
    text: str      # what is wrong, after the player's name
    visible: bool  # shows to anyone, not only to those travelling with the player


def issues(player: dict | None) -> list[Issue]:
    """What ails the player, worst first."""
    player = player or {}
    found: list[Issue] = []
    health = player.get("health")
    if isinstance(health, (int, float)) and health < 0.5:
        found.append(Issue("health", 3 if health < 0.25 else 2,
                           "is badly wounded, bleeding and barely on their feet" if health < 0.25 else
                           "is wounded and bleeding", True))
    condition = player.get("condition") or {}
    for limb in condition.get("crippled") or []:
        if limb in _LIMBS:
            found.append(Issue(f"limb:{limb}", 2, _LIMBS[limb], True))
    for need, texts in _NEEDS.items():
        value = condition.get(need)
        if not isinstance(value, (int, float)):
            continue
        level = next((level for at, level in _STAGES if value >= at), 0)
        if level:
            found.append(Issue(need, level, texts[level - 1], level >= 2 and need != "rads" or level >= 3))
    for effect in condition.get("effects") or []:
        name = str((effect or {}).get("name") or "").strip()
        if not name:
            continue
        if effect.get("kind") == "addiction":
            found.append(Issue(f"addiction:{name}", 2, f"is hooked: {name}", False))
        else:
            found.append(Issue(f"effect:{name}", 1, f"has recently taken {name} (still feeling it)", False))
    found.sort(key=lambda i: -i.level)
    return found


TIRED_HOURS = 18   # awake this long, a companion wants to turn in
NIGHT = (0, 5)     # from midnight to five, anyone on the road thinks of a camp
FIRE_REST_RATE = 0.5  # an hour sitting by a campfire is worth half an hour's sleep against tiredness
FIRE_NEAR = 1000.0    # units (~14 m): close enough to a campfire to sit by it


def own_issues(npc: dict, clock: float | None = None) -> list[Issue]:
    """What ails a companion themselves: their wounds, and being tired (`npc["awake_hours"]`, set by the
    server from when they last slept; `clock`: the time of day)."""
    found: list[Issue] = []
    health = npc.get("health")
    if isinstance(health, (int, float)) and health < 0.5 and not npc.get("in_combat"):
        found.append(Issue("self:health", 3 if health < 0.25 else 2,
                           f"you are badly wounded ({round(health * 100)}% of your health left): it hurts to walk"
                           if health < 0.25 else f"you are wounded ({round(health * 100)}% of your health left)",
                           True))
    awake = npc.get("awake_hours")
    night = isinstance(clock, (int, float)) and NIGHT[0] <= clock % 24 < NIGHT[1]
    if isinstance(awake, (int, float)) and awake >= TIRED_HOURS:
        found.append(Issue("self:tired", 3 if awake >= 24 else 2,
                           f"you have been on your feet for {int(awake)} hours and are dead tired", True))
    elif night and not npc.get("sleeping") and not npc.get("by_fire") and (awake is None or awake >= 10):
        found.append(Issue("self:tired", 2, "it is the middle of the night and you are tired", True))
    found.sort(key=lambda i: -i.level)
    return found


def describe_self(npc: dict, clock: float | None = None) -> list[str]:
    """A companion's own state, for their prompt."""
    if not travels_with_player(npc):
        return []
    lines = [i.text[0].upper() + i.text[1:] + "." for i in own_issues(npc, clock)]
    if npc.get("bedrolls"):
        lines.append("You carry a bedroll in your pack: where there is no bed, you sleep on it.")
    if npc.get("by_fire"):
        lines.append("You are sitting by a campfire you made, resting: it warms you and takes the edge off "
                     "your tiredness. Food can be cooked on it.")
    aid = [a for a in npc.get("aid") or [] if isinstance(a, dict) and a.get("name")]
    if aid:
        lines.append("In your own pack you carry: " + ", ".join(f"{a['name']} x{a.get('count', 1)}" for a in aid)
                     + ". You can use it on yourself or someone else here, right now: say so plainly and it "
                       "happens in the game.")
    return lines


def travels_with_player(npc: dict) -> bool:
    return bool(npc.get("teammate") or npc.get("follows_player") or npc.get("with_player") == "following")


def describe(npc: dict, player: dict | None, player_name: str) -> list[str]:
    """Lines for the NPC's prompt: everything for a companion, only what shows for anyone else."""
    close = travels_with_player(npc)
    return [f"{player_name} {i.text}." for i in issues(player) if close or i.visible]
