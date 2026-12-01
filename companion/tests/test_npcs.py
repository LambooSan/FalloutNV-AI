from fnvai.esm import FormIndex, FormInfo, NpcRecord
from fnvai.npcs import Catalog, GameNpc, stub


class FakeLore:
    def __init__(self, regions):
        self._regions = regions


class Region:
    def __init__(self, id, prefixes):
        self.id, self.cell_prefixes = id, prefixes


def npc(edid, refs=(), **kw):
    return GameNpc(edid=edid, key=f"falloutnv.esm:{len(edid):06X}", name=kw.pop("name", edid), female=False,
                   refs=list(refs), **kw)


def test_a_placed_reference_tells_who_it_is():
    catalog = Catalog([npc("GSSunnySmiles", ["falloutnv.esm:104C0C"]), npc("DMDog", ["deadmoney.esm:00ABCD"]),
                       npc("HHJoshua", ["honesthearts.esm:000123"]), npc("OWBDoc", ["oldworldblues.esm:000123"])])
    assert catalog.by_ref(0x00104C0C).edid == "GSSunnySmiles"
    assert catalog.by_ref(0x0400ABCD).edid == "DMDog"  # a DLC's load slot is unknown: the local ID decides
    assert catalog.by_ref(0x05000123) is None           # ...unless two DLCs share it
    assert catalog.by_ref(0xFF000800) is None           # spawned at run time


def test_search_puts_names_that_start_with_it_first():
    catalog = Catalog([npc("GSTrudy", name="Труди"), npc("VMS16Ringo", name="Ринго"), npc("PrimmRingoFan", name="Фанат Ринго"),
                       npc("NoName", name="")])
    assert [n.edid for n in catalog.search("ринго")] == ["VMS16Ringo", "PrimmRingoFan"]
    assert [n.edid for n in catalog.search("gst")] == ["GSTrudy"]
    assert catalog.search(" ") == []


def test_game_records_read_as_names_and_a_region():
    index = FormIndex({
        "falloutnv.esm:000019": FormInfo("RACE", "Caucasian", "Европеоид"),
        "falloutnv.esm:0000AA": FormInfo("VTYP", "FemaleAdult01Default", ""),
        "falloutnv.esm:0000F1": FormInfo("FACT", "GoodspringsFaction", "Гудспрингс"),
        "falloutnv.esm:0000F2": FormInfo("FACT", "GoodspringsDialogueFaction", ""),
        "falloutnv.esm:0000C1": FormInfo("CELL", "GSProspectorSaloonInterior", "Салун"),
    })
    record = NpcRecord("falloutnv.esm:104E84", "GSSunnySmiles", "Санни Смайлс", True, "falloutnv.esm:000019",
                       "falloutnv.esm:0000AA", faction_keys=[("falloutnv.esm:0000F1", 0), ("falloutnv.esm:0000F2", 0)],
                       cell_keys=["falloutnv.esm:0000C1"], ref_keys=["falloutnv.esm:104C0C"])
    sunny = GameNpc.of(record, index)
    assert (sunny.race, sunny.voice, sunny.factions, sunny.places, sunny.refs) == (
        "Европеоид", "FemaleAdult01Default", ["GoodspringsFaction"], ["Салун"], ["falloutnv.esm:104C0C"])
    lore = FakeLore({"goodsprings": Region("goodsprings", ["gs"])})
    assert sunny.region(lore) == "goodsprings"
    assert stub(lore, sunny).split("\n") == [
        "# Санни Смайлс — женщина, Европеоид · голос FemaleAdult01Default",
        "# Где: Салун",
        "# Фракции: GoodspringsFaction",
        "GSSunnySmiles:",
        "  region: goodsprings",
        "  bio: >-",
        "    [Who they are, what they do here, what they know and care about.]",
        "  speech: [How they talk.]"]


def test_the_catalog_is_cached(tmp_path, monkeypatch):
    import fnvai.npcs as npcs

    (tmp_path / "FalloutNV.esm").write_bytes(b"x")
    reads = []
    monkeypatch.setattr(npcs, "read_npcs", lambda path, encoding: reads.append(path) or
                        [NpcRecord("falloutnv.esm:000001", "Someone", "Кто-то", False)])
    first = Catalog.build(tmp_path, "cp1251", tmp_path / "cache", FormIndex(), masters=("FalloutNV.esm",))
    again = Catalog.build(tmp_path, "cp1251", tmp_path / "cache", FormIndex(), masters=("FalloutNV.esm",))
    assert len(reads) == 1 and again.by_edid("someone").name == first.by_edid("Someone").name == "Кто-то"
