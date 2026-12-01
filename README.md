# FNVAI

AI-driven conversations with NPCs in Fallout: New Vegas.

Two parts:

- **plugin/**: a 32-bit xNVSE plugin (C++). Reads game state (the NPC, who is nearby, quest progress, equipment), sends it to the companion, shows replies and carries out NPC actions. Kept deliberately thin.
- **companion/**: a 64-bit Python process. Speech recognition, prompts and lore, the language model (any OpenAI-compatible endpoint, cloud or local), cloned NPC voices, vision and action selection.

They talk over `127.0.0.1:8765` using newline-delimited JSON.

## What it does

- **Talk by voice**: hold the push-to-talk key (default `B`), speak, release. Whisper transcribes, primed with local names.
- **Replies in the game's language**, detected from the localization.
- **Lore**: per-NPC bios, regional and world knowledge in `companion/lore/*.yaml`, keyed by ESM editor IDs; `{EditorID}` placeholders become the player's localized names. Facts can depend on quest stages (`if: VCG02.done(50)`).
- **Scenes**: NPCs within earshot hear the conversation and remember it; calling someone by name ("Труди, ...") makes them answer; a bystander who gets mentioned may join in.
- **NPCs speak first**: someone near who sees you may start a conversation: about a killing just now, a drawn gun, news about you, after a long time apart, or on first meeting (`initiative:` in config.yaml, `LookAroundSeconds` in FNVAI.ini). Answer with push-to-talk.
- **Voices** by a choice of engines (`tts.engine`): XTTS-v2 cloning the game's own voice acting, here or in xtts-api-server (Coqui Public Model License: non-commercial; opt in with `tts.accept_coqui_license`); Qwen3-TTS, livelier clones from one game line and its words (heard by Whisper), inside the companion (`pip install faster-qwen3-tts`, CUDA graphs) or through the QwenTTS Adapter; Silero (Russian stress); Microsoft Edge online voices; any OpenAI-style `/v1/audio/speech` server (OpenAI, Kokoro); ElevenLabs.
- **Vision**: the frame at push-to-talk is described by a vision model while the player speaks; exact equipment comes from the game.
- **Actions**: follow, stop, attack, open trade, give or take caps, sell or give items listed in the NPC's `goods:`. The plugin only runs a fixed whitelist of game commands.

## Building the plugin

Requires Visual Studio 2022 (or Build Tools) with the C++ workload. xNVSE 6.4.8 sources go in `plugin/external/xNVSE`:

```sh
git clone --depth 1 --branch 6.4.8 https://github.com/xNVSE/NVSE.git plugin/external/xNVSE
cmake -S plugin -B plugin/build -G "Visual Studio 17 2022" -A Win32
cmake --build plugin/build --config Release
cmake --install plugin/build --config Release   # copies FNVAI.dll (+ FNVAI.ini on first install) into FNV_DIR
```

`FNV_DIR` defaults to `D:/Game/FNVEE`; pass `-DFNV_DIR=...` to the first command to change it.

## Running the companion

```sh
cd companion
python -m venv .venv
.venv\Scripts\pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\pip install -e ".[dev]"
copy config.example.yaml config.yaml        # then set models.default: model, base_url and the API key variable
.venv\Scripts\python -m fnvai               # --mock / --no-voice / --no-tts / --no-vision to switch parts off
```

While it runs, the settings panel is at http://127.0.0.1:8766: status and log, providers (address and key once, with a check button) and models by role with rotation slots that can be off or backups, voice, conversation, characters (each NPC's lore entry edited field by field with comments kept, rewritten or drafted by the `lore` model; their voice sample and a test line; their memories of you; what the game knows of them), and the lore library (edit, check, stubs from the game, apply without a restart). It answers on localhost only; saving settings rewrites `config.yaml` (the old one stays as `config.yaml.bak`, comments are not kept).

Checks without the game (`companion\tools`): `fake_game.py` (plumbing), `llm_check.py` (dialogue quality), `tts_check.py` (NPC voices; `--engine` to compare engines), `action_check.py` (action choices). Unit tests: `.venv\Scripts\python -m pytest`.

## Trying it in game

1. Start the companion, then the game, and load a save. Wait for `speech recognition ready` and the voice engine's `ready` in the companion log.
2. **Voice:** hold `B` near an NPC, speak, release. Without anyone under the crosshair, the closest NPC facing you answers.
3. **Typed:** open the console and type `AISay "Hello"` (the game console does not accept Cyrillic; use voice for that).
4. Replies appear in the corner notification and are voiced; `FNVAI.log` in the game folder shows what the plugin did.

Voice input records only while the key is held (0.3 s in-memory pre-roll). Vision grabs only the game window, only at push-to-talk, and never writes frames to disk. Nothing leaves the machine unless a model in `models:` points at a cloud endpoint, or `tts.engine` is a cloud service (edge, a cloud `openai_compatible`, elevenlabs: they get the NPC lines; elevenlabs with `clone_game_voices` also gets clips of the game's voice acting).
