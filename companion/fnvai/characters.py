"""The settings panel's Characters page: an NPC's lore entry, edited field by field, with help from the
lore model.

Entries live in lore/npcs/*.yaml next to comments a person (or lore_stub) wrote. Saving goes through
ruamel's round-trip YAML: only the fields that changed are rewritten; the file's comments, the order of
entries and how untouched text is wrapped all stay as they were.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import FoldedScalarString

from .i18n import t
from .lore import _CONDITION

FIELDS = ("region", "bio", "speech", "merchant", "speaks", "goods", "family")
_EDID = re.compile(r"^[A-Za-z0-9_]{1,80}$")
_FILE = re.compile(r"^[a-z0-9_-]{1,40}\.yaml$")
_GAP = re.compile(r"\[[A-ZА-Я][^\]]*\]")  # "[Who they are...]" left by lore_stub
_FOLD_AT = 100  # wrap long text like the hand-written files do
NEW_FILE_HEADER = ("# yaml-language-server: $schema=../schema/npcs.schema.json\n"
                   "# Character bios keyed by EditorID. Format: docs/lore-format.md\n")


def _round_trip() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096  # never re-wrap what a person wrapped
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def plain(node):
    """ruamel's nodes as plain Python values."""
    if isinstance(node, dict):
        return {str(k): plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [plain(v) for v in node]
    if isinstance(node, str):
        return str(node)
    return node


def has_gaps(entry: dict) -> bool:
    """Whether lore_stub's [...] placeholders are still there."""
    return bool(_GAP.search(json.dumps(entry, ensure_ascii=False)))


# --- checking ----------------------------------------------------------------------------------

def _texts(value, what: str, problems: list[str]) -> list | str | None:
    """A bio or speech: a string, or items of text with optional quest conditions."""
    if value in (None, "", []):
        return None
    items = [value] if isinstance(value, (str, dict)) else value
    if not isinstance(items, list):
        problems.append(f"{what}: " + t("a string or a list", "строка или список"))
        return None
    clean = []
    for n, item in enumerate(items, 1):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            problems.append(t(f"{what}, part {n}: text or {{text, if}}", f"{what}, часть {n}: текст или {{text, if}}"))
            continue
        text = str(item.get("text") or "").strip()
        conditions = item.get("if") or []
        conditions = [conditions] if isinstance(conditions, str) else conditions
        conditions = [str(c).strip() for c in conditions if str(c).strip()]
        if not text:
            if conditions:
                problems.append(t(f"{what}, part {n}: a condition without text", f"{what}, часть {n}: условие без текста"))
            continue
        for condition in conditions:
            if not _CONDITION.match(condition):
                problems.append(t(f"{what}, part {n}: unclear condition \"{condition}\"",
                                  f"{what}, часть {n}: непонятное условие «{condition}»")
                                + t(" (e.g. VCG02.done(50), not VMS16.completed)", " (пример: VCG02.done(50), not VMS16.completed)"))
        if conditions:
            clean.append({"text": text, "if": conditions[0] if len(conditions) == 1 else conditions})
        else:
            clean.append(text)
    if not clean:
        return None
    return clean[0] if len(clean) == 1 and isinstance(clean[0], str) else clean


def check(entry: dict, regions: set[str] | None = None) -> dict:
    """The entry as it will be written: empty fields dropped, texts tidied. Raises ValueError listing
    everything wrong with it."""
    problems: list[str] = []
    unknown = set(entry) - set(FIELDS)
    if unknown:
        problems.append(t("unknown fields: ", "неизвестные поля: ") + ", ".join(sorted(unknown)))
    clean: dict = {}
    region = str(entry.get("region") or "").strip()
    if region:
        if regions is not None and region not in regions:
            problems.append(t(f"no region \"{region}\" in lore/regions", f"нет региона «{region}» в lore/regions"))
        clean["region"] = region
    for key in ("bio", "speech"):
        value = _texts(entry.get(key), key, problems)
        if value is not None:
            clean[key] = value
    for key in ("merchant", "speaks"):
        if entry.get(key):
            clean[key] = True
    goods = []
    for n, good in enumerate(entry.get("goods") or [], 1):
        item = str((good or {}).get("item") or "").strip()
        if not item:
            continue
        try:
            price, most = int(good.get("price") or 0), int(good.get("max") or 1)
        except (TypeError, ValueError):
            problems.append(t(f"goods, row {n}: price and count are whole numbers", f"goods, строка {n}: цена и количество — целые числа"))
            continue
        if price < 0 or most < 1:
            problems.append(t(f"goods, row {n}: price from 0, count from 1", f"goods, строка {n}: цена от 0, количество от 1"))
        goods.append({"item": item, "price": price, "max": most})
    if goods:
        clean["goods"] = goods
    family = entry.get("family") or {}
    if not isinstance(family, dict):
        problems.append(t("family: a relative's EditorID → who they are (mother, son...)", "family: EditorID родственника → кто он (mother, son...)"))
        family = {}
    family = {str(k).strip(): str(v).strip().lower() for k, v in family.items() if str(k).strip() and str(v or "").strip()}
    for who in family:
        if not _EDID.match(who):
            problems.append(t(f"family: \"{who}\" is not an EditorID", f"family: «{who}» — не EditorID"))
    if family:
        clean["family"] = family
    if problems:
        raise ValueError("; ".join(problems))
    return clean


# --- writing YAML --------------------------------------------------------------------------------

def _folded(text: str, indent: int) -> str:
    """Long text as a `>-` block wrapped near _FOLD_AT columns; short text stays a plain string."""
    if len(text) + indent <= _FOLD_AT or "\n" in text or text != text.strip() or "  " in text:
        return text
    folded = FoldedScalarString(text)
    positions, line_start, last_space = [], 0, None
    for i, char in enumerate(text):
        if char == " ":
            if i - line_start + indent > _FOLD_AT and last_space is not None and last_space > line_start:
                positions.append(last_space)
                line_start = last_space + 1
            last_space = i
    if len(text) - line_start + indent > _FOLD_AT and last_space is not None and last_space > line_start:
        positions.append(last_space)
    folded.fold_pos = positions
    return folded


def _node(key: str, value):
    if key in ("bio", "speech"):
        if isinstance(value, str):
            return _folded(value, 4)
        seq = CommentedSeq()
        for item in value:
            if isinstance(item, str):
                seq.append(_folded(item, 6))
            else:
                part = CommentedMap()
                part["text"] = _folded(item["text"], 8)
                conditions = item["if"]
                if isinstance(conditions, list):
                    flow = CommentedSeq(conditions)
                    flow.fa.set_flow_style()
                    part["if"] = flow
                else:
                    part["if"] = conditions
                seq.append(part)
        return seq
    if key == "goods":
        seq = CommentedSeq()
        for good in value:
            row = CommentedMap(good)
            row.fa.set_flow_style()
            seq.append(row)
        return seq
    return value


def _merged(key: str, old, new):
    """`new` as a node, reusing the parts of `old` that didn't change, so they keep their wrapping."""
    if plain(old) == new:
        return old
    if key in ("bio", "speech") and isinstance(old, CommentedSeq) and isinstance(new, list):
        seq = CommentedSeq()
        olds = list(old)
        for n, item in enumerate(new):
            same = next((o for o in olds if plain(o) == item), None)
            if same is not None:
                olds.remove(same)
                seq.append(same)
            elif isinstance(item, dict) and n < len(old) and isinstance(old[n], CommentedMap):
                part = old[n]  # a reworded part keeps its condition's formatting, and the other way round
                if plain(part.get("text")) != item["text"]:
                    part["text"] = _folded(item["text"], 8)
                if plain(part.get("if")) != item["if"]:
                    part["if"] = _node(key, [item])[0]["if"]
                seq.append(part)
            else:
                seq.append(_node(key, [item])[0])
        return seq
    return _node(key, new)


class Entries:
    """lore/npcs/*.yaml, entry by entry."""

    def __init__(self, lore_dir: Path):
        self.lore_dir = lore_dir
        self.folder = lore_dir / "npcs"
        self._cache: tuple | None = None

    def _signature(self) -> tuple:
        return tuple((p.name, p.stat().st_mtime_ns) for p in sorted(self.folder.glob("*.yaml")))

    def all(self) -> dict[str, dict]:
        """edid (lowercased) -> {"edid", "file", "entry"}; the last file wins, as in the companion."""
        signature = self._signature()
        if self._cache is not None and self._cache[0] == signature:
            return self._cache[1]
        found: dict[str, dict] = {}
        for path in sorted(self.folder.glob("*.yaml")):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                continue  # the Lore tab shows it as broken
            for edid, entry in data.items() if isinstance(data, dict) else ():
                found[str(edid).lower()] = {"edid": str(edid), "file": f"npcs/{path.name}",
                                           "entry": entry if isinstance(entry, dict) else {}}
        self._cache = (signature, found)
        return found

    def regions(self) -> list[str]:
        ids = []
        for path in sorted((self.lore_dir / "regions").glob("*.yaml")):
            try:
                ids.append(str((yaml.safe_load(path.read_text(encoding="utf-8")) or {})["id"]))
            except (yaml.YAMLError, KeyError, TypeError):
                pass
        return ids

    def files(self) -> list[str]:
        return [p.name for p in sorted(self.folder.glob("*.yaml"))]

    def get(self, edid: str) -> dict | None:
        return self.all().get(edid.lower())

    def text_of(self, edid: str) -> str:
        """The entry as it reads in its file, with the comments right above it."""
        found = self.get(edid)
        if not found:
            return ""
        lines = (self.lore_dir / found["file"]).read_text(encoding="utf-8").split("\n")
        start = next((i for i, line in enumerate(lines) if re.match(re.escape(found["edid"]) + r"\s*:", line)), None)
        if start is None:
            return ""
        top = start
        while top > 0 and lines[top - 1].startswith("#"):
            top -= 1
        end = start + 1
        while end < len(lines) and (not lines[end] or lines[end][0] in " \t"):
            end += 1
        return "\n".join(lines[top:end]).rstrip()

    def save(self, edid: str, entry: dict, file: str = "", comment: list[str] = ()) -> str:
        """Writes the entry, checked; returns its file ("npcs/x.yaml"). A new entry goes to `file` (created if
        need be) under `comment` lines; an existing one stays where it is."""
        if not _EDID.match(edid):
            raise ValueError(t("EditorID: latin letters, digits and _", "EditorID: латинские буквы, цифры и _"))
        clean = check(entry, set(self.regions()))
        found = self.get(edid)
        if found:
            path = self.lore_dir / found["file"]
            text = self._update(path.read_text(encoding="utf-8"), found["edid"], clean)
        else:
            if not _FILE.match(file or ""):
                raise ValueError(t("file: latin letters, digits, - and _, ending in .yaml", "файл: латинские буквы, цифры, - и _, с .yaml на конце"))
            path = self.folder / file
            text = self._append(path.read_text(encoding="utf-8") if path.exists() else NEW_FILE_HEADER,
                                edid, clean, comment)
        self._write(path, text)
        return f"npcs/{path.name}"

    def delete(self, edid: str) -> None:
        found = self.get(edid)
        if not found:
            raise ValueError(f"{edid}: " + t("not in the library", "нет в библиотеке"))
        path = self.lore_dir / found["file"]
        y = _round_trip()
        text = path.read_text(encoding="utf-8")
        data = y.load(text)
        del data[found["edid"]]
        if not data:  # the last entry: the file keeps its header comments, not an empty "{}"
            header = []
            for line in text.split("\n"):
                if line.strip() and not line.startswith("#"):
                    break
                header.append(line)
            self._write(path, "\n".join(header).rstrip("\n") + "\n")
            return
        out = io.StringIO()
        y.dump(data, out)
        self._write(path, out.getvalue())

    @staticmethod
    def _update(text: str, edid: str, clean: dict) -> str:
        y = _round_trip()
        data = y.load(text)
        node = data.get(edid)
        if not isinstance(node, CommentedMap):
            node = data[edid] = CommentedMap()
        for key in FIELDS:
            new = clean.get(key)
            if new is None:
                if key in node:
                    del node[key]
            elif plain(node.get(key)) != new:  # untouched fields keep their formatting and comments
                node[key] = _merged(key, node.get(key), new)
        out = io.StringIO()
        y.dump(data, out)
        result = out.getvalue()
        if "\n\n\n" not in text:
            # A rewritten block scalar ends in its own line break; the blank line that followed the old
            # value stays attached to the key and would double up.
            result = re.sub(r"\n{3,}", "\n\n", result)
        return result

    @staticmethod
    def _append(text: str, edid: str, clean: dict, comment: list[str]) -> str:
        if edid.lower() in {str(k).lower() for k in (yaml.safe_load(text) or {})}:
            raise ValueError(f"{edid} " + t("is already in this file", "уже есть в этом файле"))
        node = CommentedMap()
        for key in FIELDS:
            if key in clean:
                node[key] = _node(key, clean[key])
        out = io.StringIO()
        _round_trip().dump({edid: node} if node else {edid: None}, out)
        block = "".join(f"# {line}\n" for line in comment) + out.getvalue()
        return text.rstrip("\n") + "\n\n" + block

    @staticmethod
    def _write(path: Path, text: str) -> None:
        yaml.safe_load(text)  # what the companion couldn't read is never written
        path.parent.mkdir(parents=True, exist_ok=True)
        crlf = path.exists() and b"\r\n" in path.read_bytes()[:4096]  # keep the file's line endings
        path.write_text(text, encoding="utf-8", newline="\r\n" if crlf else "\n")


# --- the lore model ------------------------------------------------------------------------------

_RULES = """Rules for entries:
- "bio": who they are, what they do here, what they know and care about. English, second person ("You are ..."),
  2-5 sentences in all. Only what this person could know: no spoilers of quests they have no part in.
- Name other characters and places as {EditorID} placeholders where the entry already does, or where you
  are given their EditorID; the game puts the localized name in. A placeholder is only the EditorID in
  braces, like {Goodsprings}. Never invent one: write anything else in plain words.
- A bio is a list of parts. A part that only holds at some point of a quest is {"text": ..., "if": ...}; keep
  every "if" exactly as written unless asked to change it.
- "speech": how they talk (tone, manner, pet words), one or two sentences in English.

Answer with JSON only, no comments: {"bio": [ "text", {"text": "...", "if": "..."} ], "speech": "..."}"""


def _known(game: dict | None) -> str:
    if not game:
        return ""
    parts = [f"Name in the player's game: {game.get('name')}", f"Sex: {'female' if game.get('female') else 'male'}"]
    for label, key in (("Race", "race"), ("Factions", "factions"), ("Where the game places them", "places"),
                       ("Voice type", "voice")):
        value = game.get(key)
        if value:
            parts.append(f"{label}: {', '.join(value) if isinstance(value, list) else value}")
    return "What the game knows about them:\n" + "\n".join(parts)


def _said(lines: list[str]) -> str:
    """Their own lines from the game (lines.for_lore), for the lore model to build on."""
    if not lines:
        return ""
    return ("What they say in the game (their own lines, in the game's language; after a line, when it is said: "
            "an \"if\" in lore's words, where X.done(N) means stage N of quest X has been reached):\n"
            + "\n".join(f"- {line}" for line in lines)
            + "\n\nBuild on these: what they do, know, want and hide is in them. A part of the bio that only holds "
              "from some point of their story gets that point's \"if\" exactly as given, and says what is true of "
              "them from then on. Every part speaks to the character as \"you\" (\"You ...\"), never of the "
              "player as \"you\": the player is \"the traveler\" or \"the courier\". Write the bio in English; "
              "never quote the lines in it. Take \"speech\" from how they talk in them.")


REWRITING_RULES = Path(__file__).resolve().parents[1] / "lore" / "REWRITING.md"


def _rewriting_rules() -> str:
    """lore/REWRITING.md, given to the lore model with every request: how an entry may and may not change."""
    try:
        return "\n\n" + REWRITING_RULES.read_text(encoding="utf-8").strip() + "\n\n"
    except OSError:
        return "\n\n"


_MAX_ADDED = 3          # new bio parts one rewrite may add
_SAME_PART = 0.5        # share of words in common with an old part: that part reworded, not a new one
_REWORDED = 0.6         # share of a new part's words the entry already has: what it says, in other words


def _part_text(part) -> str:
    return part.get("text", "") if isinstance(part, dict) else str(part)


def _part_words(part) -> set[str]:
    return {w[:6] for w in re.findall(r"\w+", _part_text(part).lower()) if len(w) > 3}


def add_only(old: dict, proposal: dict, plain: bool = False) -> dict | None:
    """The entry with only what the model added: every part of the old bio kept word for word, then its new
    parts (not a rewording of an old one, at most _MAX_ADDED); "speech" kept if there was one. None when it
    added nothing. Only parts tied to a point of their story (an "if") unless `plain`: what holds throughout
    is the author's core, and an addition without one was mostly that core said again ("You run the saloon"). A small model told to "keep what is right" still rewrote facts away (REWRITING.md):
    what an author wrote is no longer the model's to change."""
    before = old.get("bio") or []
    before = before if isinstance(before, list) else [before]
    after = proposal.get("bio") or []
    after = after if isinstance(after, list) else [after]
    seen = [_part_words(p) for p in before]
    known = set().union(*seen) if seen else set()
    added = []
    for part in after:
        words = _part_words(part)
        if not words or not _part_text(part).strip():
            continue
        if not plain and before and not (isinstance(part, dict) and part.get("if")):
            continue
        if any(other and len(words & other) / len(words | other) >= _SAME_PART for other in seen):
            continue  # one of the old parts, maybe reworded: the old wording stays
        if len(words & known) / len(words) >= _REWORDED:
            continue  # mostly what the entry already says, in other words
        if before and not (isinstance(part, dict) and part.get("if")) \
                and re.match(r"\s*you are\b", _part_text(part), re.IGNORECASE):
            continue  # "You are Barton Thorn. You hang around...": their whole bio written anew, not an addition
        added.append(part)
        known |= words
        seen.append(words)
        if len(added) == _MAX_ADDED:
            break
    if not added:
        return None
    bio = before + added
    return {**old, "bio": bio if len(bio) > 1 else bio[0],
            "speech": old.get("speech") or proposal.get("speech") or ""}


def lost_placeholders(old: dict, new: dict) -> set[str]:
    """{Placeholders} of the old entry the new one no longer has (REWRITING.md: never turn them into words)."""
    def found(entry: dict) -> set[str]:
        return set(_ANY_PLACEHOLDER.findall(json.dumps({k: entry.get(k) for k in ("bio", "speech")},
                                                       ensure_ascii=False)))
    return found(old) - found(new)


def rewrite_messages(edid: str, entry: dict, instruction: str, game: dict | None = None,
                     region_facts: list[str] = (), lines: list[str] = ()) -> list[dict]:
    """Messages asking the lore model to change an entry as the user describes."""
    current = {k: entry.get(k) for k in ("bio", "speech") if entry.get(k)}
    user = [f"Character: {edid}", _known(game),
            "What their region knows:\n" + "\n".join(f"- {f}" for f in region_facts) if region_facts else "",
            _said(list(lines)),
            "Current entry:\n" + json.dumps(current, ensure_ascii=False, indent=1),
            f"Change it like this: {instruction.strip() or 'fill in anything left as [...] and tighten the text.'}"]
    return [{"role": "system", "content": "You maintain character entries for an AI mod of Fallout: New Vegas. "
             "You change an entry as asked and keep everything else." + _rewriting_rules() + _RULES},
            {"role": "user", "content": "\n\n".join(p for p in user if p)}]


def draft_messages(edid: str, game: dict | None, instruction: str = "", region_facts: list[str] = (),
                   lines: list[str] = ()) -> list[dict]:
    """Messages asking the lore model for a first entry of an NPC the library doesn't have."""
    user = [f"Character: {edid}", _known(game),
            "What their region knows:\n" + "\n".join(f"- {f}" for f in region_facts) if region_facts else "",
            _said(list(lines)),
            f"Notes from the author: {instruction.strip()}" if instruction.strip() else "",
            "Write their entry from what you know of Fallout: New Vegas. If the game knows little of them (a "
            "generic settler or guard), keep it short and plausible for where they stand."]
    return [{"role": "system", "content": "You write character entries for an AI mod of Fallout: New Vegas."
             + _rewriting_rules() + _RULES},
            {"role": "user", "content": "\n\n".join(p for p in user if p)}]


_ANY_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_WORDS = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def tidy_placeholders(entry: dict, known: Callable[[str], bool]) -> dict:
    """Placeholders the game can't resolve ({Location: MojaveOutpost}, a made-up EditorID) as plain words."""
    def fix(match: re.Match) -> str:
        key = match.group(1).strip()
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key) and known(key):
            return "{" + key + "}"
        return _WORDS.sub(" ", key.split(":")[-1].strip())

    def walk(value):
        if isinstance(value, str):
            return _ANY_PLACEHOLDER.sub(fix, value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) if k == "text" else v for k, v in value.items()}
        return value

    return {k: walk(v) if k in ("bio", "speech") else v for k, v in entry.items()}


