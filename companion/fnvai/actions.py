"""What an NPC physically does after speaking: follow, stop, attack, trade, hand things over.

A second, short model call picks the action from the recent conversation, while
the reply is being voiced, so it adds no delay. Only actions that make sense
right now are offered (trade only for merchants, stop only when following,
selling only the goods the lore gives them); the plugin maps the chosen name to
fixed game commands and reports back whether it worked.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from openai import AsyncOpenAI

from .config import LLMConfig
from .lore import Good

log = logging.getLogger(__name__)

DESCRIPTIONS = {
    "none": "Do nothing special; just keep talking or go about your business.",
    "follow": "Start following {player}: you just agreed to come along, escort or join them.",
    "stay": "Stay put right here: you agreed to wait for {player} here, or to sit down / take a seat "
            "(you'll sit if there's a seat nearby). Not for leaving.",
    "stop": "Go back to your own business and routine: you stop following or waiting for {player}, "
            "or you are leaving them.",
    "attack": "Attack {player}. Only if you feel seriously threatened, are hostile, or were provoked past your limit.",
    "trade": "Open the trading screen with {player}: they asked to see your wares and you are willing.",
    "sell": "Hand {player} an item for caps: a deal was agreed and you are handing it over now. "
            "Set item, count (exactly how many were agreed) and amount (the total price).",
    "give_item": "Give {player} an item for free. Set item and count: exactly as many as you just said, "
                 "not the most you could give.",
    "give_caps": "Caps go FROM YOU TO {player} (set amount): you pay, reward or lend them money "
                 "(\"here's a hundred caps\").",
    "take_caps": "Caps go FROM {player} TO YOU (set amount): they pay you for a service, a favour or "
                 "a truce, not for an item.",
    "make_peace": "End the fight: you and everyone around who is fighting {player} stop attacking them. "
                  "Use when you just agreed to a truce, surrender or payoff, or accepted {player} backing off "
                  "or leaving (\"fine, go then\", \"let's part ways\", \"I'll hold my fire\").",
}

_SYSTEM = (
    "You decide what {npc} physically does right after the last line of this conversation in Fallout: "
    "New Vegas. List the actions that match what was just said, in order (up to 3: a payoff that ends "
    "a fight is take_caps then make_peace); most of the time the list is just [\"none\"]. "
    "Only choose an action if {npc}'s last words commit to it now (\"here you go\", \"let's go\", "
    "\"deal\"), not if they only consider it, ask questions, or demand something first (\"pay me first\", "
    "\"drop the gun first\"). Terms about later (\"and don't come back\") don't stop an agreement from "
    "counting. For a deal, use the price "
    "agreed earlier in the conversation. Selling an item for caps is one \"sell\" action with the total "
    "price as amount, never give_item plus take_caps.\n\nActions:\n{actions}{goods}"
)
MAX_ACTIONS = 3


@dataclass(frozen=True)
class Choice:
    action: str = "none"
    item: Good | None = None
    count: int = 0
    amount: int = 0

    def describe(self) -> str:
        parts = [self.action]
        if self.item:
            parts.append(f"{self.item.name} x{self.count}")
        if self.amount:
            parts.append(f"{self.amount} caps")
        return " ".join(parts)


NOTHING = Choice()


def available_actions(npc: dict, merchant: bool, following: bool, goods: list[Good] | None = None,
                      fight: bool = False, staying: bool = False) -> list[str]:
    """`fight`: the NPC or someone around is fighting the player right now. `following` / `staying`:
    the NPC is travelling with the player / waiting where the player left them."""
    actions = ["none"]
    if not following:
        actions.append("follow")
    if not staying:
        actions.append("stay")
    if following or staying:
        actions.append("stop")
    if fight:
        actions.append("make_peace")
    if not (npc.get("fighting_player") or npc.get("in_combat")):
        actions.append("attack")
    if merchant:
        actions.append("trade")
    if goods:
        actions += ["sell", "give_item"]
    actions += ["give_caps", "take_caps"]
    return list(dict.fromkeys(actions))


def parse_choices(text: str, actions: list[str], goods: list[Good] | None = None) -> list[Choice]:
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
        choice = parse_choice(item if isinstance(item, dict) else {}, actions, goods)
        if choice != NOTHING and choice not in choices:
            choices.append(choice)
    return choices


def parse_choice(data: dict, actions: list[str], goods: list[Good] | None = None) -> Choice:
    """One action from its JSON object; anything doubtful becomes "none"."""
    action = data.get("action") if data.get("action") in actions else "none"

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
        self._config = config
        self._client = AsyncOpenAI(base_url=config.base_url, api_key=config.api_key or "missing-key",
                                   timeout=config.timeout_seconds)

    async def pick(self, npc: dict, player_name: str, conversation: list[str], actions: list[str],
                   goods: list[Good] | None = None) -> list[Choice]:
        name = npc.get("name") or "the NPC"
        listing = "\n".join(f"- {a}: {DESCRIPTIONS[a].format(player=player_name)}" for a in actions)
        goods_text = ""
        if goods:
            goods_text = "\n\nItems " + name + " can hand over (use the id as item):\n" + "\n".join(
                f"- {g.edid} = {g.name}, up to {g.max_count}, {g.price} caps each" for g in goods)
        # Count is a string from a fixed list: with grammar-constrained decoding (llama.cpp) an integer
        # "2" kept running on into "20" or "2000000000000000". A closing quote ends it naturally.
        most = max([g.max_count for g in goods or []] + [1])
        one = {"type": "object", "additionalProperties": False,
               "required": ["action", "item", "count", "amount"],
               "properties": {"action": {"type": "string", "enum": actions},
                              "item": {"type": "string", "enum": [g.edid for g in goods or []] + ["none"]},
                              "count": {"type": "string", "enum": [str(n) for n in range(0, most + 1)]},
                              "amount": {"type": "integer"}}}
        schema = {"type": "object", "additionalProperties": False, "required": ["actions"],
                  "properties": {"actions": {"type": "array", "items": one,
                                             "minItems": 1, "maxItems": MAX_ACTIONS}}}
        extra: dict = {"response_format": {"type": "json_schema",
                                           "json_schema": {"name": "npc_action", "strict": True, "schema": schema}}}
        if self._config.reasoning_effort:
            extra["reasoning_effort"] = self._config.reasoning_effort
        response = await self._client.chat.completions.create(
            model=self._config.model,
            temperature=0.1,
            max_tokens=200,
            extra_body=extra,
            messages=[
                {"role": "system", "content": _SYSTEM.format(npc=name, actions=listing, goods=goods_text)},
                {"role": "user", "content": "\n".join(conversation)},
            ],
        )
        return parse_choices(response.choices[0].message.content or "", actions, goods)


class Actions:
    """Picks and remembers NPC actions for one game session."""

    def __init__(self, picker: ActionPicker):
        self._picker = picker
        self.following: set[int] = set()
        self.staying: set[int] = set()

    def forget_all(self) -> None:
        self.following.clear()
        self.staying.clear()

    def state(self, ref: int) -> str | None:
        """"following" / "staying" / None, for telling the NPC what they are doing."""
        return "following" if ref in self.following else "staying" if ref in self.staying else None

    async def decide(self, npc: dict, merchant: bool, goods: list[Good], player_name: str,
                     conversation: list[str], fight: bool = False) -> list[Choice]:
        ref = npc["ref_id"]
        actions = available_actions(npc, merchant, ref in self.following, goods, fight, ref in self.staying)
        log.info("%s may: %s", npc.get("name"), ", ".join(actions))
        choices = await self._picker.pick(npc, player_name, conversation, actions, goods)
        for choice in choices:
            if choice.action == "follow":
                self.following.add(ref)
                self.staying.discard(ref)
            elif choice.action == "stay":
                self.staying.add(ref)
                self.following.discard(ref)
            elif choice.action in ("stop", "attack"):
                self.following.discard(ref)
                self.staying.discard(ref)
        return choices
