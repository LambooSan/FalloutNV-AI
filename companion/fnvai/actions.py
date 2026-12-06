"""What an NPC physically does after speaking: follow, stop, attack, trade, hand things over.

A second, short model call picks the action from the recent conversation, while
the reply is being voiced, so it adds no delay. Only actions that make sense
right now are offered (trade only for merchants, stop only when following,
selling only the goods the lore gives them); the plugin maps the chosen name to
fixed game commands and reports back whether it worked. lore/actions.yaml adds
actions of its own (a drink, a round for the saloon), made of the same safe steps.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, replace

from .config import LLMConfig
from .llm import Endpoint, Rotation, log_timing
from . import condition, mood, standing
from .lore import TEACHABLE, CustomAction, Good

log = logging.getLogger(__name__)

DESCRIPTIONS = {
    "none": "Do nothing special; just keep talking or go about your business.",
    "follow": "Start following {player}: you just agreed to come along, escort or join them, gladly or not "
              "(giving in to a threat is agreeing too). Not when you refused or put it off.",
    "stay": "Stay put right here: you agreed to wait for {player} here, or to sit down / take a seat "
            "(you'll sit if there's a seat nearby). Not for leaving, and not when {player} told you to stop "
            "following them or leave them alone: agreeing to that is stop, even if you say you'll stand here. "
            "Only about you yourself: inviting {player} to sit down or stay (\"присаживайся\") is none.",
    "sleep": "Lie down and go to sleep right here, now: you just agreed to turn in or take a nap. In a bed if "
             "one is near, else on your bedroll on the ground. You sleep until {player} wakes you or tells you "
             "to come along.",
    "campfire": "Make a campfire right here and sit down by it to rest: you just agreed to make camp, stop for "
                "the night or take a break by a fire, now (\"I'll get a fire going\"). {player} can cook on it. "
                "Not for only talking about camping later.",
    "teach_bedroll": "Show {player} how to make a bedroll, now: you just agreed to teach them (for free, or "
                     "after they paid: take_caps first). They get the recipe and make it themselves at a "
                     "workbench. Not for only talking about bedrolls.",
    "lead": "Walk ahead and lead {player} to a place or a person from the list below (set target): you just "
            "agreed to show them the way there, now (\"come on, it's this way\", \"follow me\"). You go first and "
            "wait if they fall behind. Not for telling the way in words, and not for a place not on the list.",
    "stop": "Go back to your own business and routine: you stop following or waiting for {player} (you "
            "are with them now), or you are leaving them. Also when {player} tells you to stop following, "
            "go away or stay behind for good, says goodbye and goes on without you, or leaves you in someone "
            "else's care, and you go along with it (\"okay\", \"as you say\", a goodbye, \"we'll go to her, "
            "as you said\"), even unhappily. A goodbye to {player} after protesting counts: you are parting "
            "ways. Not a goodbye to someone or somewhere else while you go on with {player} (\"let's go\").",
    "attack": "You yourself open fire on {player}, now. Only if you feel seriously threatened, are hostile to "
              "{player}, or were provoked past your limit. Never for urging {player} to fight or kill someone "
              "else, siding with {player}, or anger at a third person (\"kill that bastard!\"): that is none.",
    "trade": "Open the trading screen with {player}: they asked to see your wares and you are willing.",
    "sell": "Hand {player} an item for caps: a deal was agreed and you are handing it over now. "
            "Set item, count (exactly how many were agreed) and amount (the total price).",
    "give_item": "Give {player} an item for free. Set item and count: exactly as many as you just said, "
                 "not the most you could give.",
    "take_item": "{player} is handing you food, drink or medicine they carry in these last lines and you take it "
                 "now: a gift, or what you just paid for (give_caps first). Not for things merely talked about. "
                 "Set item (one of {player}'s items) and count.",
    "return_item": "Give {player} back something they handed you earlier, now: they ask for it back and you "
                   "agree. Set item (one of the things {player} gave you) and count.",
    "share": "Open your pack to {player} so they put in what they want you to have, or take back their own: "
             "whenever they want to hand you anything that isn't food, drink or medicine (armour, weapons, ammo, "
             "any other thing), or to gear you up, or ask for their things back, and you agree. They pick the "
             "items themselves; armour and weapons they give you, you put on.",
    "eat_item": "You eat the food {player} is handing you right now: only together with take_item of the same item, "
                "in this list, after it. Set item.",
    "drink_item": "You drink the drink {player} is handing you right now: only together with take_item of the same "
                  "item, in this list, after it. Set item.",
    "treat": "Use one of YOUR OWN items (listed below) on someone right now: inject a stimpak, give RadAway, water "
             "or food to have at once. Only when you just said you would, or {player} asked for it or agreed. Set "
             "item, count 1 and target: exactly who gets it, as the lines say (\"patch up Cheyenne\" is Cheyenne, "
             "not {player}; \"yourself\" for you).",
    "give_caps": "Caps go FROM YOU TO {player} (set amount): you pay, reward or lend them money "
                 "(\"here's a hundred caps\").",
    "take_caps": "Caps go FROM {player} TO YOU (set amount): {player}'s own last line offers or agrees to pay "
                 "you for a service, a favour or a truce, not for an item. Never when they complain, ask where "
                 "their caps went or want caps back: giving caps back is give_caps.",
    "make_peace": "End the fight: you and everyone around who is fighting {player} stop attacking them, and "
                  "your people drop their grudge over it. "
                  "Use when you just agreed to a truce, surrender or payoff, or accepted {player} backing off "
                  "or leaving (\"fine, go then\", \"let's part ways\", \"I'll hold my fire\", \"we're square\").",
    "vouch": "Speak well of {player} to your people: you just said you'll vouch for them, thank them publicly, "
             "or tell everyone what they did for you. Their fame with your people grows.",
    "forgive": "Your people let go of {player}'s past wrongs: you just said you'll put in a word, that it's "
               "forgotten or that the slate is clean. Their infamy with your people shrinks.",
    "denounce": "Tell your people what {player} did wrong: you just said everyone will hear of it. "
                "Their infamy with your people grows.",
}
# What the NPC is told to do with themselves: follow, wait, turn in, leave, fight.
ORDERS = ("follow", "lead", "stay", "sleep", "campfire", "stop", "attack")
# Talking to your people about the player: once per NPC, or one chat would be a fame farm.
REPUTATION_ACTIONS = ("vouch", "forgive", "denounce")

_SYSTEM = (
    "You decide what {npc} physically does right after the last line of this conversation in Fallout: "
    "New Vegas. List the actions that match what was just said, in order (up to 3: a payoff that ends "
    "a fight is take_caps then make_peace); most of the time the list is just [\"none\"]. "
    "Lines in [brackets] already happened in the game (a finished trade, a gift handed over): never act "
    "on them again, and never take or give caps for them. "
    "Only choose an action if {npc}'s last words commit to it now (\"here you go\", \"let's go\", "
    "\"deal\"), not if they only consider it, ask questions, or demand something first (\"pay me first\", "
    "\"drop the gun first\"). Terms about later (\"and don't come back\") don't stop an agreement from "
    "counting. For a deal, use the price "
    "agreed earlier in the conversation. Selling an item for caps is one \"sell\" action with the total "
    "price as amount, never give_item plus take_caps.\n\n"
    "Also write \"rumor\": if the last two lines are something people around here would gossip about "
    "(a threat, a crime or a plan for one, a deal, a betrayal, a big favour, a confession, a fight or its end), "
    "one short sentence in the language of the conversation, in the third person, naming {player} and {npc} and "
    "what happened, with the right grammatical gender for each ({genders}). Otherwise (greetings, small talk, questions, "
    "haggling, thanks, goodbyes, begging, promises to behave, asking for help or shelter, a squabble) an empty "
    "string: most lines make no rumour. Only the last two "
    "lines: anything earlier already made its rumour.{alone}\n\n"
    "Also write \"secret\": \"kept\" if in the last two lines {npc} promised {player} (asked to, or on their own) "
    "to keep this to themselves and is the kind who keeps their word; \"kept_all\" if that promise covers "
    "everything between them so far, not just these lines (\"don't tell anyone about us\", \"not a word about "
    "yesterday\"); \"leaked\" if {npc} promised but is a gossip, or doesn't mean it, and will talk anyway; "
    "otherwise \"none\" (no promise of silence was made).\n\n{state}{fight}Actions:\n{actions}{goods}"
)
SECRETS = ("none", "kept", "kept_all", "leaked")
# A talk with no one else around only gets out if the NPC tells it: in the area nobody overheard it.
_ALONE = (" Nobody but {player} and {npc} heard this. Write a rumor only if {npc} would go and tell their own "
          "people about it (to boast, complain, or warn them); what {npc} would keep to themselves, or was "
          "told in confidence, is an empty string.")
# Without it the model can't tell whose side a hostile line is on: an officer shouting "kill him!"
# at the player about a soldier already shooting them read as the officer turning on the player.
_FIGHT = ("Right now {attackers} {verb} attacking {player}; {npc} is not part of that fight. When {npc} curses "
          "{attackers} or tells {player} to fight back, that is not attack.\n\n")
# The lines alone don't show it: a companion's "goodbye, Mormon Fort!" on the way out read as leaving the
# player, and a rescued family's "goodbye, go with God" as nothing at all.
_STATE = {"following": "Right now {npc} is travelling with {player}, following them.\n\n",
          "staying": "Right now {npc} is waiting where {player} left them.\n\n"}
MAX_ACTIONS = 3


@dataclass(frozen=True)
class Choice:
    action: str = "none"
    item: Good | None = None
    count: int = 0
    amount: int = 0
    target: str = ""  # treat: who gets it, by name ("" = the player)

    def describe(self) -> str:
        parts = [self.action]
        if self.item:
            parts.append(f"{self.item.name} x{self.count}")
        if self.target:
            parts.append(f"{'to' if self.action == 'lead' else 'on'} {self.target}")
        if self.amount:
            parts.append(f"{self.amount} caps")
        return " ".join(parts)


NOTHING = Choice()


@dataclass(frozen=True)
class Decision:
    choices: list[Choice]
    rumor: str = ""  # what people will say about the exchange, or ""
    secret: str = "none"  # whether the NPC promised to keep quiet: one of SECRETS


def available_actions(npc: dict, merchant: bool, following: bool, goods: list[Good] | None = None,
                      fight: bool = False, staying: bool = False, spoken: set[str] | None = None,
                      custom: list[CustomAction] | None = None, carried: list[Good] | None = None,
                      returnable: list[Good] | None = None, kit: list[Good] | None = None,
                      places: list[str] | None = None, campfire: bool = False,
                      teachable: list[str] | None = None) -> list[str]:
    """`fight`: the NPC or someone around is fighting the player right now. `following` / `staying`:
    the NPC is travelling with the player / waiting where the player left them. `spoken`: reputation
    actions this NPC already took. `custom`: the lore's own actions this NPC offers. `carried`: what the
    player carries and could hand over. `returnable`: what the player handed this NPC earlier. `kit`: the
    medicine, food and drink a companion carries to patch the player up with. `campfire`: a fire can be
    lit here (outdoors, none burning yet, a plugin that can). `teachable`: recipes this NPC could teach the
    player now (they know them, the player doesn't yet)."""
    actions = ["none"]
    if not following:
        actions.append("follow")
    if not staying:
        actions.append("stay")
    if following or staying:
        actions.append("stop")
    if places and not fight and npc.get("kind", "npc") == "npc" and not npc.get("sleeping"):
        actions.append("lead")
    if not fight and npc.get("kind", "npc") == "npc" and not npc.get("sleeping"):
        actions.append("sleep")
        if campfire and condition.travels_with_player(npc):
            actions.append("campfire")
    if not fight:
        actions += [f"teach_{r}" for r in teachable or [] if r in TEACHABLE]
    if fight or standing.grudges(npc) & {"attacked", "murdered"}:
        actions.append("make_peace")
    if not (npc.get("fighting_player") or npc.get("in_combat")):
        actions.append("attack")
    if merchant:
        actions.append("trade")
    if goods:
        actions += ["sell", "give_item"]
    if carried:
        actions.append("take_item")
        if not fight and any(c.kind == "aid" for c in carried):
            actions += ["eat_item", "drink_item"]
    if returnable:
        actions.append("return_item")
    if kit:
        actions.append("treat")  # a stimpak mid-fight too
    actions += ["give_caps", "take_caps"]
    if not fight:  # nobody swaps gear or pours drinks mid-fight
        actions.append("share")
        actions += [a.id for a in custom or []]
    if standing.reputation(npc):
        actions += [a for a in REPUTATION_ACTIONS if a not in (spoken or set())]
    if mood.fear(npc):  # running or bleeding: they can give up, pay or plead, not press anyone
        actions = [a for a in actions if a not in ("attack", "take_caps", "denounce")]
    return list(dict.fromkeys(actions))


MAX_CARRIED = 8  # items of the player's the actions model chooses from


_ITEM_WORD = re.compile(r"[^\W\d_][\w-]*", re.UNICODE)
# Russian adjective and noun endings, longest first: "кожаная"/"кожаную"/"кожаной" -> "кожан".
_ITEM_ENDINGS = sorted(("ая", "яя", "ое", "ее", "ый", "ий", "ой", "ые", "ие", "ую", "юю", "ых", "их", "ым", "им",
                        "ыми", "ими", "ого", "его", "ому", "ему", "ами", "ями", "ов", "ев", "ам", "ям", "ах", "ях"),
                       key=len, reverse=True)
_ITEM_CLOSE_ENOUGH = 0.6  # items scoring less than this share of the best match are not what was meant


def _item_stem(word: str) -> str:
    word = word.lower()
    for ending in _ITEM_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[:-len(ending)]
    if len(word) > 4 and word[-1] in "аяоеыиуюь":
        return word[:-1]
    return word


def _said(stem: str, words: list[str]) -> bool:
    return any(_is(word, stem) for word in words)


# What may follow an item word's stem in speech: case and number endings ("спок-а", "броне-й", "ИРП-ы").
# Anything else is another word that only starts the same: "спокойно" is not Steady ("Спок").
_ITEM_TAILS = frozenset(("", "а", "я", "о", "е", "ё", "ы", "и", "у", "ю", "ь", "й", "ом", "ем", "ём", "ой", "ей",
                         "ёй", "ою", "ею", "ам", "ям", "ах", "ях", "ами", "ями", "ов", "ев", "ёв", "ая", "яя", "ое",
                         "ее", "ый", "ий", "ые", "ие", "ую", "юю", "ых", "их", "ым", "им", "ого", "его", "ому",
                         "ему", "ыми", "ими", "s", "es", "'s"))


def _is(word: str, stem: str) -> bool:
    return word.startswith(stem) and word[len(stem):] in _ITEM_TAILS


_ADJECTIVE_ENDINGS = ("ая", "яя", "ое", "ее", "ый", "ий", "ой", "ые", "ие", "ую", "юю", "ых", "их", "ым", "им",
                      "ого", "его", "ому", "ему", "ыми", "ими")


def _adjective(word: str) -> bool:
    """Russian adjective by its ending ("кожаную", "усиленная", "силовая"); nouns and English pass as nouns."""
    return len(word) >= 5 and word.lower().endswith(_ADJECTIVE_ENDINGS)


def _meant(name: str, said: list[str]) -> bool:
    """Whether the player's words name this item: one of its nouns said ("ремень", "броню"), and every
    adjective said next to it fits the item too, so "кожаную броню усиленную" is not the T-51b or the
    leather belt, and not plain leather armour either."""
    words = [w for w in _ITEM_WORD.findall(name) if len(w) >= 2]
    nouns = {_item_stem(w) for w in words if not _adjective(w)} or {_item_stem(w) for w in words}
    stems = {_item_stem(w) for w in words}
    for at, word in enumerate(said):
        if not any(_is(word, noun) for noun in nouns):
            continue
        around = []
        for step in (-1, 1):  # the adjectives right before and after the noun
            i = at + step
            while 0 <= i < len(said) and abs(i - at) <= 2 and _adjective(said[i]):
                around.append(said[i])
                i += step
        if all(any(_is(adj, stem) for stem in stems) for adj in around):
            return True
    return False


_NUMBERS = {"один": 1, "одну": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "пару": 2, "пара": 2, "три": 3,
            "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10}
_ALL = {"все", "всё", "всю", "всех", "all", "everything"}


def _how_many(said: list[str]) -> int | None:
    """How many the player said they hand over: a number, None for "all"; 1 when they said none."""
    for word in said:
        if word.isdigit():
            return int(word)
        if word in _NUMBERS:
            return _NUMBERS[word]
        if word in _ALL:
            return None
    return 1


def carried_items(inventory: list | None, conversation: str = "") -> list[Good]:
    """What the player carries and was named in `conversation` ("Завтрак караванщика или ИРП?"), by
    their own name, which the model picks far more reliably than a number from a long list. Words many
    of the player's items share ("броня") count for little: "кожаную броню, усиленную" means the
    reinforced leather armour, not every armour carried. Only spare copies: what the player has on is
    not handed over by a word. Nothing named, nothing offered: better no hand-over than the wrong item."""
    said = [w.lower() for w in _ITEM_WORD.findall(conversation)]
    items = []
    for item in inventory or []:
        if not (isinstance(item, dict) and item.get("key") and item.get("name")):
            continue
        if int(item.get("count") or 0) <= 0:
            continue
        # Worn ones take part in finding what was meant ("броню ветерана Легиона" is the one on), and
        # are left out after: naming them hands over nothing else.
        spare = int(item.get("count") or 0) - int(item.get("worn") or 0)
        stems = {_item_stem(w) for w in _ITEM_WORD.findall(str(item["name"])) if len(w) >= 3}
        items.append((item, spare, stems))
    shared: dict[str, int] = {}
    for _, _, stems in items:
        for stem in stems:
            shared[stem] = shared.get(stem, 0) + 1
    scored: list[tuple[float, Good]] = []
    seen: set[str] = set()
    most = _how_many(said)
    for item, spare, stems in items:
        name = str(item["name"])
        score = sum(1 / shared[stem] for stem in stems if _said(stem, said))
        if score <= 0 or name in seen or not _meant(name, said):
            continue
        seen.add(name)
        offered = spare if most is None else min(spare, most)  # the model sets count; no more than said
        scored.append((score, Good(name, item["key"], name, 0, offered, str(item.get("kind") or ""))))
    if not scored:
        return []
    best = max(score for score, _ in scored)
    scored = [(s, g) for s, g in scored if s >= best * _ITEM_CLOSE_ENOUGH and g.max_count > 0]
    scored.sort(key=lambda pair: -pair[0])
    return [good for _, good in scored[:MAX_CARRIED]]


YOURSELF = "yourself"  # treat's target when the companion patches themselves up


def companion_kit(npc: dict) -> list[Good]:
    """The medicine, food and drink a companion carries (the plugin's "aid"), by name as the model picks it."""
    kit = []
    for item in npc.get("aid") or []:
        if isinstance(item, dict) and item.get("key") and item.get("name") and int(item.get("count") or 0) > 0:
            name = str(item["name"])
            if all(k.edid != name for k in kit):
                kit.append(Good(name, item["key"], name, 0, int(item["count"]), "aid"))
    return kit


def parse_rumor(text: str) -> str:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        rumor = json.loads(match.group(0)).get("rumor") if match else ""
    except (json.JSONDecodeError, AttributeError):
        rumor = ""
    return rumor.strip()[:300] if isinstance(rumor, str) else ""


def parse_secret(text: str) -> str:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        secret = json.loads(match.group(0)).get("secret") if match else "none"
    except (json.JSONDecodeError, AttributeError):
        secret = "none"
    return secret if secret in SECRETS else "none"


def parse_choices(text: str, actions: list[str], goods: list[Good] | None = None,
                  custom: list[CustomAction] | None = None, carried: list[Good] | None = None,
                  returnable: list[Good] | None = None, kit: list[Good] | None = None,
                  patients: list[str] | None = None, places: list[str] | None = None) -> list[Choice]:
    """Validates the model's JSON against what is on offer; anything doubtful is dropped.
    Tolerates servers that ignore the schema and wrap JSON in prose or code fences."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        data = {}
    items = data.get("actions") if isinstance(data.get("actions"), list) else [data]
    choices = []
    for item in items[:MAX_ACTIONS]:
        choice = parse_choice(item if isinstance(item, dict) else {}, actions, goods, custom, carried, returnable,
                              kit, patients, places)
        if choice.action in ("eat_item", "drink_item") and not any(
                c.action == "take_item" and c.item == choice.item for c in choices):
            continue  # only what was just handed over, in this same go
        if choice != NOTHING and choice not in choices:
            choices.append(choice)
    # Handed something to have now ("выпей, всё будет нормально"): only what they eat or drink. Ringo took all
    # ten bottles of Sierra Madre to drink one.
    had = {c.item.edid for c in choices if c.action in ("eat_item", "drink_item") and c.item is not None}
    return [replace(c, count=1) if c.action == "take_item" and c.item is not None and c.item.edid in had else c
            for c in choices]


def parse_choice(data: dict, actions: list[str], goods: list[Good] | None = None,
                 custom: list[CustomAction] | None = None, carried: list[Good] | None = None,
                 returnable: list[Good] | None = None, kit: list[Good] | None = None,
                 patients: list[str] | None = None, places: list[str] | None = None) -> Choice:
    """One action from its JSON object; anything doubtful becomes "none". `patients`: who treat may go to,
    the player first. `places`: where lead may go."""
    action = data.get("action") if data.get("action") in actions else "none"
    if action == "lead":
        target = data.get("target")
        return Choice("lead", target=target) if target in (places or []) else NOTHING
    if action == "treat":
        item = next((k for k in kit or [] if k.edid == data.get("item")), None)
        patients = patients or []
        target = data.get("target")
        if item is None or target not in patients:
            return NOTHING  # not sure for whom: better nothing than the player's stimpak going to the dog
        return Choice("treat", item, 1, target="" if target == patients[0] else target)
    if action in ("take_item", "eat_item", "drink_item", "return_item"):
        pool = returnable if action == "return_item" else carried
        item = next((c for c in pool or [] if c.edid == data.get("item")), None)
        if item is None or (action in ("eat_item", "drink_item") and item.kind != "aid"):
            return NOTHING
        try:
            count = max(1, min(int(data.get("count") or 1), item.max_count))
        except (TypeError, ValueError):
            count = 1
        return Choice(action, item, count if action in ("take_item", "return_item") else 1)
    own = next((a for a in custom or [] if a.id == action), None)
    if own is not None:
        # The drink named, or the first on offer; what it costs is counted when it is poured.
        drink = next((d for d in own.drinks if d.edid == data.get("item")), own.drinks[0])
        return Choice(action, drink, 1)

    def number(key: str, high: int) -> int:
        try:
            return max(0, min(int(data.get(key) or 0), high))
        except (TypeError, ValueError):
            return 0

    amount = number("amount", 5000)
    if action in ("give_caps", "take_caps"):
        return Choice(action, amount=amount) if amount else NOTHING
    if action in ("sell", "give_item"):
        good = next((g for g in goods or [] if g.edid == data.get("item")), None)
        if good is None:
            return NOTHING
        count = max(1, number("count", good.max_count))
        if action == "sell":
            return Choice("sell", good, count, amount or count * good.price)
        return Choice("give_item", good, count)
    return Choice(action)


class ActionPicker:
    def __init__(self, config: LLMConfig):
        self._rotation = Rotation(config)

    async def pick(self, npc: dict, player_name: str, conversation: list[str], actions: list[str],
                   goods: list[Good] | None = None, custom: list[CustomAction] | None = None,
                   carried: list[Good] | None = None, attackers: list[str] | None = None,
                   alone: bool = False, returnable: list[Good] | None = None,
                   player_female: bool | None = None, kit: list[Good] | None = None,
                   patients: list[str] | None = None, state: str | None = None,
                   places: list[str] | None = None) -> Decision:
        """`attackers`: others around who are fighting the player right now (not this NPC). `alone`: nobody
        else heard the exchange. `state`: "following" / "staying" (with the player), or None."""
        name = npc.get("name") or "the NPC"
        own = {a.id: a for a in custom or []}

        def describe(action: str) -> str:
            if action not in own:
                return DESCRIPTIONS[action].format(player=player_name)
            drinks = ", ".join(f"{d.edid} = {d.name}" + (f" ({d.price} caps each)" if d.price else "")
                               for d in own[action].drinks)
            return f"{own[action].description.format(player=player_name)} Drinks (set item): {drinks}."

        listing = "\n".join(f"- {a}: {describe(a)}" for a in actions)
        goods_text = ""
        if goods:
            goods_text = "\n\nItems " + name + " can hand over (use the id as item):\n" + "\n".join(
                f"- {g.edid} = {g.name}, up to {g.max_count}, {g.price} caps each" for g in goods)
        if carried and "take_item" in actions:
            goods_text += (f"\n\nItems {player_name} carries that came up in the conversation (set item to the "
                           f"exact name for take_item, eat_item, drink_item; only the one agreed on):\n"
                           + "\n".join(f"- {c.edid} x{c.max_count} ({c.kind})" for c in carried))
        if returnable and "return_item" in actions:
            goods_text += (f"\n\nThings {player_name} gave {name} earlier (set item to the exact name for "
                           f"return_item):\n" + "\n".join(f"- {r.edid} x{r.max_count}" for r in returnable))
        if kit and "treat" in actions:
            goods_text += (f"\n\nWhat {name} carries to patch someone up with (set item to the exact name for "
                           f"treat):\n" + "\n".join(f"- {k.edid} x{k.max_count}" for k in kit)
                           + "\nWho can get it (set target for treat): " + ", ".join(patients or []))
        if places and "lead" in actions:
            goods_text += (f"\n\nPlaces and people nearby {name} can lead {player_name} to (set target for lead; the "
                           f"one they agreed on):\n" + "\n".join(f"- {p}" for p in places))
        # Count is a string from a fixed list: with grammar-constrained decoding (llama.cpp) an integer
        # "2" kept running on into "20" or "2000000000000000". A closing quote ends it naturally.
        most = max([g.max_count for g in [*(goods or []), *(carried or []), *(returnable or [])]] + [1])
        one = {"type": "object", "additionalProperties": False,
               "required": ["action", "item", "count", "amount", "target"],
               "properties": {"action": {"type": "string", "enum": actions},
                              "target": {"type": "string", "enum": list(dict.fromkeys([*(patients or []), *(places or []), "none"]))},
                              "item": {"type": "string", "enum": list(dict.fromkeys(
                                  [g.edid for g in goods or []] + [d.edid for a in own.values() for d in a.drinks]
                                  + [c.edid for c in carried or []] + [r.edid for r in returnable or []]
                                  + [k.edid for k in kit or []] + ["none"]))},
                              "count": {"type": "string", "enum": [str(n) for n in range(0, most + 1)]},
                              "amount": {"type": "integer"}}}
        schema = {"type": "object", "additionalProperties": False, "required": ["actions", "rumor", "secret"],
                  "properties": {"actions": {"type": "array", "items": one,
                                             "minItems": 1, "maxItems": MAX_ACTIONS},
                                 "rumor": {"type": "string"},
                                 "secret": {"type": "string", "enum": list(SECRETS)}}}
        extra = {"response_format": {"type": "json_schema",
                                     "json_schema": {"name": "npc_action", "strict": True, "schema": schema}}}
        others = list(dict.fromkeys(a for a in attackers or [] if a and a != name))
        fight_text = _FIGHT.format(attackers=", ".join(others), verb="is" if len(others) == 1 else "are",
                                   player=player_name, npc=name) if others else ""
        messages = [
            {"role": "system", "content": _SYSTEM.format(
                npc=name, player=player_name, actions=listing, goods=goods_text, fight=fight_text,
                genders=_genders(npc, name, player_female, player_name),
                state=_STATE.get(state or "", "").format(npc=name, player=player_name),
                alone=_ALONE.format(npc=name, player=player_name) if alone else "")},
            {"role": "user", "content": "\n".join(conversation)},
        ]

        async def ask(endpoint: Endpoint) -> str:
            started = time.perf_counter()
            response = await endpoint.create(messages, 0.1, 300, extra)
            log_timing("actions" + endpoint.tag, started, response)
            return response.choices[0].message.content or ""

        content = await self._rotation.run("actions", ask)
        return Decision(parse_choices(content, actions, goods, custom, carried, returnable, kit, patients, places),
                        parse_rumor(content), parse_secret(content))


def _genders(npc: dict, name: str, player_female: bool | None, player_name: str) -> str:
    """"Сэмми is female, Курьер is male" for the rumour: models guess wrong from names."""
    parts = [f"{who} is {'female' if female else 'male'}"
             for who, female in ((name, npc.get("female")), (player_name, player_female)) if female is not None]
    return ", ".join(parts) or "as their names suggest"


_NUMBER = re.compile(r"\d+")


def _caps_from_a_note(choice: Choice, conversation: list[str], npc: dict) -> bool:
    """Caps for an amount that only a game note names ("[...bought goods from you for 1024 caps]"), never
    anyone's words: the model took the finished trade for a bill (Ada Strauss took 1024 caps for nothing)."""
    if choice.action not in ("take_caps", "give_caps") or not choice.amount:
        return False
    amount = str(choice.amount)
    said = " ".join(line for line in conversation[-4:] if not line.startswith("["))
    noted = " ".join(line for line in conversation if line.startswith("["))
    if amount in _NUMBER.findall(noted) and amount not in _NUMBER.findall(said):
        log.warning("%s: %s %s dropped: that sum is only in a note of what already happened",
                    npc.get("name"), choice.action, amount)
        return True
    return False


# Taking the player's caps needs the player's yes in their own last line. The model read "where did my
# 1024 caps go? give back 2048!" as a payment, and took 2048 more.
_PAYING = re.compile(r"держи|бери|возьми|плач|плати|оплач|по рукам|договорились|согласен|согласна|ладно|"
                     r"хорошо|идёт|идет|окей|\bок\b|\bна\b|вот тебе|\bhere\b|\btake\b|\bpay|\bdeal\b|\bok\b|"
                     r"okay|fine|agreed", re.IGNORECASE)
_WANTS_BACK = re.compile(r"верн|отдай|отдавай|укра|спизд|спёр|спер|спион|стащ|где мои|куда .*крыш|"
                         r"\bback\b|\bstole|\bthief|return", re.IGNORECASE)


# Handing goods over for caps on the NPC's own offer is too soon: "...по двадцать пять крышек за каждый.
# Идёт?" sold ten sticks of dynamite before the player said a word.
# Once the player agreed ("идёт, беру"), "Ещё что-нибудь?" after handing it over is fine.
def _asks_first(choice: Choice, conversation: list[str], player_name: str, npc: dict) -> bool:
    if choice.action != "sell":
        return False
    name = npc.get("name") or ""
    mine = [line[len(name) + 2:] for line in conversation if name and line.startswith(name + ": ")]
    last = mine[-1].rstrip(" .…»\"'-—)") if mine else ""
    theirs = [line[len(player_name) + 2:] for line in conversation if line.startswith(player_name + ": ")]
    if not last.endswith("?") or (theirs and _PAYING.search(theirs[-1])):
        return False
    log.warning("%s: %s dropped: their last line still asks (%r)", name, choice.action, last[-60:])
    return True


def _caps_unasked(choice: Choice, conversation: list[str], player_name: str, npc: dict) -> bool:
    if choice.action != "take_caps":
        return False
    mine = [line[len(player_name) + 2:] for line in conversation if line.startswith(player_name + ": ")]
    last = mine[-1] if mine else ""
    if _PAYING.search(last) and not _WANTS_BACK.search(last):
        return False
    log.warning("%s: take_caps %s dropped: %s's last line doesn't agree to pay (%r)", npc.get("name"),
                choice.amount, player_name, last[:80])
    return True


class Actions:
    """Picks and remembers NPC actions for one game session."""

    def __init__(self, picker: ActionPicker):
        self._picker = picker
        self.following: set[int] = set()
        self.staying: set[int] = set()
        self.spoken: dict[int, set[str]] = {}  # ref -> reputation actions taken
        self.received: dict[int, dict[str, Good]] = {}  # ref -> what the player handed them, by name
        self._before: dict[int, tuple[bool, bool]] = {}  # ref -> (following, staying) before the last order
        # ref -> (game hours they lay down, (following, staying) before): they get up by themselves later.
        self.asleep: dict[int, tuple[float, tuple[bool, bool]]] = {}
        self.woke: dict[int, float] = {}  # ref -> game hours they last got up: how long they've been awake
        self.resting: dict[int, float] = {}  # ref -> game hours they sat down to wait (a rest stop)
        self.by_fire: dict[int, float] = {}  # ref -> game hours they sat down by a campfire

    def use(self, picker: ActionPicker) -> None:
        """Another model from now on (config.yaml was saved); who follows whom stays."""
        self._picker = picker

    def forget_all(self) -> None:
        self.following.clear()
        self.staying.clear()
        self.spoken.clear()
        self.received.clear()
        self._before.clear()
        self.asleep.clear()
        self.woke.clear()
        self.resting.clear()
        self.by_fire.clear()

    def fell_asleep(self, ref: int, hours: float, before: tuple[bool, bool] | None = None) -> None:
        self.asleep[ref] = (hours, before or self._before.get(ref, (ref in self.following, ref in self.staying)))

    def fire_rest(self, ref: int, hours: float) -> float:
        """How many hours of tiredness sitting by the fire has taken off `ref` so far."""
        start = self.by_fire.get(ref)
        return 0.0 if start is None else max(0.0, hours - start) * condition.FIRE_REST_RATE

    def left_fire(self, ref: int, hours: float) -> None:
        """Up from the fire: the rest they had there counts, as if they had got up from bed a little later."""
        rest = self.fire_rest(ref, hours)
        self.by_fire.pop(ref, None)
        if rest and ref in self.woke:
            self.woke[ref] = min(hours, self.woke[ref] + rest)

    def woke_up(self, ref: int, hours: float) -> float:
        """They are up (by themselves or told to): back to what they did before lying down, unless the
        order that woke them says otherwise. Returns how many hours they slept."""
        start, (following, staying) = self.asleep.pop(ref, (hours, (False, False)))
        self.woke[ref] = hours
        if ref in self.staying and ref not in self.following:  # still marked as in bed: restore
            (self.following.add if following else self.following.discard)(ref)
            (self.staying.add if staying else self.staying.discard)(ref)
        return max(0.0, hours - start)

    def handed(self, ref: int, name: str, key: dict, count: int, kind: str = "") -> None:
        """The player gave `ref` this (take_item, or the exchange screen): they may ask for it back."""
        mine = self.received.setdefault(ref, {})
        had = mine[name].max_count if name in mine else 0
        mine[name] = Good(name, key, name, 0, had + count, kind)

    def returned(self, ref: int, name: str, count: int) -> None:
        """`ref` gave this back (return_item, or the player took it in the exchange screen)."""
        mine = self.received.get(ref, {})
        if name in mine:
            left = mine[name].max_count - count
            if left > 0:
                mine[name] = Good(name, mine[name].key, name, 0, left, mine[name].kind)
            else:
                del mine[name]

    def failed(self, ref: int, action: str) -> None:
        """The game couldn't do it (a follow, stay or sleep): they still do what they did before."""
        if action == "sleep":
            self.asleep.pop(ref, None)
        if action == "campfire":
            self.by_fire.pop(ref, None)
        if action in ORDERS and ref in self._before:
            following, staying = self._before.pop(ref)
            (self.following.add if following else self.following.discard)(ref)
            (self.staying.add if staying else self.staying.discard)(ref)

    def returnable(self, ref: int) -> list[Good]:
        return list(self.received.get(ref, {}).values())

    def state(self, ref: int) -> str | None:
        """"following" / "staying" / None, for telling the NPC what they are doing."""
        return "following" if ref in self.following else "staying" if ref in self.staying else None

    async def decide(self, npc: dict, merchant: bool, goods: list[Good], player_name: str,
                     conversation: list[str], fight: bool = False,
                     custom: list[CustomAction] | None = None, carried: list[Good] | None = None,
                     attackers: list[str] | None = None, alone: bool = False,
                     player_female: bool | None = None, party: list[str] | None = None,
                     only: set[str] | None = None, places: list[str] | None = None,
                     campfire: bool = False, teachable: list[str] | None = None) -> Decision:
        """`party`: names of others travelling with the player nearby (a dog too), whom treat may go to.
        `only`: the actions that fit what the NPC brought up themselves (besides "none")."""
        ref = npc["ref_id"]
        if npc.get("follows_player"):
            self.following.add(ref)  # following in the game: "follow" again would be nothing new
        # Gear goes through the exchange screen ("share"), where the player picks it: words named the
        # wrong armour too often. Food and drink are handed over by word, to be eaten right away.
        carried = [c for c in carried or [] if c.kind == "aid"]
        returnable = self.returnable(ref)
        kit = companion_kit(npc) if ref in self.following or condition.travels_with_player(npc) else []
        actions = available_actions(npc, merchant, ref in self.following, goods, fight, ref in self.staying,
                                    self.spoken.get(ref), custom, carried, returnable, kit, places, campfire,
                                    teachable)
        if only is not None:
            actions = [a for a in actions if a == "none" or a in only]
            if actions == ["none"]:
                return Decision([])  # nothing that fits on offer: no need to ask
        log.info("%s may: %s", npc.get("name"), ", ".join(actions))
        decision = await self._picker.pick(npc, player_name, conversation, actions, goods, custom, carried,
                                           attackers=attackers, alone=alone, returnable=returnable,
                                           player_female=player_female, kit=kit,
                                           patients=[player_name, YOURSELF, *(party or [])] if kit else None,
                                           state=self.state(ref), places=places)
        asking = [c for c in decision.choices if _asks_first(c, conversation, player_name, npc)]
        # A deal still asked about makes no rumour of a deal done either.
        rumor = "" if asking else decision.rumor
        decision = Decision([c for c in decision.choices if c not in asking
                             and not _caps_from_a_note(c, conversation, npc)
                             and not _caps_unasked(c, conversation, player_name, npc)], rumor,
                        decision.secret)
        for choice in decision.choices:
            if choice.action in ORDERS:
                self._before[ref] = (ref in self.following, ref in self.staying)
            if choice.action in ("follow", "lead"):
                self.following.add(ref)
                self.staying.discard(ref)
            elif choice.action in ("stay", "sleep", "campfire"):  # in bed or by the fire: waits here too
                self.staying.add(ref)
                self.following.discard(ref)
            elif choice.action in ("stop", "attack"):
                self.following.discard(ref)
                self.staying.discard(ref)
            elif choice.action in REPUTATION_ACTIONS:
                self.spoken.setdefault(ref, set()).add(choice.action)
        return decision
