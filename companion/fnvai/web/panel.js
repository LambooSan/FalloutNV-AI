"use strict";
// FNVAI settings panel. Talks to the companion's JSON API (web.py); every string is written in place,
// English first: tr("Save", "Сохранить").

// ---- language ----
// A choice made with the EN/RU switch (kept in this browser) wins; then web.language from config.yaml
// (the server fills data-panel-lang, "" for auto without a game language); then the browser's language.
const LANG_KEY = "fnvai.lang";
const LANG = (() => {
  let chosen = null;
  try { chosen = localStorage.getItem(LANG_KEY); } catch { /* storage blocked: no override */ }
  if (chosen === "en" || chosen === "ru") return chosen;
  const configured = document.documentElement.dataset.panelLang;
  if (configured === "en" || configured === "ru") return configured;
  return (navigator.language || "").toLowerCase().startsWith("ru") ? "ru" : "en";
})();
const tr = (en, ru) => LANG === "ru" ? ru : en;
document.documentElement.lang = LANG;
document.title = tr("FNVAI — settings", "FNVAI — настройки");
if (LANG === "ru") {
  for (const el of document.querySelectorAll("[data-ru]")) el.textContent = el.dataset.ru;
  for (const el of document.querySelectorAll("[data-ru-ph]")) el.placeholder = el.dataset.ruPh;
}
for (const b of document.querySelectorAll(".lang button")) {
  b.setAttribute("aria-pressed", b.dataset.lang === LANG);
  b.onclick = () => {
    if (b.dataset.lang === LANG) return;
    try { localStorage.setItem(LANG_KEY, b.dataset.lang); } catch { /* the reload still asks the server */ }
    location.reload();
  };
}
function forgetLanguageChoice() { try { localStorage.removeItem(LANG_KEY); } catch { /* nothing kept */ } }

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

async function api(path, body, timeoutMs) {
  const headers = {"X-FNVAI-Lang": LANG};
  const options = body === undefined ? {headers} :
    {method: "POST", headers: {...headers, "Content-Type": "application/json", "X-FNVAI": "1"}, body: JSON.stringify(body)};
  if (timeoutMs) options.signal = AbortSignal.timeout(timeoutMs);
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error(tr("The companion doesn't answer (busy loading models, or closed). Try again.",
                             "Компаньон не отвечает (занят загрузкой моделей или закрыт). Попробуйте ещё раз.")); }
  const data = await response.json().catch(() => ({error: response.statusText}));
  if (!response.ok || data.error) throw new Error(data.error || response.statusText);
  return data;
}

let toastTimer;
function toast(text, bad) {
  const t = $("toast");
  t.textContent = text; t.className = bad ? "err" : ""; t.style.display = "block";
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.style.display = "none", bad ? 9000 : 3500);
}

async function busy(button, work) {
  button.disabled = true;
  try { return await work(); } catch (e) { toast(e.message, true); } finally { button.disabled = false; }
}

const pill = (state, text) => `<span class="pill"><span class="dot ${state}"></span>${esc(text)}</span>`;

// ---- clearing the cache ----
let wipeWord = tr("CLEAR", "ОЧИСТИТЬ");
async function loadCacheInfo() {
  try {
    const c = await api("/api/cache", undefined, 8000);
    wipeWord = c.word || wipeWord;
    for (const [k, n, unit] of [["memory", c.memory, "NPC"], ["rumors", c.rumors, tr("rumours", "слух.")]]) {
      $("wipe-" + k + "-n").textContent = n === null ? tr("(off)", "(выключено)") : `(${n} ${unit})`;
      $("wipe-" + k).disabled = n === null;
    }
  } catch { /* the companion is busy: counts stay as they were */ }
}
async function wipeCache() {
  const memory = $("wipe-memory").checked && !$("wipe-memory").disabled;
  const rumors = $("wipe-rumors").checked && !$("wipe-rumors").disabled;
  if (!memory && !rumors) { toast(tr("Tick what to clear", "Отметьте, что очистить"), true); return; }
  await loadCacheInfo();
  const what = [memory && tr("NPC memories ", "память NPC ") + $("wipe-memory-n").textContent,
                rumors && tr("rumours ", "слухи ") + $("wipe-rumors-n").textContent].filter(Boolean).join("\n— ");
  if (!confirm(tr(`This will be deleted for good:\n— ${what}\n\nNPCs will forget every conversation with you, and nobody will have heard anything about you. Go on?`,
                  `Будет удалено навсегда:\n— ${what}\n\nNPC забудут все разговоры с вами, и никто ничего о вас не слышал. Продолжить?`))) return;
  const typed = prompt(tr(`Last confirmation. Type ${wipeWord} to delete:`, `Последнее подтверждение. Введите ${wipeWord}, чтобы удалить:`));
  if (typed === null) return;
  if (typed.trim().toUpperCase() !== wipeWord) { toast(tr("The word didn't match: nothing deleted", "Слово не совпало — ничего не удалено"), true); return; }
  const done = await api("/api/cache/clear", {memory, rumors, confirm: typed});
  toast([done.memory !== undefined && tr(`memories of ${done.memory} NPCs`, `память ${done.memory} NPC`),
         done.rumors !== undefined && tr(`${done.rumors} rumours`, `${done.rumors} слухов`)].filter(Boolean).join(", ") + tr(": cleared", " — очищено"));
  await loadCacheInfo();
}

// ---- tabs ----
const TABS = [["status", tr("Status", "Статус")], ["models", tr("Models", "Модели")], ["voice", tr("Voice", "Голос")],
              ["behaviour", tr("NPC behaviour", "Поведение")], ["characters", tr("Characters", "Персонажи")],
              ["lore", tr("Lore", "Знания")], ["system", tr("System", "Система")]];
const SETTINGS_TABS = ["models", "voice", "behaviour", "system"];
const OLD_TABS = {talk: "behaviour"};  // links from before the tabs were regrouped
function showTab(id) {
  for (const b of $("tabs").querySelectorAll("button")) b.setAttribute("aria-selected", b.dataset.id === id);
  for (const s of document.querySelectorAll("section[data-tab]")) s.hidden = s.dataset.tab !== id;
  $("savebar").hidden = !SETTINGS_TABS.includes(id);
  history.replaceState(null, "", "#" + id);
  if (id === "lore" && !loreLoaded) loadLore();
  if (id === "system") loadCacheInfo();
  if (id === "characters" && !ch.roster && !ch.loading) ch.loading = loadRoster().finally(() => { ch.loading = null; });
  if (id === "characters" && ch.id) history.replaceState(null, "", `#characters/${encodeURIComponent(ch.id)}/${ch.pane}`);
}
for (const [id, label] of TABS) {
  const b = document.createElement("button");
  b.role = "tab"; b.dataset.id = id; b.textContent = label; b.onclick = () => showTab(id);
  $("tabs").append(b);
}

// ---- status ----
const STATE = {ready: tr("running", "работает"), wait: tr("waiting", "ожидание"), error: tr("error", "ошибка"), off: tr("off", "выключено")};
let lastStatus = null;
// One request at a time: while the companion is frozen (loading Whisper holds the whole process),
// piling up requests only gets them refused.
async function pollStatus() {
  const ok = await refreshStatus();
  if (ok && !config) loadConfig();
  if (ok && loreLoaded === "failed") loadLore();
  setTimeout(pollStatus, ok ? 3000 : 5000);
}
async function refreshStatus() {
  let s;
  try { s = await api("/api/status", undefined, 8000); }
  catch { $("pills").innerHTML = pill("error", tr("The companion doesn't answer: loading or closed", "Компаньон не отвечает: занят загрузкой или закрыт")); return false; }
  lastStatus = s;
  $("pills").innerHTML = pill("ready", tr("Companion", "Компаньон")) +
    pill(s.game.connected ? "ready" : "off", s.game.connected ? tr("Game connected", "Игра подключена") + ` · ${s.game.language}` : tr("Game not connected", "Игра не подключена"));
  const parts = [[tr("Voice input", "Голосовой ввод"), s.voice], [tr("NPC voices", "Озвучка NPC"), s.tts],
                 [tr("Vision", "Зрение"), s.vision], [tr("Actions", "Действия"), s.actions]];
  $("parts").innerHTML = parts.map(([name, p]) =>
    `<tr><td><span class="pill" style="border:0;padding:0"><span class="dot ${p.state}"></span>${name}</span></td>` +
    `<td>${STATE[p.state] || p.state}${p.detail ? `<br><span class="muted">${esc(p.detail)}</span>` : ""}</td></tr>`).join("") +
    `<tr><td>${tr("Game", "Игра")}</td><td>${s.game.connected ? `${tr("plugin", "плагин")} v${esc(s.game.plugin_version)}<br><span class="muted">${esc(s.game.data_dir)}</span>`
                                                               : tr("waiting for it to connect", "ждём подключения")}</td></tr>`;
  $("models").innerHTML = `<tr><th>${tr("Role", "Роль")}</th><th>${tr("Model", "Модель")}</th><th>${tr("Server", "Сервер")}</th></tr>` + s.models.map((m) =>
    `<tr><td>${esc(ROLE_NAMES[m.role] || m.role)}</td><td>${esc(m.model || m.provider)}</td><td class="muted">${esc(m.provider)}${m.base_url ? " · " + esc(m.base_url) : ""}</td></tr>`).join("");
  const log = $("log"), atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  log.innerHTML = s.log.map((l) => {
    const cls = / (ERROR|CRITICAL) /.test(l) ? "e" : / WARNING /.test(l) ? "w" : "";
    return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
  }).join("\n");
  if (atBottom) log.scrollTop = log.scrollHeight;
  const h = Math.floor(s.uptime / 3600), m = Math.floor(s.uptime / 60) % 60;
  $("uptime").textContent = tr(`up ${h ? h + " h " : ""}${m} min`, `работает ${h ? h + " ч " : ""}${m} мин`);
  renderSteps();
  return true;
}

// First steps: shown on the status page until everything needed for a conversation is in place.
// Judged by the saved config, not by edits still waiting for "Save".
function renderSteps() {
  const s = lastStatus;
  if (!s || !savedJSON) return;
  const saved = JSON.parse(savedJSON), base = saved.models.default || {};
  const provider = saved.providers[base.provider] || null;
  const keyName = provider && provider.api_key_env;
  const ready = (p) => p.state === "ready" || p.state === "off";
  const steps = [
    {done: Boolean(saved.model_preset || base.model || base.provider === "mock"),
     text: tr("Pick a model preset, or a provider and model for the Default role.", "Выберите пресет моделей или провайдера и модель для роли «Основная»."),
     go: ["models", tr("Models", "Модели")]},
    {done: !keyName || ["saved", "env"].includes(keyStatus[keyName]),
     text: provider ? tr(`Enter the API key for ${provider.name}.`, `Введите API-ключ для «${provider.name}».`) : tr("Enter the API key.", "Введите API-ключ."),
     go: ["models", tr("Providers", "Провайдеры"), base.provider]},
    {done: s.game.connected,
     text: tr("Start the game with the FNVAI plugin and load a save.", "Запустите игру с плагином FNVAI и загрузите сохранение.")},
    {done: ready(s.voice) && ready(s.tts),
     text: tr("Wait for speech recognition and NPC voices to load (see Parts below).", "Дождитесь загрузки распознавания речи и озвучки NPC (см. «Части» ниже)."),
     go: s.voice.state === "error" || s.tts.state === "error" ? ["voice", tr("Voice", "Голос")] : null},
  ];
  const left = steps.filter((x) => !x.done).length;
  $("steps-box").hidden = !left;
  if (!left) return;
  $("steps-left").textContent = tr(`${left} left`, `осталось: ${left}`);
  $("steps").innerHTML = steps.map((x, i) => `<li class="${x.done ? "done" : ""}"><span class="n">${x.done ? "✓" : i + 1}</span>` +
    `<span class="what">${esc(x.text)}</span>${!x.done && x.go ? `<button class="b s" data-step="${i}">${esc(x.go[1])} →</button>` : ""}</li>`).join("");
  $("steps").onclick = (ev) => {
    const b = ev.target.closest("button[data-step]");
    if (!b) return;
    const [tab, , providerId] = steps[Number(b.dataset.step)].go;
    if (providerId) { openProvider = providerId; renderSettings(); }
    showTab(tab);
    if (providerId) document.querySelector(`[data-provider="${CSS.escape(providerId)}"]`)?.scrollIntoView({block: "center"});
  };
}

// ---- settings forms ----
const ROLE_NAMES = {default: tr("Default", "Основная"), dialogue: tr("Characters and replies", "Персонажи и реплики"),
                    actions: tr("Actions", "Действия"), lore: tr("World knowledge", "Знания о мире"), vision: tr("Vision", "Зрение")};
