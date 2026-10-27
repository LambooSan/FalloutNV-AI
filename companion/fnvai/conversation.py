"""Who takes part in a conversation: who is addressed, who overhears, who gets mentioned.

All distances are in game units (1000 is about 14 m). The plugin reports actors
near the player with their distance and whether they have line of sight to the
player; nothing here touches the game.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_WORD = re.compile(r"[\w-]+", re.UNICODE)
# Case endings a Russian name can take ("Чет" -> "Чета", "Чету", "Четом"; "Лиза" -> "Лизу").
_ENDINGS = {"", "а", "я", "у", "ю", "е", "ы", "и", "ой", "ей", "ом", "ем", "ым", "им", "ах", "ях", "ов", "'s", "s"}
_DECLINABLE_FINAL = "ая"        # Russian names in -а/-я change that vowel: drop it to get the stem
_INDECLINABLE_FINAL = "иоуеэюы"  # foreign names in other vowels (Труди, Санни, Ринго) never change


@dataclass
class ConversationConfig:
    hearing_radius: int = 1000   # heard at this distance if the listener can see the player
    close_radius: int = 250      # heard at this distance even without line of sight (other side of a wall)
    talk_radius: int = 700       # nobody under the crosshair: talk to the closest NPC within this
    interjections: bool = True   # NPCs mentioned by name may join in
    keep_partner_seconds: int = 90  # nobody under the crosshair: keep talking to the last partner this long


@dataclass
class Scene:
    target: dict | None
    audience: list[dict] = field(default_factory=list)  # everyone who hears, target included
    mentioned: list[dict] = field(default_factory=list)  # bystanders named in the player's line


def _stems(name: str) -> list[tuple[str, bool]]:
    """(stem, exact) per word of a name; exact stems only match the word as written."""
    stems = []
    for token in _WORD.findall(name.lower()):
        if len(token) < 3:
            continue
        if token[-1] in _INDECLINABLE_FINAL:
            stems.append((token, True))
        elif token[-1] in _DECLINABLE_FINAL and len(token) > 3:
            stems.append((token[:-1], False))
        else:
            stems.append((token, False))
    return stems


def _word_matches(word: str, stem: str, exact: bool) -> bool:
    if exact:
        return word == stem
    return word.startswith(stem) and word[len(stem):] in _ENDINGS


def mentions(name: str, text: str, only_start: bool = False) -> bool:
    """Whether `text` names this person (in any grammatical case).
    only_start: the name must open the line, as when calling someone ("Труди, налей мне")."""
    stems = _stems(name)
    words = _WORD.findall(text.lower())
    if only_start:
        words = words[:2]
    return any(_word_matches(word, stem, exact) for stem, exact in stems for word in words)


def _unique_names(actors: list[dict]) -> set[str]:
    """Names worth matching: generic ones shared by several bystanders ("Житель Гудспрингс") are not."""
    counts: dict[str, int] = {}
    for actor in actors:
        name = (actor.get("name") or "").strip()
        counts[name] = counts.get(name, 0) + 1
    return {name for name, count in counts.items() if name and count == 1}


def hears(actor: dict, config: ConversationConfig) -> bool:
    distance = actor.get("distance", 1e9)
    return distance <= config.close_radius or (distance <= config.hearing_radius and actor.get("sees_player"))


def build_scene(message: dict, text: str, config: ConversationConfig, can_talk,
                partner_ref: int | None = None) -> Scene:
    """`can_talk(actor)` filters out animals and other mute creatures. `partner_ref` is whoever
    the player was just talking to; without a crosshair target they stay the one who answers."""
    # NPCs the game flags as in combat still answer when spoken to (the player may be shooting up
    # their shop); they just don't chime into other people's conversations.
    nearby = [a for a in message.get("nearby") or [] if a.get("ref_id")]
    talkers = [a for a in nearby if can_talk(a)]
    named = _unique_names(nearby)

    crosshair = message.get("npc") or {}
    target = crosshair if crosshair.get("ref_id") and can_talk(crosshair) else None
    called = next((a for a in talkers if a.get("name") in named and mentions(a["name"], text, only_start=True)), None)
    if called is not None:
        target = called
    if target is None and partner_ref is not None:
        # Mid-conversation the player looks away, walks around, jumps on the furniture: the person
        # they were talking to is still the one listening, even without line of sight.
        target = next((a for a in talkers if a["ref_id"] == partner_ref
                       and a.get("distance", 1e9) <= config.hearing_radius), None)
    if target is None:
        # The game's line-of-sight check includes the NPC's field of view: someone right next to the
        # player with their back turned "can't see" them, yet would obviously hear and answer.
        candidates = [a for a in talkers if a.get("distance", 1e9) <= config.close_radius
                      or (a.get("distance", 1e9) <= config.talk_radius and a.get("sees_player"))]
        target = candidates[0] if candidates else None  # nearby is sorted by distance
    if target is None:
        return Scene(None)

    audience = [target] + [a for a in talkers if a["ref_id"] != target["ref_id"] and hears(a, config)]
    mentioned = [a for a in audience[1:] if a.get("name") in named and not a.get("in_combat")
                 and mentions(a["name"], text)]
    return Scene(target, audience, mentioned)


def mentioned_in(text: str, scene: Scene) -> list[dict]:
    """Bystanders named in `text` (e.g. the NPC's reply), excluding the target and anyone fighting."""
    named = _unique_names(scene.audience)
    return [a for a in scene.audience[1:] if a.get("name") in named and not a.get("in_combat")
            and mentions(a["name"], text)]
