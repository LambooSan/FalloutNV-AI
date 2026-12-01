import pytest
import yaml

from fnvai.characters import Entries, check, draft_messages, parse_reply, rewrite_messages, tidy_placeholders

LIBRARY = """\
# yaml-language-server: $schema=../schema/npcs.schema.json
# Hand-written header.

# Санни Смайлс — женщина
GSSunnySmiles:
  region: goodsprings
  bio:
    - >-
      You are a young woman from {Goodsprings}, a crack shot and hunter who looks after herself.
      Your dog {GSCheyenne} is always at your side.
    - text: >-
        Geckos have been bothering the town's spring and you mean to clear them. You are happy to teach a
        newcomer how to handle a rifle.
      if: not VCG02.done(50)
    - text: You agreed to fight the Powder Gangers.
      if: [VMS16.done(50), not VMS16.completed]
  speech: Upbeat, friendly and direct.  # her voice

GSChet:
  region: goodsprings
  merchant: true
  bio: You run the general store.
  speech: Curt.
"""


@pytest.fixture
def lore(tmp_path):
    (tmp_path / "npcs").mkdir()
    (tmp_path / "regions").mkdir()
    (tmp_path / "regions" / "goodsprings.yaml").write_text("id: goodsprings\ncell_prefixes: [GS]\n", encoding="utf-8")
    (tmp_path / "npcs" / "goodsprings.yaml").write_bytes(LIBRARY.replace("\n", "\r\n").encode("utf-8"))
    return tmp_path


def text(lore, name="goodsprings.yaml"):
    return (lore / "npcs" / name).read_bytes().decode("utf-8").replace("\r\n", "\n")


def test_saving_an_unchanged_entry_leaves_the_file_as_it_was(lore):
    entries = Entries(lore)
    entries.save("GSSunnySmiles", entries.get("gssunnysmiles")["entry"])
    assert text(lore) == LIBRARY
    assert b"\r\n" in (lore / "npcs" / "goodsprings.yaml").read_bytes()  # the file's line endings stay


def test_only_the_changed_part_is_rewritten(lore):
    entries = Entries(lore)
    entry = entries.get("GSSunnySmiles")["entry"]
    entry["bio"][2]["if"] = ["VMS16.done(60)", "not VMS16.completed"]
    entry["speech"] = "Upbeat and friendly."
    entries.save("GSSunnySmiles", entry)
    changed = [(a, b) for a, b in zip(LIBRARY.split("\n"), text(lore).split("\n")) if a != b]
    assert changed == [("      if: [VMS16.done(50), not VMS16.completed]", "      if: [VMS16.done(60), not VMS16.completed]"),
                       # the comment keeps its column
                       ("  speech: Upbeat, friendly and direct.  # her voice", "  speech: Upbeat and friendly.          # her voice")]
    assert "# Санни Смайлс — женщина" in text(lore)


def test_long_new_text_is_folded_like_the_hand_written_files(lore):
    entries = Entries(lore)
    entry = entries.get("GSChet")["entry"]
    entry["bio"] = ("You run the general store in {Goodsprings}. You care about trade and your stock above all, "
                    "and you don't extend credit to anyone, least of all strangers.")
    entries.save("GSChet", entry)
    block = text(lore).split("GSChet:")[1]
    assert "  bio: >-\n    You run the general store" in block
    assert all(len(line) <= 100 for line in block.split("\n"))
    assert yaml.safe_load(text(lore))["GSChet"]["bio"] == entry["bio"]
    assert "\n\n\n" not in text(lore)


def test_a_new_entry_goes_under_what_the_game_knows(lore):
    entries = Entries(lore)
    file = entries.save("GSNewcomer", {"region": "goodsprings", "bio": ["You are new here."], "speech": "",
                                       "merchant": False, "goods": [{"item": "Stimpak", "price": "50", "max": 2}]},
                        "goodsprings_extra.yaml", ["Новичок — мужчина, человек"])
    assert file == "npcs/goodsprings_extra.yaml"
    written = text(lore, "goodsprings_extra.yaml")
    assert written.startswith("# yaml-language-server")
    assert "# Новичок — мужчина, человек\nGSNewcomer:\n  region: goodsprings\n  bio: You are new here.\n" in written
    assert "    - {item: Stimpak, price: 50, max: 2}" in written
    with pytest.raises(ValueError, match="already in this file"):
        Entries._append(written, "gsnewcomer", {}, [])


