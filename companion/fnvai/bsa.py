"""Minimal reader for Fallout 3 / New Vegas BSA archives (version 104).

Only what voice cloning needs: list file paths and extract single files.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

_HEADER = struct.Struct("<4sIIIIIIII")
_FOLDER_RECORD = struct.Struct("<QII")
_FILE_RECORD = struct.Struct("<QII")

_ARCHIVE_HAS_DIR_NAMES = 0x1
_ARCHIVE_HAS_FILE_NAMES = 0x2
_ARCHIVE_COMPRESSED = 0x4
_ARCHIVE_EMBED_NAMES = 0x100
_FILE_TOGGLE_COMPRESSION = 0x40000000


@dataclass(frozen=True)
class BsaEntry:
    path: str  # lower-case, backslashes, e.g. "sound\voice\falloutnv.esm\maleold01\x.ogg"
    offset: int
    size: int
    compressed: bool


class BsaArchive:
    def __init__(self, path: Path):
        self.path = path
        with open(path, "rb") as file:
            magic, version, _, flags, folders, files, _, names_length, _ = _HEADER.unpack(file.read(_HEADER.size))
            if magic != b"BSA\0" or version != 104:
                raise ValueError(f"{path.name}: not a Fallout 3/NV BSA (magic {magic!r}, version {version})")
            if not flags & _ARCHIVE_HAS_DIR_NAMES or not flags & _ARCHIVE_HAS_FILE_NAMES:
                raise ValueError(f"{path.name}: archive without names is not supported")
            self._embed_names = bool(flags & _ARCHIVE_EMBED_NAMES)
            compressed_by_default = bool(flags & _ARCHIVE_COMPRESSED)

            folder_records = [_FOLDER_RECORD.unpack(file.read(_FOLDER_RECORD.size)) for _ in range(folders)]
            listing: list[tuple[str, list[tuple[int, int]]]] = []
            for _, count, _ in folder_records:
                name_length = file.read(1)[0]
                folder = file.read(name_length).rstrip(b"\0").decode("cp1252")
                records = [_FILE_RECORD.unpack(file.read(_FILE_RECORD.size)) for _ in range(count)]
                listing.append((folder, [(size, offset) for _, size, offset in records]))
            names = file.read(names_length).split(b"\0")

        self.entries: dict[str, BsaEntry] = {}
        name_index = 0
        for folder, records in listing:
            for size, offset in records:
                name = names[name_index].decode("cp1252")
                name_index += 1
                compressed = compressed_by_default != bool(size & _FILE_TOGGLE_COMPRESSION)
                full = f"{folder}\\{name}".lower()
                self.entries[full] = BsaEntry(full, offset, size & ~_FILE_TOGGLE_COMPRESSION & 0x7FFFFFFF, compressed)

    def files_in(self, folder: str) -> list[BsaEntry]:
        prefix = folder.lower().rstrip("\\") + "\\"
        return [e for p, e in self.entries.items() if p.startswith(prefix) and "\\" not in p[len(prefix):]]

    def read(self, entry: BsaEntry) -> bytes:
        with open(self.path, "rb") as file:
            file.seek(entry.offset)
            data = file.read(entry.size)
        if self._embed_names:
            data = data[1 + data[0]:]  # skip the embedded bstring path
        if entry.compressed:
            data = zlib.decompress(data[4:])  # u32 original size, then zlib stream
        return data