const ROLE_ABOUT = {
  default: tr("Every role uses it unless it sets its own.", "Её берут все роли, если не задано своё."),
  dialogue: tr("Writes NPC lines.", "Пишет реплики NPC."),
  actions: tr("Decides what an NPC does after a line. A small fast model is enough.", "Решает, что NPC делает после реплики. Хватит маленькой быстрой модели."),
  lore: tr("Writes and rewrites NPC bios on the Characters tab.", "Пишет и переписывает биографии NPC на вкладке «Персонажи»."),
  vision: tr("Looks at a frame of the game. Must accept images.", "Смотрит на кадр игры. Должна принимать изображения."),
};
const EFFORT = [["", tr("don't send", "не отправлять")], ["none", tr("none — no reasoning", "none — без рассуждений")], ["low", "low"], ["medium", "medium"], ["high", "high"]];
const LOCAL_URL = "http://localhost:11434/v1";
const CUDA = ["cuda", tr("cuda — graphics card", "cuda — видеокарта")];
const WHISPER_HINT = tr("if voice input is off; otherwise its Whisper is used", "если голос игрока выключен; иначе берётся его Whisper");
const MODEL_FIELDS = [
  {k: "provider", label: tr("Provider", "Провайдер"), provider: true, rerender: true},
  {k: "model", label: tr("Model", "Модель"), models: true},
  {k: "temperature", label: tr("Temperature", "Температура"), num: true, step: 0.05},
  {k: "max_tokens", label: tr("Max tokens", "Макс. токенов"), num: true},
  {k: "timeout_seconds", label: tr("Timeout, s", "Таймаут, с"), num: true},
  {k: "reasoning_effort", label: tr("Reasoning", "Рассуждения"), options: EFFORT},
];
const SECTIONS = {
  voice: [
    {path: "voice", title: tr("Your voice", "Голос игрока"), about: tr("Push-to-talk, recognised by faster-whisper.", "Push-to-talk, распознавание faster-whisper."), fields: [
      {k: "enabled", label: tr("On", "Включено"), bool: true},
      {k: "input_device", label: tr("Microphone", "Микрофон"), hint: tr("empty = system default, or part of its name", "пусто — системный, иначе часть названия")},
      {k: "stt_model", label: tr("Whisper model", "Модель Whisper"), options: ["tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"].map((v) => [v, v])},
      {k: "stt_device", label: tr("Device", "Устройство"), options: [CUDA, ["cpu", "cpu"]]},
      {k: "stt_compute_type", label: tr("Precision", "Точность"), options: [["int8_float16", "int8_float16 (cuda)"], ["float16", "float16 (cuda)"], ["int8", "int8 (cpu)"]]},
      {k: "loud_db", label: tr("Shout: louder than usual by, dB", "Крик: громче обычного на, дБ"), num: true, step: 1,
        hint: tr("NPCs hear a shout or a whisper only when a line is this much louder or quieter than your usual level; 0 = they never hear how loud",
                 "NPC слышат крик и шёпот, только если фраза настолько громче или тише вашей обычной; 0 — громкость не слышат")},
    ]},
    {path: "tts", title: tr("NPC voices", "Озвучка NPC"), about: tr("Which engine speaks for NPCs and where the voice plays.", "Какая служба говорит за NPC и где звучит голос."), fields: [
      {k: "enabled", label: tr("On", "Включено"), bool: true},
      {k: "engine", label: tr("Engine", "Служба"), rerender: true, options: [
        ["xtts", "XTTS-v2"], ["xtts_server", tr("XTTS-v2, server", "XTTS-v2, сервер")], ["qwen", "Qwen3-TTS"], ["qwen_server", tr("Qwen3-TTS, adapter", "Qwen3-TTS, адаптер")],
        ["silero", "Silero"], ["edge", "Microsoft Edge"], ["openai_compatible", tr("OpenAI-compatible", "OpenAI-совместимый")], ["elevenlabs", "ElevenLabs"]],
        hint: tr("details in the box below", "подробности — в блоке ниже")},
      {k: "output", label: tr("Plays", "Где звучит"), options: [["game", tr("in the game, from the NPC", "в игре, от NPC")], ["companion", tr("through this PC's speakers", "в колонках компьютера")]]},
      {k: "output_device", label: tr("Output device", "Устройство вывода"), hint: tr("only for \"through this PC's speakers\"", "только для «в колонках»")},
      {k: "volume", label: tr("Volume", "Громкость"), num: true, step: 0.1},
    ]},
    {path: "tts", when: "xtts", title: "XTTS-v2", about: tr("Clones every NPC's voice from the game's voice acting. ~2 GB of VRAM. The weights are under the Coqui Public Model License: non-commercial use only.",
                                                         "Клонирует голос каждого NPC из озвучки игры. ~2 ГБ видеопамяти. Веса — Coqui Public Model License, только некоммерческое использование."), fields: [
      {k: "accept_coqui_license", label: tr("I accept the CPML license", "Принимаю лицензию CPML"), bool: true},
      {k: "device", label: tr("Device", "Устройство"), options: [CUDA, ["cpu", "cpu"]]},
      {k: "temperature", label: tr("Expressiveness", "Выразительность"), num: true, step: 0.05, hint: tr("lower = steadier, higher = livelier and more glitches", "ниже — ровнее, выше — живее и больше сбоев")},
    ]},
    {path: "tts.xtts_server", when: "xtts_server", title: tr("XTTS server", "Сервер XTTS"), about: tr("xtts-api-server. Voice samples are passed as file paths: the server must see this PC's disk.",
                                                                                                    "xtts-api-server. Образцы голоса передаются путём к файлу: сервер должен видеть диск этого ПК."), fields: [
      {k: "base_url", label: tr("Address", "Адрес"), def: "http://localhost:8020"},
      {k: "timeout_seconds", label: tr("Timeout, s", "Таймаут, с"), num: true, def: 60},
    ]},
    {path: "tts.qwen", when: "qwen", title: "Qwen3-TTS", about: tr("Livelier than XTTS, inside the companion. Needs faster-qwen3-tts (pip install -e \".[qwen]\"), or plain qwen-tts, about five times slower. The model downloads from Hugging Face on first start: 1.7B is better (~6 GB of VRAM), 0.6B is lighter. A voice is cloned from one game line and its words, which Whisper hears once per voice type. Apache-2.0.",
                                                                "Живее XTTS, прямо в компаньоне. Нужен пакет faster-qwen3-tts (pip install -e \".[qwen]\") — или обычный qwen-tts, он медленнее раз в пять. Модель скачается с Hugging Face при первом запуске: 1.7B — лучше (~6 ГБ видеопамяти), 0.6B — легче. Голос клонируется по одной реплике игры и её словам — слова распознаёт Whisper один раз на тип голоса. Лицензия Apache-2.0."), fields: [
      {k: "model", label: tr("Model", "Модель"), options: [["Qwen/Qwen3-TTS-12Hz-1.7B-Base", tr("1.7B Base — better", "1.7B Base — лучше")], ["Qwen/Qwen3-TTS-12Hz-0.6B-Base", tr("0.6B Base — lighter", "0.6B Base — легче")]], def: "Qwen/Qwen3-TTS-12Hz-1.7B-Base"},
      {k: "device", label: tr("Device", "Устройство"), options: [CUDA, ["cpu", tr("cpu — slow", "cpu — медленно")]], def: "cuda"},
      {k: "backend", label: tr("Backend", "Движок"), options: [["auto", tr("auto", "авто")], ["faster", "faster-qwen3-tts (CUDA graphs)"], ["plain", "qwen-tts"]], def: "auto",
        hint: tr("faster-qwen3-tts is about 5x faster", "faster-qwen3-tts примерно в 5 раз быстрее")},
      {k: "temperature", label: tr("Voice variation", "Разброс голоса"), num: true, step: 0.05, def: 0.7,
        hint: tr("lower = steadier voice from line to line, higher = livelier intonation; the model's own default is 0.9",
                 "ниже — голос стабильнее от реплики к реплике, выше — живее интонации; у модели по умолчанию 0.9")},
      {k: "whisper_model", label: tr("Whisper for sample words", "Whisper для слов образцов"), def: "small", hint: WHISPER_HINT},
      {k: "whisper_device", label: tr("Whisper device", "Устройство Whisper"), options: [["cpu", "cpu"], CUDA], def: "cpu"},
    ]},
    {path: "tts.qwen_server", when: "qwen_server", title: "Qwen3-TTS (QwenTTS Adapter)", about: tr("Livelier than XTTS. Needs a running QwenTTS Adapter with a base model (not voicedesign); pick CUDA there for speed. A voice is cloned from one game line and its words, which Whisper hears once per voice type. Voices show up in the adapter as fnv_<type>.",
                                                                                                  "Живее XTTS. Нужен запущенный QwenTTS Adapter с базовой (base) моделью, не voicedesign; для скорости выберите в нём CUDA. Голос клонируется по одной реплике игры и её словам — слова распознаёт Whisper один раз на тип голоса. Голоса появятся в адаптере как fnv_<тип>."), fields: [
      {k: "base_url", label: tr("Adapter address", "Адрес адаптера"), def: "http://127.0.0.1:7861"},
      {k: "timeout_seconds", label: tr("Timeout, s", "Таймаут, с"), num: true, def: 120},
      {k: "whisper_model", label: tr("Whisper for sample words", "Whisper для слов образцов"), def: "small", hint: WHISPER_HINT},
      {k: "whisper_device", label: tr("Whisper device", "Устройство Whisper"), options: [["cpu", "cpu"], CUDA], def: "cpu"},
    ]},
    {path: "tts", when: "silero", title: "Silero", about: tr("Places Russian stress and «ё» by itself. Voices: aidar, eugene, baya, kseniya, xenia. CC BY-NC-SA: non-commercial use. The ~100 MB model downloads on first start.",
                                                            "Сама ставит ударения и «ё». Голоса: aidar, eugene, baya, kseniya, xenia. Лицензия CC BY-NC-SA — некоммерческое использование. Модель ~100 МБ скачается при первом запуске."), fields: [
      {k: "device", label: tr("Device", "Устройство"), options: [["cpu", tr("cpu — enough", "cpu — хватает")], CUDA]},
    ]},
    {path: "tts.edge", when: "edge", title: "Microsoft Edge", about: tr("Needs the internet and edge-tts (pip install -e \".[edge]\"). Few voices per language.",
                                                                       "Нужен интернет и пакет edge-tts (pip install -e \".[edge]\"). По-русски три голоса: Дмитрий, Светлана, Дарья."), fields: [
      {k: "vary", label: tr("Own pitch and pace for every voice type", "Свой тембр и темп для каждого типа голоса"), bool: true, def: true},
    ]},
    {path: "tts.openai_compatible", when: "openai_compatible", title: tr("OpenAI-compatible server", "OpenAI-совместимый сервер"), about: tr("OpenAI, Kokoro-FastAPI (http://localhost:8880/v1, model kokoro), openedai-speech, LocalAI.",
                                                                                                                                         "OpenAI, Kokoro-FastAPI (http://localhost:8880/v1, модель kokoro), openedai-speech, LocalAI."), fields: [
      {k: "base_url", label: tr("Address", "Адрес"), def: "https://api.openai.com/v1"},
      {k: "api_key_env", label: tr("Key variable", "Переменная с ключом"), def: "OPENAI_API_KEY", hint: tr("empty for a local server", "пусто для локального сервера")},
      {k: "model", label: tr("Model", "Модель"), def: "gpt-4o-mini-tts"},
      {k: "speed", label: tr("Speed", "Скорость"), num: true, step: 0.05, def: 1},
      {k: "instructions", label: tr("How to speak", "Как говорить"), hint: tr("gpt-4o-mini-tts only", "только gpt-4o-mini-tts")},
    ]},
    {path: "tts.openai_compatible.voices", when: "openai_compatible", title: tr("Server voices", "Голоса сервера"), about: tr("Every game voice type gets one voice from the list, always the same one.",
                                                                                                                         "Каждый тип голоса из игры получает один голос из списка — всегда один и тот же."), fields: [
      {k: "male", label: tr("Male", "Мужские"), list: true, def: ["onyx", "echo", "ash"]},
      {k: "female", label: tr("Female", "Женские"), list: true, def: ["nova", "shimmer", "coral"]},
    ]},
    {path: "tts.elevenlabs", when: "elevenlabs", title: "ElevenLabs", fields: [
      {k: "api_key_env", label: tr("Key variable", "Переменная с ключом"), def: "ELEVENLABS_API_KEY"},
      {k: "model", label: tr("Model", "Модель"), def: "eleven_multilingual_v2"},
      {k: "clone_game_voices", label: tr("Clone the game's voices", "Клонировать голоса игры"), bool: true, hint: tr("paid plan; the game's lines are uploaded to ElevenLabs", "платный тариф; реплики игры загружаются в ElevenLabs")},
    ]},
    {path: "tts.elevenlabs.voices", when: "elevenlabs", title: tr("ElevenLabs voices", "Голоса ElevenLabs"), about: tr("Voice IDs from your library, when not cloning.", "ID голосов из вашей библиотеки, если не клонировать."), fields: [
      {k: "male", label: tr("Male (IDs, comma-separated)", "Мужские (ID через запятую)"), list: true},
      {k: "female", label: tr("Female (IDs, comma-separated)", "Женские (ID через запятую)"), list: true},
    ]},
    {path: "tts", title: tr("Russian stress", "Ударения в русском"), about: tr("Stress marks before synthesis (водЫ, not вОды), from lore/stress.txt and, optionally, RUAccent.",
                                                                              "Ударения перед синтезом (водЫ, а не вОды): из lore/stress.txt и, по желанию, RUAccent."), fields: [
      {k: "stress", label: tr("How marks are written", "Как записывать ударение"), options: [["auto", tr("auto — as the engine reads them", "авто — как читает служба")],
        ["acute", "acute (´)"], ["plus", "plus (+)"], ["upper", tr("upper case", "заглавная буква")], ["none", tr("none", "не ставить")]]},
      {k: "stress_model", label: tr("RUAccent on every word", "RUAccent на каждое слово"), bool: true,
        hint: tr("pip install -e \".[stress]\"; Qwen3-TTS may hear marks everywhere as noise", "pip install -e \".[stress]\"; Qwen3-TTS может читать метки на каждом слове как шум")},
    ]},
  ],
  behaviour: [
    {path: "conversation", title: tr("Who takes part", "Кто участвует"), fields: [
      {k: "hearing_radius", label: tr("Hear you if they see you", "Слышат, если видят игрока"), num: true},
      {k: "close_radius", label: tr("Hear you even through a wall", "Слышат даже через стену"), num: true},
      {k: "talk_radius", label: tr("Closest NPC answers within", "Отвечает ближайший в"), num: true, hint: tr("when nobody is under the crosshair", "когда никого нет под прицелом")},
      {k: "keep_partner_seconds", label: tr("Keep the partner, s", "Помнить собеседника, с"), num: true},
      {k: "npc_exchanges", label: tr("Lines NPCs trade among themselves", "Реплик NPC между собой"), num: true, hint: tr("after answering you", "после ответа вам")},
      {k: "interjections", label: tr("Mentioned NPCs join in", "Упомянутые NPC вмешиваются"), bool: true},
    ]},
    {path: "", title: tr("Replies and actions", "Ответы и действия"), fields: [
      {k: "language", label: tr("Reply language", "Язык ответов"), hint: tr("auto = the game's language; or ru, en, de…", "auto — по языку игры; или ru, en, de…")},
      {k: "history_turns", label: tr("Lines kept with each NPC", "Помнить реплик с каждым NPC"), num: true},
      {k: "actions_enabled", label: tr("NPCs act after their lines", "NPC действуют после реплик"), bool: true},
    ]},
    {path: "initiative", title: tr("NPCs speak first", "NPC заговаривают первыми"), about: tr("A killing nearby, a drawn gun, news about you, a long time apart, a first meeting. The model may still stay quiet.",
                                                                                            "Повод: убийство рядом, оружие в руках, слух об игроке, давно не виделись, первая встреча. Модель может и промолчать."), fields: [
      {k: "enabled", label: tr("On", "Включено"), bool: true},
      {k: "radius", label: tr("Speak up closer than", "Заговаривают ближе, чем"), num: true},
      {k: "cooldown_seconds", label: tr("Pause between any two, s", "Пауза между любыми, с"), num: true},
      {k: "npc_cooldown_minutes", label: tr("Same NPC at most every, min", "Один NPC не чаще, мин"), num: true},
      {k: "quiet_seconds", label: tr("Quiet after a conversation, s", "Тишина после разговора, с"), num: true},
      {k: "return_hours", label: tr("\"Long time no see\" after, h", "«Давно не виделись» через, ч"), num: true, hint: tr("in-game", "игровых")},
      {k: "strangers", label: tr("Nameless NPCs greet you too", "Здороваются и безымянные"), bool: true, hint: tr("otherwise only NPCs with a lore bio", "иначе только NPC с биографией в lore")},
    ]},
    {path: "vision", title: tr("What NPCs see", "Что NPC видят"), about: tr("A frame of the game window at push-to-talk, described by the Vision model. Never saved to disk.",
                                                                           "Кадр окна игры по нажатию push-to-talk, его описывает модель «Зрение». Никуда не сохраняется."), fields: [
      {k: "enabled", label: tr("On", "Включено"), bool: true},
      {k: "max_width", label: tr("Frame width, px", "Ширина кадра, px"), num: true},
      {k: "wait_seconds", label: tr("Wait for the description, s", "Ждать описание, с"), num: true, step: 0.5},
      {k: "timeout_seconds", label: tr("Model timeout, s", "Таймаут модели, с"), num: true},
    ]},
    {path: "game_lines", title: tr("NPCs' own lines from the game", "Реплики NPC из игры"),
     about: tr("Read from the game's files: quoted in each NPC's prompt so they keep their voice and say what the game would at this point of their story. Each adds a few dozen tokens; 0 = off.",
               "Берутся из файлов игры и цитируются в промпте NPC: чтобы он говорил своим голосом и то, что сказал бы по сюжету в этот момент. Каждая — несколько десятков токенов; 0 = выкл."), fields: [
      {k: "style", label: tr("How they talk", "Манера речи"), num: true},
      {k: "now", label: tr("Where their story stands", "Сейчас по сюжету"), num: true},
      {k: "about", label: tr("On what you said", "По теме реплики"), num: true},
    ]},
    {path: "memory", title: tr("NPC memory", "Память NPC"), about: tr("Kept in cache/fnvai.db, per player character (in co-op: the host's). Loading a save forgets what came after it.",
                                                                     "Хранится в cache/fnvai.db, отдельно для каждого персонажа (в коопе — хоста). Загрузка сейва забывает то, что было после него."), fields: [
      {k: "keep", label: tr("Remember across restarts", "Помнить между перезапусками"), bool: true},
      {k: "summarize", label: tr("Boil old lines down to a gist", "Сжимать старое в суть"), bool: true},
      {k: "max_gists", label: tr("Gists per NPC", "Записей сути на NPC"), num: true},
    ]},
    {path: "rumors", title: tr("Rumours", "Слухи"), about: tr("In-game time: waiting and sleeping spread word too.", "Время игровое: ожидание и сон тоже разносят вести."), fields: [
      {k: "enabled", label: tr("Word gets around", "Вести расходятся"), bool: true},
      {k: "spread_hours", label: tr("Reaches their people in, h", "Доходят до своих за, ч"), num: true},
      {k: "private_spread_hours", label: tr("A private talk: in, h", "Разговор с глазу на глаз — за, ч"), num: true,
        hint: tr("nobody overheard it: only the NPC's own people learn of it, from them", "его не подслушать: узнают только люди самого NPC, с его слов")},
      {k: "forget_days", label: tr("Forgotten after, days", "Забываются через, дней"), num: true},
      {k: "max_known", label: tr("Rumours in a conversation", "Слухов в разговоре"), num: true},
      {k: "deed_kills", label: tr("A fight this deadly…", "Бой с таким числом убитых…"), num: true},
      {k: "deed_hours", label: tr("…is known everywhere in, h", "…знает всё Мохаве через, ч"), num: true},
      {k: "max_kept", label: tr("Rumours kept per player", "Хранить слухов на игрока"), num: true,
        hint: tr("the newest; older ones are forgotten for good", "самые новые; более старые забываются насовсем")},
    ]},
  ],
  system: [
    {path: "web", title: tr("This panel", "Эта панель"), fields: [
      {k: "language", label: tr("Panel language", "Язык панели"), options: [["auto", tr("auto — the game's, else the browser's", "авто — как в игре, иначе как в браузере")], ["en", "English"], ["ru", "Русский"]],
        hint: tr("the EN/RU switch at the top overrides it in this browser", "переключатель EN/RU вверху меняет его в этом браузере")},
      {k: "enabled", label: tr("On", "Включена"), bool: true}, {k: "port", label: tr("Port", "Порт"), num: true},
      {k: "open_browser", label: tr("Open when the companion starts", "Открывать при запуске"), bool: true},
    ]},
    {path: "server", title: tr("Link to the game", "Связь с игрой"), about: tr("The port must match Port in Data\\NVSE\\Plugins\\FNVAI.ini.", "Порт должен совпадать с Port в Data\\NVSE\\Plugins\\FNVAI.ini."), fields: [
      {k: "host", label: tr("Address", "Адрес"), hint: tr("127.0.0.1: this PC's game only; 0.0.0.0: friends' games too (through fnvai relay)",
                                                          "127.0.0.1: только игра на этом ПК; 0.0.0.0: и игры друзей (через fnvai relay)")},
      {k: "port", label: tr("Port", "Порт"), num: true},
      {k: "token", label: tr("Session token", "Токен сессии"), hint: tr("friends' relays must give it; required unless the address is 127.0.0.1 (needs a restart)",
                                                                        "его передают relay друзей; обязателен, если адрес не 127.0.0.1 (нужен перезапуск)")},
      {k: "data_dir", label: tr("Game Data folder", "Папка Data игры"), hint: tr("only for a server no game on this PC connects to (a VPS): voices and names are read from it",
                                                                                 "только для сервера, к которому не подключается игра с этого ПК (VPS): голоса и имена берутся оттуда")},
    ]},
  ],
};

