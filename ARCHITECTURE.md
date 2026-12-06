# FNVAI architecture

How the parts fit, who owns which data, and how they talk. Read this before adding a message, an NPC action or anything the companion keeps; the rules below are what keeps one player's game, several co-op games and the companion from disagreeing about the world.

Diagrams of the parts and of one conversation, step by step: [docs/architecture.html](docs/architecture.html) (open it in a browser).

## Parts

```
 Player's PC                                   Friend's PC
 FalloutNV.exe                                 FalloutNV.exe
 ├─ NVCoop.dll (optional, our fork)            ├─ NVCoop.dll  ◄──── co-op's own network ────►
 └─ FNVAI.dll  ── TCP, localhost ──┐           └─ FNVAI.dll ── TCP, localhost ── fnvai relay
                                   │                                               │
                         companion (python -m fnvai)  ◄────── TCP + token ─────────┘
                         models, lore, memory, rumours, voices
                         settings panel at 127.0.0.1:8766
```

| Part | Where | What it is |
|---|---|---|
| [plugin/](plugin/) `FNVAI.dll` | in every game | xNVSE plugin: reads game state, runs NPC actions, plays NPC voices, push-to-talk. Thin: decides nothing. |
| [companion/](companion/) | one PC or a VPS | Python process: speech recognition, language models, lore, memory, rumours, voices, choosing actions. Serves one or several games. |
| `fnvai relay` ([relay.py](companion/fnvai/relay.py)) | a friend's PC | stands in for the companion on 127.0.0.1: records the friend's microphone, grabs frames, writes voice clips; models run on the companion. |
| [NewVegasCoop-FNAI/](NewVegasCoop-FNAI/) `NVCoop.dll` | optional | fork of New Vegas Co-op with a read-only API ([NVCoopApi.h](NewVegasCoop-FNAI/include/NVCoopApi.h)). Co-op never depends on FNVAI; FNVAI uses co-op when it is there. |

## Model settings

The panel has five model settings ([config.py](companion/fnvai/config.py) `MODEL_ROLES`). **Default** is called by nothing: each of the four roles takes from it every field it leaves empty, so one model can do everything. A role with a model or address of its own doesn't take Default's rotation; one with an address of its own doesn't take its key. A model preset replaces the whole `models:` section.

| Setting (panel) | config.yaml | Called by | When / loaded |
|---|---|---|---|
| Default («Основная») | `models.default` (older `llm:`) | nobody directly | - |
| Characters and replies | `models.dialogue` | `Dialogue`: replies, bystanders chiming in, retries, memory gists; `initiative` openers go through it | always; logged at start, kept loaded by `model_loader` |
| Actions | `models.actions` | `ActionPicker` after each reply: actions, the rumour (`rumors` has no model of its own) and `secret`, in one JSON | `actions_enabled`, not `--mock` |
| Vision | `models.vision` | `VisionModel`: the frame grabbed at push-to-talk | `vision.enabled`, not `--no-vision` / `--mock`; must accept images |
| World knowledge («Знания о мире») | `models.lore` | `web.ask_lore_model`: the Characters page's draft / rewrite of an NPC's bio | only on that button: not in `roles_in_use`, so not logged at start and not loaded by `model_loader`; at least 1500 tokens, 120 s, temperature at most 0.7 |

## Who owns what

The rule: **every piece of state has one owner; everyone else reads it from the owner and never keeps a competing copy.**

| Layer | Owner | What | Others |
|---|---|---|---|
| **World** | the world's game: a player's own game, or in co-op the **host's** | where NPCs are and what package they run (follow, wait, sleep), combat, NPCs' inventories, deaths, quests, game time, the save | the companion reads it from the plugin's reports (`escort`, `in_combat`, `bodies`, `quests`, `game_hours`…) and may cache it for a moment, but a new report always wins. A friend's game mirrors the host's: its reports about the world don't count. |
| **Mind** | the companion | what each NPC remembers (per world), rumours, personality and lore, what an NPC says, what it decides to do | games never store it; they only show it (subtitles, voice) and carry it out (actions). |
| **Player** | each player's own game | their microphone, screen, speakers, HUD, inventory and caps | the companion asks that game, and only it, to change them. |
| **Session** | co-op (NVCoop.dll) | who hosts, who is in the session, which host actor a friend's copy stands for, the actor standing for each player | FNVAI reads it through the API, every second (`coop` message). |

