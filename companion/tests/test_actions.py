from types import SimpleNamespace

from fnvai.actions import ActionPicker, Actions, Choice, Decision, available_actions, parse_choices, parse_rumor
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
        "none", "follow", "stay", "sleep", "attack", "give_caps", "take_caps", "share"]
    assert "share" not in available_actions({"fighting_player": True}, False, False, fight=True)  # no gear swaps mid-fight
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

    async def pick(self, npc, player_name, conversation, actions, goods=None, custom=None, carried=None,
                   attackers=None, alone=False, returnable=None, player_female=None, kit=None, patients=None,
                   state=None, places=None):
        self.offered.append(actions)
        self.attackers = attackers
        return Decision(self.choices.pop(0))


async def test_the_picker_is_told_who_attacks_the_player():
    """From the game: the sergeant said "kill that bastard!" about a private shooting the player,
    and the picker, not knowing who fought whom, had him turn on the player."""
    seen = []

    class Endpoint:
        tag = ""

        async def create(self, messages, *args):
            seen.append(messages[0]["content"])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"actions": [{"action": "none"}], "rumor": ""}'))], usage=None)

    picker = ActionPicker.__new__(ActionPicker)
    picker._rotation = SimpleNamespace(run=lambda role, ask: ask(Endpoint()))
    astor = {"name": "Астор"}
    await picker.pick(astor, "Курьер", ["Астор: Убей этого ублюдка!"], ["none", "attack"],
                      attackers=["Эдвардс", "Астор"])
    assert "Right now Эдвардс is attacking Курьер; Астор is not part of that fight" in seen[0]
    await picker.pick(astor, "Курьер", ["Астор: Привет."], ["none", "attack"])
    assert "Right now" not in seen[1]

    picker_fake = FakePicker([Choice("none")])
    await Actions(picker_fake).decide({"ref_id": 1, "name": "Астор"}, False, [], "Курьер", [],
                                      attackers=["Эдвардс"])
    assert picker_fake.attackers == ["Эдвардс"]


async def test_a_talk_nobody_else_heard_makes_a_rumour_only_if_the_npc_would_tell():
    seen = []

    class Endpoint:
        tag = ""

        async def create(self, messages, *args):
            seen.append(messages[0]["content"])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"actions": [{"action": "none"}], "rumor": ""}'))], usage=None)

    picker = ActionPicker.__new__(ActionPicker)
    picker._rotation = SimpleNamespace(run=lambda role, ask: ask(Endpoint()))
    await picker.pick({"name": "Аврелий"}, "Курьер", ["Аврелий: Ты умрёшь."], ["none"], alone=True)
    await picker.pick({"name": "Аврелий"}, "Курьер", ["Аврелий: Ты умрёшь."], ["none"])
    assert "Nobody but Курьер and Аврелий heard this" in seen[0]
    assert "Nobody but" not in seen[1]


async def test_the_picker_is_told_the_npc_travels_with_the_player():
    """From the game: Mrs Weathers, escorted to the Mormon Fort, said "goodbye, go with God, we'll go to
    Julie Farkas as you said" and kept following; a companion's "goodbye, Mormon Fort!" on the way out
    read as leaving the player. The lines alone don't say who is with the player."""
    seen = []

    class Endpoint:
        tag = ""

        async def create(self, messages, *args):
            seen.append(messages[0]["content"])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"actions": [{"action": "none"}], "rumor": ""}'))], usage=None)

    picker = ActionPicker.__new__(ActionPicker)
    picker._rotation = SimpleNamespace(run=lambda role, ask: ask(Endpoint()))
    actions = Actions(picker)
    weathers = {"ref_id": 7, "name": "Миссис Уэзерс"}
    actions.following.add(7)
    await actions.decide(weathers, False, [], "Курьер", ["Миссис Уэзерс: Прощай, иди с богом."])
    assert "Right now Миссис Уэзерс is travelling with Курьер" in seen[0]
    assert "goodbye to Курьер" in seen[0]  # the stop action: parting with a goodbye counts
    actions.following.clear()
    await actions.decide(weathers, False, [], "Курьер", ["Миссис Уэзерс: Привет."])
    assert "Right now" not in seen[1]


