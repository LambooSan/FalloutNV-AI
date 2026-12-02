import asyncio

from fnvai.dialogue import Dialogue
from fnvai.memory import Heard, Memories, MemoryConfig
from fnvai.store import Store

from test_dialogue import ScriptedModel

TRUDY = {"ref_id": 2, "name": "Труди", "kind": "npc"}


def courier(hours):
    return {"name": "Курьер", "game_hours": hours}


def test_memories_survive_a_restart_per_character(tmp_path):
    memory = Memories(10, Store(tmp_path / "fnvai.db"))
    memory.use("Курьер", 100)
    memory.add(2, Heard(0x14, "Курьер", "Труди", "Привет", 100))
    memory.add_gist(2, "Курьер обещал вернуться.", 90)

    again = Memories(10, Store(tmp_path / "fnvai.db"))
    again.use("Курьер", 101)
    assert [h.text for h in again.lines(2)] == ["Привет"]
    assert again.gists(2) == ["Курьер обещал вернуться. (11 hours ago)"]
    again.use("Другой", 101)
    assert again.lines(2) == [] and again.gists(2) == []


def test_loading_an_earlier_save_forgets_what_came_after(tmp_path):
    memory = Memories(10, Store(tmp_path / "fnvai.db"))
    memory.use("Курьер", 100)
    for hours, text in ((100, "до"), (110, "после")):
        memory.add(2, Heard(0x14, "Курьер", "Труди", text, hours))
    memory.add_gist(2, "давнее", 50)
    memory.add_gist(2, "будущее", 108)
    memory.load_game("Курьер", 105)
    assert [h.text for h in memory.lines(2)] == ["до"]
    assert [g.split(" (")[0] for g in memory.gists(2)] == ["давнее"]
    assert [h.text for h in Memories(10, Store(tmp_path / "fnvai.db")).lines(2)] == []  # other player folder until use()


def test_not_kept_memory_is_forgotten_on_load(tmp_path):
    store = Store(tmp_path / "fnvai.db")
    memory = Memories(10, store, MemoryConfig(keep=False))
    memory.use("Курьер", 100)
    memory.add(2, Heard(0x14, "Курьер", "Труди", "Привет", 100))
    memory.load_game("Курьер", 200)
    assert memory.lines(2) == []
    assert store.count_npcs() == 0  # nothing was kept


async def test_old_lines_become_a_gist_the_npc_brings_up(tmp_path):
    answers = [f"Ответ {i}." for i in range(3)] + ["Курьер угрожал мне, но заплатил 50 крышек.", "Помню тебя."]
    model = ScriptedModel(*answers)
    memory = Memories(4, Store(tmp_path / "fnvai.db"), MemoryConfig(summarize=True))  # chunk of 2: summed up at 6 lines
    dialogue = Dialogue(model, history_turns=2, memory=memory)
    for i in range(3):
        await dialogue.reply(TRUDY, courier(100 + i), f"Реплика {i}", "ru")
    await asyncio.sleep(0)  # let the summary run
    await asyncio.gather(*dialogue._summaries)
    assert "Реплика 0" not in "\n".join(dialogue.recent_lines(TRUDY))
    assert "language" not in model.seen[3][0]["content"] and "Russian" in model.seen[3][0]["content"]
    assert "Реплика 0" in model.seen[3][1]["content"]

    await dialogue.reply(TRUDY, courier(150), "Помнишь меня?", "ru")
    system, history = model.seen[-1][0]["content"], model.seen[-1][1:]
    assert "## What you remember from before" in system
    assert "Курьер угрожал мне, но заплатил 50 крышек. (2 days ago)" in system
    assert any("[2 days later]" in m["content"] for m in history)


def test_the_panel_sees_who_remembers_and_can_edit_it(tmp_path):
    memory = Memories(10, Store(tmp_path / "fnvai.db"))
    memory.use("Курьер", 100)
    memory.note(2, "Труди", "GSTrudy")
    memory.add(2, Heard(0x14, "Курьер", "Труди", "Привет", 100))
    memory.add(2, Heard(2, "Труди", "Курьер", "И тебе.", 100.5))
    memory.add(7, Heard(7, "Ринго", "Курьер", "Спасибо!", 99))  # an older file without a note

    assert memory.folders() == ["Курьер"]
    assert memory.known("Курьер") == [
        {"ref": 2, "name": "Труди", "edid": "GSTrudy", "lines": 2, "gists": 0, "hours": 100.5},
        {"ref": 7, "name": "Ринго", "edid": "", "lines": 1, "gists": 0, "hours": 99}]

    memory.write_gist("Курьер", 2, "Курьер помог с радио.")
    memory.forget("Курьер", 2, lines=[0])
    record = memory.record("Курьер", 2)
    assert [h["text"] for h in record["lines"]] == ["И тебе."]
    assert record["gists"] == [{"text": "Курьер помог с радио.", "hours": 100}] and record["now"] == 100
    memory.write_gist("Курьер", 2, "Курьер починил радио.", position=0)
    assert memory.gists(2) == ["Курьер починил радио."]  # the live memory changed, not only the file

    again = Memories(10, Store(tmp_path / "fnvai.db"))  # what the panel wrote is on disk, with who it is
    assert again.record("Курьер", 2)["who"] == {"name": "Труди", "edid": "GSTrudy"}
    assert again.record("Курьер", 2)["gists"][0]["text"] == "Курьер починил радио."


def test_the_panel_edits_another_player_on_disk_without_touching_the_current_one(tmp_path):
    other = Memories(10, Store(tmp_path / "fnvai.db"))
    other.use("Старый", 50)
    other.add(2, Heard(2, "Труди", "Старый", "Давно не виделись.", 50))

    memory = Memories(10, Store(tmp_path / "fnvai.db"))
    memory.use("Курьер", 100)
    memory.add(2, Heard(2, "Труди", "Курьер", "Привет.", 100))
    memory.forget("Старый", 2, lines=[0])
    assert memory.record("Старый", 2)["lines"] == []
    assert [h.text for h in memory.lines(2)] == ["Привет."]
    assert memory.record("Старый", 2)["now"] is None
