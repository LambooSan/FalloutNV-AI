"""Reads editor IDs and names out of Fallout: New Vegas master files.

The game hands us form IDs; lore and bios are keyed by editor IDs such as
"GSSunnySmiles", which are the same in every localization. This module builds
that mapping once from the ESMs (a few seconds) and caches it as JSON.
"""

from __future__ import annotations

import json
import logging
import mmap
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# Record types worth indexing: people, creatures, places, factions, quests, voice types and items.
# Map markers (REFR with XMRK) are indexed too, as type "MARK".
INDEXED_TYPES = {b"NPC_", b"CREA", b"CELL", b"WRLD", b"FACT", b"QUST", b"VTYP", b"RACE",
                 b"WEAP", b"ALCH", b"AMMO", b"MISC", b"ARMO", b"BOOK", b"KEYM"}
ITEM_TYPES = {"WEAP", "ALCH", "AMMO", "MISC", "ARMO", "BOOK", "KEYM"}  # things that can change hands

# Vanilla masters plus DLCs, in load order. Others are skipped if absent.
DEFAULT_MASTERS = (
    "FalloutNV.esm", "DeadMoney.esm", "HonestHearts.esm", "OldWorldBlues.esm",
    "LonesomeRoad.esm", "GunRunnersArsenal.esm",
)

_RECORD_HEADER = struct.Struct("<4sIII4xHH")  # type, data size, flags, form id, (vc), version, unknown
_GROUP_HEADER = struct.Struct("<4sI4sI8x")     # "GRUP", total size, label, group type
_SUBRECORD_HEADER = struct.Struct("<4sH")
_COMPRESSED = 0x00040000
_HEADER_SIZE = 24
_CACHE_VERSION = 6


@dataclass(frozen=True)
class FormInfo:
    type: str
    edid: str
    name: str


def form_key(mod: str, local_id: int) -> str:
    return f"{mod.lower()}:{local_id & 0xFFFFFF:06X}"


def _fields(data: bytes, wanted: tuple[bytes, ...]) -> dict[bytes, bytes]:
    found: dict[bytes, bytes] = {}
    offset = 0
    while offset + 6 <= len(data):
        kind, size = _SUBRECORD_HEADER.unpack_from(data, offset)
        offset += 6
        if kind == b"XXXX":  # next subrecord is larger than 64 KB
            size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            kind, _ = _SUBRECORD_HEADER.unpack_from(data, offset)
            offset += 6
        if kind in wanted and kind not in found:
            found[kind] = data[offset:offset + size]
            if len(found) == len(wanted):
                break
        offset += size
    return found


def _text(raw: bytes | None, encoding: str) -> str:
    return raw.split(b"\0", 1)[0].decode(encoding, errors="replace") if raw else ""


def read_esm(path: Path, encoding: str) -> dict[str, FormInfo]:
    """Indexes one master file. Keys are form_key(defining mod, local id)."""
    result: dict[str, FormInfo] = {}
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        kind, size, flags, _, _, _ = _RECORD_HEADER.unpack_from(data, 0)
        if kind != b"TES4":
            raise ValueError(f"{path.name} is not a TES4 plugin")
        header = data[_HEADER_SIZE:_HEADER_SIZE + size]
        # A form ID's top byte indexes this file's master list; past its end means the file itself.
        masters = [_text(raw, "latin-1") for raw in _all_fields(header, b"MAST")]
        owners = [m.lower() for m in masters] + [path.name.lower()]

        offset = _HEADER_SIZE + size
        end = len(data)
        while offset < end:
            kind = data[offset:offset + 4]
            if kind == b"GRUP":
                offset += _HEADER_SIZE  # step inside: cells and NPCs live in nested groups
                continue
            _, size, flags, form_id, _, _ = _RECORD_HEADER.unpack_from(data, offset)
            body_start = offset + _HEADER_SIZE
            offset = body_start + size
            is_reference = kind == b"REFR"
            if kind not in INDEXED_TYPES and not is_reference:
                continue
            body = data[body_start:offset]
            if flags & _COMPRESSED:
                body = zlib.decompress(body[4:])
            if is_reference:
                # Only map markers: they carry the localized names of towns and landmarks.
                if b"XMRK" not in body:
                    continue
                kind = b"MARK"
            fields = _fields(body, (b"EDID", b"FULL"))
            edid = _text(fields.get(b"EDID"), "latin-1")
            name = _text(fields.get(b"FULL"), encoding)
            if kind == b"MARK":
                name = name.title()  # markers are stored in capitals ("ГУДСПРИНГС")
            elif not edid:
                continue
            owner = owners[min(form_id >> 24, len(owners) - 1)]
            result[form_key(owner, form_id)] = FormInfo(kind.decode(), edid, name)
    return result