async def test_following_and_staying_state():
    picker = FakePicker([Choice("follow")], [Choice("stay")], [Choice("stop")])
    actions = Actions(picker)
    sunny = {"ref_id": 7, "name": "Санни"}
    decision = await actions.decide(sunny, False, [], "Курьер", ["Курьер: Пойдём?", "Санни: Пошли."])
    assert decision.choices == [Choice("follow")]
    assert actions.state(7) == "following"
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Присядь тут.", "Санни: Ладно, присяду."])
    assert "follow" not in picker.offered[1] and actions.state(7) == "staying"
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Иди по делам.", "Санни: Пока."])
    assert "stay" not in picker.offered[2] and actions.state(7) is None


async def test_going_to_bed_and_an_order_the_game_could_not_carry_out():
    picker = FakePicker([Choice("follow")], [Choice("sleep")], [Choice("stay")])
    actions = Actions(picker)
    sunny = {"ref_id": 7, "name": "Санни", "kind": "npc"}
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Пойдём?", "Санни: Пошли."])
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Вон койка, ложись.", "Санни: Ладно, сплю."])
    assert "sleep" in picker.offered[1] and actions.state(7) == "staying"
    actions.failed(7, "sleep")  # the game said no: she still follows
    assert actions.state(7) == "following"
    assert "sleep" not in available_actions({"kind": "creature"}, False, False)
    assert "sleep" not in available_actions({"kind": "npc"}, False, False, fight=True)


async def test_making_camp_by_a_campfire_and_resting_by_it():
    picker = FakePicker([Choice("follow")], [Choice("campfire")])
    actions = Actions(picker)
    sunny = {"ref_id": 7, "name": "Санни", "kind": "npc", "follows_player": True}
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Пойдём?", "Санни: Пошли."])
    await actions.decide(sunny, False, [], "Курьер", ["Курьер: Привал?", "Санни: Разведу костёр."], campfire=True)
    assert "campfire" in picker.offered[1] and actions.state(7) == "staying"  # sits by it: waits there
    actions.failed(7, "campfire")  # indoors after all: she still follows
    assert actions.state(7) == "following"
    # Only a companion lights one, only where a fire can be lit, and not mid-fight or in bed.
    assert "campfire" not in available_actions({"kind": "npc"}, False, False, campfire=True)
    assert "campfire" not in available_actions(sunny, False, True)
    assert "campfire" not in available_actions(sunny, False, True, fight=True, campfire=True)
    assert "campfire" not in available_actions({**sunny, "sleeping": True}, False, True, campfire=True)
    assert "campfire" in available_actions(sunny, False, True, campfire=True)


def test_rest_by_the_fire_takes_off_half_its_hours_of_tiredness():
    actions = Actions(FakePicker())
    actions.woke[7] = 100.0  # up since hour 100
    actions.by_fire[7] = 110.0
    assert actions.fire_rest(7, 114.0) == 2.0
    actions.left_fire(7, 114.0)  # four hours by the fire: as if she had got up two hours later
    assert actions.woke[7] == 102.0 and 7 not in actions.by_fire
    actions.left_fire(7, 120.0)  # not by a fire: nothing changes
    assert actions.woke[7] == 102.0


def test_teaching_the_bedroll_is_offered_only_when_there_is_something_to_teach():
    sunny = {"ref_id": 7, "name": "Санни", "kind": "npc"}
    assert "teach_bedroll" in available_actions(sunny, False, False, teachable=["bedroll"])
    assert "teach_bedroll" not in available_actions(sunny, False, False)
    assert "teach_bedroll" not in available_actions(sunny, False, False, fight=True, teachable=["bedroll"])
    assert "teach_bedroll" not in available_actions(sunny, False, False, teachable=["fishing"])  # not a recipe


GOODSPRINGS ={"name": "Гудспрингс", "fame": 4, "infamy": 30, "fame_level": 0, "infamy_level": 2}


def test_reputation_and_grudges_open_actions():
    villager = {"factions": [{"name": "", "reputation": GOODSPRINGS}]}
    assert {"vouch", "forgive", "denounce"} <= set(available_actions(villager, False, False))
    assert "vouch" not in available_actions({"factions": [{"name": "Бандиты"}]}, False, False)
    # Nobody is shooting right now, but the town holds the attack against the player: peace can still be made
    grudge = {"factions": [{"name": "", "grudge": ["attacked"]}]}
    assert "make_peace" in available_actions(grudge, False, False)
    assert "make_peace" not in available_actions({"factions": [{"name": "", "grudge": ["enemy"]}]}, False, False)