In code: `GameSession.authority` is true for a game whose word on the world counts (its own world, or the co-op host's). Anything that **changes the companion's picture of the world** from a report (who follows: `_reconcile_escorts`; who died: `_notice_deaths`; quest news: `_watch_quests`; waking sleepers: `_wake_sleepers`; rewinding on load: `game_loaded`) runs only for such a game, or keys the fact by the host's id so it is counted once per world (deaths: `Runtime.dead`).

What the companion still keeps about the world is timing it can't read from the game (when an NPC lay down, when they last woke: `Actions.asleep`, `Actions.woke`), always keyed by the host's id, and replaced whenever the game's report says otherwise.

## Co-op

A **world** is one co-op session, named by its host (`party.world_of`); a game outside co-op is a world of its own. NPCs are known by the **host's reference id**: ids from the game's files are the same in every game; an actor the host's game made while playing has another id in a friend's game, reported alongside as `host_ref`.

| What | How | Code |
|---|---|---|
| Memory | NPCs remember into the world (the host's character), with who said each line | `GameSession._world`, `Dialogue._now` |
| Other players | another player's character in your game (co-op's stand-in, `coop_player` on the actor) is a person, never an NPC: taken out of the actors before anything reads them; those within earshot are the player's `fellows` in the prompt, rumours about them count too, and "have we met" goes by each player's own lines | `party.split_players`, `prompts.build_system_prompt`, `Dialogue.acquaintance` |
| Hearing | an NPC's reply goes to every player who reported that NPC within `conversation.hearing_radius` in the last 15 s: subtitles, and the voice (made once) at their copy of the NPC | `party.Nearby`, `party.Chorus`, `GameSession._deliver` |
| Turns | an NPC talks with one player at a time; another's line waits up to a minute. Only in co-op: a player alone never waits | `party.Floor`, `GameSession._answer` |
| Speaking first | an NPC who just spoke doesn't open a conversation in another player's game for a minute | `GameSession._on_look_around` |
| Actions asked in a friend's game | run where each part lives (below), one step after another, each waited for | `party.run_shared`, `party.Errands`, `GameSession._act_in_both_games` |

Where an NPC action asked for in a friend's game runs:

| Action | Runs in |
|---|---|
| `follow`, `lead`, `stay`, `sleep`, `campfire`, `stop`, `rest_up` | the host's game (the NPC's package). A follower follows the host's character. `lead` is offered only in the host's own game: its escort package waits for the host's character. A campfire or bedroll is placed in the host's world; the friend's game shows a copy (below). |
| `attack`, `make_peace` | the host's game, against / with the friend's stand-in there (`target_player`), the scene around the NPC (`around_npc`) |
| `give_item`, `return_item`, `give_caps`, `sell`, `take_item`, `take_caps`, `consume` | split: the NPC's half in the host's game (`npc_hand` / `npc_get`, or `consume` on an NPC), the friend's half in theirs (`player_hand` / `player_get` / `player_eat`); the second half moves exactly the `count` the first reported |
| `trade`, `share`, `vouch`, `forgive`, `denounce`, anything new | the friend's game: co-op keeps trade screens and reputation in step itself |

Campfires and bedrolls companions place are world objects co-op doesn't know of. The host's plugin reports what it placed and where (`camp`: base, cell or worldspace, position, angle) when that changes and every 30 s; the companion passes the host's list on to each friend's game in the same world (`camp_sync`, only when it changed, and again after the friend loads a save). The friend's plugin places a copy of each once its player is within ~8000 units, takes away copies of what is gone, and keeps the host-to-copy map in its co-save (`MIRR`). It accepts only the vanilla campfire and bedroll forms, nothing else.