def _all_fields(data: bytes, wanted: bytes) -> list[bytes]:
    values = []
    offset = 0
    while offset + 6 <= len(data):
        kind, size = _SUBRECORD_HEADER.unpack_from(data, offset)
        offset += 6
        if kind == wanted:
            values.append(data[offset:offset + size])
        offset += size
    return values


@dataclass
class NpcRecord:
    """An NPC_ record with what a bio author needs: who they are and where the game places them."""
    key: str                # form key, "falloutnv.esm:104E84"
    edid: str
    name: str               # localized
    female: bool
    race_key: str = ""
    voice_key: str = ""
    template_key: str = ""  # levelled / templated NPCs take traits from this NPC
    faction_keys: list[tuple[str, int]] = field(default_factory=list)  # (faction key, rank)
    cell_keys: list[str] = field(default_factory=list)                 # cells they are placed in
    # For placements outdoors (cells there rarely have names): the closest map marker, e.g. Goodsprings.
    near_marker_keys: list[str] = field(default_factory=list)
    ref_keys: list[str] = field(default_factory=list)  # their placed references (ACHR): who a ref ID is


_GROUP_WORLD_CHILDREN = 1
_GROUP_CELL_CHILDREN = 6


def read_npcs(path: Path, encoding: str) -> list[NpcRecord]:
    """Every NPC_ in one master file, with the cells its references (ACHR) are placed in."""
    npcs: dict[str, NpcRecord] = {}
    # (base NPC key, cell key, worldspace label or None, x, y, reference key)
    placements: list[tuple[str, str, int | None, float, float, str]] = []
    markers: list[tuple[str, int, float, float]] = []  # (marker key, worldspace label, x, y)
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        _, size, _, _, _, _ = _RECORD_HEADER.unpack_from(data, 0)
        header = data[_HEADER_SIZE:_HEADER_SIZE + size]
        owners = [_text(raw, "latin-1").lower() for raw in _all_fields(header, b"MAST")] + [path.name.lower()]

        def key_of(form_id: int) -> str:
            return form_key(owners[min(form_id >> 24, len(owners) - 1)], form_id)

        groups: list[tuple[int, int, int]] = []  # (end offset, group type, label)
        offset = _HEADER_SIZE + size
        end = len(data)
        while offset < end:
            while groups and offset >= groups[-1][0]:
                groups.pop()
            kind = data[offset:offset + 4]
            if kind == b"GRUP":
                _, group_size, label, group_type = _GROUP_HEADER.unpack_from(data, offset)
                groups.append((offset + group_size, group_type, struct.unpack("<I", label)[0]))
                offset += _HEADER_SIZE
                continue
            _, size, flags, form_id, _, _ = _RECORD_HEADER.unpack_from(data, offset)
            body = data[offset + _HEADER_SIZE:offset + _HEADER_SIZE + size]
            offset += _HEADER_SIZE + size
            if kind not in (b"NPC_", b"ACHR", b"REFR"):
                continue
            if kind == b"REFR" and b"XMRK" not in body and not flags & _COMPRESSED:
                continue  # only map markers matter among plain references
            if flags & _COMPRESSED:
                body = zlib.decompress(body[4:])
            if kind in (b"ACHR", b"REFR"):
                cell = next((label for _, t, label in reversed(groups) if t == _GROUP_CELL_CHILDREN), None)
                world = next((label for _, t, label in reversed(groups) if t == _GROUP_WORLD_CHILDREN), None)
                found = _fields(body, (b"NAME", b"DATA", b"XMRK"))
                x, y = struct.unpack_from("<ff", found[b"DATA"]) if len(found.get(b"DATA", b"")) >= 8 else (0.0, 0.0)
                if kind == b"REFR":
                    if b"XMRK" in found and world is not None:
                        markers.append((key_of(form_id), world, x, y))
                elif cell is not None and found.get(b"NAME"):
                    base = key_of(struct.unpack("<I", found[b"NAME"][:4])[0])
                    placements.append((base, key_of(cell), world, x, y, key_of(form_id)))
                continue

            record = NpcRecord(key_of(form_id), "", "", False)
            sub = 0
            while sub + 6 <= len(body):
                field_kind, field_size = _SUBRECORD_HEADER.unpack_from(body, sub)
                value = body[sub + 6:sub + 6 + field_size]
                sub += 6 + field_size
                if field_kind == b"EDID":
                    record.edid = _text(value, "latin-1")
                elif field_kind == b"FULL":
                    record.name = _text(value, encoding)
                elif field_kind == b"ACBS" and len(value) >= 4:
                    record.female = bool(struct.unpack_from("<I", value)[0] & 1)
                elif field_kind == b"RNAM" and len(value) >= 4:
                    record.race_key = key_of(struct.unpack_from("<I", value)[0])
                elif field_kind == b"VTCK" and len(value) >= 4:
                    record.voice_key = key_of(struct.unpack_from("<I", value)[0])
                elif field_kind == b"TPLT" and len(value) >= 4:
                    record.template_key = key_of(struct.unpack_from("<I", value)[0])
                elif field_kind == b"SNAM" and len(value) >= 5:
                    record.faction_keys.append((key_of(struct.unpack_from("<I", value)[0]), value[4]))
            if record.edid:
                npcs[record.key] = record

    for npc_key, cell_key, world, x, y, ref_key in placements:
        npc = npcs.get(npc_key)
        if npc is None:
            continue
        npc.ref_keys.append(ref_key)
        if cell_key not in npc.cell_keys:
            npc.cell_keys.append(cell_key)
        if world is not None:
            nearby = [m for m in markers if m[1] == world]
            if nearby:
                closest = min(nearby, key=lambda m: (m[2] - x) ** 2 + (m[3] - y) ** 2)[0]
                if closest not in npc.near_marker_keys:
                    npc.near_marker_keys.append(closest)
    return list(npcs.values())


