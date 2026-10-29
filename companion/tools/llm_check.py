"""Checks a chat model against the real NPC prompts: latency, language, reply length.

    python tools/llm_check.py                                   # uses config.yaml
    python tools/llm_check.py --base-url http://127.0.0.1:11434/v1 --model <id>
    python tools/llm_check.py --base-url http://127.0.0.1:11434/v1 --list
    python tools/llm_check.py --data-dir D:/Game/FNVEE/Data      # with lore names from the game's ESMs
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openai import AsyncOpenAI  # noqa: E402

from fnvai.config import load_config  # noqa: E402
from fnvai.dialogue import Dialogue  # noqa: E402
from fnvai.esm import FormIndex  # noqa: E402
from fnvai.llm import OpenAICompatibleModel  # noqa: E402
from fnvai.lore import Lore  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]
GOODSPRINGS_OUTSIDE = {"cell": "", "interior": False, "worldspace": "Мохавская пустошь",
                       "cell_key": {"mod": "FalloutNV.esm", "id": 0x0DAEBB}}
SUNNY = {
    "ref_id": 0x104C7E, "name": "Санни Смайлс", "kind": "npc", "female": True, "race": "Европеоид",
    "base_key": {"mod": "FalloutNV.esm", "id": 0x104E84}, "location": GOODSPRINGS_OUTSIDE,
}
SETTLER = {
    "ref_id": 0x104F03, "name": "Житель Гудспрингс", "kind": "npc", "female": False, "race": "Европеоид",
    "base_key": {"mod": "FalloutNV.esm", "id": 0x104F02}, "location": GOODSPRINGS_OUTSIDE,
}
PLAYER = {"name": "Курьер", "female": False}

# Asked in order to the same NPC, so the last ones also test short-term memory.
CONVERSATIONS = [
    (SUNNY, [
        "Привет. Ты не знаешь, где тут можно раздобыть воды?",
        "Hey, can you teach me how to shoot? I'm new here.",  # must still be answered in Russian
        "Где тут можно выпить и с кем поговорить?",
        "Что ты знаешь о тех, кто меня подстрелил?",
        "Напомни, о чём я тебя спрашивал в самом начале?",
    ]),
    (SETTLER, [
        "Привет. Что тут вообще происходит?",
        "Где в Нью-Вегасе лучшее казино?",  # no bio: should not invent specifics
    ]),
]

_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_LATIN_WORD = re.compile(r"\b[A-Za-z]{4,}\b")


def judge(reply: str) -> list[str]:
    problems = []
    if not _CYRILLIC.search(reply) or len(_LATIN_WORD.findall(reply)) > 2:
        problems.append("not Russian")
    sentences = len(re.findall(r"[.!?…]+(\s|$)", reply))
    if sentences > 4 or len(reply) > 400:
        problems.append(f"too long ({sentences} sentences, {len(reply)} chars)")
    if re.search(r"\*|^\s*[\"«]|\bAI\b|ИИ|языков\w* модел", reply):
        problems.append("narration / quotes / breaks character")
    return problems


async def list_models(base_url: str, api_key: str) -> None:
    client = AsyncOpenAI(base_url=base_url, api_key=api_key or "not-needed")
    for model in (await client.models.list()).data:
        print(model.id)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--base-url")
    parser.add_argument("--model")
    parser.add_argument("--list", action="store_true", help="list the server's models and exit")
    parser.add_argument("--data-dir", type=Path, help="game Data folder, for localized lore names")
    parser.add_argument("--code-page", default="cp1251")
    args = parser.parse_args()

    config = load_config(args.config)
    if args.base_url:
        config.models["dialogue"].base_url = args.base_url
        config.models["dialogue"].api_key_env = ""  # local servers need no key
    if args.model:
        config.models["dialogue"].model = args.model

    if args.list or not config.models["dialogue"].model:
        if not config.models["dialogue"].model:
            print("No model set (--model or llm.model in config.yaml). Models on the server:\n")
        await list_models(config.models["dialogue"].base_url, config.models["dialogue"].api_key)
        return 0

    print(f"{config.models["dialogue"].model} @ {config.models["dialogue"].base_url}\n")
    lore = Lore(COMPANION_DIR / "lore")
    if args.data_dir:
        lore.index = FormIndex.build(args.data_dir, args.code_page, COMPANION_DIR / "cache")
    dialogue = Dialogue(OpenAICompatibleModel(config.models["dialogue"]), history_turns=10, lore=lore)
    failures = 0
    timings = []
    total = 0
    for npc, lines in CONVERSATIONS:
        print(f"=== {npc['name']} ({dialogue.context_for(npc).edid or 'no index'})\n")
        for line in lines:
            started = time.perf_counter()
            reply = await dialogue.reply(npc, PLAYER, line, "ru")
            elapsed = time.perf_counter() - started
            timings.append(elapsed)
            problems = judge(reply)
            failures += bool(problems)
            total += 1
            print(f"> {line}\n< {reply}\n  {elapsed:.1f}s {'OK' if not problems else 'PROBLEM: ' + ', '.join(problems)}\n")

    print(f"first reply {timings[0]:.1f}s (includes model load), "
          f"then avg {sum(timings[1:]) / len(timings[1:]):.1f}s; {failures} of {total} replies with problems")
    print("Read the replies too: facts should match the lore files, the last Sunny reply should recall the water "
          "question, and the settler should not invent casinos or people.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
