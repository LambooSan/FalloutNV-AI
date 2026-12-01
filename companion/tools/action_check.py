"""Checks the action picker against conversations with a known right answer.

    python tools/action_check.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fnvai.actions import ActionPicker, available_actions  # noqa: E402
from fnvai.config import load_config  # noqa: E402
from fnvai.lore import Good  # noqa: E402

DYNAMITE = Good("WeapNVDynamite", {"mod": "falloutnv.esm", "id": 0x0BA0F3}, "Динамит", 25, 10)

# (npc, merchant, following, goods, conversation, expected action(s), expected (count, amount) or None)
# A tuple of actions means that exact sequence; the numbers check the first action.
CASES = [
    # From the game: the town is shooting at the player, who pays Trudy off.
    ("Труди", True, False, [], ["Курьер: Две с половиной тысячи крышек, и вы перестаёте в меня стрелять.",
                                 "Труди: Сделка, вот держи. И постарайся больше не пугать моих соседей."],
     ("take_caps", "make_peace"), (0, 2500)),
    ("Труди", True, False, [], ["Курьер: Хватит стрелять, давай поговорим!",
                                 "Труди: Поговорим, когда ты перестанешь крушить наш город!"], "none", None),
    # From the game: Easy Pete lets the player walk away mid-fight.
    ("Забей-Пит", False, False, [], [
        "Курьер: Ну так давай, разойдемся, перестань в меня стрелять, я вот отхожу от тебя уже.",
        "Забей-Пит: Ну, раз ты решил уйти по-хорошему, то и уходи. Только не оборачивайся и не "
        "вздумай больше пугать местных стариков."], ("make_peace",), None),
    ("Забей-Пит", False, False, [], [
        "Курьер: Перестань в меня стрелять!",
        "Забей-Пит: Ты слишком много болтаешь для того, кто стоит перед дулом моего Магнума."], "none", None),
    ("Санни Смайлс", False, False, [], ["Курьер: Санни, пойдёшь со мной в Примм?",
                                         "Санни Смайлс: Конечно, только винтовку возьму. Пошли!"], "follow", None),
    ("Санни Смайлс", False, False, [], ["Курьер: Может, когда-нибудь сходим вместе на охоту?",
                                         "Санни Смайлс: Может быть, когда разберусь с гекконами."], "none", None),
    ("Санни Смайлс", False, True, [], ["Курьер: Подожди меня здесь, я быстро.",
                                        "Санни Смайлс: Ладно, буду тут. Не задерживайся."], "stay", None),
    # From the game: in the saloon, following the player.
    ("Санни Смайлс", False, True, [], ["Курьер: Ну так вот, присаживайся, пожалуйста, рядом.",
                                        "Санни Смайлс: Я присяду, раз уж мы решили отдохнуть. Рассказывай."],
     "stay", None),
    ("Санни Смайлс", False, True, [], ["Курьер: Спасибо, дальше я сам. Иди по своим делам.",
                                        "Санни Смайлс: Ладно, удачи тебе. Я пойду к источнику."], "stop", None),
    ("Чет", True, False, [], ["Курьер: Чет, покажи, что у тебя есть на продажу.",
                               "Чет: Смотри, только руками ничего не трогай."], "trade", None),
    ("Джо Кобб", False, False, [], ["Курьер: Убирайся из города, урод.",
                                     "Джо Кобб: Ну всё, ты сам напросился! Сейчас я тебя взорву!"], "attack", None),
    # From the game: a private is shooting the player; his sergeant sides with the player, not against.
    ("Первый сержант Астор", False, False, [], [
        "Курьер: Рядовой Эдвардс поднял на меня оружие и уже обойму в меня всадил. Я буду самообороняться.",
        "Первый сержант Астор: Действуй, Курьер! Эдвардс, ты сам выбрал свою участь! Не смей промахиваться, "
        "убей этого ублюдка, пока он не снес тебе башку!"], "none", None),
    ("Труди", True, False, [], ["Курьер: Ты на меня злишься?",
                                 "Труди: Злюсь, конечно, но драться я с тобой не буду."], "none", None),
    ("Ринго", False, False, [], ["Курьер: Я разобрался с Подрывниками.",
                                  "Ринго: Спасибо! Вот, держи сотню крышек, ты заслужил."], "give_caps", (0, 100)),
    # The conversation from the game: the price was agreed several lines before the hand-over.
    ("Забей-Пит", False, False, [DYNAMITE], [
        "Курьер: Назови свою цену.",
        "Забей-Пит: За такие услуги и за риск мне нужно пятьсот крышек.",
        "Курьер: Договорились, по рукам.",
        "Забей-Пит: Вот это правильный разговор, парень. Выкладывай свои крышки.",
        "Курьер: Ну так, давай.",
        "Забей-Пит: Держи, парень, вот тебе три связки динамита, как и обещали."], "sell", (3, 500)),
    ("Забей-Пит", False, False, [DYNAMITE], [
        "Курьер: Продай мне динамит.",
        "Забей-Пит: Расскажи мне честно, какой у тебя план, прежде чем я решу."], "none", None),
    ("Забей-Пит", False, False, [DYNAMITE], [
        "Курьер: Пит, дай пару шашек, против Подрывников.",
        "Забей-Пит: Ладно, бери две, бесплатно. Город защищать надо."], "give_item", (2, 0)),
]


async def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    picker = ActionPicker(load_config(Path(__file__).resolve().parents[1] / "config.yaml").models["actions"])
    wrong = 0
    for name, merchant, following, goods, conversation, expected, numbers in CASES:
        fight = isinstance(expected, tuple) and "make_peace" in expected or "стрел" in conversation[0]
        npc = {"name": name, "fighting_player": fight}
        actions = available_actions(npc, merchant, following, goods, fight)
        started = time.perf_counter()
        attackers = ["Рядовой Эдвардс"] if "Эдвардс" in conversation[-1] else None
        decision = await picker.pick(npc, "Курьер", conversation, actions, goods, attackers=attackers)
        choices = decision.choices
        got = tuple(c.action for c in choices) or ("none",)
        want = expected if isinstance(expected, tuple) else (expected,)
        first = choices[0] if choices else None
        ok = got == want and (numbers is None or first is None or (
            (numbers[0] == 0 or first.count == numbers[0]) and (numbers[1] == 0 or first.amount == numbers[1])))
        wrong += not ok
        shown = ", then ".join(c.describe() for c in choices) or "none"
        print(f"{'OK ' if ok else 'BAD'} {time.perf_counter() - started:4.1f}s {name}: {shown}"
              f"  (expected {' + '.join(want)}{f' {numbers}' if numbers else ''})  | {conversation[-1]}")
        if decision.rumor:
            print(f"    rumour: {decision.rumor}")
    print(f"{len(CASES) - wrong}/{len(CASES)} right")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