class FormIndex:
    """form key -> FormInfo, plus edid -> FormInfo, across the vanilla masters."""

    def __init__(self, forms: dict[str, FormInfo] | None = None):
        self._forms = forms or {}
        self._key_by_edid = {info.edid.lower(): key for key, info in self._forms.items() if info.edid}

    def __len__(self) -> int:
        return len(self._forms)

    def get(self, key: dict | None) -> FormInfo | None:
        """`key` is what the plugin sends: {"mod": "FalloutNV.esm", "id": 1068043}."""
        if not key or not key.get("mod"):
            return None
        return self._forms.get(form_key(key["mod"], int(key["id"])))

    def by_edid(self, edid: str) -> FormInfo | None:
        key = self._key_by_edid.get(edid.lower())
        return self._forms[key] if key else None

    def key_of(self, edid: str) -> str | None:
        """The form key ("falloutnv.esm:10a214") of an editor ID."""
        return self._key_by_edid.get(edid.lower())

    def by_ref(self, ref: str) -> FormInfo | None:
        """`ref` as written in lore files: "FalloutNV.esm:0CDF51"."""
        mod, _, local_id = ref.rpartition(":")
        return self._forms.get(form_key(mod, int(local_id, 16))) if mod else None

    @classmethod
    def build(cls, data_dir: Path, encoding: str, cache_dir: Path,
              masters: tuple[str, ...] = DEFAULT_MASTERS) -> "FormIndex":
        files = [data_dir / name for name in masters if (data_dir / name).exists()]
        signature = [_CACHE_VERSION, encoding] + [[f.name, f.stat().st_size, int(f.stat().st_mtime)] for f in files]
        cache = cache_dir / "form_index.json"
        if cache.exists():
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                if cached.get("signature") == signature:
                    return cls({k: FormInfo(*v) for k, v in cached["forms"].items()})
            except (OSError, ValueError, TypeError):
                log.warning("form index cache unreadable, rebuilding")

        forms: dict[str, FormInfo] = {}
        for file in files:
            forms.update(read_esm(file, encoding))
            log.info("indexed %s (%d forms so far)", file.name, len(forms))
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(
            {"signature": signature, "forms": {k: [v.type, v.edid, v.name] for k, v in forms.items()}},
            ensure_ascii=False), encoding="utf-8")
        return cls(forms)
