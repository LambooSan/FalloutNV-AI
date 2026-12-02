from fnvai.prompts import build_system_prompt
from fnvai.rumors import Rumors, RumorsConfig
from fnvai.store import Store

SALOON = {"mod": "FalloutNV.esm", "id": 0x1234}
GOODSPRINGS = {"mod": "FalloutNV.esm", "id": 0x104C6E}
TRUDY = {"ref_id": 1, "name": "Труди", "factions": [{"key": GOODSPRINGS}], "location": {"cell_key": SALOON}}
SUNNY = {"ref_id": 2, "name": "Санни", "factions": [{"key": GOODSPRINGS}], "location": {}}
STRANGER = {"ref_id": 3, "name": "Бродяга", "factions": [], "location": {}}
LOCAL = {"ref_id": 4, "name": "Пьяница", "factions": [], "location": {"cell_key": SALOON}}
PATRON = {"ref_id": 5, "name": "Посетитель", "factions": [], "location": {"cell_key": SALOON}}  # someone else in the room
THREAT = "Курьер пригрозил Труди, что сожжёт салун."


def test_word_spreads_to_faction_and_place_after_a_while(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, forget_days=1))
    rumors.add("Курьер", THREAT, 100.0, [TRUDY, PATRON], ["goodsprings"])
    assert rumors.known_by(TRUDY, "Курьер", 100.0, []) == []  # she was there: she remembers the talk itself
    assert rumors.known_by(SUNNY, "Курьер", 101.0, []) == []          # too soon
    assert rumors.known_by(SUNNY, "Курьер", 102.5, []) == [THREAT]    # same faction
    assert rumors.known_by(LOCAL, "Курьер", 102.5, []) == [THREAT]    # same saloon
    assert rumors.known_by(STRANGER, "Курьер", 102.5, ["goodsprings"]) == [THREAT]  # same region
    assert rumors.known_by(STRANGER, "Курьер", 102.5, []) == []       # none of the above
    assert rumors.known_by(SUNNY, "Курьер", 130.0, []) == []          # old news
    assert rumors.known_by(SUNNY, "Другой", 102.5, []) == []          # about someone else


def test_a_talk_nobody_overheard_gets_out_only_as_the_npcs_own_story(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, private_spread_hours=12, forget_days=3))
    rumors.add("Курьер", THREAT, 100.0, [TRUDY], ["goodsprings"])
    assert rumors.known_by(TRUDY, "Курьер", 100.0, []) == []  # she was there: she remembers the talk itself
    assert rumors.known_by(LOCAL, "Курьер", 130.0, []) == []                    # nobody in the saloon overheard
    assert rumors.known_by(STRANGER, "Курьер", 130.0, ["goodsprings"]) == []    # nor anyone in the area
    assert rumors.known_by(SUNNY, "Курьер", 105.0, []) == []                    # Trudy hasn't told her people yet
    assert rumors.known_by(SUNNY, "Курьер", 113.0, []) == [
        THREAT + " (so Труди tells it; nobody else was there)"]


def test_a_body_is_seen_by_all_and_old_private_talks_stay_private(tmp_path):
    path = Store(tmp_path / "fnvai.db")
    rumors = Rumors(path, RumorsConfig(spread_hours=2))
    rumors.add("Курьер", "Чет was killed.", 100.0, [TRUDY], ["goodsprings"], public=True)
    assert rumors.known_by(LOCAL, "Курьер", 103.0, []) == ["Чет was killed."]

    old = {"text": THREAT, "hours": 100.0, "witnesses": [1], "factions": [], "places": ["goodsprings"]}
    path.put_rumors("Курьер", [old])  # as an older companion kept it
    assert Rumors(path).known_by(STRANGER, "Курьер", 103.0, ["goodsprings"]) == []


def test_rumors_survive_restart_and_rewind_with_saves(tmp_path):
    path = Store(tmp_path / "fnvai.db")
    Rumors(path).add("Курьер", THREAT, 100.0, [TRUDY, PATRON], [])
    rumors = Rumors(path)
    assert rumors.known_by(SUNNY, "Курьер", 103.0, []) == [THREAT]
    rumors.rewind("Курьер", 90.0)  # an earlier save: the threat hasn't happened yet
    assert Rumors(path).known_by(TRUDY, "Курьер", 103.0, []) == []


def test_prompt_lists_rumors():
    prompt = build_system_prompt(SUNNY, {"name": "Курьер"}, "ru", rumors=[THREAT])
    assert "What you've heard lately" in prompt and THREAT in prompt


def test_the_same_talk_retold_replaces_its_rumour(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2))
    boone = {"ref_id": 9, "name": "Бун", "factions": [], "location": {"cell_key": SALOON}}
    rumors.add("Курьер", "Бун и Курьер обсуждали похищение жены Буна легионом Цезаря.", 100.0, [boone, PATRON], [])
    rumors.add("Курьер", "Бун и Курьер договорились о передаче документов о похищении жены Буна.", 101.0,
               [boone, PATRON], [])
    rumors.add("Курьер", "Курьер пригрозил Труди, что сожжёт салун.", 101.5, [TRUDY, PATRON], [])
    texts = [r.text for r in rumors._all["Курьер"]]
    assert texts == ["Бун и Курьер договорились о передаче документов о похищении жены Буна.", THREAT]
    assert rumors._all["Курьер"][0].hours == 100.0  # spreads from when it first happened