async def test_reputation_actions_once_per_npc():
    picker = FakePicker([Choice("vouch")], [Choice("none")])
    actions = Actions(picker)
    trudy = {"ref_id": 9, "name": "Труди", "factions": [{"name": "", "reputation": GOODSPRINGS}]}
    await actions.decide(trudy, False, [], "Курьер", ["Курьер: Я убил гекконов.", "Труди: Всем расскажу!"])
    await actions.decide(trudy, False, [], "Курьер", ["Курьер: Расскажи ещё раз.", "Труди: Хватит."])
    assert "vouch" not in picker.offered[1] and "forgive" in picker.offered[1]


def test_rumor_is_read_from_the_same_json():
    text = '{"actions": [{"action": "none"}], "rumor": " Курьер пригрозил Труди. "}'
    assert parse_rumor(text) == "Курьер пригрозил Труди."
    assert parse_rumor('{"actions": [{"action": "none"}]}') == ""
    assert parse_rumor("not json") == ""


def test_a_fleeing_or_dying_npc_cannot_press_the_player():
    fleeing = {"in_combat": True, "ai_procedure": 16, "health": 0.9}
    offered = available_actions(fleeing, False, False, fight=True)
    assert "attack" not in offered and "take_caps" not in offered
    assert {"make_peace", "give_caps"} <= set(offered)
    dying = {"fighting_player": True, "ai_procedure": 13, "health": 0.2}
    assert "take_caps" not in available_actions(dying, False, False, fight=True)
    healthy = {"fighting_player": True, "ai_procedure": 13, "health": 0.8}
    assert "take_caps" in available_actions(healthy, False, False, fight=True)


def test_a_lore_action_is_offered_and_picks_one_of_its_drinks():
    from fnvai.lore import CustomAction

    beer = Good("Beer", {"mod": "falloutnv.esm", "id": 0x015197}, "Пиво", 5, 1)
    whiskey = Good("Whiskey", {"mod": "falloutnv.esm", "id": 0x032C75}, "Виски", 12, 1)
    round_ = CustomAction("buy_round", "Round for everyone.", (beer, whiskey), everyone=True)
    offered = available_actions({}, merchant=True, following=False, custom=[round_])
    assert "buy_round" in offered
    assert "buy_round" not in available_actions({}, True, False, fight=True, custom=[round_])
    pick = parse_choices(f'{{"actions": [{one("buy_round", "Whiskey")}]}}', offered, [], [round_])
    assert pick == [Choice("buy_round", whiskey, 1)]
    assert parse_choices(f'{{"actions": [{one("buy_round", "Vodka")}]}}', offered, [], [round_])[0].item == beer


def test_only_what_was_named_can_be_handed_over_and_eaten():
    from fnvai.actions import carried_items

    def item(name, kind="aid", count=1):
        return {"key": {"mod": "FalloutNV.esm", "id": hash(name) & 0xFFFFFF}, "name": name, "count": count, "kind": kind}

    inventory = [item("Шашлык из игуаны"), item("Завтрак караванщика", count=2), item("ИРП (меню 2)"),
                 item("Сломанный радиоприёмник", "misc"), item("", "misc")]
    talk = ("LambooSan: Что тебе давать? Завтрак караванщика или ИРП с меню номер два? "
            "Санни Смайлс: Ой, давай ИРП с меню номер два! Давай его, не томи!")
    carried = carried_items(inventory, talk)
    assert {c.name for c in carried} == {"ИРП (меню 2)", "Завтрак караванщика"}  # the kebab never came up
    assert carried_items(inventory, "Держи, это тебе.") == []  # nothing named: nothing to hand over

    offered = available_actions({}, False, False, carried=carried)
    assert {"take_item", "eat_item", "drink_item"} <= set(offered)
    assert "eat_item" not in available_actions({}, False, False, fight=True, carried=carried)
    assert "take_item" not in available_actions({}, False, False)

    mre = next(c for c in carried if c.name == "ИРП (меню 2)")
    text = f'{{"actions": [{one("take_item", "ИРП (меню 2)", 5)}, {one("eat_item", "ИРП (меню 2)")}]}}'
    assert parse_choices(text, offered, carried=carried) == [Choice("take_item", mre, 1), Choice("eat_item", mre, 1)]
    assert parse_choices(f'{{"actions": [{one("take_item", "Шашлык из игуаны")}]}}', offered, carried=carried) == []
    radio = carried_items(inventory, "Возьми радиоприёмник")
    assert parse_choices(f'{{"actions": [{one("eat_item", "Сломанный радиоприёмник")}]}}', offered,
                         carried=radio) == []  # not food