A new action must be placed in this table (`party.IN_HOSTS_GAME`, a split in `run_shared`, or the friend's game by default) before it ships.

## Protocol

Newline-delimited JSON over TCP, one UTF-8 object per line, both ways; lines up to 32 MiB ([remote.py](companion/fnvai/remote.py)). The plugin connects to `Host:Port` from FNVAI.ini (the companion, or a relay on 127.0.0.1) and reconnects by itself.

**Version.** `hello.protocol` is the plugin's `kProtocolVersion` ([main.cpp](plugin/src/main.cpp)); the companion's is `PROTOCOL_VERSION` ([\_\_init\_\_.py](companion/fnvai/__init__.py)). On a mismatch the companion logs it and tells the player which one to update. Raise both together when a message changes meaning or a new field becomes required; a new optional field doesn't need it.

| Version | Added |
|---|---|
| 1 | everything up to co-op |
| 2 | `action_result.step_id` / `count`, the halves of a deal (`npc_hand`, `npc_get`, `player_hand`, `player_get`, `player_eat`), `around_npc` / `target_player`, `escort` on actors |

**Security.** A connection from another computer must open with `hello.token` equal to `server.token` (config.yaml); the companion refuses to listen beyond 127.0.0.1 without one. The settings panel listens on `web.host`, 127.0.0.1 by default: keep it there, it can read and change everything.

### Plugin → companion

| Message | Key fields | When |
|---|---|---|
| `hello` | `protocol`, `plugin_version`, `language_probe`, `data_dir`, `audio`, `coop` (+ `token`, `relay` from a relay) | on every (re)connect |
| `coop` | `state`: `loaded`, `api`, `role`, `me`, `players` | the co-op session changed, and after reconnecting |
| `player_say` | `request_id`, `text`, `npc`, `nearby`, `bodies`, `places`, `player`, `inventory`, `quests`, `window` | console `AISay` |
| `ptt_start` / `ptt_stop` | as `player_say` (+ `frame` / `audio` from a relay) | push-to-talk pressed / released |
| `look_around` | `nearby`, `bodies`, `player`, `quests` | every few seconds while nobody talks |

`places` (optional, newer plugins): doors (named after where they lead) and map markers in the player's cell and the cells around, nearest first, one per name: `ref_id`, `name`, `kind` (`door` / `marker`), `distance`. The `lead` action takes `place_ref` (one of these, or a living actor nearby) and `place` (its name).

A quest in `quests` carries `key`, `done` (stages done), `completed`, `running`, `objectives` (Pip-Boy ones) and `stage` (where it is now, GetStage; optional, newer plugins).
| `game_loaded` | `player`, `escorted` | a save was loaded |
| `action_result` | `ref_id`, `action`, `ok`, `reason` (+ `step_id`, `count`) | after each NPC action step |
| `barter_done` / `exchange_done` | `ref_id`, what changed hands | the game's barter / container screen closed |
| `lead_done` | `ref_id`, `place` | an NPC leading the player got there; they follow the player from now on |

An actor (`npc`, `nearby[]`) carries `ref_id`, `base_key`, `name`, `kind`, `distance`, `location`, `factions`, combat and health state, `teammate`, `follows_player`, `escort` (`follow` / `stay` / `sleep` / null: the plugin's own package on them, the world's word), in a friend's co-op game `host_ref`, and on another co-op player's stand-in `coop_player` (their id; optional, older plugins don't send it).

### Companion → plugin

| Message | Key fields | Means |
|---|---|---|
| `npc_say` | `ref_id`, `speaker`, `text` (+ `request_id` for the one who asked) | show this line |
| `npc_audio` / `npc_audio_stop` | `ref_id`, `path` (or `wav`, base64, to a relay), `volume` | play a voice clip at the NPC / stop all |
| `npc_speech` | `ref_id`, `seconds` | the companion plays the voice itself: gesture this long |
| `npc_actions` | `ref_id`, `actions[]` (each may carry `step_id`) | run in order, stop at the first that fails, report each |
| `npc_wake` | `ref_id` | spoken to in bed: get up |
| `player_said` | `request_id`, `text` | what speech recognition heard |
| `notice` / `error` | `text` (+ `request_id`, `fatal`) | tell the player |
| `watch_quests` | `quests` | report these quests' progress: what lore depends on, and the quests the lines of NPCs met lately depend on |
| `relay_setup` | `vision` | (to a relay only) whether to send frames |

## Storage

| What | Where | Notes |
|---|---|---|
| NPC memories, rumours | `companion/cache/fnvai.db` (SQLite, WAL) | one row per NPC per world, one per player's rumours ([store.py](companion/fnvai/store.py)); older versions' files are read in once and kept as `*.migrated` |
| indexes of the game's files, voice references | `companion/cache/*.json`, `cache/voices/` | built from the game, rebuilt if missing |
| NPCs' own lines from the game | `companion/cache/line_book.json` | every dialogue line tied to one NPC, with its quest conditions ([lines.py](companion/fnvai/lines.py)); the game's text, kept only on the companion's computer |
| who follows / waits / sleeps | the game's save (the plugin's serialization) | the world's; the companion only mirrors it |
| bedrolls rolled out: by companions where no bed was, by the player dropping theirs (NPC or 0x14, bedroll ref, whose item it was; NPC 0: one rolled up while its cell was unloaded, removed once it is back) | the game's save (record `BROL`) | rolled up (removed, the item given back) once the NPC is off the sleep package, or the player is ~2000 units away |
| campfires companions lit (ref, game hour lit) | the game's save (the plugin's serialization, record `CAMP`) | burn out and are removed after 10 game hours; who rests by one (`Actions.by_fire`) is the companion's timing, like `asleep` |
| settings | `companion/config.yaml`, `keys.yaml`, `plugin/dist/FNVAI.ini` | not committed |

## Changing things: a checklist

- **A new fact about the world** (an NPC's state, an item, a quest): the plugin reports it; the companion reads it from the report and does not keep it beyond the next one. If it must act on a change, do it only for `authority` games, keyed by the host's id.
- **A new NPC action**: the plugin runs it; place it in the co-op table above; one `action_result` per step.
- **A new message or field**: add it to the tables here; if old plugins or companions would misread it, raise the protocol version on both sides.
- **Anything that may differ between players**: ask the player's own game (their inventory, their HUD), never another player's.