def test_killing_in_one_place_adds_up_to_one_fight_that_everyone_hears_of(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, deed_hours=24, deed_kills=3))
    camp = {"ref_id": 50, "name": "Раб", "factions": [{"key": {"mod": "FalloutNV.esm", "id": 9}}]}
    for name in ("Легионер", "Легионер", "Декан"):
        rumors.add_death("Курьер", name, 100.0, [camp], ["cottonwood"], "Коттонвуд-Коув")
    rumors.add("Курьер", "Курьер поболтал с Труди.", 101.0, [TRUDY, PATRON], ["goodsprings"])
    fight = "Курьер was in a fight at Коттонвуд-Коув that left 3 dead: Легионер x2, Декан."
    far_away = {"ref_id": 77, "name": "Ван Графф"}
    assert rumors.known_by(far_away, "Курьер", 110.0, []) == []          # not yet
    assert rumors.known_by(far_away, "Курьер", 125.0, []) == [fight]     # the whole Mojave, a day later
    local = {"ref_id": 78, "name": "Житель", "location": {}}
    assert rumors.known_by(local, "Курьер", 125.0, ["goodsprings"]) == [fight, "Курьер поболтал с Труди."]


def test_someone_who_got_back_up_is_not_counted_dead(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"))
    for name in ("Кенни", "Легионер", "Легионер"):
        rumors.add_death("Курьер", name, 100.0, [TRUDY], ["cottonwood"], "")
    rumors.revived("Курьер", "Кенни")
    assert rumors.known_by(TRUDY, "Курьер", 100.0, []) == []  # a witness remembers it herself
    assert rumors._all["Курьер"][0].dead == {"Легионер": 2}
    assert rumors._all["Курьер"][0].text == "Курьер was in a fight that left 2 dead: Легионер x2."


def test_word_needs_a_witness_who_lives_to_tell_it(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, deed_hours=24, deed_kills=3))
    camp = {"ref_id": 50, "name": "Раб", "location": {}}
    for name in ("Легионер", "Легионер", "Декан"):
        rumors.add_death("Курьер", name, 100.0, [camp], ["cottonwood"], "Коттонвуд-Коув")
    rumors.witness_died(50, 100.5)  # the slave was shot before telling anyone
    far_away, local = {"ref_id": 77}, {"ref_id": 78, "location": {}}
    assert rumors.known_by(far_away, "Курьер", 200.0, []) == []
    assert rumors.known_by(local, "Курьер", 200.0, ["cottonwood"]) == [
        "3 people were found dead at Коттонвуд-Коув (Легионер x2, Декан). Nobody saw who did it."]


def test_a_witness_who_had_time_to_talk_before_dying_spread_it(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2))
    rumors.add("Курьер", THREAT, 100.0, [TRUDY, PATRON], ["goodsprings"])
    rumors.witness_died(TRUDY["ref_id"], 101.0)
    rumors.witness_died(PATRON["ref_id"], 103.0)  # three hours after: they had told it by then
    assert rumors.known_by(LOCAL, "Курьер", 104.0, []) == [THREAT]


def test_nobody_but_the_players_party_saw_it(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, deed_hours=24, deed_kills=1))
    rumors.add_death("Курьер", "Бандит", 100.0, [], ["goodsprings"], "", at={"ref_id": 5, "location": {}})
    assert rumors.known_by({"ref_id": 77}, "Курьер", 200.0, []) == []


def test_a_promise_to_keep_quiet_holds_and_a_gossip_only_takes_longer(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, private_spread_hours=12, forget_days=3))
    rumors.add("Курьер", THREAT, 100.0, [TRUDY], ["goodsprings"], secret="kept")
    assert rumors.known_by(SUNNY, "Курьер", 130.0, []) == []  # she gave her word
    other = Rumors(Store(tmp_path / "other.db"), RumorsConfig(spread_hours=2, private_spread_hours=12, forget_days=3))
    other.add("Курьер", THREAT, 100.0, [TRUDY], ["goodsprings"], secret="leaked")
    assert other.known_by(SUNNY, "Курьер", 113.0, []) == []  # holds her tongue a while...
    assert other.known_by(SUNNY, "Курьер", 125.0, []) != []  # ...then tells it anyway


def test_a_promise_binds_only_the_one_who_made_it(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2))
    stranger = {"ref_id": 6, "name": "Бродяга", "factions": [{"key": {"mod": "FalloutNV.esm", "id": 7}}],
                "location": {"cell_key": SALOON}}
    rumors.add("Курьер", THREAT, 100.0, [TRUDY, stranger], ["goodsprings"], secret="kept")
    assert rumors.known_by(SUNNY, "Курьер", 103.0, []) == []        # Trudy's people: she keeps quiet
    assert rumors.known_by(LOCAL, "Курьер", 103.0, []) == [THREAT]  # but the saloon overheard it


def test_dont_tell_anyone_hushes_what_she_alone_knows_and_has_not_told_yet(tmp_path):
    rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=2, private_spread_hours=12, forget_days=3))
    rumors.add("Курьер", "Курьер признался Труди в старом долге.", 80.0, [TRUDY], [])  # told long ago
    rumors.add("Курьер", THREAT, 100.0, [TRUDY], ["goodsprings"])
    rumors.add("Курьер", "Курьер пригрозил Санни.", 100.0, [SUNNY], [])  # someone else's to tell
    assert rumors.hush("Курьер", TRUDY["ref_id"], 100.5, within=1.0) == 1
    assert rumors.known_by(SUNNY, "Курьер", 130.0, []) == [
        "Курьер признался Труди в старом долге. (so Труди tells it; nobody else was there)"]
