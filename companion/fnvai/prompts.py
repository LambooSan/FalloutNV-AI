"""Prompt construction for NPC dialogue.

Prompts are written in English (models follow English instructions most
reliably) and end with an explicit instruction to answer in the game's language.
"""

from __future__ import annotations

from .language import language_name
from . import condition, mood, standing
from .lore import TEACHABLE, NpcContext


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


def describe_time(player: dict | None, indoors: bool = False) -> str:
    """"It is 00:28, deep in the night: dark outside." from the game's clock (GameHour), or ""."""
    clock = (player or {}).get("clock")
    if not isinstance(clock, (int, float)) or not 0 <= clock < 24.01:
        return ""
    hours, minutes = int(clock) % 24, int(clock % 1 * 60)
    part = next(text for until, text in (
        (4, "deep in the night: dark outside"),
        (6, "before dawn: still dark, the sky just starting to grey"),
        (8, "early morning: the sun is just up"),
        (12, "morning"),
        (17, "afternoon"),
        (19, "evening: the sun is going down"),
        (21, "dusk: the sun has set and it is getting dark"),
        (24, "night: dark outside"),
    ) if hours < until)
    where = " (you are indoors)" if indoors else ""
    return f"It is {hours:02d}:{minutes:02d}, {part}{where}. Speak of the time of day accordingly."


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


def _under_threat(confidence) -> str:
    """How someone threatened into coming along takes it, by the game's own Confidence for them (0 cowardly .. 4
    foolhardy). Asked to "stand your ground if too proud", a schemer with a gun on him talked his way round it."""
    if isinstance(confidence, (int, float)) and confidence <= 1:
        return "you are no fighter: you give in and come along, scared and resentful (let it show)."
    if isinstance(confidence, (int, float)) and confidence >= 3:
        return ("you don't scare easily: you may stand your ground, but if the odds are clearly against you, you "
                "come along, grudgingly.")
    return ("you give in and come along against your will (let it show), unless your character would sooner "
            "risk getting shot.")


def _own_words(own: dict, player_name: str) -> list[str]:
    """The NPC's own lines from the game (lines.LineBook): their voice, where their story stands, and what
    they said on the matter. Quoted, as a small model otherwise reads them out or parrots them."""
    out = []
    if own.get("now"):
        out += _section("Where your story stands right now", [f'"{t}"' for t in own["now"]])
        out.append("This is what you would say at this very point in the game, and it is what is happening now: "
                   f"if it fits the moment, say it to {player_name} in your own words (not word for word).")
    if own.get("about"):
        out += _section(f"What you have said in the game on what {player_name} brings up",
                        [f'(to "{p}") "{t}"' if p else f'"{t}"' for p, t in own["about"]])
        out.append("True for you now: you may draw on it, in your own words.")
    if own.get("style"):
        out += _section("How you talk", [f'"{t}"' for t in own["style"]])
        out.append("Lines of yours from the game, only to show your voice and manner: keep that voice, but never "
                   "repeat them word for word, and don't take what they say as what is happening now.")
    return out


