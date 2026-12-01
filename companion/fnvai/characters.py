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


def rewrite_messages(edid: str, entry: dict, instruction: str, game: dict | None = None,
                     region_facts: list[str] = ()) -> list[dict]:
    """Messages asking the lore model to change an entry as the user describes."""
    current = {k: entry.get(k) for k in ("bio", "speech") if entry.get(k)}
    user = [f"Character: {edid}", _known(game),
            "What their region knows:\n" + "\n".join(f"- {f}" for f in region_facts) if region_facts else "",
            "Current entry:\n" + json.dumps(current, ensure_ascii=False, indent=1),
            f"Change it like this: {instruction.strip() or 'fill in anything left as [...] and tighten the text.'}"]
    return [{"role": "system", "content": "You maintain character entries for an AI mod of Fallout: New Vegas. "
             "You change an entry as asked and keep everything else.\n\n" + _RULES},
            {"role": "user", "content": "\n\n".join(p for p in user if p)}]


def draft_messages(edid: str, game: dict | None, instruction: str = "", region_facts: list[str] = ()) -> list[dict]:
    """Messages asking the lore model for a first entry of an NPC the library doesn't have."""
    user = [f"Character: {edid}", _known(game),
            "What their region knows:\n" + "\n".join(f"- {f}" for f in region_facts) if region_facts else "",
            f"Notes from the author: {instruction.strip()}" if instruction.strip() else "",
            "Write their entry from what you know of Fallout: New Vegas. If the game knows little of them (a "
            "generic settler or guard), keep it short and plausible for where they stand."]
    return [{"role": "system", "content": "You write character entries for an AI mod of Fallout: New Vegas.\n\n"
             + _RULES},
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


def parse_reply(text: str) -> dict:
    """{"bio", "speech"} from the model's answer, checked like an entry."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(t("the model did not answer with JSON: ", "модель ответила не JSON: ") + text.strip()[:200])
    try:
        raw = json.loads(match.group())
    except ValueError as error:
        raise ValueError(t(f"the model answered with broken JSON ({error})", f"модель ответила неразборчивым JSON ({error})")) from None
    return check({k: raw.get(k) for k in ("bio", "speech")})
