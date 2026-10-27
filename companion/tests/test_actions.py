from fnvai.actions import Actions, Choice, available_actions, parse_choice
from fnvai.lore import Good

DYNAMITE = Good("WeapNVDynamite", {"mod": "falloutnv.esm", "id": 0x0BA0F3}, "Динамит", 25, 10)
ALL = ["none", "follow", "attack", "trade", "sell", "give_item", "give_caps", "take_caps"]


def test_parse_simple_actions_even_inside_prose():
    assert parse_choice('{"action": "follow", "item": "none", "count": 0, "amount": 0}', ALL) == Choice("follow")
    assert parse_choice('```json\n{"action": "give_caps", "amount": 25}\n```', ALL) == Choice("give_caps", amount=25)


def test_parse_rejects_anything_unexpected():
    assert parse_choice('{"action": "explode"}', ALL) == Choice()
    assert parse_choice("I think she follows.", ALL) == Choice()
    assert parse_choice('{"action": "give_caps", "amount": 0}', ALL) == Choice()  # giving nothing
    assert parse_choice('{"action": "take_caps", "amount": 99999}', ALL) == Choice("take_caps", amount=5000)


def test_parse_sale_checks_the_item_and_fills_in_the_price():
    sale = parse_choice('{"action": "sell", "item": "WeapNVDynamite", "count": 3, "amount": 0}', ALL, [DYNAMITE])
    assert sale == Choice("sell", DYNAMITE, 3, 75)  # 3 x 25 caps
    agreed = parse_choice('{"action": "sell", "item": "WeapNVDynamite", "count": 3, "amount": 500}', ALL, [DYNAMITE])
    assert agreed.amount == 500  # the price agreed in conversation wins
    too_many = parse_choice('{"action": "sell", "item": "WeapNVDynamite", "count": 50, "amount": 0}', ALL, [DYNAMITE])
    assert too_many.count == 10
    assert parse_choice('{"action": "sell", "item": "Stimpak", "count": 1}', ALL, [DYNAMITE]) == Choice()


def test_only_sensible_actions_are_offered():
    assert available_actions({}, merchant=False, following=False) == [
        "none", "follow", "attack", "give_caps", "take_caps"]
    assert "trade" in available_actions({}, merchant=True, following=False)
    assert {"sell", "give_item"} <= set(available_actions({}, False, False, [DYNAMITE]))
    following = available_actions({}, merchant=False, following=True)
    assert "stop" in following and "follow" not in following


class FakePicker:
    def __init__(self, *choices):
        self.choices = list(choices)
        self.offered = []

    async def pick(self, npc, player_name, conversation, actions, goods=None):
        self.offered.append(actions)
        return self.choices.pop(0)


async def test_following_state_changes_what_is_offered_next():
    picker = FakePicker(Choice("follow"), Choice("stop"))
    actions = Actions(picker)
    sunny = {"ref_id": 7, "name": "Санни"}
    assert await actions.decide(sunny, False, [], "Курьер", ["Курьер: Пойдём?", "Санни: Пошли."]) == Choice("follow")
    assert 7 in actions.following
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Жди тут.", "Санни: Ладно, жду."])
    assert "stop" in picker.offered[1] and "follow" not in picker.offered[1]
    assert 7 not in actions.following
