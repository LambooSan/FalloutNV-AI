"""Builds FNVAI_Camping.esp: the bedroll a player learns to make, for companions to sleep on in the wasteland.

    python tools/build_camping_esp.py [--lang ru|en] [--out ../plugin/dist/FNVAI_Camping.esp]

What it holds (FalloutNV.esm is its only master; everything else it uses is vanilla):

- MISC FNVAICampBedroll: the bedroll, rolled up (the Legion bedroll's rolled mesh). A companion who
  carries one, or whose player does, rolls it out where no bed is (FNVAI.dll), and rolls it up again.
  The player rolls theirs out by dropping it, and gets it back once they move on.
- NOTE FNVAICampRecipeBedrollNote: the recipe, in the Pip-Boy's notes. Hunters and scouts in the lore
  (`teaches: [bedroll]`) can teach it: FNVAI.dll gives the player this note (AddNote).
- RCPE FNVAICampRecipeBedroll, FNVAICampRecipeBedrollCoyote: the bedroll at a workbench (Survival 30),
  from tanned gecko hides or coyote hides, a leather belt and duct tape; like the vanilla recipes from
  notes, only for a player who has the note (GetHasNote).

The form IDs below are fixed: FNVAI.dll looks them up by this file's name and these IDs. Written the way
the GECK writes a plugin, byte for byte the same every time for the same language.
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path

ESP_NAME = "FNVAI_Camping.esp"
MASTER = "FalloutNV.esm"
OWN = 0x01000000  # this file's own forms: index 1, after its one master

BEDROLL = OWN | 0x800
RECIPE_NOTE = OWN | 0x801
RECIPE_GECKO = OWN | 0x802
RECIPE_COYOTE = OWN | 0x803
NEXT_OBJECT_ID = 0x804

# FalloutNV.esm
GECKO_HIDE_TANNED = 0x0013D52F
COYOTE_HIDE = 0x0015D9B0
LEATHER_BELT = 0x0002210C
DUCT_TAPE = 0x0013B2B2
WORKBENCH_RECIPES = 0x0013B2C1  # RCCT
MISC_SUB_RECIPES = 0x0013E11B   # RCCT
SURVIVAL = 44                   # actor value
GET_HAS_NOTE = 0x017E           # condition function

TEXTS = {
    "ru": {
        "encoding": "cp1251",
        "bedroll": "Спальный мешок",
        "note": "Рецепт. Спальный мешок",
        "note_text": "Этот рецепт позволяет вам сделать спальный мешок на верстаке: две выделанные шкуры "
                     "геккона или три шкуры койота, кожаный ремень и изолента. Чтобы расстелить его и лечь спать, "
                     "выбросьте его из инвентаря; когда вы уйдёте, он свернётся и вернётся к вам.",
        "recipe_gecko": "Спальный мешок",
        "recipe_coyote": "Спальный мешок (шкуры койота)",
    },
    "en": {
        "encoding": "cp1252",
        "bedroll": "Bedroll",
        "note": "Recipe: Bedroll",
        "note_text": "This recipe lets you make a bedroll at a workbench: two tanned gecko hides or three "
                     "coyote hides, a leather belt and duct tape. To roll it out and sleep on it, drop it from your "
                     "inventory; once you move on, it rolls up and comes back to you.",
        "recipe_gecko": "Bedroll",
        "recipe_coyote": "Bedroll (coyote hides)",
    },
}

FORM_VERSION = 15  # Fallout: New Vegas records
HEDR_VERSION = 1.34


def sub(kind: bytes, data: bytes) -> bytes:
    return struct.pack("<4sH", kind, len(data)) + data


def zstring(text: str, encoding: str) -> bytes:
    return text.encode(encoding) + b"\0"


def record(kind: bytes, form_id: int, fields: list[bytes]) -> bytes:
    data = b"".join(fields)
    return struct.pack("<4sIIIIHH", kind, len(data), 0, form_id, 0, FORM_VERSION, 0) + data


def group(kind: bytes, records: list[bytes]) -> bytes:
    data = b"".join(records)
    return struct.pack("<4sI4sIHHI", b"GRUP", 24 + len(data), kind, 0, 0, 0, 0) + data


def condition_has_note(note: int) -> bytes:
    # Equal to 1.0: GetHasNote <note>, run on the subject (the player at the workbench).
    return struct.pack("<B3sfHHIIII", 0x00, b"\0\0\0", 1.0, GET_HAS_NOTE, 0, note, 0, 0, 0)


def recipe(form_id: int, edid: str, name: str, encoding: str, inputs: list[tuple[int, int]]) -> bytes:
    fields = [
        sub(b"EDID", zstring(edid, "ascii")),
        sub(b"FULL", zstring(name, encoding)),
        sub(b"CTDA", condition_has_note(RECIPE_NOTE)),
        sub(b"DATA", struct.pack("<IIII", SURVIVAL, 30, WORKBENCH_RECIPES, MISC_SUB_RECIPES)),
    ]
    for item, count in inputs:
        fields += [sub(b"RCIL", struct.pack("<I", item)), sub(b"RCQY", struct.pack("<I", count))]
    fields += [sub(b"RCOD", struct.pack("<I", BEDROLL)), sub(b"RCQY", struct.pack("<I", 1))]
    return record(b"RCPE", form_id, fields)


def build(lang: str) -> bytes:
    t = TEXTS[lang]
    enc = t["encoding"]
    bedroll = record(b"MISC", BEDROLL, [
        sub(b"EDID", zstring("FNVAICampBedroll", "ascii")),
        # The rolled Legion bedroll's bounds (NVBedrollCaesarRol, FalloutNV.esm).
        sub(b"OBND", struct.pack("<6h", -36, -18, 1, 36, 19, 38)),
        sub(b"FULL", zstring(t["bedroll"], enc)),
        sub(b"MODL", zstring("furniture\\NV_Bedroll_Caesar_rol.nif", "ascii")),
        sub(b"ICON", zstring("Interface\\Icons\\PipboyImages\\Items\\item_junk.dds", "ascii")),
        sub(b"DATA", struct.pack("<if", 15, 3.0)),  # value in caps, weight
    ])
    note = record(b"NOTE", RECIPE_NOTE, [
        sub(b"EDID", zstring("FNVAICampRecipeBedrollNote", "ascii")),
        sub(b"OBND", bytes(12)),
        sub(b"FULL", zstring(t["note"], enc)),
        sub(b"MODL", zstring("Clutter\\Junk\\BluePrintPaper01.NIF", "ascii")),
        sub(b"ICON", zstring("Interface\\Icons\\PipboyImages\\Items\\items_note.dds", "ascii")),
        sub(b"DATA", b"\x01"),  # a text note
        sub(b"TNAM", zstring(t["note_text"], enc)),
    ])
    recipes = [
        recipe(RECIPE_GECKO, "FNVAICampRecipeBedroll", t["recipe_gecko"], enc,
               [(GECKO_HIDE_TANNED, 2), (LEATHER_BELT, 1), (DUCT_TAPE, 1)]),
        recipe(RECIPE_COYOTE, "FNVAICampRecipeBedrollCoyote", t["recipe_coyote"], enc,
               [(COYOTE_HIDE, 3), (LEATHER_BELT, 1), (DUCT_TAPE, 1)]),
    ]
    groups = [group(b"MISC", [bedroll]), group(b"NOTE", [note]), group(b"RCPE", recipes)]
    count = 4 + len(groups)  # records and groups, as the GECK counts them
    header = record(b"TES4", 0, [
        sub(b"HEDR", struct.pack("<fiI", HEDR_VERSION, count, NEXT_OBJECT_ID)),
        sub(b"CNAM", zstring("FNVAI", "ascii")),
        sub(b"SNAM", zstring("FNVAI camping: the bedroll recipe hunters teach, for companions to sleep "
                             "on in the wasteland.", "ascii")),
        sub(b"MAST", zstring(MASTER, "ascii")),
        sub(b"DATA", bytes(8)),
    ])
    return header + b"".join(groups)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lang", choices=sorted(TEXTS), default="ru", help="the game's language (default ru)")
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).resolve().parents[2] / "plugin" / "dist" / ESP_NAME)
    args = parser.parse_args()
    data = build(args.lang)
    args.out.write_bytes(data)
    print(f"{args.out} ({len(data)} bytes, {args.lang})")


if __name__ == "__main__":
    main()