def test_a_word_that_only_starts_like_an_item_names_nothing():
    """Sunny's "спокойно поспать" handed her Steady ("Спок") when the player's "ИРП" was heard as "РП"."""
    from fnvai.actions import carried_items

    inventory = [{"key": {"mod": "FalloutNV.esm", "id": 1}, "name": "Спок", "count": 2, "kind": "aid"}]
    assert carried_items(inventory, "Тогда уж точно можно будет спокойно поспать.") == []
    assert [g.name for g in carried_items(inventory, "Держи спок")] == ["Спок"]
    assert [g.name for g in carried_items(inventory, "Поделись со мной споком")] == ["Спок"]


def test_eating_needs_the_hand_over_in_the_same_go():
    from fnvai.actions import carried_items

    carried = carried_items([{"key": {"mod": "FalloutNV.esm", "id": 1}, "name": "ИРП", "count": 1, "kind": "aid"}], "держи ИРП")
    offered = available_actions({}, False, False, carried=carried)
    assert parse_choices(f'{{"actions": [{one("eat_item", "ИРП")}]}}', offered, carried=carried) == []
    assert [c.action for c in parse_choices(f'{{"actions": [{one("take_item", "ИРП")}, {one("eat_item", "ИРП")}]}}',
                                            offered, carried=carried)] == ["take_item", "eat_item"]


INVENTORY = [  # what the player carried when Sammy took the wrong armour
    {"key": {"mod": "FalloutNV.esm", "id": 1}, "name": "Броня ветерана Легиона", "count": 1, "kind": "armor", "worn": 1},
    {"key": {"mod": "FalloutNV.esm", "id": 2}, "name": "Кожаная броня, усиленная", "count": 3, "kind": "armor"},
    {"key": {"mod": "FalloutNV.esm", "id": 3}, "name": "Кожаная броня", "count": 1, "kind": "armor"},
    {"key": {"mod": "FalloutNV.esm", "id": 4}, "name": "Силовая броня Оставшихся", "count": 1, "kind": "armor"},
    {"key": {"mod": "FalloutNV.esm", "id": 5}, "name": "Силовая броня T-51b", "count": 1, "kind": "armor"},
]


def test_the_armour_named_is_offered_not_every_armour_nor_what_the_player_wears():
    from fnvai.actions import carried_items

    asked = carried_items(INVENTORY, "Сними её, надень кожаную броню усиленную.")
    assert [g.name for g in asked] == ["Кожаная броня, усиленная"]
    assert asked[0].max_count == 1  # no number said: one, not all three
    assert carried_items(INVENTORY, "Держи две кожаные брони, усиленные.")[0].max_count == 2
    # the reinforced one is meant: not the T-51b nor the leather belt for "кожаную броню усиленную"
    belt = {"key": {"mod": "FalloutNV.esm", "id": 9}, "name": "Кожаный ремень", "count": 9, "kind": "misc"}
    none_left = [i for i in INVENTORY if i["name"] != "Кожаная броня, усиленная"] + [belt]
    assert carried_items(none_left, "Давай я тебе передам кожаную броню усиленную.") == []
    # a word every armour shares names none in particular: all spare ones, never the worn one
    assert "Броня ветерана Легиона" not in [g.name for g in carried_items(INVENTORY, "Возьми броню.")]
    assert carried_items(INVENTORY, "Держи броню ветерана Легиона.") == []  # it's on the player


async def test_what_the_player_handed_over_can_be_asked_back():
    picker = FakePicker([Choice("none")], [Choice("none")])
    actions = Actions(picker)
    sammy = {"ref_id": 7, "name": "Сэмми"}
    await actions.decide(sammy, False, [], "Курьер", [])
    assert "return_item" not in picker.offered[-1]
    actions.handed(7, "Силовая броня T-51b", {"mod": "FalloutNV.esm", "id": 5}, 1, "armor")
    await actions.decide(sammy, False, [], "Курьер", [])
    assert "return_item" in picker.offered[-1]
    back = parse_choices('{"actions": [{"action": "return_item", "item": "Силовая броня T-51b", "count": "1"}]}',
                         ["none", "return_item"], returnable=actions.returnable(7))
    assert back[0].action == "return_item" and back[0].item.key == {"mod": "FalloutNV.esm", "id": 5}
    actions.returned(7, "Силовая броня T-51b", 1)
    assert actions.returnable(7) == []


