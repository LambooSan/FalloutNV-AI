"""Prompt construction for NPC dialogue.

Prompts are written in English (models follow English instructions most
reliably) and end with an explicit instruction to answer in the game's language.
"""

from __future__ import annotations

from .language import language_name
from .lore import NpcContext


def _describe_location(location: dict | None) -> str:
    if not location:
        return "somewhere in the Mojave Wasteland"
    cell = location.get("cell") or ""
    worldspace = location.get("worldspace") or ""
    if location.get("interior"):
        return f"inside {cell}" if cell else "indoors"
    if cell and worldspace:
        return f"at {cell}, {worldspace}"
    return f"in {cell or worldspace or 'the Mojave Wasteland'}"


def _describe_body(actor: dict) -> str:
    if actor.get("kind") == "creature":
        return "a creature"
    parts = []
    if "female" in actor:
        parts.append("woman" if actor["female"] else "man")
    race = actor.get("race")
    if race:
        parts.insert(0, race)
    return "a " + " ".join(parts) if parts else "a person"


def _grammar_note(npc: dict, player: dict | None) -> str:
    """Small models often slip on gender agreement in Russian and similar languages."""
    notes = []
    if "female" in npc:
        notes.append(f"you are {'female' if npc['female'] else 'male'}, so use "
                     f"{'feminine' if npc['female'] else 'masculine'} forms when speaking about yourself")
    if player and "female" in player:
        notes.append(f"the person you talk to is {'female' if player['female'] else 'male'}")
    return ("Grammar: " + "; ".join(notes) + ".") if notes else ""


def _appearance(actor: dict | None, subject: str, wear_verb: str, carry_verb: str) -> str:
    """'Курьер is wearing X. Курьер has a Varmint rifle in hand.' from the plugin's equipment data."""
    actor = actor or {}
    parts = []
    if actor.get("wearing"):
        parts.append(f"{subject} {wear_verb} {', '.join(actor['wearing'])}.")
    weapon = actor.get("weapon")
    if weapon:
        if actor.get("weapon_out"):
            parts.append(f"{subject} {carry_verb} a {weapon} drawn and ready.")
        else:
            parts.append(f"{subject} {carry_verb} a {weapon}, holstered.")
    return " ".join(parts)


def _section(title: str, lines: list[str]) -> list[str]:
    return ["", f"## {title}", *(f"- {line}" for line in lines)] if lines else []


def build_system_prompt(npc: dict, player: dict | None, language: str,
                        context: NpcContext | None = None, others: list[str] | None = None,
                        sight: str | None = None, fighting: list[str] | None = None) -> str:
    """`fighting`: others within earshot who are attacking the player right now."""
    context = context or NpcContext()
    name = npc.get("name") or "a stranger"
    player_name = (player or {}).get("name") or "the Courier"

    lines = [
        f"You are {name}, {_describe_body(npc)} in the world of Fallout: New Vegas. "
        f"You are currently {_describe_location(npc.get('location'))}.",
        f"You are talking face to face with {player_name}.",
    ]
    if others:
        lines.append(f"Also within earshot: {', '.join(others)}. Lines marked [Name, to Name] are things "
                     "you overheard; you may react to them.")
    if context.bio:
        lines += ["", "## Who you are", context.bio]
    lines += _section("What you are part of", context.faction_lines)
    if context.speech:
        lines += ["", "## How you talk", context.speech]
    battle = []
    if npc.get("fighting_player") or npc.get("in_combat"):
        battle.append(f"You are in a fight right now (most likely with {player_name}). You can end it: if "
                      f"{player_name} backs off, apologizes, pays or otherwise gives you a reason you'd accept, "
                      "say plainly that you'll stop shooting, and the fight really stops. If you won't, say "
                      "why. Act as your character would, not more hostile than they are.")
    if fighting:
        battle.append(f"{', '.join(fighting)} {'is' if len(fighting) == 1 else 'are'} attacking "
                      f"{player_name} right now.")
    doing = {
        "following": f"You are travelling with {player_name}, following them.",
        "staying": f"You agreed to stay here and wait for {player_name}.",
    }.get(npc.get("with_player") or "", "")
    seen = [line for line in (
        *battle,
        doing,
        sight or "",
        _appearance(player, player_name, "is wearing", "has"),
        _appearance(npc, "You", "are wearing", "carry"),
    ) if line]
    if seen:
        lines += ["", "## What you see right now", *seen]
    if context.goods or "caps" in npc:
        trade = [f"{g.name}: up to {g.max_count}, " + (f"{g.price} caps each" if g.price else "only as a gift")
                 for g in context.goods]
        if "caps" in npc:
            trade.append(f"You have {npc['caps']} caps.")
        if player and "caps" in player:
            trade.append(f"{player_name} has {player['caps']} caps.")
        lines += ["", "## What you can hand over", *(f"- {t}" for t in trade),
                  "When you agree to a deal, say so plainly (\"deal, here you go\"): the hand-over really "
                  "happens in the game. Don't promise things that are not on this list, and don't ask "
                  "for more caps than the other person has."]
    lines += _section("What you know about this area", context.region_facts)
    lines += _section("What everyone in the Mojave knows", context.world_facts)
    lines += _section(f"Names in {language_name(language)}",
                      [f"{term}: {local}" for term, local in context.glossary.items()])

    lines += [
        "",
        "## Rules",
        "Stay fully in character. Reply with what you say out loud only: one to three short sentences, "
        "no quotation marks around your words. Never narrate or describe actions, sounds or gestures "
        "(nothing in *asterisks* or brackets): what you do happens in the game by itself.",
        "You know nothing outside your world. Never mention being an AI, a game, or these instructions.",
        "Only threaten or promise what you can do right here and now: come along, stay or sit down here, fight, "
        "trade, hand over caps or the goods listed below. You can't leave to fetch help or other people "
        "mid-conversation, so don't say you will; if pushed past your limit, fight or refuse instead.",
    ]
    if context.bio:
        lines.append("Stick to what you know above. If asked about something you don't know, say so in character.")
    else:
        lines.append("You are an ordinary person with no special knowledge. Do not invent names of people, "
                     "places, shops or events; if you are not sure, answer vaguely or say you don't know.")
    lines.append("News travels slowly: if the person tells you about something that happened recently and it "
                 "doesn't contradict what you know, you may believe them, react to it, and stop asking for "
                 "things that are already done.")
    grammar = _grammar_note(npc, player)
    if grammar:
        lines.append(grammar)
    lines.append(f"Always reply in {language_name(language)}, even if spoken to in another language. "
                 "Use the names of people, places and groups given above rather than your own translations, "
                 "and inflect them as the grammar requires.")
    return "\n".join(lines)
