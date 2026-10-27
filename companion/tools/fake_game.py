"""Pretends to be the game plugin, to test the companion without launching FNV.

    python tools/fake_game.py "Привет, как дела?"
    python tools/fake_game.py --lang en "Hey, what's going on?"
"""

from __future__ import annotations

import argparse
import asyncio
import json

PROBES = {"ru": "Крышка", "en": "Bottle Cap"}

DOC_MITCHELL = {
    "ref_id": 0x00104C0C,
    "base_id": 0x00104C0B,
    "name": "Док Митчелл",
    "kind": "npc",
    "female": False,
    "race": "Европеоид",
    "location": {"cell": "Дом Дока Митчелла", "interior": True, "worldspace": ""},
}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("text", nargs="+")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--lang", choices=PROBES, default="ru")
    args = parser.parse_args()

    reader, writer = await asyncio.open_connection(args.host, args.port)

    async def send(message: dict) -> None:
        writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        await writer.drain()

    await send({"type": "hello", "protocol": 1, "plugin_version": 0,
                "language_probe": {"caps_name": PROBES[args.lang], "code_page": 1251}})
    player = {"ref_id": 0x14, "name": "Курьер", "kind": "npc", "female": False, "is_player": True}

    for request_id, text in enumerate(args.text, start=1):
        print(f"> {text}")
        await send({"type": "player_say", "request_id": request_id, "text": text,
                    "npc": DOC_MITCHELL, "player": player})
        reply = json.loads(await reader.readline())
        print(f"< {reply.get('speaker', '')}: {reply.get('text')}" if reply["type"] == "npc_say" else f"! {reply}")

    writer.close()


if __name__ == "__main__":
    asyncio.run(main())