def test_wrong_entries_are_refused_with_every_problem_named(lore):
    entries = Entries(lore)
    with pytest.raises(ValueError) as refused:
        entries.save("GSChet", {"region": "mars", "bio": [{"text": "x", "if": "VMS16.whenever"}, {"text": "", "if": "VMS16.running"}],
                                "goods": [{"item": "Caps", "price": -1, "max": 1}], "mood": "sad"})
    for problem in ("mars", "VMS16.whenever", "a condition without text", "price from 0", "mood"):
        assert problem in str(refused.value)
    assert text(lore) == LIBRARY
    with pytest.raises(ValueError, match="EditorID"):
        entries.save("Not an id", {})
    with pytest.raises(ValueError, match="file"):
        entries.save("GSNobody", {}, "../world.yaml")


def test_check_tidies_what_the_form_sends():
    assert check({"region": "", "bio": [{"text": " Hi. ", "if": []}], "speech": "", "merchant": False, "speaks": False,
                  "goods": [{"item": "", "price": 0, "max": 1}]}) == {"bio": "Hi."}
    assert check({"bio": ["A.", {"text": "B.", "if": ["X.running"]}]}) == {"bio": ["A.", {"text": "B.", "if": "X.running"}]}


def test_deleting_the_last_entry_keeps_the_header(lore):
    entries = Entries(lore)
    entries.save("GSNewcomer", {"bio": "x"}, "solo.yaml")
    entries.delete("GSNewcomer")
    assert text(lore, "solo.yaml") == "# yaml-language-server: $schema=../schema/npcs.schema.json\n" \
                                       "# Character bios keyed by EditorID. Format: docs/lore-format.md\n"
    entries.delete("GSChet")
    assert "GSChet" not in text(lore) and "GSSunnySmiles" in text(lore)


def test_the_entry_text_comes_with_its_comments(lore):
    shown = Entries(lore).text_of("gssunnysmiles")
    assert shown.startswith("# Санни Смайлс — женщина\nGSSunnySmiles:") and shown.endswith("# her voice")


def test_the_lore_model_answer_is_read_and_checked():
    reply = 'Sure!\n```json\n{"bio": ["You are kind.", {"text": "Later.", "if": "VMS16.completed"}], "speech": "Soft."}\n```'
    assert parse_reply(reply) == {"bio": ["You are kind.", {"text": "Later.", "if": "VMS16.completed"}], "speech": "Soft."}
    with pytest.raises(ValueError, match="not answer with JSON"):
        parse_reply("I can't do that.")
    with pytest.raises(ValueError, match="condition"):
        parse_reply('{"bio": [{"text": "x", "if": "sometimes"}]}')


def test_placeholders_the_game_cannot_fill_become_words():
    known = {"Goodsprings", "GSTrudy"}.__contains__
    entry = {"bio": ["You live in {Goodsprings} near {Location: MojaveOutpost}.",
                     {"text": "You owe {GSTrudy} and {PrimmSheriffMeyers}.", "if": "VMS16.running"}],
             "speech": "Calm.", "region": "goodsprings"}
    assert tidy_placeholders(entry, known) == {
        "bio": ["You live in {Goodsprings} near Mojave Outpost.",
                {"text": "You owe {GSTrudy} and Primm Sheriff Meyers.", "if": "VMS16.running"}],
        "speech": "Calm.", "region": "goodsprings"}


def test_prompts_carry_the_entry_the_request_and_what_the_game_knows():
    game = {"name": "Чет", "female": False, "race": "Европеоид", "factions": ["GoodspringsFaction"], "places": ["Магазин"]}
    messages = rewrite_messages("GSChet", {"bio": "You run the store.", "region": "goodsprings"}, "make him greedier",
                                game, ["{Goodsprings} is a small town."])
    user = messages[1]["content"]
    assert "make him greedier" in user and "You run the store." in user and "Чет" in user and "small town" in user
    assert "region" not in user.split("Current entry:")[1]  # only bio and speech are the model's to change
    assert "JSON" in messages[0]["content"]
    assert "Character: GSNobody" in draft_messages("GSNobody", None)[1]["content"]