def _salvage_ifs(bio):
    """A bio's parts with conditions lore can read: "A, B" in one string becomes [A, B]; a part with a
    condition the model made up ("BMRaulJoinMe", "X.done(N)") is left out rather than shown at the wrong time."""
    if not isinstance(bio, list):
        return bio
    kept = []
    for part in bio:
        if isinstance(part, dict) and part.get("if"):
            ifs = part["if"] if isinstance(part["if"], list) else str(part["if"]).split(",")
            ifs = [str(c).strip() for c in ifs if str(c).strip()]
            if not ifs or not all(_CONDITION.match(c) for c in ifs):
                continue
            part = {**part, "if": ifs[0] if len(ifs) == 1 else ifs}
        kept.append(part)
    return kept


def parse_reply(text: str, salvage: bool = False) -> dict:
    """{"bio", "speech"} from the model's answer, checked like an entry. `salvage`: parts with unreadable
    conditions are mended or left out (a batch run nobody watches), not refused (the panel shows why)."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(t("the model did not answer with JSON: ", "модель ответила не JSON: ") + text.strip()[:200])
    try:
        raw = json.loads(match.group())
    except ValueError as error:
        raise ValueError(t(f"the model answered with broken JSON ({error})", f"модель ответила неразборчивым JSON ({error})")) from None
    bio = _salvage_ifs(raw.get("bio")) if salvage else raw.get("bio")
    return check({"bio": bio, "speech": raw.get("speech")})


# --- regions: what everyone there knows --------------------------------------------------------------

_REGION_RULES = """Rules for facts:
- A fact is what anyone living there knows: places, people, troubles, events. English, one to three sentences.
- Name characters and places as {EditorID} placeholders only where you are given the EditorID; anything else in
  plain words. Never invent one.
