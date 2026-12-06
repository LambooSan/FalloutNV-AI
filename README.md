

![alt text](img/Logo.png "Title")
# FNVAI
**[English](#english) · [Русский](#русский)**

---

<a id="english"></a>

## English

AI-driven conversations with NPCs in Fallout: New Vegas: talk to anyone by voice, hear them answer in their own (cloned) voice, and watch them act on what was said.

### How it works

The mod has two parts that talk over `127.0.0.1:8765` using newline-delimited JSON:

| Part | What it is | What it does |
|---|---|---|
| [plugin/](plugin/) | 32-bit xNVSE plugin (C++) | Reads game state (the NPC, who is nearby, quests, reputation, the player's condition, equipment), sends it to the companion, plays NPC voices positioned at the speaker, and runs NPC actions. Kept deliberately thin: it executes only a fixed whitelist of game commands. |
| [companion/](companion/) | 64-bit Python process | Speech recognition, prompts and lore, language models (any OpenAI-compatible endpoint, cloud or local), NPC voices, vision, action selection, memory and rumours, and a settings panel in the browser. |

Who owns which data (the game owns the world, the companion NPCs' minds, each player their own game), how co-op games share one companion, and the full message protocol: [ARCHITECTURE.md](ARCHITECTURE.md).

### Features

- **Talk by voice.** Hold push-to-talk (default `B`), speak, release. Whisper transcribes, primed with local names. Shouting or whispering is noticed, relative to your usual level.
- **Replies in the game's language**, detected from its localization (or forced with `language:`).
- **Lore.** Per-NPC bios, regional, faction and world knowledge in [companion/lore/](companion/lore/), keyed by ESM editor IDs. `{EditorID}` placeholders become the names your localization shows. Facts can depend on quest stages (`if: VCG02.done(50)`). Format: [docs/lore-format.md](docs/lore-format.md) (in Russian).
- **Scenes.** NPCs within earshot hear the conversation and remember it; calling someone by name makes them answer; a bystander who gets mentioned may join in; NPCs may trade a few lines among themselves.
- **NPCs speak first.** Someone nearby who sees you may start a conversation: about a killing just now, a drawn gun, news about you, after a long time apart, or on first meeting (`initiative:` in `config.yaml`, `LookAroundSeconds` in `FNVAI.ini`).
- **Memory.** Each NPC remembers its recent lines with you and keeps older ones as a short gist, per player character, across restarts. Loading an earlier save forgets what happened after it.
- **Rumours.** Threats, deals, crimes and favours spread on the game's clock to the witnesses' factions and people in the same area; big fights become known across the Mojave.
- **The world as the game sees it.** NPCs know your reputation and crimes against their factions, which of your quests they have a part in, how you look (wounds, rads, a limp; companions notice thirst, hunger and chems and may patch you up), and how a fight is going for them.
- **Camping.** A tired companion may suggest making camp: they light a campfire you can cook on and sit by it, and an hour by the fire takes off half an hour of tiredness. Told to sleep where there is no bed, they roll out a bedroll. With the optional `FNVAI_Camping.esp` (enable it in the load order) the bedroll is an item made at a workbench (Survival 30, hides, a leather belt, duct tape), from a recipe hunters and scouts can teach you (Sunny Smiles, Mojave hunters, Follows-Chalk). Drop yours from the inventory to roll it out and sleep on it; once you move on, it rolls up and is back in your pack. A companion without one of their own uses yours, or sits down to rest. In co-op the friends' games show the host's campfires and bedrolls.
- **Voices** (`tts.engine`):
  - `xtts` / `xtts_server`: XTTS-v2 cloning the game's own voice acting (Coqui Public Model License, non-commercial; opt in with `tts.accept_coqui_license`);
  - `qwen` / `qwen_server`: Qwen3-TTS, livelier clones from one game line and its words, inside the companion or via the QwenTTS Adapter;
  - `silero`: Russian with correct stress and «ё», runs fine on CPU;
  - `edge`: Microsoft Edge online voices, free, no key;
  - `openai_compatible`: any `/v1/audio/speech` server (OpenAI, Kokoro-FastAPI, LocalAI…);
  - `elevenlabs`: your voice library, or clones of the game's voices.

  Russian stress marks come from `lore/stress.txt` and, optionally, RUAccent. Voices play inside the game from the speaking NPC (`tts.output: game`) or through the PC's sound output.
- **Their own lines.** Each NPC's own dialogue is read from the game's files (in the game's language) and quoted in their prompt: a few lines for their voice, the line the game would have them say at this point of their quest (Barton Thorn owns up to his trap exactly when it springs), and what they said in the game on what you just brought up. Lines from later in a story stay out until it gets there. Amounts in `game_lines:`.
- **Vision.** The frame at push-to-talk is described by a vision model while you speak; exact equipment comes from the game. Screen capture can't see exclusive fullscreen: with DXVK (`d3d9.dll` + `dxvk.conf` next to the game, as in many mod lists) set `dxvk.allowFse = False`, or play in a borderless window.
- **Actions.** Follow, lead the way (to a door or landmark nearby, or to someone standing there: they walk ahead and wait if you fall behind), stop, attack, open trade, give or take caps, sell or give items listed in the NPC's `goods:`, plus custom actions from [lore/actions.yaml](companion/lore/actions.yaml) built from the same safe steps.
- **Models by role** (`dialogue`, `actions`, `lore`, `vision`), each with rotation and backup slots, from built-in providers (OpenRouter, OpenAI, Anthropic, Gemini, DeepSeek, Groq, Mistral, a local LM Studio / Ollama / llama.cpp server) or your own. Ready-made presets are in [companion/presets/](companion/presets/).
- **Settings panel** at http://127.0.0.1:8766 (see below).

### Requirements

- Windows, Fallout: New Vegas with [xNVSE](https://github.com/xNVSE/NVSE) installed.
- Python 3.11–3.14 (3.12 recommended).
- An NVIDIA GPU is recommended (Whisper and voice cloning); CPU-only works with a smaller Whisper model and `silero`, `edge` or a cloud TTS.
- A language model: an API key for a cloud provider, or a local OpenAI-compatible server.
- To build the plugin: Visual Studio 2022 (or Build Tools) with the C++ workload, CMake.

> **Load and cost.** Every NPC line is one or more language-model calls (the reply, the action choice, sometimes a rumour or memory summary), plus speech recognition and voice synthesis. With a cloud provider that is paid per request; with a local model it keeps your GPU busy while NPCs talk. NPCs speaking up on their own (`initiative:` in `config.yaml`, `LookAroundSeconds` in `FNVAI.ini`) adds calls even when you are silent: lower or turn it off to save tokens or GPU time. The `openrouter-cheap` preset and a smaller Whisper model are the lightest setup. A local model on the gaming PC shares the GPU with the game, and with `[AutoStart]` it loads while the game does: if the game stutters, use a smaller model or run it on another computer.
>
> **With New Vegas Co-op** ([NewVegasCoop](https://github.com/Zyrcxies/NewVegasCoop)): both mods load together; co-op doesn't need FNVAI. The fork in [NewVegasCoop-FNAI/](NewVegasCoop-FNAI/) adds a small read-only API ([NVCoopApi.h](NewVegasCoop-FNAI/include/NVCoopApi.h)) through which FNVAI learns who hosts, who is in the session, and which host NPC a friend's copy stands for (the official build works too, without that). Friends talk to NPCs through one shared companion: see *Playing with friends* below.

### Building the plugin

xNVSE 6.4.8 sources go in `plugin/external/xNVSE`:

```sh
git clone --depth 1 --branch 6.4.8 https://github.com/xNVSE/NVSE.git plugin/external/xNVSE
cmake -S plugin -B plugin/build -G "Visual Studio 17 2022" -A Win32 -DFNV_DIR="D:/Game/FNVEE"
cmake --build plugin/build --config Release
cmake --install plugin/build --config Release   # copies FNVAI.dll (+ FNVAI.ini on first install) into Data\NVSE\Plugins, FNVAI_Camping.esp into Data
```

`FNV_DIR` is the game folder (default `D:/Game/FNVEE`). The plugin's settings (push-to-talk key, port, scan radius, code page) are in [FNVAI.ini](plugin/dist/FNVAI.ini). Set `CodePage=1252` for English/Western localizations (`1251` is for Cyrillic).

### Running the companion

```sh
cd companion
python -m venv .venv                          # Python 3.11–3.14; 3.12 recommended
.venv\Scripts\pip install -r requirements.txt
copy config.example.yaml config.yaml
.venv\Scripts\python -m fnvai                 # --mock / --no-voice / --no-tts / --no-vision switch parts off
```

[requirements.txt](companion/requirements.txt) installs the package from [pyproject.toml](companion/pyproject.toml) with the `dev` extra and takes torch/torchaudio from the PyTorch CUDA 12.8 index (PyPI only has CPU builds for Windows). Optional extras: `edge` (Edge voices), `qwen` (Qwen3-TTS; uninstall plain `qwen-tts` first), `stress` (RUAccent), `all` (all three). Add them with e.g. `.venv\Scripts\pip install -e ".[all]"`.

Then open http://127.0.0.1:8766, pick a model preset (or set `models.default`), and type your API key on the Providers page. Keys are stored in `keys.yaml` (not committed, never part of a preset); an environment variable named by `api_key_env` works too. Everything is also documented in [config.example.yaml](companion/config.example.yaml).

#### Starting it with the game

The plugin can start the companion itself when the game starts, so the models load while the game does. In [FNVAI.ini](plugin/dist/FNVAI.ini):

```ini
[AutoStart]
Enabled=1
Dir=E:\FalloutNV-AI\companion   ; the folder with .venv and config.yaml
Args=-m fnvai                   ; or, for a friend: -m fnvai relay --server host:8765 --token ...
CloseWithGame=1                 ; closed with the game, even after a crash
Window=1                        ; 0 none (output in companion\fnvai.log), 1 minimized, 2 shown
```

It runs `Dir\.venv\Scripts\python.exe Args` in `Dir`. Nothing is started if something already listens on `Port` (a companion you started by hand, or one kept running with `CloseWithGame=0`), or if `Host` is another computer. Whisper and the voice engine take from seconds to a couple of minutes to load: push-to-talk does nothing until then (the console shows "FNVAI: companion is not running"), and the plugin connects by itself once it is up. `FNVAI.log` says what was started; a relay's token is left out of it.

### Playing with friends (one companion for several games)

One companion (the "server": your PC or a VPS) runs the models; each friend runs only `fnvai relay`, which records their microphone, sends a frame of their game when NPCs look, and plays NPC voices in their game. Friends need no GPU and no API keys.

On the server, in `config.yaml`:

```yaml
server:
  host: 0.0.0.0          # listen on the network, not only this PC
  port: 8765
  token: <python -m fnvai token>
  data_dir: ""           # on a VPS with no game: a folder with the game's .esm and voice .bsa files
```

Open the port (TCP 8765) in the firewall/router. Your own game connects as before (127.0.0.1 needs no token). Each friend, with the companion installed:

```sh
.venv\Scripts\python -m fnvai relay --server <server address>:8765 --token <the token>
```

and the game as usual: FNVAI.ini keeps `Host=127.0.0.1`, the relay stands there (with `[AutoStart]`, put that relay line in `Args` and it starts with the game). The token is what keeps strangers from making your NPCs talk and running console lines in the game: share it only with the players. With New Vegas Co-op (the fork's API, in a session):

- NPCs remember into the host's world (one memory of everyone), and a friend loading the host's save rewinds nothing.
- NPCs tell the group apart: they know who of you is standing there, answer whoever spoke, keep each one's words and deeds apart, have heard rumours about each of you, and haven't "met" a player just because they talked with another. Other players' characters are never taken for NPCs.
- Everyone standing near an NPC (`conversation.hearing_radius`) hears their reply: subtitles and the voice at the NPC in their own game. The voice is made once for all.
- An NPC talks with one player at a time: another player's line to them waits until they're done (up to a minute, then "…is talking with …"). Different NPCs answer different players at once; a player alone never waits.
- An NPC who just spoke doesn't open a new conversation in another player's game for a minute.

- What an NPC does for a friend runs where it lives. The NPC's own doings (follow, wait, sleep, fight, make peace) run in the host's game, which moves the NPCs; a fight is with the friend's character there. A handover (give, sell, pay, return, patch up) is split: the NPC's half in the host's game, the friend's half in theirs, moving exactly what the other half did. Trading screens and reputation stay in the friend's game, as co-op keeps those in step itself.

Limits: a follower follows the host's character (the group), not the friend. This needs the host's game connected to the same companion and the current FNVAI.dll in every game (a fight with a friend also needs the co-op fork's API v2); otherwise what NPCs do for a friend happens in the friend's game only, and the host's game may undo it.

### Settings panel

While the companion runs, http://127.0.0.1:8766 (localhost only, no internet needed) has these tabs:

| Tab | What's there |
|---|---|
| **Status** | parts, models in use, the log, and a *First steps* checklist until everything is in place |
| **Models** | presets, **providers** (address and key once, with a check button), **models by role** with rotation and backup slots |
| **Voice** | your microphone and Whisper, the NPC voice engine and its settings, Russian stress marks |
| **NPC behaviour** | who hears and answers, NPCs speaking first, what NPCs see, memory, rumours |
| **Characters** | each NPC's lore entry edited field by field (file comments are kept), rewritten or drafted by the `lore` model (built on their own lines from the game); their voice sample and a test line; their memories of you; what the game knows of them |
| **Lore** | the library's files: edit, check, stubs from the game files, apply without a restart |
| **System** | panel language, ports, and clearing NPC memories and rumours |

The panel speaks English and Russian: `web.language` in `config.yaml` (`auto` follows the game's language, else the browser's), or the EN/RU switch in its header. Saving settings (`Ctrl+S` works too) applies what it can at once and rewrites `config.yaml`; the previous file stays as `config.yaml.bak` (its comments are not kept).

### Trying it in game

1. Start the companion, then the game, and load a save. Wait for `speech recognition ready` and the voice engine's `ready` in the companion log.
2. **Voice:** hold `B` near an NPC, speak, release. With nobody under the crosshair, the closest NPC facing you (or your last partner) answers.
3. **Typed:** open the console and type `AISay "Hello"` (the console does not accept Cyrillic; use voice for that).
4. Replies show in the corner notification and are voiced; `FNVAI.log` in the game folder shows what the plugin did.

### Tools and tests

Without the game, in `companion\tools`:

| Tool | Checks |
|---|---|
| `fake_game.py` | the plumbing: pretends to be the plugin |
| `llm_check.py` | dialogue quality; `--list` shows a server's models |
| `tts_check.py` | NPC voices; `--engine` compares engines |
| `action_check.py` | action choices |
| `lore_check.py` | the lore library against the game's files |
| `lore_stub.py` | starter lore entries for NPCs from the game's files |
| `lore_draft.py` | entries drafted by the `lore` model from what each NPC says in the game, with quest-stage `if`s; `--rewrite` checks existing entries against their lines (`--list`, `--dry-run` first; then `git diff lore/`); the rules it and the panel give the model: [lore/REWRITING.md](companion/lore/REWRITING.md) |

Unit tests: `.venv\Scripts\python -m pytest`.

### Project layout

```
plugin/              xNVSE plugin (C++): src/, dist/FNVAI.ini, CMakeLists.txt
companion/
├─ fnvai/            the companion package (fnvai/web/ is the settings panel)
├─ lore/             world, factions, regions, NPC bios, actions, stress words
├─ presets/          built-in model presets (your own go to presets/mine/)
├─ tools/            checks and lore helpers
├─ tests/            pytest suite
└─ config.example.yaml
docs/                lore format and background world notes (Russian)
```

### Privacy

Voice input records only while the key is held (0.3 s in-memory pre-roll). Vision grabs only the game window, only at push-to-talk, and never writes frames to disk. Nothing leaves the machine unless a model in `models:` points at a cloud endpoint, or `tts.engine` is a cloud service (`edge`, a cloud `openai_compatible`, `elevenlabs`: they get the NPC lines; `elevenlabs` with `clone_game_voices` also gets clips of the game's voice acting). Through `fnvai relay`, a friend's push-to-talk audio and, when NPCs look, a frame of their game go to the companion's computer (unencrypted: over the internet, prefer a VPN such as Tailscale or ZeroTier). NPC memories and rumours stay on the companion's computer, in `companion/cache/fnvai.db`; the settings panel's *System* tab clears them (files kept by older versions are read in once and left as `*.migrated`).

### Licensing notes

XTTS-v2 weights are under the Coqui Public Model License and Silero models under CC BY-NC-SA 4.0: both are non-commercial. Game assets (voices, master files) are read from your own installation and are not distributed.

---

<a id="русский"></a>

## Русский

Разговоры с NPC в Fallout: New Vegas на базе ИИ: говорите с кем угодно голосом, слушайте ответ его собственным (клонированным) голосом и смотрите, как он действует по итогам разговора.

### Как это устроено

Мод состоит из двух частей, которые общаются через `127.0.0.1:8765` построчным JSON:

| Часть | Что это | Что делает |
|---|---|---|
| [plugin/](plugin/) | 32-битный плагин xNVSE (C++) | Читает состояние игры (NPC, кто рядом, квесты, репутация, состояние игрока, снаряжение), отправляет его компаньону, проигрывает голоса NPC из точки, где стоит говорящий, и выполняет действия NPC. Намеренно тонкий: исполняет только фиксированный белый список игровых команд. |
| [companion/](companion/) | 64-битный процесс на Python | Распознавание речи, промпты и лор, языковые модели (любой OpenAI-совместимый сервер, облачный или локальный), голоса NPC, зрение, выбор действий, память и слухи, панель настроек в браузере. |

Кому принадлежат какие данные (миром владеет игра, разумом NPC — компаньон, своей игрой — каждый игрок), как кооп-игры делят один компаньон, и полный протокол сообщений: [ARCHITECTURE.md](ARCHITECTURE.md) (на английском).

### Возможности

- **Разговор голосом.** Зажмите клавишу рации (по умолчанию `B`), скажите, отпустите. Whisper распознаёт речь с подсказкой местных имён. Крик и шёпот замечаются относительно вашей обычной громкости.
- **Ответы на языке игры** — определяется по локализации (или задаётся в `language:`).
- **Лор.** Биографии NPC, знания районов, фракций и мира в [companion/lore/](companion/lore/), по editor ID из ESM. Плейсхолдеры `{EditorID}` превращаются в имена из вашей локализации. Факты могут зависеть от стадий квестов (`if: VCG02.done(50)`). Формат: [docs/lore-format.md](docs/lore-format.md).
- **Сцены.** NPC в пределах слышимости слышат разговор и запоминают его; если назвать кого-то по имени («Труди, …»), ответит он; упомянутый свидетель может вмешаться; NPC могут перекинуться парой реплик между собой.
- **NPC заговаривают первыми.** Тот, кто рядом и видит вас, может начать разговор: о только что случившемся убийстве, о вынутом оружии, о слухах про вас, после долгой разлуки или при первой встрече (`initiative:` в `config.yaml`, `LookAroundSeconds` в `FNVAI.ini`).
- **Память.** Каждый NPC помнит недавние реплики с вами, а старые хранит как короткую выжимку — для каждого персонажа игрока отдельно и между перезапусками. Загрузка более раннего сохранения стирает то, что было после него.
- **Слухи.** Угрозы, сделки, преступления и услуги расходятся по игровому времени: к фракциям свидетелей и людям в той же местности; о крупных побоищах узнаёт всё Мохаве.
- **Мир глазами игры.** NPC знают вашу репутацию и преступления против их фракций, в каких ваших квестах они участвуют, как вы выглядите (раны, радиация, хромота; спутники замечают жажду, голод и химию и могут подлечить), и каково им самим в бою.
- **Привалы.** Уставший спутник может предложить разбить лагерь: разводит костёр, на котором можно готовить, и садится к нему; час у огня снимает полчаса усталости. Если велеть ему спать там, где нет кровати, он раскладывает спальник. С необязательным `FNVAI_Camping.esp` (включите его в порядке загрузки) спальный мешок — предмет, который делают на верстаке (Выживание 30, шкуры, кожаный ремень, изолента) по рецепту, которому учат охотники и разведчики (Санни Смайлс, охотники Мохаве, Следующий-за-Мелом). Выбросьте свой из инвентаря, и он расстелется, чтобы на нём спать; когда уйдёте, свернётся и вернётся в рюкзак. Спутник без своего берёт ваш или садится отдохнуть. В ко-опе друзья видят костры и спальники хоста.
- **Голоса** (`tts.engine`):
  - `xtts` / `xtts_server` — XTTS-v2 клонирует озвучку самой игры (Coqui Public Model License, только некоммерческое использование; включается через `tts.accept_coqui_license`);
  - `qwen` / `qwen_server` — Qwen3-TTS, более живые клоны по одной реплике из игры и её тексту, внутри компаньона или через QwenTTS Adapter;
  - `silero` — русский с правильными ударениями и «ё», хорошо работает на CPU;
  - `edge` — онлайн-голоса Microsoft Edge, бесплатно, без ключа;
  - `openai_compatible` — любой сервер `/v1/audio/speech` (OpenAI, Kokoro-FastAPI, LocalAI…);
  - `elevenlabs` — голоса из вашей библиотеки или клоны голосов игры.

  Ударения в русском берутся из `lore/stress.txt` и, по желанию, из RUAccent. Голоса звучат в игре от говорящего NPC (`tts.output: game`) или через звуковой выход компьютера.
- **Свои реплики.** Реплики каждого NPC читаются из файлов игры (на языке игры) и цитируются в его промпте: несколько — для манеры речи, та, что игра дала бы ему на этой стадии квеста (Бартон Торн признаётся в подставе ровно тогда, когда она срабатывает), и то, что он говорил в игре на тему вашей реплики. Реплики из будущего по сюжету не попадают, пока до него не дошло. Количество — в `game_lines:`.
- **Зрение.** Кадр в момент нажатия рации описывает модель зрения, пока вы говорите; точное снаряжение сообщает сама игра. Захват экрана не видит эксклюзивный полноэкранный режим: с DXVK (`d3d9.dll` + `dxvk.conf` рядом с игрой, как во многих сборках) поставьте `dxvk.allowFse = False` или играйте в окне без рамки.
- **Действия.** Идти следом, вести (к двери или ориентиру поблизости или к кому-то рядом: NPC идёт впереди и ждёт, если вы отстали), остановиться, атаковать, открыть торговлю, дать или забрать крышки, продать или отдать предметы из `goods:` NPC, плюс свои действия из [lore/actions.yaml](companion/lore/actions.yaml), собранные из тех же безопасных шагов.
- **Модели по ролям** (`dialogue`, `actions`, `lore`, `vision`), у каждой — ротация и резервные слоты; провайдеры встроенные (OpenRouter, OpenAI, Anthropic, Gemini, DeepSeek, Groq, Mistral, локальный LM Studio / Ollama / llama.cpp) или свои. Готовые пресеты — в [companion/presets/](companion/presets/).
- **Панель настроек** на http://127.0.0.1:8766 (см. ниже).

### Требования

- Windows, Fallout: New Vegas с установленным [xNVSE](https://github.com/xNVSE/NVSE).
- Python 3.11–3.14 (рекомендуется 3.12).
- Желательна видеокарта NVIDIA (Whisper и клонирование голосов); без неё работает с меньшей моделью Whisper и `silero`, `edge` или облачным TTS.
- Языковая модель: API-ключ облачного провайдера или локальный OpenAI-совместимый сервер.
- Для сборки плагина: Visual Studio 2022 (или Build Tools) с компонентом C++, CMake.

> **Нагрузка и стоимость.** Каждая реплика NPC — это один или несколько запросов к языковой модели (ответ, выбор действия, иногда слух или сводка памяти), плюс распознавание речи и синтез голоса. У облачного провайдера каждый запрос платный; локальная модель держит видеокарту занятой, пока NPC говорят. NPC, заговаривающие сами (`initiative:` в `config.yaml`, `LookAroundSeconds` в `FNVAI.ini`), добавляют запросы, даже когда вы молчите: уменьшите или отключите, чтобы сэкономить токены или GPU. Самая лёгкая конфигурация — пресет `openrouter-cheap` и меньшая модель Whisper. Локальная модель на игровом ПК делит видеокарту с игрой, а с `[AutoStart]` грузится одновременно с ней: если игра подтормаживает, возьмите модель поменьше или вынесите её на другой компьютер.
>
> **С New Vegas Co-op** ([NewVegasCoop](https://github.com/Zyrcxies/NewVegasCoop)): оба мода грузятся вместе; коопу FNVAI не нужен. Форк в [NewVegasCoop-FNAI/](NewVegasCoop-FNAI/) добавляет небольшой API только для чтения ([NVCoopApi.h](NewVegasCoop-FNAI/include/NVCoopApi.h)), через который FNVAI узнаёт, кто хост, кто в сессии и какому NPC хоста соответствует копия у друга (с официальной сборкой тоже работает, но без этого). Друзья говорят с NPC через один общий компаньон: см. *Игра с друзьями* ниже.

### Сборка плагина

Исходники xNVSE 6.4.8 кладутся в `plugin/external/xNVSE`:

```sh
git clone --depth 1 --branch 6.4.8 https://github.com/xNVSE/NVSE.git plugin/external/xNVSE
cmake -S plugin -B plugin/build -G "Visual Studio 17 2022" -A Win32 -DFNV_DIR="D:/Game/FNVEE"
cmake --build plugin/build --config Release
cmake --install plugin/build --config Release   # копирует FNVAI.dll (+ FNVAI.ini при первой установке) в Data\NVSE\Plugins, FNVAI_Camping.esp в Data
```

`FNV_DIR` — папка игры (по умолчанию `D:/Game/FNVEE`). Настройки плагина (клавиша рации, порт, радиус сканирования, кодовая страница) — в [FNVAI.ini](plugin/dist/FNVAI.ini). Для русской локализации `CodePage=1251`, для английской и западных — `1252`.

### Запуск компаньона

```sh
cd companion
python -m venv .venv                          # Python 3.11–3.14; рекомендуется 3.12
.venv\Scripts\pip install -r requirements.txt
copy config.example.yaml config.yaml
.venv\Scripts\python -m fnvai                 # --mock / --no-voice / --no-tts / --no-vision отключают части
```

[requirements.txt](companion/requirements.txt) ставит пакет из [pyproject.toml](companion/pyproject.toml) с дополнением `dev` и берёт torch/torchaudio из CUDA 12.8-индекса PyTorch (на PyPI для Windows есть только CPU-сборки). Необязательные дополнения: `edge` (голоса Edge), `qwen` (Qwen3-TTS; сначала удалите обычный `qwen-tts`), `stress` (RUAccent), `all` (все три). Ставятся так: `.venv\Scripts\pip install -e ".[all]"`.

Затем откройте http://127.0.0.1:8766, выберите пресет моделей (или задайте `models.default`) и введите API-ключ на странице провайдеров. Ключи хранятся в `keys.yaml` (не коммитится и не попадает в пресеты); подойдёт и переменная окружения, указанная в `api_key_env`. Все параметры описаны в [config.example.yaml](companion/config.example.yaml).

#### Запуск вместе с игрой

Плагин может сам запускать компаньон при старте игры, и модели грузятся, пока грузится игра. В [FNVAI.ini](plugin/dist/FNVAI.ini):

```ini
[AutoStart]
Enabled=1
Dir=E:\FalloutNV-AI\companion   ; папка с .venv и config.yaml
Args=-m fnvai                   ; или, у друга: -m fnvai relay --server host:8765 --token ...
CloseWithGame=1                 ; закрывается вместе с игрой, даже если она упала
Window=1                        ; 0 без окна (вывод в companion\fnvai.log), 1 свёрнуто, 2 видно
```

Запускается `Dir\.venv\Scripts\python.exe Args` в папке `Dir`. Ничего не запускается, если порт `Port` уже кто-то слушает (компаньон, запущенный вручную или оставленный с `CloseWithGame=0`), или если `Host` — другой компьютер. Whisper и движок озвучки грузятся от нескольких секунд до пары минут: до этого push-to-talk ничего не делает (в консоли — «FNVAI: companion is not running»), а плагин подключится сам, как только компаньон поднимется. В `FNVAI.log` видно, что запущено; токен relay туда не пишется.

### Игра с друзьями (один компаньон на несколько игр)

Модели работают в одном компаньоне («сервер»: ваш ПК или VPS); у каждого друга запущен только `fnvai relay`: он записывает его микрофон, отправляет кадр игры, когда NPC смотрят, и проигрывает голоса NPC в его игре. Друзьям не нужны видеокарта и API-ключи.

На сервере, в `config.yaml`:

```yaml
server:
  host: 0.0.0.0          # слушать сеть, а не только этот ПК
  port: 8765
  token: <python -m fnvai token>
  data_dir: ""           # на VPS без игры: папка с .esm и голосовыми .bsa игры
```

Откройте порт (TCP 8765) в файрволе/роутере. Ваша игра подключается как раньше (с 127.0.0.1 токен не нужен). Каждый друг, установив компаньон:

```sh
.venv\Scripts\python -m fnvai relay --server <адрес сервера>:8765 --token <токен>
```

и запускает игру как обычно: в FNVAI.ini остаётся `Host=127.0.0.1`, там relay (с `[AutoStart]` эту строку relay можно указать в `Args`, и он стартует вместе с игрой). Токен защищает от чужих, которые иначе могли бы заставить ваших NPC говорить и выполнять консольные команды в игре: давайте его только игрокам. С New Vegas Co-op (API форка, в сессии):

- NPC помнят в мир хоста (одна память обо всех), а загрузка сейва хоста у друга ничего не откатывает.
- NPC различают группу: знают, кто из вас стоит рядом, отвечают тому, кто говорил, не путают слова и поступки разных игроков, слышали слухи о каждом из вас и не считают, что «знакомы» с игроком, только потому что говорили с другим. Персонажей других игроков они никогда не принимают за NPC.
- Ответ NPC слышат все, кто стоит рядом с ним (`conversation.hearing_radius`): субтитры и голос у NPC в своей игре. Голос синтезируется один раз для всех.
- NPC говорит с одним игроком за раз: реплика другого игрока ждёт, пока он закончит (до минуты, потом «…занят разговором с …»). Разные NPC отвечают разным игрокам одновременно; игрок в одиночной игре никогда не ждёт.
- NPC, который только что говорил, минуту не начинает новый разговор в игре другого игрока.

- То, что NPC делает для друга, выполняется там, где это живёт. Собственные действия NPC (следовать, ждать, спать, драться, мириться) — в игре хоста, которая двигает NPC; драка — с персонажем друга там. Передача (дать, продать, заплатить, вернуть, подлечить) делится пополам: половина NPC — в игре хоста, половина друга — в его игре, ровно на то, что прошло в первой половине. Экраны торговли и репутация остаются в игре друга: их кооп синхронизирует сам.

Ограничения: спутник следует за персонажем хоста (за группой), а не за другом. Нужно, чтобы игра хоста была подключена к тому же компаньону и во всех играх стоял текущий FNVAI.dll (для драки с другом — ещё и API v2 форка коопа); иначе действия NPC для друга происходят только в его игре, и игра хоста может их отменить.

### Панель настроек

Пока компаньон запущен, на http://127.0.0.1:8766 (только с localhost, интернет не нужен) есть вкладки:

| Вкладка | Что там |
|---|---|
| **Статус** | части, используемые модели, лог и список «Первые шаги», пока всё не настроено |
| **Модели** | пресеты, **провайдеры** (адрес и ключ один раз, с кнопкой проверки), **модели по ролям** со слотами ротации и резервными |
| **Голос** | микрофон и Whisper, движок озвучки NPC и его настройки, ударения в русском |
| **Поведение** | кто слышит и отвечает, NPC заговаривают первыми, что NPC видят, память, слухи |
| **Персонажи** | запись лора каждого NPC, редактируемая по полям (комментарии в файле сохраняются), переписывание или черновик от модели `lore` (по собственным репликам NPC из игры); образец голоса и тестовая фраза; что NPC помнит о вас; что о нём знает игра |
| **Знания** | файлы библиотеки: правка, проверка, заготовки из файлов игры, применение без перезапуска |
| **Система** | язык панели, порты, очистка памяти NPC и слухов |

Панель говорит по-английски и по-русски: `web.language` в `config.yaml` (`auto` — по языку игры, иначе браузера) или переключатель EN/RU в её заголовке. Сохранение настроек (работает и `Ctrl+S`) сразу применяет что можно и перезаписывает `config.yaml`; предыдущий файл остаётся как `config.yaml.bak` (комментарии в нём не сохраняются).

### Проверка в игре

1. Запустите компаньон, затем игру, загрузите сохранение. Дождитесь в логе компаньона `speech recognition ready` и `ready` от голосового движка.
2. **Голосом:** зажмите `B` рядом с NPC, скажите, отпустите. Если под прицелом никого нет, ответит ближайший NPC, смотрящий на вас (или последний собеседник).
3. **Текстом:** откройте консоль и введите `AISay "Hello"` (консоль не принимает кириллицу — для русского используйте голос).
4. Ответы появляются в уведомлении в углу экрана и озвучиваются; `FNVAI.log` в папке игры показывает, что сделал плагин.

### Инструменты и тесты

Без игры, в `companion\tools`:

| Инструмент | Что проверяет |
|---|---|
| `fake_game.py` | связку: притворяется плагином |
| `llm_check.py` | качество диалогов; `--list` показывает модели сервера |
| `tts_check.py` | голоса NPC; `--engine` сравнивает движки |
| `action_check.py` | выбор действий |
| `lore_check.py` | библиотеку знаний по файлам игры |
| `lore_stub.py` | заготовки записей лора для NPC из файлов игры |
| `lore_draft.py` | записи, которые пишет модель `lore` по репликам NPC из игры, с `if` по стадиям квестов; `--rewrite` сверяет существующие записи с репликами (сначала `--list`, `--dry-run`; потом `git diff lore/`); правила, которые получает модель: [lore/REWRITING.md](companion/lore/REWRITING.md) |

Юнит-тесты: `.venv\Scripts\python -m pytest`.

### Структура проекта

```
plugin/              плагин xNVSE (C++): src/, dist/FNVAI.ini, CMakeLists.txt
companion/
├─ fnvai/            пакет компаньона (fnvai/web/ — панель настроек)
├─ lore/             мир, фракции, районы, биографии NPC, действия, ударения
├─ presets/          встроенные пресеты моделей (ваши — в presets/mine/)
├─ tools/            проверки и помощники для лора
├─ tests/            тесты pytest
└─ config.example.yaml
docs/                формат лора и заметки о мире игры
```

### Приватность

Микрофон пишет только пока зажата клавиша (0,3 с предзаписи в памяти). Зрение захватывает только окно игры, только в момент нажатия рации, и никогда не сохраняет кадры на диск. Ничего не покидает компьютер, если только модель в `models:` не указывает на облачный сервер или `tts.engine` — облачный сервис (`edge`, облачный `openai_compatible`, `elevenlabs`: им уходят реплики NPC; `elevenlabs` с `clone_game_voices` получает ещё и фрагменты озвучки игры). Через `fnvai relay` звук рации друга и, когда NPC смотрят, кадр его игры уходят на компьютер компаньона (без шифрования: через интернет лучше через VPN вроде Tailscale или ZeroTier). Память NPC и слухи хранятся на компьютере компаньона, в `companion/cache/fnvai.db`; очистить их можно на вкладке *Система* панели (файлы старых версий читаются один раз и остаются как `*.migrated`).

### Лицензии

Веса XTTS-v2 распространяются по Coqui Public Model License, модели Silero — по CC BY-NC-SA 4.0: обе только для некоммерческого использования. Ресурсы игры (озвучка, мастер-файлы) читаются из вашей установки и не распространяются.