let config = null, savedJSON = "";
const get = (path) => path.split(".").filter(Boolean).reduce((o, k) => (o[k] ??= {}), config);
const configDirty = () => config !== null && savedJSON !== "" && JSON.stringify(config) !== savedJSON;
function updateDirty() { $("config-dirty").hidden = !configDirty(); }

const MOCK_NAME = tr("mock — no model", "mock — без модели");
function providerName(id) {
  return id === "mock" ? MOCK_NAME : config.providers[id]?.name || id || "—";
}

// A model's provider select: every provider; the default model may also run without one (mock),
// a role or a rotation slot may keep the provider of the model it belongs to.
function providerField(obj, f, placeholder) {
  const opts = Object.entries(config.providers).map(([id, p]) => [id, p.name]);
  if (placeholder === undefined) opts.push(["mock", MOCK_NAME]);
  else opts.unshift(["", placeholder]);
  const current = obj.provider || "";
  return `<label class="f">${esc(f.label)}<select>${opts.map(([v, t]) =>
    `<option value="${esc(v)}" ${current === v ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>` +
    `<span class="hint">${tr("address and key: under Providers above", "адрес и ключ — в «Провайдерах» выше")}</span></label>`;
}

function field(obj, f, placeholder) {
  if (f.provider) return providerField(obj, f, placeholder);
  const id = "f" + Math.random().toString(36).slice(2);
  let value = obj[f.k] ?? f.def;
  if (f.list && Array.isArray(value)) value = value.join(", ");
  const hint = f.hint ? `<span class="hint">${esc(f.hint)}</span>` : "";
  if (f.bool) return `<label class="c"><input type="checkbox" id="${id}" ${value ? "checked" : ""}>${esc(f.label)}</label>`;
  let input;
  if (f.options) {
    const opts = placeholder !== undefined ? [["", tr(`same as Default (${placeholder || "—"})`, `как у основной (${placeholder || "—"})`)], ...f.options] : f.options;
    input = `<select id="${id}">${opts.map(([v, t]) => `<option value="${esc(v)}" ${String(value ?? "") === v ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
  } else {
    input = `<input type="${f.num ? "number" : "text"}" id="${id}" ${f.step ? `step="${f.step}"` : ""} value="${esc(value ?? "")}"` +
      `${placeholder !== undefined ? ` placeholder="${esc(placeholder)}"` : ""}${f.models ? ` autocomplete="off"` : ""}>`;
    if (f.models) input = `<span class="combo">${input}<span class="combo-list" hidden></span></span>`;
  }
  return `<label class="f">${esc(f.label)}${input}${hint}</label>`;
}

// onEdit: called on every change; model: {url: () => base_url, role} for the model suggestions.
function bind(container, obj, fields, onEdit, model) {
  const inputs = container.querySelectorAll("input, select");
  fields.forEach((f, i) => {
    const el = inputs[i];
    if (f.provider) {
      el.addEventListener("change", () => {
        if (el.value) obj.provider = el.value; else delete obj.provider;
        onEdit?.();
        renderSettings();
      });
      return;
    }
    el.addEventListener(f.bool ? "change" : "input", () => {
      if (f.bool) obj[f.k] = el.checked;
      else if (f.list) obj[f.k] = el.value.split(",").map((v) => v.trim()).filter(Boolean);
      else if (f.num) el.value === "" ? delete obj[f.k] : obj[f.k] = Number(el.value);
      else obj[f.k] = el.value;
      onEdit?.();
      updateDirty();
    });
    if (f.rerender) el.addEventListener("change", renderSettings);
    if (f.models) modelList(el, () => suggestModels(model.url(), model.role));
  });
}

const modelCache = {};  // base_url -> [{id, image}]
// Embedding and reranking models are listed by servers too, but they can't chat.
const NOT_CHAT = /embed|(^|[\/:_-])bge|rerank|(^|[\/])e5-|minilm/i;

// [{id, note}] for a role on a provider: what the presets use there first, then what the server has.
async function suggestModels(url, role) {
  url = (url || "").replace(/\/+$/, "");
  const picks = [];
  for (const p of presetList)
    for (const e of p.picks[role === "default" ? "dialogue" : role] || [])
      if (e.base_url === url && e.model && !picks.includes(e.model)) picks.push(e.model);
  let live = [];
  try { live = modelCache[url] ??= (await api("/api/models?base_url=" + encodeURIComponent(url))).models; }
  catch { /* server offline or no key yet: the recommended ones and free text still work */ }
  const ids = new Set(live.map((m) => m.id));
  const recommended = picks.filter((id) => !live.length || ids.has(id));
  const rest = live.filter((m) => !recommended.includes(m.id) && !NOT_CHAT.test(m.id) &&
                                  (role !== "vision" || m.image !== false));
  return [...recommended.map((id) => ({id, note: tr("★ recommended", "★ рекомендовано")})),
          ...rest.map((m) => ({id: m.id, note: m.image ? tr("sees images", "видит картинки") : ""}))];
}

// A model field's drop-down in the panel's own look: opens on focus, narrows as you type, arrows and
// Enter pick, Escape closes. Any name can still be typed in.
function modelList(input, load) {
  const list = input.parentElement.querySelector(".combo-list");
  let items = [], shown = [], active = -1, typed = false;
  const close = () => { list.hidden = true; active = -1; };
  const render = () => {
    const q = input.value.trim().toLowerCase();
    shown = typed && q ? items.filter((m) => m.id.toLowerCase().includes(q)) : items;
    list.innerHTML = shown.length ? shown.map((m, i) =>
      `<div class="combo-item${i === active ? " on" : ""}${m.id === input.value ? " cur" : ""}" data-i="${i}">` +
      `${esc(m.id)}${m.note ? `<span>${esc(m.note)}</span>` : ""}</div>`).join("")
      : `<div class="combo-empty">${items.length ? tr("no matches — you can type your own", "нет совпадений — можно вписать своё")
                                                 : tr("the server gave no list — type the model", "сервер не дал список — впишите модель")}</div>`;
    list.hidden = false;
    list.querySelector(".on")?.scrollIntoView({block: "nearest"});
  };
  const open = async () => {
    typed = false;
    active = -1;
    list.innerHTML = `<div class="combo-empty">${tr("loading the list…", "загружаю список…")}</div>`;
    list.hidden = false;
    items = await load();
    if (document.activeElement === input) render(); else close();
  };
  const pick = (m) => { input.value = m.id; input.dispatchEvent(new Event("input")); close(); };
  input.addEventListener("focus", open);
  input.addEventListener("click", () => { if (list.hidden) open(); });
  input.addEventListener("blur", close);
  input.addEventListener("input", () => { if (list.hidden) return; typed = true; active = -1; render(); });
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") return close();
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      if (list.hidden) return open();
      if (!shown.length) return;
      active = (active + (ev.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length;
      render();
    } else if (ev.key === "Enter" && !list.hidden && shown[active]) {
      ev.preventDefault();
      pick(shown[active]);
    }
  });
  list.addEventListener("mousedown", (ev) => {  // keeps the focus in the input
    ev.preventDefault();
    const item = ev.target.closest("[data-i]");
    if (item) pick(shown[Number(item.dataset.i)]);
  });
  list.addEventListener("click", (ev) => ev.preventDefault());  // the label around would click the input again
}

function box(title, about, inner) {
  return `<div class="box"><div class="head"><h2>${esc(title)}</h2>${about ? `<span class="muted">${esc(about)}</span>` : ""}</div><div class="body grid">${inner}</div></div>`;
}

// ---- models: presets, keys, rotation ----
let presetList = [], keyStatus = {}, basedOn = "";
const ROTATION_FIELDS = [
  {k: "provider", label: tr("Provider", "Провайдер"), provider: true},
  {k: "model", label: tr("Model", "Модель"), models: true},
  {k: "temperature", label: tr("Temperature", "Температура"), num: true, step: 0.05},
  {k: "reasoning_effort", label: tr("Reasoning", "Рассуждения"), options: EFFORT},
  {k: "enabled", label: tr("On", "Включена"), bool: true, def: true},
  {k: "backup", label: tr("Backup only", "Только запасная"), bool: true},
];
const urlOf = (providerId) => config.providers[providerId]?.base_url || "";
const filled = (o) => Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v !== "" && v != null));
const MANUAL = tr("Models are set by hand below.", "Модели заданы вручную ниже.");

function presetName(id) { return (presetList.find((p) => p.id === id) || {}).name || id; }
function customLabel() {
  return basedOn ? tr(`Own settings (based on "${presetName(basedOn)}")`, `Свои настройки (на основе «${presetName(basedOn)}»)`) : tr("Own settings", "Свои настройки");
}

// Any edit to a model leaves the preset: config.yaml then keeps its own models.
function markEdited() {
  if (!config.model_preset) return;
  basedOn = config.model_preset;
  config.model_preset = "";
  const select = $("preset");
  if (select) { select.options[0].textContent = customLabel(); select.value = ""; }
  $("preset-about").textContent = MANUAL;
}

function presetBox() {
  const current = config.model_preset, chosen = presetList.find((p) => p.id === current);
  const option = (p) => `<option value="${esc(p.id)}" ${p.id === current ? "selected" : ""}>${esc(p.name)}</option>`;
  const builtin = presetList.filter((p) => p.builtin), mine = presetList.filter((p) => !p.builtin);
  const about = !chosen ? MANUAL : chosen.about +
    (chosen.builtin ? tr(" While the preset is chosen, its models update with the companion.", " Пока пресет выбран, его модели обновляются вместе с компаньоном.") : "");
  return `<div class="box"><div class="head"><h2>${tr("Preset", "Пресет")}</h2><span class="muted">${tr("A set of models for every role at once, without keys", "Набор моделей для всех ролей сразу, без ключей")}</span></div>
    <div class="body"><div class="row">
      <label class="f" style="flex: 1 1 300px">${tr("Preset", "Пресет")}<select id="preset">
        <option value="" ${current ? "" : "selected"}>${esc(customLabel())}</option>
        <optgroup label="${tr("Built-in", "Встроенные")}">${builtin.map(option).join("")}</optgroup>
        ${mine.length ? `<optgroup label="${tr("Mine", "Мои")}">${mine.map(option).join("")}</optgroup>` : ""}
      </select><span class="hint" id="preset-about">${esc(about)}</span></label>
      <label class="f" style="flex: 1 1 200px">${tr("Name of your own", "Название своего")}<input type="text" id="preset-name" placeholder="${tr("My preset", "Мой пресет")}"></label>
      <button class="b" id="preset-save">${tr("Save as my own", "Сохранить как свой")}</button>
      <button class="b" id="preset-export">${tr("Export", "Экспорт")}</button>
      <button class="b" id="preset-import">${tr("Import", "Импорт")}</button>
      ${chosen && !chosen.builtin ? `<button class="b" id="preset-delete">${tr("Delete", "Удалить")}</button>` : ""}
      <input type="file" id="preset-file" accept=".yaml,.yml,.json" hidden>
    </div></div></div>`;
}

// Servers a preset uses that this config doesn't have yet; the config's own of the same name stay.
function takeProviders(preset) {
  for (const [id, p] of Object.entries(preset.providers || {})) config.providers[id] ??= structuredClone(p);
}

async function reloadPresets(select) {
  presetList = (await api("/api/presets")).presets;
  if (select) {
    const preset = presetList.find((p) => p.id === select);
    takeProviders(preset);
    config.models = structuredClone(preset.models);
    config.model_preset = select;
    basedOn = "";
  }
  renderSettings();
}

const SAVE_TO_APPLY = tr("Save config.yaml to apply.", "Сохраните config.yaml, чтобы применить.");
function bindPresets(div) {
  div.querySelector("#preset").onchange = (ev) => {
    const preset = presetList.find((p) => p.id === ev.target.value);
    if (!preset) { config.model_preset = ""; return renderSettings(); }  // keeps the models as they are
    takeProviders(preset);
    config.models = structuredClone(preset.models);
    config.model_preset = preset.id;
    basedOn = "";
    renderSettings();
    toast(tr(`Preset "${preset.name}" chosen. `, `Пресет «${preset.name}» выбран. `) + SAVE_TO_APPLY);
  };
  div.querySelector("#preset-save").onclick = (ev) => busy(ev.target, async () => {
    const name = div.querySelector("#preset-name").value.trim();
    if (!name) throw new Error(tr("Type a name for the preset", "Впишите название пресета"));
    const {id} = await api("/api/presets", {name, about: "", models: config.models, providers: config.providers});
    await reloadPresets(id);
    toast(tr(`Preset "${name}" saved. `, `Пресет «${name}» сохранён. `) + SAVE_TO_APPLY);
  });
  div.querySelector("#preset-export").onclick = (ev) => busy(ev.target, async () => {
    const name = config.model_preset ? presetName(config.model_preset) : (div.querySelector("#preset-name").value.trim() || tr("My preset", "Мой пресет"));
    const chosen = presetList.find((p) => p.id === config.model_preset);
    const {text} = await api("/api/presets/export", {name, about: chosen?.about || "", models: config.models,
                                                     providers: config.providers});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], {type: "text/yaml"}));
    link.download = name.replace(/[^\wа-яё-]+/gi, "-") + ".yaml";
    link.click();
    URL.revokeObjectURL(link.href);
  });
  const file = div.querySelector("#preset-file");
  div.querySelector("#preset-import").onclick = () => file.click();
  file.onchange = () => busy(div.querySelector("#preset-import"), async () => {
    if (!file.files[0]) return;
    const {id} = await api("/api/presets/import", {text: await file.files[0].text()});
    await reloadPresets(id);
    toast(tr("Preset imported. Keys don't come with it: check the providers.", "Пресет импортирован. Ключи в нём не переносятся — проверьте «Провайдеров»."));
  });
  const remove = div.querySelector("#preset-delete");
  if (remove) remove.onclick = (ev) => busy(ev.target, async () => {
    if (!confirm(tr(`Delete the preset "${presetName(config.model_preset)}"?`, `Удалить пресет «${presetName(config.model_preset)}»?`))) return;
    await api("/api/presets/delete", {id: config.model_preset});
    config.model_preset = "";
    await reloadPresets();
  });
}

// A provider that has no key variable yet gets this one when a key is typed for it.
const ownKeyName = (id) => `FNVAI_${id.toUpperCase().replace(/[^A-Z0-9]/g, "_")}_KEY`;
let openProvider = "";        // the one provider whose key and settings are unfolded
const checkResults = {};      // provider id -> [class, text] of the last check

// Which models use a provider, as role names: shown in its row, and one in use isn't removed.
function providerUsers(id) {
  const users = [];
  for (const [role, obj] of Object.entries(config.models))
    if (obj.provider === id || (obj.rotation || []).some((e) => e.provider === id)) users.push(ROLE_NAMES[role] || role);
  return users;
}

function keyPill(id, p) {
  const state = keyStatus[p.api_key_env || ownKeyName(id)];
  if (state === "saved") return pill("ready", tr("key from the panel", "ключ из панели"));
  if (state === "env") return pill("ready", tr("key from the environment", "ключ из окружения"));
  if (!p.api_key_env) return pill("off", tr("no key", "без ключа"));
  return pill(providerUsers(id).length ? "error" : "off", tr("key missing", "нет ключа"));  // red only where it matters
}

function providerEditor(id, p) {
  const keyName = p.api_key_env || ownKeyName(id);
  const state = keyStatus[keyName];
  const server = !p.builtin || id === "local";  // a model server of its own: LM Studio / Bionic settings
  const own = p.builtin ? "" :
    `<label class="f">${tr("Name", "Название")}<input type="text" data-p="name" value="${esc(p.name)}"><span class="hint">id: ${esc(id)}</span></label>
     <label class="f">${tr("Address", "Адрес")}<input type="text" data-p="base_url" value="${esc(p.base_url)}"><span class="hint">${tr("OpenAI-compatible, usually …/v1", "OpenAI-совместимый, обычно …/v1")}</span></label>`;
  const serverFields = !server ? "" :
    `<label class="f">${tr("Context when loading", "Контекст при загрузке")}<input type="number" data-p="context_length" value="${esc(p.context_length)}"><span class="hint">LM Studio / Bionic</span></label>
     <label class="c"><input type="checkbox" data-p="autoload" ${p.autoload ? "checked" : ""}>${tr("Load models by itself", "Загружать модели сама")}</label>
     <label class="c"><input type="checkbox" data-p="unload_other_models" ${p.unload_other_models ? "checked" : ""}>${tr("Unload models no role needs", "Выгружать лишние модели")}</label>`;
  const placeholder = {saved: tr("saved in the panel", "сохранён в панели"), env: tr("from an environment variable", "из переменной окружения")}[state] ||
    (p.api_key_env ? tr("not set", "не задан") : tr("not needed, or not set", "не нужен или не задан"));
  return `<div class="prov-edit grid">${own}
    <label class="f">${tr("API key", "Ключ API")}<span class="keyrow"><input type="password" data-key="${esc(keyName)}" autocomplete="off" placeholder="${esc(placeholder)}">` +
    `<button class="b" type="button" data-keysave>${tr("Save", "Сохранить")}</button>` +
    (state === "saved" ? `<button class="b" type="button" data-clear="${esc(keyName)}" title="${tr("Delete the saved key", "Удалить сохранённый ключ")}">×</button>` : "") +
    `</span><span class="hint">${esc(keyName)}</span></label>${serverFields}
    ${p.builtin ? "" : `<div class="row"><button class="b" data-remove>${tr("Remove server", "Убрать сервер")}</button></div>`}</div>`;
}

function providerRow(id, p) {
  const users = providerUsers(id), open = openProvider === id, result = checkResults[id];
  return `<div class="prov" data-provider="${esc(id)}"><div class="prov-line">
    <span class="prov-name">${esc(p.name)}${users.length ? ` <span class="muted">· ${esc(users.join(", ").toLowerCase())}</span>` : ""}</span>
    <span class="prov-url muted" title="${esc(p.base_url)}">${esc(p.base_url)}</span>
    ${keyPill(id, p)}
    <span class="prov-btns"><button class="b s" data-check>${tr("Check", "Проверить")}</button>
      <button class="b s" data-open>${open ? tr("Fold", "Свернуть") : p.builtin ? tr("Key", "Ключ") : tr("Set up", "Настроить")}</button></span>
    ${result ? `<span class="prov-result ${result[0]}">${esc(result[1])}</span>` : ""}
    </div>${open ? providerEditor(id, p) : ""}</div>`;
}

function providersBox() {
  // The ones in use first, then the ones with a key, then the rest.
  const rank = ([id, p]) => providerUsers(id).length ? 0 : keyStatus[p.api_key_env] ? 1 : 2;
  const rows = Object.entries(config.providers).sort((a, b) => rank(a) - rank(b)).map(([id, p]) => providerRow(id, p)).join("");
  return `<div class="box"><div class="head"><h2>${tr("Providers", "Провайдеры")}</h2><span class="muted">${tr(
      "Address and key are set here once; the roles below pick a provider. Keys go to keys.yaml, never into presets.",
      "Адрес и ключ задаются здесь один раз, роли ниже выбирают провайдера. Ключи — в keys.yaml, в пресеты не попадают.")}</span></div>
    <div class="body">${rows}
    <div class="row" style="margin-top: 12px"><button class="b" id="provider-add">${tr("+ own server", "+ свой сервер")}</button></div></div></div>`;
}

function bindProviders(div) {
  for (const row of div.querySelectorAll("[data-provider]")) {
    const id = row.dataset.provider, p = config.providers[id];
    for (const input of row.querySelectorAll("[data-p]")) {
      const k = input.dataset.p;
      input.addEventListener(input.type === "checkbox" ? "change" : "input", () => {
        p[k] = input.type === "checkbox" ? input.checked : input.type === "number" ? Number(input.value) : input.value.trim();
        updateDirty();
      });
    }
    row.querySelector("[data-open]").onclick = () => { openProvider = openProvider === id ? "" : id; renderSettings(); };
    row.querySelector("[data-check]").onclick = (ev) => busy(ev.target, async () => {
      try {
        const {models} = await api("/api/models?base_url=" + encodeURIComponent(p.base_url), undefined, 15000);
        modelCache[p.base_url.replace(/\/+$/, "")] = models;
        checkResults[id] = ["ok", tr(`answers, models: ${models.length}`, `отвечает, моделей: ${models.length}`) + (models.length
          ? ` (${models.slice(0, 3).map((m) => m.id).join(", ")}${models.length > 3 ? ", …" : ""})` : "")];
      } catch (e) {
        checkResults[id] = ["err", e.message];
      }
      renderSettings();
    });
    const remove = row.querySelector("[data-remove]");
    if (remove) remove.onclick = () => {
      const users = providerUsers(id);
      if (users.length) return toast(tr(`"${p.name}" is used by: ${users.join(", ")}. Pick another provider for them first.`,
                                        `«${p.name}» используют: ${users.join(", ")}. Сначала выберите им другой провайдер.`), true);
      delete config.providers[id];
      openProvider = "";
      renderSettings();
    };
  }
  div.querySelector("#provider-add").onclick = () => {
    let id = "server";
    for (let n = 2; config.providers[id]; n++) id = `server-${n}`;
    config.providers[id] = {name: tr("Own server", "Свой сервер"), base_url: LOCAL_URL, api_key_env: "", autoload: true,
                            context_length: 8192, unload_other_models: true, builtin: false};
    openProvider = id;
    renderSettings();
    toast(tr("Server added: type its address, pick it for roles and save config.yaml.", "Сервер добавлен: впишите адрес, выберите его ролям и сохраните config.yaml."));
  };
}

async function saveKeys(button, updates, named) {
  await busy(button, async () => {
    const {applied} = await api("/api/keys", updates);
    keyStatus = {...keyStatus, ...(await api("/api/keys")).keys};
    for (const [name, value] of Object.entries(updates)) if (value) keyStatus[name] ??= "saved"; else delete keyStatus[name];
    for (const url in modelCache) delete modelCache[url];
    renderSettings();
    renderSteps();
    toast(named ? tr("Key saved. Save config.yaml too: the server got a key variable.", "Ключ сохранён. Сохраните и config.yaml: у сервера появилась переменная с ключом.")
                : applied ? tr("Key saved, the models took it.", "Ключ сохранён, модели его взяли.")
                          : tr("Key saved. Restart the companion for the models to take it.", "Ключ сохранён. Перезапустите компаньон, чтобы модели его взяли."));
  });
}

function bindKeys(div) {
  for (const button of div.querySelectorAll("[data-keysave]")) button.onclick = () => {
    const input = button.parentElement.querySelector("[data-key]");
    if (!input.value.trim()) return toast(tr("Type the key", "Впишите ключ"), true);
    const p = config.providers[button.closest("[data-provider]").dataset.provider];
    const named = !p.api_key_env;
    if (named) p.api_key_env = input.dataset.key;
    saveKeys(button, {[input.dataset.key]: input.value.trim()}, named);
  };
  for (const button of div.querySelectorAll("[data-clear]"))
    button.onclick = (ev) => { ev.preventDefault(); saveKeys(button, {[button.dataset.clear]: ""}); };
}

function rotationPart(role, obj) {
  const base = config.models.default;
  const parent = role === "default" ? base : {...base, ...filled(obj)};
  const list = obj.rotation || [];
  const ownModel = role !== "default" && (filled(obj).model || filled(obj).provider);
  const inherited = (base.rotation || []).length;
  const single = tr("None — one model.", "Нет — одна модель.");
  const none = role === "default" || ownModel ? single :
    inherited ? tr(`Same as Default: ${inherited + 1} models.`, `Как у основной: ${inherited + 1} модели.`) : single;
  const wrap = document.createElement("div");
  wrap.innerHTML = `<div class="rot-head"><span class="muted">${tr(
      "Rotation: models answer in turn; on an error the request goes to the next one, then to the backups. Switched-off ones aren't asked.",
      "Ротация: модели отвечают по очереди; при ошибке запрос уходит следующей, потом запасным. Выключенные не спрашиваются.")} ${list.length ? "" : none}</span>` +
    `<button class="b" data-add>${tr("+ model to the rotation", "+ модель в ротацию")}</button></div>`;
  const whose = role === "default" ? tr("Default", "основной") : tr("the role", "роли");
  list.forEach((entry, i) => {
    const div = document.createElement("div");
    div.className = "rot";
    div.innerHTML = `<div class="grid">${ROTATION_FIELDS.map((f) => field(entry, f,
      f.provider ? tr(`same as ${whose} (${providerName(parent.provider)})`, `как у ${whose} (${providerName(parent.provider)})`) : String(parent[f.k] ?? ""))).join("")}</div>` +
      `<button class="b" data-remove>${tr("Remove", "Убрать")}</button>`;
    bind(div.querySelector(".grid"), entry, ROTATION_FIELDS, markEdited, {url: () => urlOf(entry.provider || parent.provider), role});
    div.querySelector("[data-remove]").onclick = () => { list.splice(i, 1); markEdited(); renderSettings(); };
    wrap.append(div);
  });
  wrap.querySelector("[data-add]").onclick = () => { obj.rotation = [...list, {}]; markEdited(); renderSettings(); };
  return wrap;
}

function renderModels() {
  const forms = $("model-forms");
  forms.innerHTML = "";
  const top = document.createElement("div");
  top.innerHTML = presetBox() + providersBox();
  forms.append(top);
  bindPresets(top);
  bindProviders(top);
  bindKeys(top);
  const base = config.models.default;
  for (const role of ["default", ...Object.keys(config.models).filter((r) => r !== "default")]) {
    const obj = config.models[role];
    const div = document.createElement("div");
    div.innerHTML = box(ROLE_NAMES[role] || role, ROLE_ABOUT[role], MODEL_FIELDS.map((f) => field(obj, f, role === "default" ? undefined :
      f.provider ? tr(`same as Default (${providerName(base.provider)})`, `как у основной (${providerName(base.provider)})`) : String(base[f.k] ?? ""))).join(""));
    forms.append(div);
    bind(div.querySelector(".body"), obj, MODEL_FIELDS, markEdited, {url: () => urlOf(obj.provider || base.provider), role});
    div.querySelector(".box").append(rotationPart(role, obj));
  }
}

function renderSettings() {
  renderModels();
  for (const [tab, sections] of Object.entries(SECTIONS)) {
    const target = $(tab + "-forms");
    target.innerHTML = "";
    for (const s of sections) {
      if (s.when && config.tts.engine !== s.when) continue;
      const div = document.createElement("div");
      div.innerHTML = box(s.title, s.about, s.fields.map((f) => field(get(s.path), f)).join(""));
      target.append(div);
      bind(div, get(s.path), s.fields);
    }
  }
  updateDirty();
}

async function loadConfig() {
  try {
    const data = await api("/api/config");
    [presetList, keyStatus] = await Promise.all([
      api("/api/presets").then((d) => d.presets).catch(() => []),
      api("/api/keys").then((d) => d.keys).catch(() => ({})),
    ]);
    config = data.config;
    $("config-path").textContent = data.path;
    renderSettings();
    savedJSON = JSON.stringify(config);  // after rendering: it fills in sections the file left out
    updateDirty();
    renderSteps();
  } catch (e) { $("config-path").textContent = tr("couldn't read the settings — will retry when the companion answers", "настройки не прочитались — повторю, когда компаньон ответит"); }
}
$("save-config").onclick = (ev) => busy(ev.target, async () => {
  if (!config) throw new Error(tr("Settings aren't loaded yet", "Настройки ещё не загружены"));
  const before = savedJSON ? JSON.parse(savedJSON).web.language : config.web.language;
  const {applied} = await api("/api/config", config, 70000);
  savedJSON = JSON.stringify(config);
  updateDirty();
  renderSteps();
  toast(applied ? tr(`config.yaml saved: ${applied}.`, `config.yaml сохранён — ${applied}.`)
                : tr("config.yaml saved. Restart the companion to apply.", "config.yaml сохранён. Перезапустите компаньон, чтобы применить."));
  if (config.web.language !== before) { forgetLanguageChoice(); setTimeout(() => location.reload(), 1200); }
});

// ---- lore ----
let loreLoaded = false, currentFile = null, savedText = "";
async function loadLore() {
  loreLoaded = true;
  try {
    const data = await api("/api/lore");
    if (!$("data-dir").value) $("data-dir").value = data.game.data_dir || "";
    const groups = {world: tr("World", "Мир"), regions: tr("Regions", "Регионы"), npcs: tr("Characters", "Персонажи")};
    $("files-count").textContent = data.files.length;
    $("files").innerHTML = Object.entries(groups).map(([g, title]) =>
      `<div class="group">${title}</div>` + data.files.filter((f) => f.group === g).map((f) =>
        `<button data-path="${esc(f.path)}">${esc(f.path.split("/").pop())}${f.broken ? ` <span class="err">${tr("YAML error", "ошибка YAML")}</span>` : ""}</button>` +
        (f.npcs || []).map((n) => `<button class="npc" data-path="${esc(f.path)}" data-npc="${esc(n)}">${esc(n)}</button>`).join("")
      ).join("")).join("");
    filterFiles();
    for (const b of $("files").querySelectorAll("button")) b.setAttribute("aria-current", b.dataset.path === currentFile && !b.dataset.npc);
  } catch (e) { loreLoaded = "failed"; $("files").innerHTML = `<div class="group err">${esc(e.message)}</div>`; }
}
function filterFiles() {
  const needle = $("files-filter").value.trim().toLowerCase();
  const npcMatches = (path) => [...$("files").querySelectorAll("button.npc")]
    .some((n) => n.dataset.path === path && n.dataset.npc.toLowerCase().includes(needle));
  let group = null, shown = 0;
  const finish = () => { if (group) group.hidden = Boolean(needle) && !shown; };
  for (const el of $("files").children) {
    if (el.classList.contains("group")) { finish(); group = el; shown = 0; continue; }
    // a file stays visible when one of its NPCs matches; NPCs show when they or their file match
    const file = el.dataset.path.toLowerCase(), npc = (el.dataset.npc || "").toLowerCase();
    const match = !needle || file.includes(needle) || (npc ? npc.includes(needle) : npcMatches(el.dataset.path));
    el.hidden = !match;
    if (match) shown++;
  }
  finish();
}
$("files-filter").addEventListener("input", filterFiles);

// ---- YAML highlighting ----
const TOKENS = /(\{[A-Za-z]\w*\}|\[[A-ZА-Я][^\]]*\]|\b[A-Za-z]\w*\.(?:done\(\d+\)|completed|running)\b)/;
function hlText(text) {  // {Placeholders}, [unfilled gaps] left by lore_stub, quest conditions
  return text.split(TOKENS).map((part, i) => {
    if (i % 2 === 0) return esc(part);
    const cls = part.startsWith("{") ? "y-p" : part.startsWith("[") ? "y-g" : "y-q";
    return `<span class="${cls}">${esc(part)}</span>`;
  }).join("");
}
function hlValue(text) {
  return text.split(/("(?:[^"\\]|\\.)*"?|'[^']*'?)/).map((part, i) => {
    if (i % 2) return `<span class="y-s">${hlText(part)}</span>`;
    return hlText(part)
      .replace(/(^|[\s[{,])(true|false|null|-?\d+(?:\.\d+)?)(?=$|[\s\]},])/g, '$1<span class="y-n">$2</span>')
      .replace(/(^\s*)(&gt;-?|\|-?)(\s*)$/, '$1<span class="y-b">$2</span>$3');
  }).join("");
}
function hlLine(line) {
  let code = line, comment = "";
  const hash = line.search(/(^|\s)#/);
  if (hash >= 0 && line.slice(0, hash).split('"').length % 2 === 1) {  // not inside a quoted string
    const at = line[hash] === "#" ? hash : hash + 1;
    code = line.slice(0, at); comment = `<span class="y-c">${esc(line.slice(at))}</span>`;
  }
  const key = code.match(/^(\s*)((?:- )*)([\w.$-]+)(:)(?=\s|$)(.*)$/);
  if (key) return key[1] + `<span class="y-d">${key[2]}</span><span class="y-k">${esc(key[3])}</span><span class="y-d">:</span>` + hlValue(key[5]) + comment;
  const item = code.match(/^(\s*)((?:- )+)(.*)$/);
  if (item) return item[1] + `<span class="y-d">${item[2]}</span>` + hlValue(item[3]) + comment;
  return hlText(code) + comment;  // folded text under bio: >-
}
function highlight() {
  $("highlight").innerHTML = $("text").value.split("\n").map((l) => `<span>${hlLine(l)}</span>`).join("\n") + "\n";
  syncScroll();
}
function syncScroll() { $("highlight").scrollTop = $("text").scrollTop; }
$("text").addEventListener("input", highlight);
$("text").addEventListener("scroll", syncScroll);
$("files").onclick = async (ev) => {
  const b = ev.target.closest("button");
  if (!b) return;
  if (b.dataset.path !== currentFile) {
    if ($("text").value !== savedText && !confirm(tr("The open file has unsaved edits. Open another one?", "В открытом файле есть несохранённые правки. Открыть другой?"))) return;
    try {
      const {text} = await api("/api/lore/file?path=" + encodeURIComponent(b.dataset.path));
      currentFile = b.dataset.path; savedText = text; $("text").value = text; $("text").scrollTop = 0; highlight();
      $("file-title").textContent = "lore/" + currentFile; $("save-file").disabled = false;
    } catch (e) { return toast(e.message, true); }
  }
  for (const other of $("files").querySelectorAll("button")) other.setAttribute("aria-current", other === b);
  if (b.dataset.npc) jumpTo(b.dataset.npc + ":");
};
function jumpTo(line) {
  const ta = $("text"), at = ta.value.search(new RegExp("^" + line.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "m"));
  if (at < 0) return;
  ta.focus({preventScroll: true}); ta.setSelectionRange(at, at + line.length);
  const lineNo = ta.value.slice(0, at).split("\n").length;
  const row = $("highlight").children[lineNo - 1];  // lines wrap: measure the highlighted copy
  ta.scrollTop = Math.max(0, (row ? row.offsetTop : 0) - 60);
  syncScroll();
}
async function saveFile() {
  if (!currentFile) return;
  await busy($("save-file"), async () => {
    await api("/api/lore/file", {path: currentFile, text: $("text").value});
    savedText = $("text").value;
    toast(tr("Saved. Press Apply for NPCs to learn it.", "Сохранено. «Применить» — чтобы NPC узнали."));
    loadLore();
  });
}
$("save-file").onclick = saveFile;
$("text").addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && ev.key === "s") { ev.preventDefault(); saveFile(); }
  if (ev.key === "Tab" && !ev.shiftKey) {  // two spaces, as YAML wants
    ev.preventDefault();
    const ta = ev.target, s = ta.selectionStart;
    ta.setRangeText("  ", s, ta.selectionEnd, "end");
    highlight();
  }
});
$("reload-lore").onclick = (ev) => busy(ev.target, async () => {
  const {summary} = await api("/api/lore/reload", {});
  toast(tr("Lore reloaded: ", "Знания перечитаны: ") + summary);
});

function showTool(target, result) {
  const text = [result.out, result.err].filter(Boolean).join("\n").trim() || tr("(empty)", "(пусто)");
  $(target).innerHTML = text.split("\n").map((l) =>
    l.startsWith("ERR") ? `<span class="e">${esc(l)}</span>` : l.startsWith("WARN") ? `<span class="w">${esc(l)}</span>` : esc(l)).join("\n");
}
const toolBody = () => ({data_dir: $("data-dir").value.trim()});
$("check").onclick = (ev) => busy(ev.target, async () => {
  $("check-out").textContent = tr("Checking… (the first time it indexes the game's files, up to a minute)", "Проверяю… (первый раз индексирует файлы игры, это до минуты)");
  showTool("check-out", await api("/api/lore/check", toolBody()));
});
function stubBody(out) {
  return {...toolBody(), mode: $("stub-mode").value, query: $("stub-query").value, generic: $("stub-generic").checked, out};
}
$("stub-find").onclick = (ev) => busy(ev.target, async () => {
  $("stub-out").textContent = tr("Searching…", "Ищу…");
  showTool("stub-out", await api("/api/lore/stub", stubBody()));
});
$("stub-add").onclick = (ev) => busy(ev.target, async () => {
  const file = $("stub-file").value.trim();
  if (!file) throw new Error(tr("Name the file, e.g. primm.yaml", "Укажите файл, например primm.yaml"));
  const result = await api("/api/lore/stub", stubBody(file));
  showTool("stub-out", result);
  if (result.code === 0) toast(tr("Stubs added to lore/npcs/", "Заготовки добавлены в lore/npcs/") + file);
  loadLore();
});

// ---- characters ----
const ch = {roster: null, group: "all", id: null, card: null, pane: "profile", form: null, saved: "", proposal: null, folder: ""};
const CH_GROUPS = [["all", tr("All", "Все")], ["seen", tr("Met", "Встречались")], ["memory", tr("Remember you", "Помнят")],
                   ["library", tr("Library", "Библиотека")], ["gaps", tr("Unfinished", "Не дописаны")], ["missing", tr("No entry", "Без записи")]];
const chDirty = () => ch.form !== null && JSON.stringify(ch.form) !== ch.saved;
const sexWord = (female) => female === null || female === undefined ? "" : female ? tr("female", "женщина") : tr("male", "мужчина");
const UNSAVED = tr("unsaved edits", "есть несохранённые правки");

function ago(seconds) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  return s < 60 ? tr("just now", "только что") : s < 3600 ? tr(`${Math.floor(s / 60)} min ago`, `${Math.floor(s / 60)} мин назад`)
                                                            : tr(`${Math.floor(s / 3600)} h ago`, `${Math.floor(s / 3600)} ч назад`);
}
function gameTime(hours) {
  if (hours === null || hours === undefined) return "";
  const day = Math.floor(hours / 24) + 1, h = Math.floor(hours % 24), m = Math.floor((hours * 60) % 60);
  return `${tr("day", "день")} ${day}, ${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

async function loadRoster(keep) {
  try {
    ch.roster = await api("/api/characters" + (ch.folder ? "?folder=" + encodeURIComponent(ch.folder) : ""), undefined, 120000);
    ch.folder = ch.roster.folder;
  } catch (e) { ch.roster = null; $("ch-list").innerHTML = `<div class="group err">${esc(e.message)}</div>`; return; }
  renderChips(); renderRoster();
  if (keep && ch.id) markCurrent();
}
function renderChips() {
  const list = ch.roster.characters, count = {
    all: list.length, seen: list.filter((c) => c.seen).length, memory: list.filter((c) => c.memories).length,
    library: list.filter((c) => c.file).length, gaps: list.filter((c) => c.gaps || (c.file && !c.bio)).length,
    missing: list.filter((c) => !c.file).length};
  $("ch-chips").innerHTML = CH_GROUPS.map(([id, label]) =>
    `<button class="chip" data-group="${id}" aria-pressed="${ch.group === id}">${label} ${count[id]}</button>`).join("");
}
$("ch-chips").onclick = (ev) => {
  const b = ev.target.closest("button[data-group]");
  if (!b) return;
  ch.group = b.dataset.group; renderChips(); renderRoster();
};
function chMatches(c) {
  const g = ch.group;
  if (g === "seen" && !c.seen) return false;
  if (g === "memory" && !c.memories) return false;
  if (g === "library" && !c.file) return false;
  if (g === "gaps" && !(c.gaps || (c.file && !c.bio))) return false;
  if (g === "missing" && c.file) return false;
  const needle = $("ch-filter").value.trim().toLowerCase();
  return !needle || c.name.toLowerCase().includes(needle) || c.edid.toLowerCase().includes(needle);
}
function renderRoster() {
  const shown = ch.roster.characters.filter(chMatches);
  const sections = [[tr("Met this session", "Встречались за сессию"), shown.filter((c) => c.seen).sort((a, b) => b.seen - a.seen)],
                    [tr("Remember you", "Помнят вас"), shown.filter((c) => !c.seen && c.memories)],
                    [tr("Library", "Библиотека"), shown.filter((c) => !c.seen && !c.memories)]];
  $("ch-count").textContent = shown.length;
  $("ch-list").innerHTML = sections.filter(([, items]) => items.length).map(([title, items]) =>
    `<div class="group">${title}</div>` + items.map((c) => {
      const tags = [];
      if (!c.file) tags.push(`<span class="tag err">${tr("no entry", "нет записи")}</span>`);
      else if (c.gaps || !c.bio) tags.push(`<span class="tag err">${tr("unfinished", "не дописан")}</span>`);
      if (c.memories) tags.push(`<span class="tag">♦${c.memories}</span>`);
      if (c.seen) tags.push(`<span class="tag">${ago(c.seen)}</span>`);
      return `<button class="ch" data-id="${esc(c.id)}" title="${esc(c.edid)}"><span>${esc(c.name)}</span><span>${tags.join(" ")}</span></button>`;
    }).join("")).join("") || `<div class="group">${tr("Nobody found", "Никого не нашлось")}</div>`;
  markCurrent();
}
function markCurrent() {
  for (const b of $("ch-list").querySelectorAll("button")) b.setAttribute("aria-current", b.dataset.id === ch.id);
}
$("ch-filter").addEventListener("input", () => ch.roster && renderRoster());
$("ch-list").onclick = (ev) => {
  const b = ev.target.closest("button[data-id]");
  if (b) openCharacter(b.dataset.id);
};

async function openCharacter(id, pane) {
  if (id !== ch.id && chDirty() && !confirm(tr("The card has unsaved edits. Open another character?", "В карточке есть несохранённые правки. Открыть другого персонажа?"))) return;
  try {
    const card = await api(`/api/characters/card?id=${encodeURIComponent(id)}&folder=${encodeURIComponent(ch.folder)}`, undefined, 60000);
    ch.id = id; ch.card = card; ch.proposal = null;
    ch.form = card.entry ? formOf(card.entry) : null; ch.saved = JSON.stringify(ch.form);
    if (["profile", "voice", "memory", "game"].includes(pane)) ch.pane = pane;
    renderCard(); markCurrent();
    history.replaceState(null, "", `#characters/${encodeURIComponent(id)}/${ch.pane}`);
  } catch (e) { toast(e.message, true); }
}

// The form edits an entry as parts: each bio/speech part is {text, cond} with conditions as one line.
function partsOf(value) {
  const items = value === undefined || value === null || value === "" ? [] : Array.isArray(value) ? value : [value];
  return items.map((item) => typeof item === "string" ? {text: item, cond: ""} :
    {text: item.text || "", cond: [].concat(item.if || []).join(", ")});
}
function formOf(entry) {
  return {region: entry.region || "", bio: partsOf(entry.bio), speech: partsOf(entry.speech).map((p) => p.text).join(" "),
          merchant: Boolean(entry.merchant), speaks: Boolean(entry.speaks),
          goods: (entry.goods || []).map((g) => ({item: g.item || "", price: g.price ?? 0, max: g.max ?? 1})),
          family: Object.entries(entry.family || {}).map(([who, rel]) => `${who}: ${rel}`).join("\n")};
}
function entryOf(form) {
  const bio = form.bio.filter((p) => p.text.trim()).map((p) => {
    const cond = p.cond.split(",").map((c) => c.trim()).filter(Boolean);
    return cond.length ? {text: p.text.trim(), if: cond.length === 1 ? cond[0] : cond} : p.text.trim();
  });
  return {region: form.region, bio, speech: form.speech.trim(), merchant: form.merchant, speaks: form.speaks,
          goods: form.goods.filter((g) => g.item.trim()).map((g) => ({item: g.item.trim(), price: Number(g.price) || 0, max: Number(g.max) || 1})),
          family: Object.fromEntries(form.family.split("\n").map((l) => l.split(":").map((x) => x.trim()))
            .filter(([who, rel]) => who && rel))};
}

function renderCard() {
  const c = ch.card, game = c.game, live = c.live[0];
  const facts = [c.edid, sexWord(c.female), game && game.race, c.voice && tr("voice ", "голос ") + c.voice, c.file && "lore/" + c.file].filter(Boolean);
  const memCount = c.memories.reduce((n, m) => n + m.lines.length + m.gists.length, 0);
  const panes = [["profile", tr("Profile", "Профиль")], ["voice", tr("Voice", "Голос")],
                 ["memory", tr("Memory", "Память") + (memCount ? " " + memCount : "")], ["game", tr("Game", "Игра")]];
  $("ch-card").innerHTML = `<div class="box">
    <div class="head"><div><h2>${esc(c.name)}</h2><div class="ch-sub">${facts.map(esc).join(" · ")}</div></div>
      <div class="row">${live ? pill("ready", tr("seen ", "видели ") + ago(live.seen_at)) : ""}${c.entry ? "" : pill("error", tr("not in the library", "нет в библиотеке"))}</div></div>
    <nav class="subtabs" id="ch-panes">${panes.map(([id, label]) => `<button data-pane="${id}" aria-selected="${ch.pane === id}">${label}</button>`).join("")}</nav>
    <div class="body" id="ch-pane"></div></div>`;
  $("ch-panes").onclick = (ev) => {
    const b = ev.target.closest("button[data-pane]");
    if (b) { ch.pane = b.dataset.pane; renderCard(); history.replaceState(null, "", `#characters/${encodeURIComponent(ch.id)}/${ch.pane}`); }
  };
  ({profile: renderProfile, voice: renderVoice, memory: renderMemory, game: renderGame})[ch.pane]();
}

function autosize(ta) { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + 2 + "px"; }
function bindAutosize(root) {
  for (const ta of root.querySelectorAll("textarea.prose")) { autosize(ta); ta.addEventListener("input", () => autosize(ta)); }
}

// ---- profile ----
function renderProfile() {
  const c = ch.card, pane = $("ch-pane");
  if (!ch.form) {
    const s = c.suggest || {};
    const draftLabel = tr("Draft with AI", "Черновик через ИИ");
    pane.innerHTML = `<div class="stack">
      <div class="notice">${tr(`There is no entry for ${esc(c.name)} in the library: the NPC talks without a bio, only from their faction and region. Create one — empty, or a draft from the World knowledge model.`,
                               `Записи о ${esc(c.name)} в библиотеке нет: NPC говорит без биографии, только по фракции и региону. Создайте запись — пустую или черновик от модели «Знания о мире».`)}</div>
      ${c.edid ? `<div class="row">
        <label class="f" style="flex: 1 1 220px">${tr("File", "Файл")} lore/npcs/<input type="text" id="ch-file" list="ch-files" value="${esc(s.file || "panel.yaml")}"></label>
        <datalist id="ch-files">${ch.roster.files.map((f) => `<option value="${esc(f)}">`).join("")}</datalist>
        <button class="b" id="ch-create">${tr("Empty entry", "Пустая запись")}</button></div>
      <label class="f">${tr("Wishes for the draft (optional)", "Пожелания к черновику (необязательно)")}<textarea class="prose" id="ch-draft-note" placeholder="${tr("e.g. a former prospector, grumbles about the NCR", "например: бывший старатель, ворчит на НКР")}"></textarea></label>
      <div class="row"><button class="b main" id="ch-draft">${draftLabel}</button></div>`
      : `<div class="muted">${tr("This actor's EditorID is unknown (spawned by a script or a mod), so no entry can be made for them.",
                                 "EditorID этого актёра неизвестен (появился скриптом или из мода), поэтому запись для него не создать.")}</div>`}
    </div>`;
    bindAutosize(pane);
    if (!c.edid) return;
    $("ch-create").onclick = () => { ch.form = formOf({region: s.region, merchant: s.merchant}); ch.saved = ""; ch.newFile = $("ch-file").value; renderProfile(); };
    $("ch-draft").onclick = (ev) => busy(ev.target, async () => {
      ev.target.textContent = tr("Writing…", "Пишу…");
      try {
        const {proposal} = await api("/api/characters/ask", {edid: c.edid, draft: true, instruction: $("ch-draft-note").value,
                                                             entry: {region: s.region}}, 180000);
        ch.newFile = $("ch-file").value;
        ch.form = formOf({region: s.region, merchant: s.merchant, ...proposal}); ch.saved = "";
        renderProfile(); toast(tr("The draft is ready: check it and save.", "Черновик готов: проверьте и сохраните."));
      } finally { ev.target.textContent = draftLabel; }
    });
    return;
  }
  const f = ch.form, regions = ch.roster.regions;
  const proposeLabel = tr("Propose", "Предложить");
  pane.innerHTML = `<div class="stack">
    ${!c.entry ? `<div class="notice">${tr(`The new entry goes to lore/npcs/${esc(ch.newFile)}: save it for the NPC to learn it.`, `Новая запись пойдёт в lore/npcs/${esc(ch.newFile)} — сохраните, чтобы NPC её узнал.`)}</div>` : ""}
    <div class="row">
      <label class="f" style="flex: 0 1 260px">${tr("Region", "Регион")}<select id="ch-region"><option value="">${tr("— none —", "— нет —")}</option>${regions.map((r) => `<option ${r === f.region ? "selected" : ""}>${esc(r)}</option>`).join("")}</select></label>
      <label class="c"><input type="checkbox" id="ch-merchant" ${f.merchant ? "checked" : ""}>${tr("Trades (barter window)", "Торгует (окно бартера)")}</label>
      <label class="c"><input type="checkbox" id="ch-speaks" ${f.speaks ? "checked" : ""}>${tr("A creature, but talks", "Существо, но говорит")}</label>
    </div>
    <div><div class="row" style="justify-content: space-between; margin-bottom: 8px"><h2>${tr("Bio", "Биография")}</h2>
      <span class="muted">${tr("in English, second person: \"You are…\"; {EditorID} becomes the name from the game", "по-английски, от второго лица: «You are…»; {EditorID} — имя из игры")}</span></div>
      <div class="stack" id="ch-parts"></div>
      <div class="row" style="margin-top: 8px"><button class="b s" id="ch-add-part">${tr("+ Part", "+ Часть")}</button>
        <button class="b s" id="ch-add-cond">${tr("+ Part with a condition", "+ Часть с условием")}</button></div></div>
    <label class="f">${tr("Manner of speech", "Манера речи")}<textarea class="prose" id="ch-speech">${esc(f.speech)}</textarea></label>
    <label class="f">${tr("Family", "Семья")} <span class="muted">${tr("one per line: the relative's EditorID: who they are to this NPC (mother, father, son, daughter, brother, sister, husband, wife)",
                                                                          "по строке: EditorID родственника: кто он этому NPC (mother, father, son, daughter, brother, sister, husband, wife)")}</span>
      <textarea class="prose" id="ch-family" placeholder="NVCCMrsWeathers: mother">${esc(f.family)}</textarea></label>
    <div><h2 style="margin-bottom: 8px">${tr("Gives and sells in conversation", "Отдаёт и продаёт в разговоре")}</h2>
      <table id="ch-goods"></table><button class="b s" id="ch-add-good" style="margin-top: 8px">${tr("+ Item", "+ Предмет")}</button></div>
    <div class="row">
      <button class="b main" id="ch-save">${tr("Save", "Сохранить")}</button>
      <button class="b" id="ch-revert">${tr("Undo edits", "Отменить правки")}</button>
      ${c.entry ? `<button class="b" id="ch-open-lore">${tr("Open the file in Lore", "Открыть файл в «Знаниях»")}</button><button class="b warn" id="ch-delete">${tr("Delete entry", "Удалить запись")}</button>` : ""}
      <span class="muted" id="ch-state"></span>
    </div>
    <div class="box" style="margin: 0"><div class="head"><h2>${tr("Rewrite with AI", "Переписать через ИИ")}</h2><span class="muted">${tr("the World knowledge role's model", "модель роли «Знания о мире»")}</span></div>
      <div class="body stack">
        <label class="f">${tr("What to change", "Что изменить")}<textarea class="prose" id="ch-ask" placeholder="${tr("e.g. make him meaner and add that he owes Chet caps; or empty to fill the [...] gaps and tighten the text",
                                                                                                      "например: сделай злее и добавь, что он должен крышки Чету; или пусто — дописать [...] и подтянуть текст")}"></textarea></label>
        <div class="row"><button class="b" id="ch-ask-go">${proposeLabel}</button></div>
        <div id="ch-proposal"></div>
      </div></div>
    ${c.text ? `<details><summary class="muted" style="cursor: pointer">${tr("How it is written in", "Как это записано в")} lore/${esc(c.file)}</summary>
      <pre class="out" style="border: 1px solid var(--line); margin-top: 8px">${c.text.split("\n").map(hlLine).join("\n")}</pre></details>` : ""}
  </div>`;
  renderParts(); renderGoods(); bindAutosize(pane);
  const sync = () => { $("ch-state").textContent = chDirty() ? UNSAVED : ""; };
  $("ch-region").onchange = (ev) => { f.region = ev.target.value; sync(); };
  $("ch-merchant").onchange = (ev) => { f.merchant = ev.target.checked; sync(); };
  $("ch-speaks").onchange = (ev) => { f.speaks = ev.target.checked; sync(); };
  $("ch-speech").oninput = (ev) => { f.speech = ev.target.value; sync(); };
  $("ch-family").oninput = (ev) => { f.family = ev.target.value; sync(); };
  pane.addEventListener("input", sync);
  $("ch-add-part").onclick = () => { f.bio.push({text: "", cond: ""}); renderParts(); sync(); };
  $("ch-add-cond").onclick = () => { f.bio.push({text: "", cond: "VXXX.done(10)"}); renderParts(); sync(); };
  $("ch-add-good").onclick = () => { f.goods.push({item: "", price: 0, max: 1}); renderGoods(); sync(); };
  $("ch-save").onclick = (ev) => busy(ev.target, saveCharacter);
  $("ch-revert").onclick = () => {
    if (c.entry) { ch.form = formOf(c.entry); ch.saved = JSON.stringify(ch.form); } else { ch.form = null; }
    ch.proposal = null; renderProfile();
  };
  if (c.entry) {
    $("ch-open-lore").onclick = () => openInLore(c.file, c.edid);
    $("ch-delete").onclick = (ev) => busy(ev.target, async () => {
      if (!confirm(tr(`Delete the entry ${c.edid} from lore/${c.file}? The comments above it go too.`, `Удалить запись ${c.edid} из lore/${c.file}? Комментарии над ней тоже уйдут.`))) return;
      const {applied} = await api("/api/characters/delete", {edid: c.edid});
      toast(tr("Entry deleted", "Запись удалена") + (applied ? tr(". Lore reloaded: ", ". Знания перечитаны: ") + applied : ""));
      await loadRoster(true); openCharacter(ch.id);
    });
  }
  $("ch-ask-go").onclick = (ev) => busy(ev.target, async () => {
    ev.target.textContent = tr("Thinking…", "Думаю…");
    try {
      const {proposal, warnings} = await api("/api/characters/ask", {edid: c.edid, entry: entryOf(f), instruction: $("ch-ask").value}, 180000);
      ch.proposal = proposal; ch.warnings = warnings || []; renderProposal();
    } finally { ev.target.textContent = proposeLabel; }
  });
  renderProposal(); sync();
}
function renderParts() {
  const f = ch.form;
  $("ch-parts").innerHTML = f.bio.map((p, i) => `<div class="part ${p.cond ? "cond" : ""}" data-i="${i}">
      <textarea class="prose" data-k="text" aria-label="${tr("Part", "Часть")} ${i + 1}">${esc(p.text)}</textarea>
      <div class="row">
        <input type="text" data-k="cond" value="${esc(p.cond)}" placeholder="${tr("always — or a condition: VCG02.done(50), not VMS16.completed", "всегда — или условие: VCG02.done(50), not VMS16.completed")}" aria-label="${tr("Condition", "Условие")}">
        <button class="b s" data-act="up" ${i ? "" : "disabled"} title="${tr("Up", "Выше")}">↑</button>
        <button class="b s" data-act="down" ${i < f.bio.length - 1 ? "" : "disabled"} title="${tr("Down", "Ниже")}">↓</button>
        <button class="b s" data-act="drop" title="${tr("Remove the part", "Убрать часть")}">✕</button>
      </div></div>`).join("") || `<div class="muted">${tr("No bio.", "Биографии нет.")}</div>`;
  bindAutosize($("ch-parts"));
  $("ch-parts").oninput = (ev) => {
    const part = ev.target.closest(".part");
    if (!part || !ev.target.dataset.k) return;
    f.bio[part.dataset.i][ev.target.dataset.k] = ev.target.value;
    if (ev.target.dataset.k === "cond") part.classList.toggle("cond", Boolean(ev.target.value.trim()));
  };
  $("ch-parts").onclick = (ev) => {
    const b = ev.target.closest("button[data-act]");
    if (!b) return;
    const i = Number(b.closest(".part").dataset.i), act = b.dataset.act;
    if (act === "drop") f.bio.splice(i, 1);
    else { const j = act === "up" ? i - 1 : i + 1; [f.bio[i], f.bio[j]] = [f.bio[j], f.bio[i]]; }
    renderParts(); $("ch-state").textContent = chDirty() ? UNSAVED : "";
  };
}
function renderGoods() {
  const f = ch.form;
  $("ch-goods").innerHTML = f.goods.length ? `<tr><th>${tr("Item (EditorID)", "Предмет (EditorID)")}</th><th>${tr("Caps each", "Крышек за штуку")}</th><th>${tr("At most at once", "Не больше за раз")}</th><th></th></tr>` +
    f.goods.map((g, i) => `<tr data-i="${i}"><td><input type="text" data-k="item" value="${esc(g.item)}" placeholder="WeapNVDynamite"></td>
      <td><input type="number" data-k="price" min="0" value="${esc(g.price)}"></td><td><input type="number" data-k="max" min="1" value="${esc(g.max)}"></td>
      <td><button class="b s" data-drop="${i}" title="${tr("Remove", "Убрать")}">✕</button></td></tr>`).join("")
    : `<tr><td class="muted" style="border: 0; padding-left: 0">${tr("Nothing. A price of 0 means \"only as a gift\".", "Ничего — цена 0 значит «только даром».")}</td></tr>`;
  $("ch-goods").oninput = (ev) => {
    const row = ev.target.closest("tr[data-i]");
    if (row && ev.target.dataset.k) f.goods[row.dataset.i][ev.target.dataset.k] = ev.target.value;
  };
  $("ch-goods").onclick = (ev) => {
    const b = ev.target.closest("button[data-drop]");
    if (b) { f.goods.splice(Number(b.dataset.drop), 1); renderGoods(); }
  };
}
async function saveCharacter() {
  const c = ch.card;
  const result = await api("/api/characters/save", {edid: c.edid, entry: entryOf(ch.form), file: c.entry ? "" : ch.newFile}, 60000);
  toast(tr(`Saved to lore/${result.file}`, `Сохранено в lore/${result.file}`) + (result.applied ? tr(". Lore reloaded: ", ". Знания перечитаны: ") + result.applied : ""));
  loreLoaded = false;  // the Lore tab reads the files again when opened
  await loadRoster(true);
  await openCharacter(c.edid.toLowerCase());
}
async function openInLore(file, edid) {
  showTab("lore");
  await loadLore();
  const b = [...$("files").querySelectorAll("button.npc")].find((n) => n.dataset.path === file && n.dataset.npc === edid);
  if (b) b.click();
}

// Words that differ between two texts: removed ones struck out, new ones highlighted.
function wordDiff(a, b) {
  const A = a.split(/(\s+)/).filter(Boolean), B = b.split(/(\s+)/).filter(Boolean);
  if (A.length * B.length > 400000) return `<del>${esc(a)}</del>\n<ins>${esc(b)}</ins>`;
  const n = A.length, m = B.length, L = Array.from({length: n + 1}, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  let i = 0, j = 0, out = "";
  while (i < n || j < m) {
    if (i < n && j < m && A[i] === B[j]) { out += esc(A[i]); i++; j++; }
    else if (j < m && (i === n || L[i][j + 1] >= L[i + 1][j])) { out += `<ins>${esc(B[j])}</ins>`; j++; }
    else { out += `<del>${esc(A[i])}</del>`; i++; }
  }
  return out;
}
function bioText(parts) {
  return parts.filter((p) => p.text.trim()).map((p) => (p.cond ? `[${tr("if", "если")} ${p.cond}] ` : "") + p.text.trim()).join("\n\n");
}
function renderProposal() {
  const box = $("ch-proposal");
  if (!box) return;
  if (!ch.proposal) { box.innerHTML = ""; return; }
  const next = formOf({...entryOf(ch.form), ...ch.proposal});
  box.innerHTML = `<div class="stack">
    ${(ch.warnings || []).map(w => `<div style="color: var(--err)">${esc(w)} ${tr("— see lore/REWRITING.md", "— см. lore/REWRITING.md")}</div>`).join("")}
    <div class="muted">${tr("The model's proposal:", "Предложение модели:")} <ins style="color: var(--ok); text-decoration: none">${tr("added", "новое")}</ins> ${tr("and", "и")} <del style="color: var(--err)">${tr("removed", "убранное")}</del>. ${tr("What you accept goes into the form; you save it yourself.", "Принятое попадёт в форму — сохраните его сами.")}</div>
    <div><h2 style="margin-bottom: 6px">${tr("Bio", "Биография")}</h2><div class="diff">${wordDiff(bioText(ch.form.bio), bioText(next.bio))}</div></div>
    <div><h2 style="margin-bottom: 6px">${tr("Manner of speech", "Манера речи")}</h2><div class="diff">${wordDiff(ch.form.speech, next.speech)}</div></div>
    <div class="row"><button class="b main" id="ch-accept">${tr("Accept into the form", "Принять в форму")}</button><button class="b" id="ch-reject">${tr("Reject", "Отклонить")}</button></div></div>`;
  $("ch-accept").onclick = () => { ch.form.bio = next.bio; ch.form.speech = next.speech; ch.proposal = null; renderProfile(); };
  $("ch-reject").onclick = () => { ch.proposal = null; renderProposal(); };
}

// ---- voice ----
async function renderVoice() {
  const c = ch.card, pane = $("ch-pane"), female = c.female ? "1" : "0";
  if (!c.voice) { pane.innerHTML = `<div class="muted">${tr("The voice type is unknown: the game didn't report it and the NPC catalog doesn't have it.", "Тип голоса неизвестен: игра его не сообщала, а в каталоге NPC его нет.")}</div>`; return; }
  pane.innerHTML = `<div class="muted">${tr("Preparing the voice sample…", "Готовлю образец голоса…")}</div>`;
  let v;
  try { v = await api(`/api/characters/voice?type=${encodeURIComponent(c.voice)}&female=${female}`, undefined, 120000); }
  catch (e) { pane.innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  if (ch.pane !== "voice" || ch.card !== c) return;
  const query = `type=${encodeURIComponent(c.voice)}&female=${female}`;
  const sayLabel = tr("Say it", "Произнести");
  const fallback = v.used && v.used.toLowerCase().replace(/^fnv_/, "") !== c.voice.toLowerCase()
    ? ` <span class="muted">${tr(`(no lines of its own — the fallback ${esc(v.used.replace(/^fnv_/, ""))} plays)`, `(своих реплик нет — звучит запасной ${esc(v.used.replace(/^fnv_/, ""))})`)}</span>` : "";
  pane.innerHTML = `<div class="stack">
    <dl class="kv"><dt>${tr("Voice type", "Тип голоса")}</dt><dd>${esc(c.voice)}${fallback}</dd>
      <dt>${tr("Engine", "Озвучка")}</dt><dd>${esc(v.engine || tr("off", "выключена"))}${v.state === "error" ? ` <span class="err">${esc(v.error)}</span>` : ""}</dd></dl>
    ${v.clip ? `<div><h2 style="margin-bottom: 6px">${tr("Sample from the game", "Образец из игры")}</h2><audio controls preload="none" src="/api/characters/voice/clip?${query}"></audio>
      <div class="muted">${v.single ? tr("One short line: Qwen3-TTS clones from it and its words.", "Одна короткая реплика: по ней и её словам клонирует Qwen3-TTS.")
                                    : tr("A few calm lines in a row: the voice is cloned from them.", "Несколько спокойных реплик подряд: по ним клонируется голос.")}</div></div>` : ""}
    ${v.single && v.clip ? `<label class="f">${tr("Sample words", "Слова образца")}<span class="hint">${tr("Qwen3-TTS clones worse with the wrong words. Whisper may have misheard — fix them by the sample.", "Qwen3-TTS клонирует хуже, если слова не те. Whisper мог ослышаться — поправьте по образцу.")}</span>
      <textarea class="prose" id="ch-words">${esc(v.words || "")}</textarea></label>
      <div class="row"><button class="b" id="ch-words-save">${tr("Save the words", "Сохранить слова")}</button></div>` : ""}
    <div><h2 style="margin-bottom: 6px">${tr("Try it", "Проверить")}</h2>
      <textarea class="prose" id="ch-test">${tr("Hello, Courier. Haven't seen you around here in a while.", "Привет, Курьер. Давно тебя здесь не было.")}</textarea>
      <div class="row" style="margin-top: 8px"><button class="b main" id="ch-test-go" ${v.state === "ready" ? "" : "disabled"}>${sayLabel}</button><span class="muted">${tr("plays here, in the browser", "звучит здесь, в браузере")}</span></div>
      <audio id="ch-test-audio" controls hidden style="margin-top: 8px"></audio></div>
  </div>`;
  bindAutosize(pane);
  if ($("ch-words-save")) $("ch-words-save").onclick = (ev) => busy(ev.target, async () => {
    await api("/api/characters/voice/words", {type: c.voice, female: c.female, text: $("ch-words").value});
    toast(tr("Words saved: the voice is cloned anew with the next line.", "Слова сохранены: голос клонируется заново при следующей реплике."));
  });
  $("ch-test-go").onclick = (ev) => busy(ev.target, async () => {
    ev.target.textContent = tr("Synthesizing…", "Синтезирую…");
    try {
      const response = await fetch("/api/characters/voice/test", {method: "POST", signal: AbortSignal.timeout(180000),
        headers: {"Content-Type": "application/json", "X-FNVAI": "1", "X-FNVAI-Lang": LANG},
        body: JSON.stringify({type: c.voice, female: c.female, text: $("ch-test").value})});
      if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || response.statusText);
      const audio = $("ch-test-audio");
      if (audio.src) URL.revokeObjectURL(audio.src);
      audio.src = URL.createObjectURL(await response.blob()); audio.hidden = false; audio.play();
    } finally { ev.target.textContent = sayLabel; }
  });
}

// ---- memory ----
function renderMemory() {
  const c = ch.card, pane = $("ch-pane");
  const folders = c.folders.length > 1 ? `<label class="f" style="max-width: 280px">${tr("Player", "Игрок")}<select id="ch-folder">${c.folders.map((f) =>
    `<option ${f === c.folder ? "selected" : ""}>${esc(f)}</option>`).join("")}</select></label>` : "";
  if (!c.memories.length) {
    pane.innerHTML = `<div class="stack">${folders}<div class="muted">${c.folder ? tr(`${esc(c.name)} remembers nothing about ${esc(c.folder)}.`, `${esc(c.name)} ничего не помнит о ${esc(c.folder)}.`)
                                                                                 : tr(`${esc(c.name)} remembers nothing.`, `${esc(c.name)} ничего не помнит.`)}</div></div>`;
  } else {
    pane.innerHTML = `<div class="stack">${folders}
      <input type="text" id="ch-mem-filter" placeholder="${tr("Find in memory", "Найти в памяти")}" aria-label="${tr("Find in memory", "Найти в памяти")}">
      ${c.memories.map((m, k) => `<div class="box" style="margin: 0" data-k="${k}">
        <div class="head"><h2>${c.memories.length > 1 ? tr("Actor ", "Актёр ") + m.ref.toString(16).toUpperCase().padStart(8, "0") : tr("What they remember", "Что помнит")}</h2>
          <span class="muted">${tr(`${m.lines.length} lines · ${m.gists.length} gists`, `${m.lines.length} реплик · ${m.gists.length} выжимок`)}${m.now !== null ? tr(" · now ", " · сейчас ") + gameTime(m.now) : ""}</span></div>
        <div class="body">
          <h2 style="margin-bottom: 4px">${tr("Long ago, in their own words", "Давнее, своими словами")}</h2>
          ${m.gists.map((g, i) => `<div class="mem" data-gist="${i}"><div class="text">${esc(g.text)}<div class="who">${gameTime(g.hours)}</div></div>
            <div class="btns"><button class="b s" data-act="edit-gist" title="${tr("Rewrite", "Переписать")}">✎</button><button class="b s" data-act="drop-gist" title="${tr("Forget", "Забыть")}">✕</button></div></div>`).join("")
            || `<div class="muted" style="padding: 6px 0">${tr("None yet: old lines are boiled down here when they fall out of the history.", "Пока нет: старые реплики сжимаются сюда, когда выпадают из истории.")}</div>`}
          <div class="row" style="margin: 8px 0 16px"><textarea class="prose" data-new placeholder="${tr("A new memory: \"The Courier saved me from the geckos\"", "Новое воспоминание: «Курьер спас меня от гекконов»")}" style="flex: 1 1 300px"></textarea>
            <button class="b s" data-act="add-gist">${tr("Add", "Добавить")}</button></div>
          <div class="row" style="justify-content: space-between"><h2>${tr("Recent lines", "Недавние реплики")}</h2><button class="b s" data-act="drop-lines">${tr("Forget the ticked ones", "Забыть отмеченные")}</button></div>
          ${m.lines.map((h, i) => `<label class="mem" data-line="${i}"><input type="checkbox">
            <div class="text"><div class="who">${esc(h.speaker || tr("[event]", "[событие]"))}${h.addressee ? " → " + esc(h.addressee) : ""} · ${gameTime(h.hours)}</div>${esc(h.text)}</div></label>`).join("")
            || `<div class="muted">${tr("None.", "Нет.")}</div>`}
        </div></div>`).join("")}</div>`;
  }
  bindAutosize(pane);
  if ($("ch-folder")) $("ch-folder").onchange = async (ev) => { ch.folder = ev.target.value; await loadRoster(true); openCharacter(ch.id); };
  if ($("ch-mem-filter")) $("ch-mem-filter").oninput = (ev) => {
    const needle = ev.target.value.trim().toLowerCase();
    for (const el of pane.querySelectorAll(".mem")) el.hidden = Boolean(needle) && !el.textContent.toLowerCase().includes(needle);
  };
  pane.onclick = (ev) => {
    const b = ev.target.closest("button[data-act]");
    if (!b) return;
    const box = b.closest("[data-k]"), m = c.memories[box.dataset.k];
    const send = (body, done) => busy(b, async () => {
      await api("/api/characters/memory", {folder: c.folder, ref: m.ref, ...body});
      toast(done); await openCharacter(ch.id); loadRoster(true);
    });
    const act = b.dataset.act;
    if (act === "drop-gist") send({action: "forget", gists: [Number(b.closest("[data-gist]").dataset.gist)]}, tr("Forgotten.", "Забыто."));
    if (act === "edit-gist") {
      const i = Number(b.closest("[data-gist]").dataset.gist), text = prompt(tr("How it is remembered now:", "Как это помнится теперь:"), m.gists[i].text);
      if (text && text.trim()) send({action: "write", position: i, text}, tr("Rewritten.", "Переписано."));
    }
    if (act === "add-gist") {
      const text = box.querySelector("textarea[data-new]").value;
      if (text.trim()) send({action: "write", text}, tr("Remembered.", "Запомнил."));
    }
    if (act === "drop-lines") {
      const lines = [...box.querySelectorAll("[data-line]")].filter((l) => l.querySelector("input").checked).map((l) => Number(l.dataset.line));
      if (lines.length) send({action: "forget", lines}, tr(`Lines forgotten: ${lines.length}.`, `Забыто реплик: ${lines.length}.`));
      else toast(tr("Tick the lines to forget.", "Отметьте реплики, которые забыть."));
    }
  };
}

// ---- game ----
function renderGame() {
  const c = ch.card, g = c.game, pane = $("ch-pane");
  const kv = (rows) => `<dl class="kv">${rows.filter(([, v]) => v !== undefined && v !== null && v !== "" && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => `<dt>${k}</dt><dd>${Array.isArray(v) ? v.map(esc).join(", ") : esc(v)}</dd>`).join("")}</dl>`;
  const parts = [];
  if (g) parts.push(`<div><h2 style="margin-bottom: 6px">${tr("From the game's files", "Из файлов игры")}</h2>${kv([
    [tr("Name", "Имя"), g.name], ["EditorID", g.edid], [tr("Form", "Форма"), g.key], [tr("Sex", "Пол"), sexWord(g.female)], [tr("Race", "Раса"), g.race], [tr("Voice", "Голос"), g.voice],
    [tr("Factions", "Фракции"), g.faction_names.map((n, i) => n === g.factions[i] ? n : `${n} (${g.factions[i]})`)], [tr("Stands at", "Где стоит"), g.places],
    [tr("Template", "Шаблон"), g.template], [tr("Placed", "Размещён"), g.refs.length ? tr(`${g.refs.length} times`, `${g.refs.length} раз`) : tr("no (by a script or a levelled list)", "нет (скриптом или уровневым списком)")]])}</div>`);
  for (const a of c.live) parts.push(`<div><h2 style="margin-bottom: 6px">${tr("In the game", "В игре")} · ${ago(a.seen_at)}${c.live.length > 1 ? " · " + a.ref_id.toString(16).toUpperCase() : ""}</h2>${kv([
    [tr("Where", "Где"), a.location], [tr("Health", "Здоровье"), a.health !== null && a.health !== undefined ? Math.round(a.health * 100) + "%" : ""],
    [tr("Fight", "Бой"), a.fighting_player ? tr("fighting you", "дерётся с вами") : a.in_combat ? tr("in combat", "в бою") : tr("calm", "спокоен")], [tr("Caps", "Крышки"), a.caps],
    [tr("Weapon", "Оружие"), a.weapon ? a.weapon + (a.weapon_out ? tr(" (drawn)", " (в руках)") : "") : ""],
    [tr("Wearing", "Одет"), a.wearing], [tr("Factions", "Фракции"), a.factions.map((f) => f.name + (f.reputation ? tr(` — you are "${f.reputation}" to them`, ` — вы для них «${f.reputation}»`) : "") +
                                                                                        (f.grudge.length ? tr(" — grudge: ", " — обида: ") + f.grudge.join(", ") : ""))]])}</div>`);
  pane.innerHTML = parts.join("") || `<div class="muted">${tr("Neither the game nor the NPC catalog knows anything about them. The catalog is built from the game's files once the game has connected.",
                                                               "Ни игра, ни каталог NPC о нём ничего не знают. Каталог строится из файлов игры, когда она хоть раз подключалась.")}</div>`;
}

// ---- new character from the game ----
$("ch-new").onclick = () => {
  if (chDirty() && !confirm(tr("The card has unsaved edits. Leave?", "В карточке есть несохранённые правки. Уйти?"))) return;
  ch.id = null; ch.card = null; ch.form = null; markCurrent();
  const typeMore = tr("Start typing.", "Начните печатать.");
  $("ch-card").innerHTML = `<div class="box"><div class="head"><h2>${tr("The game's NPCs", "NPC игры")}</h2><span class="muted">${ch.roster ? tr(`${ch.roster.catalog} in the catalog`, `${ch.roster.catalog} в каталоге`) : ""}</span></div>
    <div class="body stack"><input type="text" id="ch-search" placeholder="${tr("Name or EditorID, e.g. Ringo or GSRingo", "Имя или EditorID, например «Ринго» или GSRingo")}" aria-label="${tr("Find a game NPC", "Найти NPC игры")}">
      <div id="ch-found" class="muted">${typeMore}</div></div></div>`;
  let timer;
  $("ch-search").focus();
  $("ch-search").oninput = (ev) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = ev.target.value.trim();
      if (q.length < 2) { $("ch-found").textContent = typeMore; return; }
      try {
        const {found} = await api("/api/characters/search?q=" + encodeURIComponent(q), undefined, 60000);
        $("ch-found").innerHTML = found.length ? `<table><tr><th>${tr("Name", "Имя")}</th><th>EditorID</th><th>${tr("Where", "Где")}</th><th></th></tr>${found.map((n) =>
          `<tr><td>${esc(n.name)}</td><td>${esc(n.edid)}</td><td class="muted">${esc(n.places.join(", "))}</td>
           <td><button class="b s" data-edid="${esc(n.edid)}">${n.in_library ? tr("Open", "Открыть") : tr("Create", "Создать")}</button></td></tr>`).join("")}</table>`
          : tr("Nobody.", "Никого.");
      } catch (e) { $("ch-found").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
    }, 250);
  };
  $("ch-found").onclick = (ev) => {
    const b = ev.target.closest("button[data-edid]");
    if (b) openCharacter(b.dataset.edid.toLowerCase(), "profile");
  };
};

// ---- keys and start ----
document.addEventListener("keydown", (ev) => {
  if (!(ev.ctrlKey || ev.metaKey) || ev.key !== "s") return;
  const tab = document.querySelector("section[data-tab]:not([hidden])")?.dataset.tab;
  if (tab === "characters" && ch.form && ch.pane === "profile") { ev.preventDefault(); busy($("ch-save"), saveCharacter); }
  else if (SETTINGS_TABS.includes(tab)) { ev.preventDefault(); $("save-config").click(); }
});
window.addEventListener("beforeunload", (ev) => {
  if ((currentFile && $("text").value !== savedText) || chDirty() || configDirty()) ev.preventDefault();
});

$("wipe-go").onclick = (ev) => busy(ev.target, wipeCache);
loadConfig();
pollStatus();
{
  const [hashTab, id, pane] = location.hash.slice(1).split("/");  // #characters/gssunnysmiles/voice opens that card
  const tab = OLD_TABS[hashTab] || hashTab;
  showTab(TABS.some(([t]) => t === tab) ? tab : "status");
  if (tab === "characters" && id) (ch.loading || loadRoster()).then(() => ch.roster && openCharacter(decodeURIComponent(id), pane));
}
