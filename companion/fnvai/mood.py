"""How an NPC feels in a fight, from what the game's AI is doing with them.

The plugin reports the AI procedure (GetCurrentAIProcedure), health (0..1) and Confidence. An NPC
the game sends running, or one bleeding out, is in no position to threaten anyone, whatever the
conversation so far says.
"""

from __future__ import annotations

FLEE_PROCEDURES = {16, 35}  # FLEE (in combat), FLEE_NON_COMBAT
BADLY_HURT = 0.3
COWARDLY = 0


def fear(npc: dict) -> str:
    """"fleeing", "hurt" (badly wounded in a fight), or "" for no particular fear."""
    if npc.get("ai_procedure") in FLEE_PROCEDURES:
        return "fleeing"
    fighting = npc.get("fighting_player") or npc.get("in_combat")
    health = npc.get("health")
    if fighting and isinstance(health, (int, float)) and health < BADLY_HURT:
        return "hurt"
    return ""


def describe(npc: dict, player_name: str) -> str:
    """A line for "What you see right now", or ""."""
    state = fear(npc)
    if state == "fleeing":
        return (f"You are running from {player_name} in panic, terrified for your life. You are in no position "
                "to threaten, demand caps or give orders, whatever you said earlier: beg to be left alone, "
                "offer what you have, or surrender.")
    if state == "hurt":
        return (f"You are badly wounded ({round(npc['health'] * 100)}% of your health left) and scared. Threats "
                "and demands would be bluster you can't back up: plead, bargain for your life or surrender.")
    if (npc.get("fighting_player") or npc.get("in_combat")) and npc.get("confidence") == COWARDLY:
        return "You are no fighter: you'd rather pay, beg or run than keep fighting."
    return ""