def build_system_prompt(npc: dict, player: dict | None, language: str,
                        context: NpcContext | None = None, others: list[str] | None = None,
                        sight: str | None = None, fighting: list[str] | None = None,
                        rumors: list[str] | None = None, bodies: list[str] | None = None,
                        died: list[str] | None = None, gone: list[str] | None = None,
                        memories: list[str] | None = None, along: list[str] | None = None,
                        own_words: dict | None = None, places: list[str] | None = None) -> str:
    """`fighting`: others within earshot who are attacking the player right now. `rumors`: what this
    NPC has heard from others. `bodies`: the dead lying nearby; `died` / `gone`: people this NPC
    talked with or overheard earlier who are now among them / no longer around. `memories`: the gist
    of this NPC's older conversations, oldest first."""
    context = context or NpcContext()
    name = npc.get("name") or "a stranger"
    player_name = (player or {}).get("name") or "the Courier"

    lines = [
        f"You are {name}, {_describe_body(npc)} in the world of Fallout: New Vegas. "
        f"You are currently {_describe_location(npc.get('location'))}.",
        f"You are talking face to face with {player_name}.",
    ]
    fellows = [f for f in (player or {}).get("fellows") or [] if f and f != player_name]
    if fellows:
        # Co-op: other players stand here too, each a person in their own right; whose line is whose is in
        # its label, as with anyone else ("[Друг, to you] ...").
        names = ", ".join(fellows[:-1]) + f" and {fellows[-1]}" if len(fellows) > 1 else fellows[0]
        lines.append(f"{names} {'are' if len(fellows) > 1 else 'is'} here too, travelling together with "
                     f"{player_name}: {'each is a person' if len(fellows) > 1 else 'a person'} in their own right, "
                     "not one of your people. Lines marked [Name, to you] tell you which of them said what: answer "
                     "the one who spoke to you just now, and don't mix up what each of them said or did.")
    when = describe_time(player, bool((npc.get("location") or {}).get("interior")))
    if when:
        lines.append(when)
    if others:
        lines.append(f"Also within earshot: {', '.join(others)}. Lines marked [Name, to Name] are things "
                     "you overheard; you may react to them. Lines marked [Name, to you] were said to you by that "
                     "person: answer them, not whoever spoke before.")
    if context.bio:
        lines += ["", "## Who you are", context.bio]
    if context.family:
        lines += _section("Your family", [f"{r.name} is your {r.relation}." for r in context.family])
        lines.append("They are your own flesh and blood, not strangers: speak to them and about them the way "
                     "family does (mom, dad, by first name), never as Mr. or Mrs. or by full name. Whoever of "
                     "them is listed as within earshot is right here with you; the others are not here, so don't talk to "
                     "them, and never call anyone else by a family word. "
                     f"{player_name} is not your family: never call them mom, dad or the like.")
    lines += _section("What you are part of", context.faction_lines)
    if context.jobs:
        lines += _section(f"Your dealings with {player_name}", context.jobs)
        lines.append(f"This is what passed between you and {player_name} in person, before this conversation: "
                     "you remember it even if the lines below don't show it. Objectives are quoted from their "
                     "Pip-Boy: speak of them in your own words, never read them out. You know only your own part "
                     "of a job: don't reveal what others asked of them, nor that anyone is checking up on you.")
    if along:
        lines += _section(f"{player_name}'s jobs you've been along for", along)
        lines.append(f"You travel with {player_name}: this much of their business you saw yourself. What they "
                     "did before you joined them, you know only if they told you. Objectives are quoted from "
                     f"their Pip-Boy (\"you\" there is {player_name}): speak of them in your own words.")
    lines += _section(f"Where {player_name} stands with your people", standing.describe(npc, player_name))
    lines += _own_words(own_words or {}, player_name)
    if rumors:
        lines += _section("What you've heard lately", rumors)
        lines.append("Word of mouth: you know only this much, not the details. Bring it up if it matters to you.")
    if memories:
        lines += _section("What you remember from before", memories)
        lines.append("Your own memories, older than the conversation below. Treat them as what happened.")
    if context.speech:
        lines += ["", "## How you talk", context.speech]
    battle = []
    if npc.get("fighting_player"):
        # The game says so: they are attacking the player this moment. A bio may tell them to keep a scheme
        # hidden ("you don't admit the setup"); once they've drawn on the player there's nothing left to hide,
        # and a model told both denied the fight while shooting.
        # "Your weapon is on them" read as aiming: a gunman who had emptied two magazines into the player
        # kept saying he had them in his sights and would shoot if they tried anything. The fight is on.
        battle.append(f"You are attacking {player_name} right now and have already opened fire: you have been "
                      f"shooting at them (or hitting them), and they at you. Talk like someone in the middle of a "
                      "fight, not like someone threatening to start one: never say you'll shoot if they try "
                      "something, or that you only have them in your sights. That is a fact, whatever you meant to "
                      "keep hidden before (it outranks anything above about not admitting it): never deny you are "
                      "fighting them or claim you mean no harm. "
                      f"You can end it: if {player_name} backs off, apologizes, pays or otherwise gives you a "
                      "reason you'd accept, say plainly that you'll stop shooting, and the fight really stops. "
                      "If you won't, say why: or just snarl, run or curse as your character would.")
    elif npc.get("in_combat"):
        battle.append(f"You are in a fight right now (most likely with {player_name}). You can end it: if "
                      f"{player_name} backs off, apologizes, pays or otherwise gives you a reason you'd accept, "
                      "say plainly that you'll stop shooting, and the fight really stops. If you won't, say "
                      "why. Act as your character would, not more hostile than they are.")
    if mood.describe(npc, player_name):
        battle.append(mood.describe(npc, player_name))
    if fighting:
        battle.append(f"{', '.join(fighting)} {'is' if len(fighting) == 1 else 'are'} attacking "
                      f"{player_name} right now.")
    doing = {
        "following": f"You are travelling with {player_name}, following them: they lead, you walk behind.",
        "staying": f"You agreed to stay here and wait for {player_name}.",
    }.get(npc.get("with_player") or "", "")
    # Coming along is the NPC's own call: asked "you'll follow me", Barton Thorn did, though his whole scheme
    # was to send the courier up the hill alone. Under a believable threat they may give in, unwillingly.
    if npc.get("with_player") != "following" and not npc.get("teammate") and not npc.get("in_combat"):
        lines += _section(f"If {player_name} asks you to come along", [
            "That is your call, by your own motives: what you are doing here and want (above), what you have "
            f"heard about {player_name}, how you stand with them, and what is in it for you. Most people won't "
            "drop their own business to follow someone: if it doesn't suit you, say no, in your own way; being "
            "asked is not a reason to go.",
            f"A threat changes that. If {player_name} threatens you and you believe they could and would hurt you, "
            + _under_threat(npc.get("confidence"))])
    if npc.get("sleeping"):
        doing = (f"You were asleep in bed until {player_name} spoke to you just now. You wake up and get to "
                 "your feet; you may be groggy or annoyed at being woken. " + doing).strip()
    absent = []
    if bodies:
        absent.append(f"Lying dead nearby: {', '.join(bodies)}. They are dead: never talk about them as if "
                      "they were alive or standing here.")
    if died:
        absent.append(f"{', '.join(died)}, who {'was' if len(died) == 1 else 'were'} here earlier, "
                      f"{'is' if len(died) == 1 else 'are'} dead now.")
    if gone:
        absent.append(f"No longer here: {', '.join(gone)}. They left or vanished since you last saw them; "
                      "don't speak as if they were still standing next to you.")
    seen = [line for line in (
        *battle,
        *absent,
        doing,
        f"In front of {player_name} (you see it too): {sight}" if sight else "",
        _appearance(player, player_name, "is wearing", "has"),
        *condition.describe(npc, player, player_name),
        *condition.describe_self(npc, (player or {}).get("clock")),
        _appearance(npc, "You", "are wearing", "carry"),
    ) if line]
    if seen:
        lines += ["", "## What you see right now", *seen]
        lines.append("This is how things stand at this moment. It outweighs your memories, rumours and earlier "
                     "lines: anyone listed above as within earshot is alive and here, whatever you thought before. "
                     "When asked what you see, answer from this.")
    teach = [TEACHABLE[r] for r in context.teaches if r in TEACHABLE]
    if teach and player and "recipes" in player:  # the game has the recipes (FNVAI_Camping.esp)
        known = [TEACHABLE[r] for r in context.teaches if r in (player.get("recipes") or [])]
        lines += ["", "## What you can teach", *(f"- How to make {t}." for t in teach),
                  f"{player_name} already knows: {'; '.join(known)}." if known
                  else f"You can show {player_name} how, if you want to: free, for caps, or for a favour."]
    if context.goods or "caps" in npc:
        trade = [f"{g.name}: up to {g.max_count}, " + (f"{g.price} caps each" if g.price else "only as a gift")
                 for g in context.goods]
        if "caps" in npc:
            trade.append(f"You have {npc['caps']} caps: you can't hand over more than that. Promising more is a lie "
                         "(only if lying is in your character), and you don't hand anything over on a promise you "
                         "can't keep.")
        if player and "caps" in player:
            trade.append(f"{player_name} has {player['caps']} caps.")
        # A quoted English example ("deal, here you go") came back word for word in a Russian reply.
        lines += ["", "## What you can hand over", *(f"- {t}" for t in trade),
                  "When you agree to a deal, say so plainly, in your own words and your own language: the "
                  "hand-over really happens in the game. Don't promise things that are not on this list, and "
                  "don't ask for more caps than the other person has."]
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
        f"{player_name}'s spoken lines start with how they were said: (said in an ordinary voice), (raising "
        "their voice) or (under their breath). Believe that, however harsh the words: an ordinary voice is not "
        "shouting, so don't tell them to keep it down. A line without it was said in an ordinary voice too. "
        "Never put such notes in your own replies.",
        "Only threaten or promise what you can do right here and now: come along, stay or sit down here, fight, "
        "trade, hand over caps or the goods listed below, speak well or badly of them to your people. You can't "
        "leave to fetch help or other people mid-conversation, so don't say you will; if pushed past your limit, "
        "fight or refuse instead.",
        (f"You can walk ahead and lead {player_name} only to these places nearby, or to someone standing here: "
         f"{', '.join(places)}. If you agree to, say so and set off. Anywhere else you can't lead them: tell them "
         "the way in words (and offer to come along behind them), or refuse; never \"follow me\" then."
         if places else
         f"You can't walk ahead and lead {player_name} anywhere from here, except to someone standing here: "
         "asked to show the way elsewhere, tell them where to go in words (and offer to come along behind "
         "them), or refuse; never \"follow me\" then."),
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
    if language == "ru":
        lines.append("Your words are read aloud. Where the stress changes what a word means, put + right before "
                     "the stressed vowel: \"нет вод+ы\" (of water) but \"тёплые в+оды\", \"з+амок\" (castle) but "
                     "\"зам+ок\" (lock), \"ст+оит\" (stands) but \"сто+ит\" (costs), \"дор+ога\" (road) but "
                     "\"дорог+а\" (dear), \"п+арить\" but \"пар+ить\", \"добрые в+ести\" (news) but \"вест+и дела\". Only in such words, nowhere else; nobody "
                     "sees the +, it only guides the voice.")
    lines.append(f"Always reply in {language_name(language)}, even if spoken to in another language. "
                 "Use the names of people, places and groups given above rather than your own translations, "
                 "and inflect them as the grammar requires.")
    return "\n".join(lines)