- A fact true only from some point of a quest is {"text": ..., "if": ...}, with an "if" exactly as given with a
  line (X.done(N), not X.done(N), X.completed, X.running; a list of them means all).
- Only what is new: never repeat, reword or contradict a fact the region already has.

Answer with JSON only: {"facts": [ "text", {"text": "...", "if": "..."} ]} (0 to 5 new facts; none is fine)."""


def region_messages(region: str, facts: list, said: list[str]) -> list[dict]:
    """Messages asking the lore model for facts a region's people would all know, from what they say."""
    user = [f"Region: {region}",
            "What everyone there already knows (keep, don't repeat):\n" + json.dumps(facts, ensure_ascii=False, indent=1),
            "What the people there say in the game (in the game's language; after a line, when it is said: an \"if\" "
            "in lore's words, where X.done(N) means stage N of quest X has been reached):\n"
            + "\n".join(f"- {line}" for line in said),
            "Add what these lines show that everyone around would know and the facts lack."]
    return [{"role": "system", "content": "You keep the common knowledge of regions for an AI mod of Fallout: New "
             "Vegas: what every local knows." + _rewriting_rules() + _REGION_RULES},
            {"role": "user", "content": "\n\n".join(user)}]


def parse_region_reply(text: str) -> list:
    """The new facts in the model's answer, each checked: a string, or {"text", "if"} with ifs lore can read."""
    from .lore import _CONDITION

    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(t("the model did not answer with JSON: ", "модель ответила не JSON: ") + text.strip()[:200])
    try:
        raw = json.loads(match.group()).get("facts") or []
    except (ValueError, AttributeError) as error:
        raise ValueError(t(f"the model answered with broken JSON ({error})", f"модель ответила неразборчивым JSON ({error})")) from None
    facts = []
    for fact in raw if isinstance(raw, list) else []:
        if isinstance(fact, str) and fact.strip():
            facts.append(fact.strip())
        elif isinstance(fact, dict) and isinstance(fact.get("text"), str) and fact["text"].strip():
            ifs = fact.get("if")
            ifs = [ifs] if isinstance(ifs, str) else ifs
            if not ifs:
                facts.append(fact["text"].strip())
            elif isinstance(ifs, list) and all(isinstance(c, str) and _CONDITION.match(c.strip()) for c in ifs):
                facts.append({"text": fact["text"].strip(), "if": ifs[0].strip() if len(ifs) == 1 else [c.strip() for c in ifs]})
            # an "if" lore can't read: the fact is left out rather than shown at the wrong time
    return facts


def append_region_facts(path: Path, facts: list, note: str) -> None:
    """Adds `facts` at the end of a region file's facts, under a comment line; everything else is kept as is."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    y = _round_trip()
    text = path.read_text(encoding="utf-8")
    data = y.load(text)
    seq = data.get("facts")
    if not isinstance(seq, CommentedSeq):
        raise ValueError(f"{path.name}: " + t("no facts list", "нет списка facts"))
    before = len(seq)
    for fact in facts:
        if isinstance(fact, dict):
            node = CommentedMap()
            node["text"] = fact["text"]
            node["if"] = fact["if"]
            seq.append(node)
        else:
            seq.append(fact)
    seq.yaml_set_comment_before_after_key(before, before=note, indent=2)
    out = io.StringIO()
    y.dump(data, out)
    new = out.getvalue()
    old_facts = yaml.safe_load(text)["facts"]
    if yaml.safe_load(new)["facts"][:len(old_facts)] != old_facts:
        raise ValueError(f"{path.name}: " + t("existing facts would change", "изменились бы существующие факты"))
    Entries._write(path, new)
