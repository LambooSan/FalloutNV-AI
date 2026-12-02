"""cache/fnvai.db: memories and rumours in SQLite, and the files an older companion kept."""

import json

from fnvai.memory import Heard, Memories
from fnvai.rumors import Rumors, RumorsConfig
from fnvai.store import Store

TRUDY = {"ref_id": 2, "name": "Труди", "factions": [{"key": {"mod": "FalloutNV.esm", "id": 1}}]}
PATRON = {"ref_id": 3, "name": "Посетитель", "factions": [{"key": {"mod": "FalloutNV.esm", "id": 1}}]}


def _legacy(tmp_path):
    """What an older companion left in cache/: one file per NPC per player, one file of rumours."""
    memory_dir = tmp_path / "memory"
    (memory_dir / "Курьер").mkdir(parents=True)
    (memory_dir / "Курьер" / "00000002.json").write_text(json.dumps({
        "lines": [{"speaker_ref": 20, "speaker": "Курьер", "addressee": "Труди", "text": "Привет", "hours": 100.0}],
        "gists": [{"text": "Курьер обещал заплатить", "hours": 90.0}],
        "who": {"name": "Труди"}}, ensure_ascii=False), encoding="utf-8")
    (memory_dir / "Курьер" / "notes.json").write_text("{}", encoding="utf-8")  # not an NPC's: left alone
    rumors_file = tmp_path / "rumors.json"
    rumors_file.write_text(json.dumps({"Курьер": [
        {"text": "Курьер угрожал Труди.", "hours": 100.0, "witnesses": [2, 3], "factions": [], "places": []}]},
        ensure_ascii=False), encoding="utf-8")
    return memory_dir, rumors_file


def test_the_old_files_are_read_in_once_and_kept_as_a_backup(tmp_path):
    memory_dir, rumors_file = _legacy(tmp_path)
    store = Store(tmp_path / "fnvai.db")
    store.import_legacy(memory_dir, rumors_file)

    memory = Memories(10, store)
    memory.use("Курьер", 101)
    assert [h.text for h in memory.lines(2)] == ["Привет"]
    assert memory.gists(2) == ["Курьер обещал заплатить (11 hours ago)"]
    assert Rumors(store).count() == 1
    # The files stay, renamed: nothing an older companion kept is lost if something went wrong.
    assert not memory_dir.exists() and (tmp_path / "memory.migrated" / "Курьер" / "00000002.json").exists()
    assert not rumors_file.exists() and (tmp_path / "rumors.json.migrated").exists()

    # Once only: files appearing again later (an older companion run once more) aren't read over what's kept.
    _legacy(tmp_path)
    memory.add(2, Heard(20, "Курьер", "Труди", "Новая реплика", 102))
    Store(tmp_path / "fnvai.db").import_legacy(memory_dir, rumors_file)
    again = Memories(10, Store(tmp_path / "fnvai.db"))
    again.use("Курьер", 102)
    assert [h.text for h in again.lines(2)] == ["Привет", "Новая реплика"]


def test_without_old_files_nothing_happens(tmp_path):
    store = Store(tmp_path / "fnvai.db")
    store.import_legacy(tmp_path / "memory", tmp_path / "rumors.json")
    assert store.count_npcs() == 0 and store.rumors() == {}


def test_each_world_keeps_its_own_memories_and_the_latest_played_comes_first(tmp_path):
    store = Store(tmp_path / "fnvai.db")
    memory = Memories(10, store)
    for player in ("Курьер", "Другой", "Курьер"):
        memory.use(player, 100)
        memory.add(2, Heard(20, player, "Труди", f"Я {player}", 100))
    assert store.worlds() == ["Курьер", "Другой"]
    assert memory.folders() == ["Курьер", "Другой"]
    assert [h.text for h in memory.lines(2)] == ["Я Курьер", "Я Курьер"]


def test_only_the_newest_rumours_are_kept_about_each_player(tmp_path):
    store = Store(tmp_path / "fnvai.db")
    rumors = Rumors(store, RumorsConfig(max_kept=3))
    for n in range(5):  # different talks, far apart: not the same one retold
        rumors.add("Курьер", f"Разговор номер {n} про совсем разные вещи {n * 'х'}", 100.0 + n * 10, [TRUDY], [])
    rumors.add("Другой", "Другой украл бутылку", 100.0, [TRUDY, PATRON], [])
    kept = store.rumors()
    assert [r["hours"] for r in kept["Курьер"]] == [120.0, 130.0, 140.0]  # the oldest two are gone for good
    assert len(kept["Другой"]) == 1  # a word about one player doesn't touch another's
    assert Rumors(store).count() == 4


def test_two_sessions_writing_dont_overwrite_each_other(tmp_path):
    """Two games' sessions (or the panel and a game) write different NPCs: each row is its own."""
    first, second = Memories(10, Store(tmp_path / "fnvai.db")), Memories(10, Store(tmp_path / "fnvai.db"))
    first.use("Курьер", 100)
    second.use("Курьер", 100)
    first.add(2, Heard(20, "Курьер", "Труди", "Труди, привет", 100))
    second.add(3, Heard(21, "Друг", "Посетитель", "Посетитель, привет", 100))
    fresh = Memories(10, Store(tmp_path / "fnvai.db"))
    fresh.use("Курьер", 100)
    assert [h.text for h in fresh.lines(2)] == ["Труди, привет"]
    assert [h.text for h in fresh.lines(3)] == ["Посетитель, привет"]


def test_a_name_with_a_space_around_it_is_the_same_character_and_keeps_its_memories(tmp_path):
    store = Store(tmp_path / "fnvai.db")
    before = Memories(10, store)
    before.use(" Курьер", 100)  # as an older companion kept it: under "_Курьер"
    before._world = lambda: "_Курьер"
    before.add(2, Heard(20, " Курьер", "Труди", "Привет", 100))
    assert store.worlds() == ["_Курьер"]

    after = Memories(10, store)
    after.use(" Курьер", 101)  # the same game: its name now trimmed
    assert [h.text for h in after.lines(2)] == ["Привет"]
    assert store.worlds() == ["Курьер"]


def test_worlds_kept_apart_by_mistake_are_merged_in_game_time_order(tmp_path):
    from fnvai.memory import merge_world

    store = Store(tmp_path / "fnvai.db")
    memory = Memories(10, store)
    memory.use("Курьер", 100)
    memory.add(2, Heard(20, "Курьер", "Труди", "Утром", 100))
    memory.use("Player", 101)  # co-op's name for the host, used as the world by mistake
    memory.add(2, Heard(20, "Курьер", "Труди", "Днём", 102))
    memory.add(3, Heard(20, "Курьер", "Чет", "Привет, Чет", 102))
    assert merge_world(store, "Player", "Курьер") == 2
    memory.use("Курьер", 103)
    assert [h.text for h in memory.lines(2)] == ["Утром", "Днём"]
    assert [h.text for h in memory.lines(3)] == ["Привет, Чет"]
    assert store.worlds() == ["Курьер"]


def test_rumours_about_a_name_with_a_space_are_about_the_same_player(tmp_path):
    store = Store(tmp_path / "fnvai.db")
    store.put_rumors(" Курьер", [{"text": "Курьер угрожал Труди.", "hours": 100.0, "witnesses": [2, 3],
                                  "factions": [], "places": []}])
    store.put_rumors("Курьер", [{"text": "Курьер помог Санни.", "hours": 101.0, "witnesses": [2, 3],
                                 "factions": [], "places": []}])
    rumors = Rumors(store)
    assert rumors.count() == 2 and set(store.rumors()) == {"Курьер"}
