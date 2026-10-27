from fnvai.actions import Actions, Choice, available_actions, parse_choices
from fnvai.lore import Good

DYNAMITE = Good("WeapNVDynamite", {"mod": "falloutnv.esm", "id": 0x0BA0F3}, "Динамит", 25, 10)
ALL = ["none", "follow", "attack", "trade", "sell", "give_item", "give_caps", "take_caps", "make_peace"]


def one(action, item="none", count=0, amount=0):
    return f'{{"action": "{action}", "item": "{item}", "count": {count}, "amount": {amount}}}'


def test_parse_lists_and_bare_objects_even_inside_prose():
    assert parse_choices(f'{{"actions": [{one("follow")}]}}', ALL) == [Choice("follow")]
    assert parse_choices(f'```json\n{{"actions": [{one("give_caps", amount=25)}]}}\n```', ALL) == [
        Choice("give_caps", amount=25)]
    assert parse_choices('{"action": "attack"}', ALL) == [Choice("attack")]  # server ignored the schema


def test_payoff_then_truce_keeps_its_order():
    text = f'{{"actions": [{one("take_caps", amount=2500)}, {one("make_peace")}]}}'
    assert parse_choices(text, ALL) == [Choice("take_caps", amount=2500), Choice("make_peace")]


def test_parse_drops_anything_unexpected():
    assert parse_choices('{"actions": [{"action": "explode"}]}', ALL) == []
    assert parse_choices("I think she follows.", ALL) == []
    assert parse_choices(f'{{"actions": [{one("none")}]}}', ALL) == []
    assert parse_choices(f'{{"actions": [{one("give_caps")}]}}', ALL) == []  # giving nothing
    assert parse_choices(f'{{"actions": [{one("take_caps", amount=99999)}]}}', ALL) == [
        Choice("take_caps", amount=5000)]
    four = ", ".join([one("follow"), one("attack"), one("trade"), one("make_peace")])
    assert len(parse_choices(f'{{"actions": [{four}]}}', ALL)) == 3


def test_parse_sale_checks_the_item_and_fills_in_the_price():
    def sale(item, count, amount):
        return parse_choices(f'{{"actions": [{one("sell", item, count, amount)}]}}', ALL, [DYNAMITE])

    assert sale("WeapNVDynamite", 3, 0) == [Choice("sell", DYNAMITE, 3, 75)]  # 3 x 25 caps
    assert sale("WeapNVDynamite", 3, 500)[0].amount == 500  # the price agreed in conversation wins
    assert sale("WeapNVDynamite", 50, 0)[0].count == 10
    assert sale("Stimpak", 1, 0) == []


def test_only_sensible_actions_are_offered():
    assert available_actions({}, merchant=False, following=False) == [
        "none", "follow", "stay", "attack", "give_caps", "take_caps"]
    assert "trade" in available_actions({}, merchant=True, following=False)
    assert {"sell", "give_item"} <= set(available_actions({}, False, False, [DYNAMITE]))
    following = available_actions({}, merchant=False, following=True)
    assert {"stop", "stay"} <= set(following) and "follow" not in following
    staying = available_actions({}, merchant=False, following=False, staying=True)
    assert {"stop", "follow"} <= set(staying) and "stay" not in staying
    in_a_fight = available_actions({"fighting_player": True}, False, False, fight=True)
    assert "make_peace" in in_a_fight and "attack" not in in_a_fight
    assert "make_peace" not in available_actions({}, False, False)
    # In combat, but the game didn't report the player as the target: still no fresh attack
    combat_only = available_actions({"in_combat": True}, False, False, fight=True)
    assert "make_peace" in combat_only and "attack" not in combat_only


class FakePicker:
    def __init__(self, *choices):
        self.choices = list(choices)
        self.offered = []

    async def pick(self, npc, player_name, conversation, actions, goods=None):
        self.offered.append(actions)
        return self.choices.pop(0)


async def test_following_and_staying_state():
    picker = FakePicker([Choice("follow")], [Choice("stay")], [Choice("stop")])
    actions = Actions(picker)
    sunny = {"ref_id": 7, "name": "Санни"}
    assert await actions.decide(sunny, False, [], "Курьер", ["Курьер: Пойдём?", "Санни: Пошли."]) == [Choice("follow")]
    assert actions.state(7) == "following"
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Присядь тут.", "Санни: Ладно, присяду."])
    assert "follow" not in picker.offered[1] and actions.state(7) == "staying"
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Иди по делам.", "Санни: Пока."])
    assert "stay" not in picker.offered[2] and actions.state(7) is None
