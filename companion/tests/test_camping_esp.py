import importlib.util
import struct
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "build_camping_esp.py"
spec = importlib.util.spec_from_file_location("build_camping_esp", TOOL)
esp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(esp)


def records(data: bytes) -> dict[int, tuple[bytes, dict[bytes, list[bytes]]]]:
    """Form id -> (record type, subrecords by kind), for every record in the plugin's groups."""
    found = {}
    size = struct.unpack_from("<I", data, 4)[0]
    i = 24 + size
    while i < len(data):
        assert data[i:i + 4] == b"GRUP"
        end = i + struct.unpack_from("<I", data, i + 4)[0]
        i += 24
        while i < end:
            kind, length, flags, form_id, _, version, _ = struct.unpack_from("<4sIIIIHH", data, i)
            assert version == 15 and flags == 0
            fields: dict[bytes, list[bytes]] = {}
            j = i + 24
            while j < i + 24 + length:
                sub, n = struct.unpack_from("<4sH", data, j)
                fields.setdefault(sub, []).append(data[j + 6:j + 6 + n])
                j += 6 + n
            assert j == i + 24 + length
            found[form_id] = (kind, fields)
            i += 24 + length
    return found


def test_the_camping_plugin_holds_the_bedroll_its_recipe_note_and_two_recipes_behind_the_note():
    data = esp.build("ru")
    assert data == esp.build("ru")  # the same bytes every time
    assert data[:4] == b"TES4" and b"MAST\x0e\x00FalloutNV.esm\x00" in data
    found = records(data)
    assert {k: v[0] for k, v in found.items()} == {
        esp.BEDROLL: b"MISC", esp.RECIPE_NOTE: b"NOTE", esp.RECIPE_GECKO: b"RCPE", esp.RECIPE_COYOTE: b"RCPE"}
    assert found[esp.BEDROLL][1][b"FULL"] == ["Спальный мешок".encode("cp1251") + b"\0"]
    for recipe in (esp.RECIPE_GECKO, esp.RECIPE_COYOTE):
        fields = found[recipe][1]
        kind, _, value, function, _, note, *_ = struct.unpack("<B3sfHHIIII", fields[b"CTDA"][0])
        assert (kind, value, function, note) == (0, 1.0, esp.GET_HAS_NOTE, esp.RECIPE_NOTE)
        assert struct.unpack("<IIII", fields[b"DATA"][0])[:2] == (esp.SURVIVAL, 30)
        assert fields[b"RCOD"] == [struct.pack("<I", esp.BEDROLL)]
    hedr = struct.unpack_from("<fiI", data, 30)
    assert hedr[1] == 4 + 3 and hedr[2] == esp.NEXT_OBJECT_ID


def test_the_english_plugin_differs_only_in_its_texts():
    found = records(esp.build("en"))
    assert found[esp.BEDROLL][1][b"FULL"] == [b"Bedroll\0"]
    assert set(found) == set(records(esp.build("ru")))


def test_the_shipped_plugin_is_the_one_the_tool_builds():
    shipped = Path(__file__).resolve().parents[2] / "plugin" / "dist" / esp.ESP_NAME
    assert shipped.read_bytes() == esp.build("ru")