async def test_gear_goes_through_the_exchange_screen_and_food_by_word():
    from fnvai.lore import Good

    armour = Good("Кожаная броня, усиленная", {"mod": "FalloutNV.esm", "id": 2}, "Кожаная броня, усиленная", 0, 1, "armor")
    mre = Good("ИРП", {"mod": "FalloutNV.esm", "id": 3}, "ИРП", 0, 1, "aid")
    picker = FakePicker([Choice("none")], [Choice("none")])
    actions = Actions(picker)
    await actions.decide({"ref_id": 7, "name": "Сэмми"}, False, [], "Курьер", [], carried=[armour])
    assert "take_item" not in picker.offered[-1] and "share" in picker.offered[-1]
    await actions.decide({"ref_id": 7, "name": "Сэмми"}, False, [], "Курьер", [], carried=[armour, mre])
    assert {"take_item", "eat_item", "share"} <= set(picker.offered[-1])


async def test_a_finished_trade_is_no_bill():
    """Ada Strauss took 1024 caps after a barter: the note of it named the sum, nobody asked for it."""
    picker = FakePicker([Choice("take_caps", amount=1024)], [Choice("take_caps", amount=50)])
    actions = Actions(picker)
    ada = {"ref_id": 5, "name": "Ада"}
    talk = ["[Курьер bought goods from you for 1024 caps.]", "Курьер: Где ты это услышала?",
            "Ада: Слухи в Новаке быстро расходятся."]
    assert (await actions.decide(ada, False, [], "Курьер", talk)).choices == []
    paid = talk + ["Курьер: Держи 50 крышек за лечение.", "Ада: Спасибо, вот так лучше."]
    assert (await actions.decide(ada, False, [], "Курьер", paid)).choices == [Choice("take_caps", amount=50)]


async def test_caps_are_taken_only_when_the_player_agrees_to_pay():
    lines = {
        "Курьер: Ты куда тысячу двадцать четыре крышек у меня спионерила?": False,
        "Курьер: Опять 1024, ты чё? Верни, верни 2048 крышек-то.": False,
        "Курьер: Где мои крышки?": False,
        "Курьер: Ладно, держи 50 крышек.": True,
        "Курьер: По рукам.": True,
        "Курьер: Here, take 100 caps.": True,
    }
    for line, paid in lines.items():
        picker = FakePicker([Choice("take_caps", amount=50)])
        decision = await Actions(picker).decide({"ref_id": 5, "name": "Ада"}, False, [], "Курьер",
                                                ["Ада: С вас 50 крышек.", line])
        assert bool(decision.choices) == paid, line


async def test_a_companion_speaking_up_only_does_what_fits_what_they_said():
    picker = FakePicker([Choice("sleep")])
    actions = Actions(picker)
    sunny = {"ref_id": 7, "name": "Санни", "kind": "npc"}
    # "Eat something now!": worried about the player, she may hand over food, not go to bed.
    decision = await actions.decide(sunny, False, [], "Курьер", ["Санни: Ешь немедленно!"], only={"treat"})
    assert decision.choices == [] and picker.offered == []  # nothing fitting on offer: not even asked
    await actions.decide(sunny, False, [], "Курьер", ["Санни: Всё, я спать."], only={"stay", "sleep"})
    assert set(picker.offered[0]) == {"none", "stay", "sleep"}


async def test_an_offer_still_asked_about_is_no_sale_yet():
    pete = {"ref_id": 1, "name": "Забей-Пит"}
    offer = ["Курьер: Мне надо твой динамит.", "Забей-Пит: Отдам по двадцать пять крышек за каждый. Идёт?"]
    sold = Choice("sell", DYNAMITE, 10, 250)
    decision = await Actions(FakePicker([sold])).decide(pete, True, [DYNAMITE], "Курьер", offer)
    assert decision.choices == []
    # Once the player said yes, "anything else?" after handing it over is still a sale.
    agreed = ["Курьер: Идёт, беру.", "Забей-Пит: Держи. Ещё что-нибудь?"]
    decision = await Actions(FakePicker([sold])).decide(pete, True, [DYNAMITE], "Курьер", agreed)
    assert decision.choices == [sold]


def test_a_drink_handed_over_to_have_now_is_one_bottle():
    martini = Good("SierraMadreMartini", {"mod": "deadmoney.esm", "id": 1}, 'Мартини "Сьерра-Мадре"', 0, 10, "aid")
    text = ('{"actions": [{"action": "take_item", "item": "SierraMadreMartini", "count": 10}, '
            '{"action": "drink_item", "item": "SierraMadreMartini", "count": 1}]}')
    choices = parse_choices(text, ["none", "take_item", "drink_item"], carried=[martini])
    assert [(c.action, c.count) for c in choices] == [("take_item", 1), ("drink_item", 1)]
