"""Drafts lore entries with the lore model from what each NPC says in the game, or checks existing ones
against it.

    python tools/lore_draft.py --all --list                            # who has no entry yet
    python tools/lore_draft.py --near Примм --dry-run                  # see the drafts, write nothing
    python tools/lore_draft.py --near Примм                            # write them
    python tools/lore_draft.py --rewrite --near Гудспрингс --dry-run   # existing entries, checked
    python tools/lore_draft.py --rewrite --edid VESGSGeckoman          #   against their lines
    python tools/lore_draft.py --regions --region goodsprings --dry-run  # new facts for a region

Drafting: for every NPC the library has no entry for (named, not one of a crowd sharing a name), with at
least --min-lines lines of their own in the game, the `lore` model (models.lore in config.yaml) writes a
bio and "speech" built on those lines; a line said only from some point of a quest gives its bio part that
point's "if". Each draft goes into lore/npcs/<region>.yaml (or drafted.yaml), under a comment with what the
game knows of them and a note that it is a draft.

--rewrite goes over NPCs that do have an entry instead: the model checks it against their lines, and only
the parts it adds are taken (at most 3, a part that rewords an old one isn't new), and only ones tied to a
point of their story (with an "if"; --plain takes others too): what the entry says stays word for word, and
so does "speech". A small model told to keep what is right rewrote facts away anyway
(lore/REWRITING.md). --free takes its whole bio instead: only with a strong model, and read the diff. The
lore files are in git: look at `git diff lore/` after.

--regions goes over the regions instead (lore/regions/*.yaml): from what the people living there say, the
model proposes facts every local would know and the region lacks, 0 to 5. They are only added, at the end of
its facts under a comment: the facts already there, their ifs and comments stay exactly as they are.

One model call per NPC (or region), one after another: with a cloud model each costs a little, with a local one it
takes a while. --dry-run prints what it would write and writes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import re
import sys
import time

import yaml
from dataclasses import asdict, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fnvai import characters  # noqa: E402
from fnvai.config import load_config  # noqa: E402
from fnvai.esm import FormIndex  # noqa: E402
from fnvai.lines import LineBook, for_lore, for_region  # noqa: E402
from fnvai.llm import create_model  # noqa: E402
from fnvai.lore import Lore, _raw_text  # noqa: E402
from fnvai.npcs import CORPSE_PREFIXES, Catalog  # noqa: E402

COMPANION_DIR = Path(__file__).resolve().parents[1]
DRAFT_NOTE = "Черновик модели lore по репликам из игры: проверьте, прежде чем полагаться на него."
# What to do; how (and what never to do) is in lore/REWRITING.md, which the model gets with every request.
REVISE = ("Check the entry against their lines from the game, following the rules for rewriting lore: correct "
          "only what a line contradicts, add what the lines show and the entry lacks, keep everything else.")
REGION_NOTE = "drafted by the lore model from what people here say in the game: check before relying on it"
NOT_PEOPLE = re.compile(r"narrator|debug|^test", re.IGNORECASE)  # voices over the game, test actors
# One event loop for the whole run: the model's HTTP client stays bound to the loop it first ran in, and
# asyncio.run per NPC closed it under every other call ("Event loop is closed").
LOOP = asyncio.new_event_loop()
ENTRY_TOKENS = 1500  # a whole entry as JSON (web._ENTRY_TOKENS)


def _game_files(args) -> tuple[Path, str]:
    if args.data_dir:
        return args.data_dir, args.code_page
    try:
        game = json.loads((COMPANION_DIR / "cache" / "game.json").read_text(encoding="utf-8"))
        return Path(game["data_dir"]), game.get("code_page", args.code_page)
    except (OSError, ValueError, KeyError):
        raise SystemExit("where is the game? pass --data-dir (or connect the game to the companion once)")


def _model(args):
    """The lore model, with room for a whole entry in JSON and the time to write it."""
    config = load_config(args.config if args.config.exists() else None).models["lore"]
    return create_model(replace(config, max_tokens=max(config.max_tokens, ENTRY_TOKENS),
                                timeout_seconds=max(config.timeout_seconds, 120), temperature=min(config.temperature, 0.7),
                                rotation=[{**e, "max_tokens": max(int(e["max_tokens"]), ENTRY_TOKENS)}
                                          if e.get("max_tokens") else e for e in config.rotation]))


def _regions(args, lore, npcs, book, edid_of, index) -> int:
    """--regions: facts every local would know, drawn from what the people living there say."""
    files = {}
    for path in sorted((COMPANION_DIR / "lore" / "regions").glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if data.get("id"):
            files[str(data["id"])] = (path, data.get("facts") or [])
    wanted = [args.region] if args.region else sorted(files)
    unknown = [r for r in wanted if r not in files]
    if unknown:
        raise SystemExit(f"no such region: {', '.join(unknown)} (known: {', '.join(sorted(files))})")
    people: dict[str, list] = collections.defaultdict(list)
    for npc in npcs:
        if npc.name and not NOT_PEOPLE.search(npc.edid) and book.lines_of(npc.key):
            region = npc.region(lore)
            if region in wanted:
                people[region].append(npc)
    chosen = [(r, sorted(people[r], key=lambda n: -len(book.lines_of(n.key)))) for r in wanted if people[r]]
    if args.limit:
        chosen = chosen[:args.limit]
    print(f"# {len(chosen)} regions with people who talk", file=sys.stderr)
    if args.list:
        for region, who in chosen:
            print(f"{region}	{len(who)} people	{sum(len(book.lines_of(n.key)) for n in who)} lines	"
                  f"{len(files[region][1])} facts")
        return 0
    if not chosen:
        return 0
    model = _model(args)

    def known(key: str) -> bool:
        return key in lore._aliases or index.by_edid(key) is not None

    added = failed = 0
    for i, (region, who) in enumerate(chosen, 1):
        path, facts = files[region]
        said = for_region(book, [(n.name, n.key) for n in who], edid_of)
        started = time.perf_counter()
        try:
            reply = LOOP.run_until_complete(model.complete(characters.region_messages(region, facts, said)))
            new = characters.tidy_placeholders({"bio": characters.parse_region_reply(reply)}, known)["bio"]
        except Exception as error:
            failed += 1
            print(f"[{i}/{len(chosen)}] {region}: failed: {error}", file=sys.stderr)
            continue
        took = time.perf_counter() - started
        if args.dry_run:
            print(f"\n# [{i}/{len(chosen)}] {region}: {len(who)} people, {len(said)} lines, {took:.0f}s; "
                  f"{len(new)} new facts")
            print(json.dumps(new, ensure_ascii=False, indent=1))
            continue
        if not new:
            print(f"[{i}/{len(chosen)}] {region}: nothing new ({took:.0f}s)", file=sys.stderr)
            continue
        try:
            characters.append_region_facts(path, new, REGION_NOTE)
        except ValueError as error:
            failed += 1
            print(f"[{i}/{len(chosen)}] {region}: not written: {error}", file=sys.stderr)
            continue
        added += len(new)
        print(f"[{i}/{len(chosen)}] {region}: {len(new)} facts added to regions/{path.name} ({took:.0f}s)",
              file=sys.stderr)
    if not args.dry_run:
        print(f"# {added} facts added, {failed} regions failed. See them: git diff lore/regions/", file=sys.stderr)
    return 1 if failed and not added else 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, help="the game's Data folder (default: the one the game reported)")
    parser.add_argument("--code-page", default="cp1251", help="cp1251 for Cyrillic localizations, cp1252 otherwise")
    parser.add_argument("--config", type=Path, default=COMPANION_DIR / "config.yaml", help="for models.lore")
    parser.add_argument("--near", help="part of a place name: a map marker, an interior, a cell EditorID")
    parser.add_argument("--name", help="part of the NPC's name in your localization")
    parser.add_argument("--edid", help="start of the NPC's EditorID")
    parser.add_argument("--all", action="store_true", help="every NPC without an entry (with --rewrite: with one)")
    parser.add_argument("--rewrite", action="store_true",
                        help="check existing entries against their lines: only new parts are added")
    parser.add_argument("--plain", action="store_true",
                        help="with --rewrite: also add parts without an if (by default only story points)")
    parser.add_argument("--free", action="store_true",
                        help="with --rewrite: let the model rewrite the whole bio (only with a strong model)")
    parser.add_argument("--regions", action="store_true", help="new facts for regions, from what locals say")
    parser.add_argument("--region", help="with --regions: this region's id only (goodsprings)")
    parser.add_argument("--min-lines", type=int, default=5, help="only NPCs with at least this many lines (5)")
    parser.add_argument("--only", help="exactly these EditorIDs, comma-separated (e.g. the ones a run failed on)")
    parser.add_argument("--limit", type=int, default=0, help="at most this many NPCs (0: no limit)")
    parser.add_argument("--dry-run", action="store_true", help="print what it would write, write nothing")
    parser.add_argument("--list", action="store_true", help="only list who it would go over (no model calls)")
    args = parser.parse_args()
    if args.regions and not (args.region or args.all):
        parser.error("say which regions: --region ID or --all")
    if not args.regions and not (args.near or args.name or args.edid or args.all or args.only):
        parser.error("say which NPCs: --near, --name, --edid, --only or --all")
    only = {e.strip().lower() for e in (args.only or "").split(",") if e.strip()}

    data_dir, code_page = _game_files(args)
    cache = COMPANION_DIR / "cache"
    index = FormIndex.build(data_dir, code_page, cache)
    lore = Lore(COMPANION_DIR / "lore", index)
    npcs = Catalog.build(data_dir, code_page, cache, index).npcs
    book = LineBook.build(data_dir, code_page, cache)
    entries = characters.Entries(COMPANION_DIR / "lore")

    def edid_of(quest: str) -> str | None:
        info = index.by_ref(quest)
        return info.edid if info else None

    if args.regions:
        return _regions(args, lore, npcs, book, edid_of, index)

    names = collections.Counter(n.name for n in npcs if n.name)
    existing = {key.lower() for key in lore._npcs}
    chosen = []
    for npc in npcs:
        if not npc.name or names[npc.name] >= 3 or NOT_PEOPLE.search(npc.edid):
            continue  # nameless templates, crowds sharing a name, narrators and test actors
        if (npc.edid.lower() in existing) != args.rewrite:
            continue  # drafting: no entry yet; rewriting: an entry to check
        if npc.name.lower().startswith(CORPSE_PREFIXES):
            continue
        if args.edid and not npc.edid.lower().startswith(args.edid.lower()):
            continue
        if only and npc.edid.lower() not in only:
            continue
        if args.name and args.name.lower() not in npc.name.lower():
            continue
        if args.near and args.near.lower() not in (" ".join(npc.places) + " " + " ".join(npc.cells)).lower():
            continue
        if len(book.lines_of(npc.key)) >= args.min_lines:
            chosen.append((npc, for_lore(book, npc.key, edid_of)))
    chosen.sort(key=lambda pair: -len(book.lines_of(pair[0].key)))  # the most to say first
    if args.limit:
        chosen = chosen[:args.limit]
    what = "check" if args.rewrite else "draft"
    print(f"# {len(chosen)} NPCs to {what} ({'with an' if args.rewrite else 'no'} entry, "
          f"{args.min_lines}+ lines of their own)", file=sys.stderr)
    if args.list:
        for npc, _ in chosen:
            print(f"{npc.edid}\t{npc.name}\t{len(book.lines_of(npc.key))} lines\t{npc.region(lore) or '-'}")
        return 0
    if not chosen:
        return 0

    model = _model(args)

    def known(key: str) -> bool:
        return key in lore._aliases or index.by_edid(key) is not None

    written = failed = 0
    for i, (npc, said) in enumerate(chosen, 1):
        region = npc.region(lore)
        facts = [_raw_text(f) for f in lore._regions[region].facts][:12] if region in lore._regions else []
        current = (entries.get(npc.edid) or {}).get("entry") or {}
        if args.rewrite:
            messages = characters.rewrite_messages(npc.edid, current, REVISE, asdict(npc), facts, said)
        else:
            messages = characters.draft_messages(npc.edid, asdict(npc), "", facts, said)
        started = time.perf_counter()
        try:
            reply = LOOP.run_until_complete(model.complete(messages))
            proposal = characters.tidy_placeholders(characters.parse_reply(reply, salvage=True), known)
            lost = characters.lost_placeholders(current, proposal) if args.rewrite and args.free else set()
            if lost:  # REWRITING.md: never turn a placeholder into words; the entry stays as it was
                raise ValueError("dropped " + ", ".join("{" + p + "}" for p in sorted(lost)))
        except Exception as error:  # one NPC the model got wrong doesn't stop the rest
            failed += 1
            print(f"[{i}/{len(chosen)}] {npc.edid} ({npc.name}): failed: {error}", file=sys.stderr)
            continue
        took = time.perf_counter() - started
        if args.rewrite and args.free:  # the model's whole bio; the rest of the entry (region, goods...) stays
            entry = {**current, "bio": proposal["bio"], **({"speech": proposal["speech"]} if proposal.get("speech") else {})}
        elif args.rewrite:  # only what it added: the entry as written stays word for word (REWRITING.md)
            entry = characters.add_only(current, proposal, plain=args.plain)
            if entry is None:
                print(f"[{i}/{len(chosen)}] {npc.edid} ({npc.name}): nothing new ({took:.0f}s)", file=sys.stderr)
                continue
        else:
            entry = {"region": region, **proposal} if region else proposal
        if args.dry_run:
            print(f"\n# [{i}/{len(chosen)}] {npc.edid} ({npc.name}), {len(said)} lines, {took:.0f}s")
            if args.rewrite and not args.free:
                before = current.get("bio") or []
                kept = len(before) if isinstance(before, list) else 1
                bio = entry["bio"] if isinstance(entry["bio"], list) else [entry["bio"]]
                print("## added (the entry stays as it is):")
                print(json.dumps(bio[kept:], ensure_ascii=False, indent=1))
                continue
            if args.rewrite:
                print("## now:")
                print(json.dumps({k: current.get(k) for k in ("bio", "speech")}, ensure_ascii=False, indent=1))
                print("## proposed:")
            print(json.dumps({k: entry.get(k) for k in ("bio", "speech")} if args.rewrite else entry,
                             ensure_ascii=False, indent=1))
            continue
        try:
            file = entries.save(npc.edid, entry, f"{region or 'drafted'}.yaml",
                                [] if args.rewrite else npc.comment() + [DRAFT_NOTE])
        except ValueError as error:
            failed += 1
            print(f"[{i}/{len(chosen)}] {npc.edid} ({npc.name}): not written: {error}", file=sys.stderr)
            continue
        written += 1
        print(f"[{i}/{len(chosen)}] {npc.edid} ({npc.name}) -> {file} ({len(said)} lines, {took:.0f}s)",
              file=sys.stderr)
    if not args.dry_run:
        done = "entries rewritten (see them: git diff lore/)" if args.rewrite else "drafts written"
        print(f"# {written} {done}, {failed} failed. Apply them: the panel's Lore tab, or restart the companion.",
              file=sys.stderr)
    return 1 if failed and not written else 0


if __name__ == "__main__":
    sys.exit(main())
