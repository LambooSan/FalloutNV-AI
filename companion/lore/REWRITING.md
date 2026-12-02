# Rewriting lore

How a lore entry (an NPC's `bio` and `speech`, a region's `facts`) is written or changed: by the `lore`
model, from the settings panel or `tools/lore_draft.py`, and by anyone editing by hand. The model is given
this whole file with every request. The file format is in `docs/lore-format.md`.

These rules come from real failures. A bulk rewrite by a small local model turned Veronica, "loyal to the
Brotherhood even when furious with it", into "a former member of the Brotherhood". It dropped her
`{Trading188}` placeholder and her "champ", and tied made-up events to real quest stages. Every rule
below guards against one of those failures.

## What wins

1. **The game.** What the NPC says in the game (their own lines, given with the request) is the truth
   about them.
2. **The entry as it stands.** An author wrote it on purpose. Whatever the lines don't contradict stays
   true, even if the lines don't mention it.
3. **Style.** Wording comes last. Never trade a fact for a nicer sentence.

## Never

- **Never drop or weaken a fact the entry has** unless one of their lines says the opposite. When in doubt,
  keep it. This matters most for loyalties ("loyal to the Brotherhood"), relationships ("you like
  {GSTrudy}"), secrets and schemes ("you do not admit the setup"), what they refuse ("you don't extend
  credit"), and what they trade.
- **Never turn a `{Placeholder}` into plain words**, and never invent one. Every `{X}` in the entry is
  still there after the rewrite, spelled the same way. A new one may only be an EditorID the request
  gives you.
- **Never invent an `if`.** The only conditions you may use are the ones printed after a line, copied
  exactly. A part with such an `if` says what that line shows, nothing more. If you can't say which line
  backs a part, leave the part out.
- **Never put two conditions in one string.** `"if": "A, B"` is wrong. A list is right:
  `"if": ["A", "B"]`.
- **Never tie an event the lines don't show to a quest stage.** "You have finally found Elijah" under
  `VMQ02.done(100)`, with no line of hers about it, is made up.
- **Never let a part without `if` tell something that only happens later in their story.** No spoilers.
  The confession that comes with the ambush goes under the ambush's `if`, not into the opening part.
- **Never quote their lines** in the bio, and never translate the bio. The bio is English, whatever
  language the lines are in.
- **Never call the player "you".** In a bio, "you" is the NPC. The player is "the courier" or "the
  traveler".

## Do

- **Keep the entry's own sentences** where they are right. Change a sentence only to correct it or to add
  to it.
- **Add what their lines show and the entry lacks**: what they know (places, people, dangers), what they
  want, what they hide, what they sell or ask for.
- **Give each point of their story its own part**, with the `if` of the line that shows it. Example:
  Barton Thorn's lines are tied to `VES02DialogueGeckoman` stages 50, 60 and 70. The part about dropping
  the act belongs under `VES02DialogueGeckoman.done(70)`, the stage where he says "Sorry I lied".
- **Keep `speech`** as it is (its descriptions, their pet words) and add only what their lines clearly
  show.
- **Stay about as long as the entry.** The part without `if` stays 2–5 sentences. A rewrite that comes
  out much shorter has lost something, so put it back.

## Regions: `facts`

- **Only add.** A region's existing facts, their `if`s and the comments around them are an author's
  work. A new fact goes at the end of the list.
- A fact is what **every** local knows: places, people, troubles, events. Not one person's secret, and not
  what only the courier saw.
- Never repeat, reword or contradict a fact that's already there.
- The `if` rules are the same as for NPCs: only conditions given with a line, copied exactly.

## Before answering

Check your answer against this list. If any answer is "no", fix it first.

1. Is every `{Placeholder}` of the old entry still there?
2. Is every loyalty, relationship, secret, refusal and trade of the old entry still there, or contradicted
   by a line?
3. Is every `if` copied exactly from a line, and backed by what that line says?
4. Is every condition list a list, not one string with commas?
5. Does the part without `if` hold from the start of their story?
6. Is "you" the NPC throughout?
7. Is the core bio still 2–5 sentences?

## For people running it

- **`--rewrite` only adds.** The tool keeps every word of an entry and its `speech`, and takes only the
  parts the model adds. That means at most 3, each tied to a point of the NPC's story (an `if`), and none
  that rewords what the entry already says. This mechanical guard exists because a small model breaks
  the "never drop" rules above anyway. `--plain` also takes added parts without an `if`. `--free` takes the
  model's whole bio: use it only with a strong model, and read every diff.
- **The added parts are what to review.** The tool can check that an `if` is real, but not that the text
  under it is what the line says: "You have found Elijah" passed every check. Read the `--dry-run` output
  and drop what the lines don't back.
- **Look before you write.** Use `tools/lore_draft.py ... --list`, then `--dry-run` on one region, and
  only then write. Afterwards read `git diff companion/lore/` and roll back what reads worse
  (`git checkout -- <file>`, or hand-pick from the diff).
- **A strong model pays off here.** This is a one-off job of a few hundred calls. A small local model
  ignores "keep what is right"; use a strong model for the `lore` role while you run it.
- **Check a few by hand**, especially companions and quest-givers. Their entries carry the most `if`s, and
  they are the ones players talk to most.
- The batch tool backs up nothing by itself. Lore lives in git, so commit before a big run.
