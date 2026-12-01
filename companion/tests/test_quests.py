import struct

from fnvai.lore import QuestState
from fnvai.prompts import build_system_prompt
from fnvai.lore import NpcContext
from fnvai.quests import QuestBook, QuestInfo, link, read_quest_records

KING, ORRIS, PACER = 0x10C762, 0x115C38, 0x10E037
QUEST = 0x10E196
KEY = "falloutnv.esm:10E196"


def _sub(kind: bytes, data: bytes) -> bytes:
    return kind + struct.pack("<H", len(data)) + data


def _record(kind: bytes, form_id: int, body: bytes) -> bytes:
    return kind + struct.pack("<III4xHH", len(body), 0, form_id, 0, 0) + body


def _speaker(form_id: int) -> bytes:
    return _sub(b"CTDA", struct.pack("<B3xfH2xIIII", 0, 1.0, 72, form_id, 0, 0, 0))


def _esm(tmp_path):
    quest = _record(b"QUST", QUEST, b"".join([
        _sub(b"EDID", b"VMS19\0"), _sub(b"FULL", "СОЛДАТСКИЙ БЛЮЗ\0".encode("cp1251")),
        _sub(b"INDX", struct.pack("<h", 10)), _sub(b"QSDT", b"\0"),
        _sub(b"CNAM", b"The King has asked you to investigate the guard.\0"),
        _sub(b"INDX", struct.pack("<h", 100)), _sub(b"QSDT", b"\x01"),
        _sub(b"CNAM", b"You helped the Kings.\0"),
        _sub(b"QOBJ", struct.pack("<i", 10)), _sub(b"NNAM", "Наймите охранника по имени Оррис.\0".encode("cp1251")),
        _sub(b"QOBJ", struct.pack("<i", 20)), _sub(b"NNAM", "Следуйте за Оррисом.\0".encode("cp1251")),
    ]))
    talk = _record(b"QUST", 0x10E195, _sub(b"EDID", b"VFreeformFreeside\0") + _sub(b"FULL", b"Freeside Dialogs\0"))
    starts = _record(b"INFO", 1, _speaker(KING) + _sub(b"QSTI", struct.pack("<I", 0x10E195))
                     + _sub(b"SCTX", b"; hire Orris\r\nSetStage VMS19 10\0"))
    moves = _record(b"INFO", 2, _speaker(ORRIS) + _sub(b"SCTX", b"SetObjectiveCompleted VMS19 10 1\0"))
    filed = _record(b"INFO", 3, _speaker(PACER) + _sub(b"QSTI", struct.pack("<I", QUEST)))
    header = _record(b"TES4", 0, b"")
    path = tmp_path / "FalloutNV.esm"
    path.write_bytes(header + quest + talk + starts + moves + filed)
    return path


def test_who_gave_a_quest_and_who_has_a_part_in_it(tmp_path):
    quests, lines = read_quest_records(_esm(tmp_path), "cp1251")
    assert list(quests) == [KEY]  # the dialogue holder has no objectives: not a quest the player sees
    link(quests, lines)
    info = quests[KEY]
    assert info.name == "Солдатский блюз"
    assert info.objectives == {10: "Наймите охранника по имени Оррис.", 20: "Следуйте за Оррисом."}
    assert info.stages[100] == (1, "You helped the Kings.")
    assert info.givers == ["falloutnv.esm:10C762"]
    assert info.involved == ["falloutnv.esm:10E037", "falloutnv.esm:115C38"]


def _book():
    return QuestBook({KEY: QuestInfo(
        "VMS19", "Солдатский блюз", {10: "Наймите Орриса", 20: "Следуйте за Оррисом"},
        {10: (0, "The King has asked you to investigate the guard."), 100: (1, "You helped the Kings.")},
        ["falloutnv.esm:10C762"], ["falloutnv.esm:115C38"])})


def test_the_giver_knows_where_the_job_stands_and_others_only_their_part():
    states = {KEY: QuestState({10}, False, True, {10: 3, 20: 1})}
    [king] = _book().jobs_for("falloutnv.esm:10C762", states)
    assert "a job you gave the player" in king and "under way" in king
    assert "Наймите Орриса." in king and "Следуйте за Оррисом." in king
    assert '"you" there is the player' in king
    assert "investigate the guard" in king
    [orris] = _book().jobs_for("falloutnv.esm:115C38", states)
    assert "Следуйте" not in orris and "investigate" not in orris  # he mustn't learn he's being watched
    assert _book().jobs_for("falloutnv.esm:10E037", states) == []  # no part in it


def test_nothing_before_the_player_comes_across_it_and_the_ending_after():
    assert _book().jobs_for("falloutnv.esm:10C762", {}) == []
    [done] = _book().jobs_for("falloutnv.esm:10C762", {KEY: QuestState({10, 100}, True, False, {})})
    assert "It is done." in done and "You helped the Kings." in done


def test_prompt_has_the_dealings():
    prompt = build_system_prompt({"name": "Король"}, {"name": "Курьер"}, "ru",
                                 NpcContext(jobs=["«Солдатский блюз»: a job you gave the player."]))
    assert "## Your dealings with Курьер" in prompt and "Солдатский блюз" in prompt


def test_what_moved_on_between_two_reports():
    from fnvai.quests import changes
    before = {KEY: QuestState({10}, False, True, {10: 1})}
    now = {KEY: QuestState({10, 100}, True, False, {10: 3, 20: 1}), "other:1": QuestState(set(), False, True, {5: 1})}
    assert changes(before, now) == [(KEY, "done", 10), (KEY, "objective", 20), (KEY, "stage", 100),
                                    (KEY, "completed", 0), ("other:1", "started", 0), ("other:1", "objective", 5)]
    assert changes(now, before) == []  # an earlier save is no news


def test_a_companion_knows_only_what_happened_while_they_were_along():
    from fnvai.memory import QuestNews
    book = _book()
    states = {KEY: QuestState({10}, False, True, {10: 3, 20: 1})}
    # Joined after Orris was hired: saw only the next objective come up.
    [line] = book.seen_along([QuestNews(KEY, "objective", 20, 5.0)], states)
    assert "already under way when you joined" in line and "Следуйте за Оррисом." in line
    assert "Наймите" not in line
    # Was there from the start.
    news = [QuestNews(KEY, "started", 0, 1.0), QuestNews(KEY, "done", 10, 2.0), QuestNews(KEY, "objective", 20, 2.0)]
    [line] = book.seen_along(news, states)
    assert "you were there when the player took it on" in line and "Наймите Орриса." in line
    assert book.seen_along(news, states, "falloutnv.esm:10C762") == []  # the King has it among his own jobs
    assert book.seen_along([], states) == []
    prompt = build_system_prompt({"name": "Санни"}, {"name": "Курьер"}, "ru", NpcContext(), along=[line])
    assert "Курьер's jobs you've been along for" in prompt and "before you joined them" in prompt
