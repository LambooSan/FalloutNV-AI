# Библиотека знаний: формат и работа с ней

Всё, что NPC знают, лежит в YAML-файлах в `companion/lore/`. Фоновый процесс читает их при запуске;
после правок его достаточно перезапустить.

```
companion/lore/
├─ world.yaml            общие знания всего Мохаве, короткие имена мест, глоссарий
├─ factions.yaml         строка о фракции для её членов
├─ regions/*.yaml        что знают жители района (Гудспрингс, Примм…)
├─ npcs/*.yaml           биографии отдельных NPC: файлов сколько угодно, читаются все
└─ schema/               схема для подсказок и проверки в редакторе
```

## Порядок работы

1. **Заготовки из игры.** Генератор находит NPC и пишет для каждого запись с ключом и комментарием
   (имя в вашей локализации, пол, раса, тип голоса, фракции, где стоит):
   ```powershell
   cd F:\FalloutNV-AI\companion
   .venv\Scripts\python tools\lore_stub.py --data-dir D:/Game/FNVEE/Data --edid Primm --out lore/npcs/primm.yaml
   ```
   Отбор: `--edid Primm` (начало EditorID — лучше всего для города), `--name Ринго` (часть имени),
   `--near Новак` (часть названия места). Уже описанные NPC, массовка с одинаковыми именами и трупы
   пропускаются; `--generic` включает и их. Без `--out` записи печатаются на экран.
2. **Заполнить** `[...]` в заготовках: биографию, манеру речи, регион.
3. **Проверить** библиотеку на ошибки:
   ```powershell
   .venv\Scripts\python tools\lore_check.py --data-dir D:/Game/FNVEE/Data
   ```
4. **Перезапустить** фоновый процесс.

В VS Code с расширением YAML (Red Hat) поля подсказываются и проверяются прямо при наборе: первая строка
файла NPC — `# yaml-language-server: $schema=../schema/npcs.schema.json`.

## NPC: `npcs/*.yaml`

Ключ записи — **EditorID** NPC из ESM, не имя: EditorID одинаковый во всех локализациях.

```yaml
GSSunnySmiles:
  region: goodsprings
  bio:
    - >-
      You are a young woman from {Goodsprings}, a crack shot and hunter.
      Your dog {GSCheyenne} is always at your side.
    - text: Geckos have been bothering the town's spring and you mean to clear them.
      if: not VCG02.done(50)
    - text: You fought beside the courier against {GSJoeCobb}'s Powder Gangers, and you won.
      if: VMS16.completed
  speech: Upbeat, friendly and direct; practical advice, no fuss.
  merchant: false
  goods:
    - {item: WeapNVDynamite, price: 25, max: 10}
  speaks: true
```

| Поле | Что это |
|---|---|
| `bio` | Кто NPC, чем занят, что знает. Строка или список частей; часть с `if:` действует только при условии |
| `speech` | Как говорит (тон, манера, словечки). Тоже строка или список |
| `region` | ID региона из `regions/`: его факты NPC знает, даже когда он не дома |
| `merchant` | `true` — может открыть обычное окно торговли игры |
| `goods` | Что может отдать или продать в разговоре: `item` — EditorID предмета, `price` — крышек за штуку (0 — только даром), `max` — сколько максимум за раз. Сначала берётся из инвентаря NPC, остальное — «из запаса» |
| `speaks` | Только для существ и роботов: без `true` они не говорят (Виктор — `true`, собака — нет) |

Других полей нет; лишнее поле — ошибка в `lore_check`.

### Как писать биографию

- **По-английски, от второго лица** («You are…»): так модели лучше всего держат роль. Отвечает NPC всё
  равно на языке игры.
- **Коротко и по делу**: 2–5 предложений. Всё, что в биографии, модель читает перед каждой репликой.
- **Только то, что этот человек знает и думает.** Не спойлеры квестов, о которых он знать не может.
- **Отношения с соседями** называйте через `{EditorID}`: «You like {GSTrudy}».
- Если что-то меняется по ходу сюжета — отдельной частью с `if:`.

## Названия: `{EditorID}` и `{Alias}`

В любом тексте `{EditorID}` заменяется названием из вашей локализации: `{GSTrudy}` → «Труди»,
`{GSProspectorSaloonInterior}` → «Салун "Старатель"». Модель говорит так же, как подписано в игре,
и склоняет названия.

У городов и мест на карте EditorID часто нет (у метки Гудспрингса его нет вовсе). Для них в `world.yaml`
есть раздел `names:` — короткое имя → форма `Файл.esm:ID`:

```yaml
names:
  Goodsprings: FalloutNV.esm:0CDF51
  Primm: FalloutNV.esm:0CDF46
```

Неизвестный плейсхолдер читается как английские слова (`{PrimmMayor}` → «Primm Mayor») — `lore_check`
предупреждает о таком.

**Не ставьте `{…}` на ячейки вида «Гудспрингс - магазин»**: в речи это звучит коряво. Пишите такие места
словами («the general store»).

## Условия по квестам: `if:`

| Запись | Когда верно |
|---|---|
| `VCG02.done(50)` | стадия 50 квеста VCG02 выполнена |
| `VMS16.completed` | квест завершён |
| `VMS16.running` | квест идёт |
| `not VCG02.done(50)` | любое из них с `not` — наоборот |
| `[VMS16.done(10), not VMS16.completed]` | список — должны выполняться все |

Квест — по EditorID. Фоновый процесс сам находит все упомянутые квесты и просит плагин сообщать
их состояние с каждой репликой.

**Что значит стадия**, смотрите в FNVEdit (`D:\Game\FNVEE\FNVEdit`): у записи квеста стадии — `INDX`,
понятнее всего их комментарии в скриптах стадий и цели квеста (`QOBJ`/`NNAM`).

## Регион: `regions/*.yaml`

```yaml
id: goodsprings
cell_prefixes: [GS, Goodsprings]   # NPC в ячейке, EditorID которой начинается так, — «в регионе»
facts:
  - "{Goodsprings} is a small settlement in the hills of the southwest Mojave."
  - text: "{GSRingo} is hiding in the gas station."
    if: not VMS16.completed
```

Факты региона знают все, кто в нём стоит, и все, у кого `region:` указывает на него.

## Фракции: `factions.yaml`

```yaml
NCRFactionNV: "You serve with or support the New California Republic."
```

Ключ — EditorID фракции. Член фракции получает эту строку как часть того, кто он. Фракции, которых нет
в файле (служебные), ни на что не влияют.

## Весь мир: `world.yaml`

| Раздел | Что это |
|---|---|
| `facts` | Что знают все в Мохаве. Коротко: идёт в каждый промпт |
| `names` | Короткие имена для мест без EditorID (см. выше) |
| `glossary` | Как называть термины на языке игры: `Powder Gangers: Подрывники`. Только для своего языка (`ru:`) |
| `speech_words` | Слова-подсказки распознаванию речи (`гекконы`, `крышки`…) |

Имена в `glossary` для русского взяты из имён NPC в русском `FalloutNV.esm` («Боец НКР»,
«Охранник „Красного каравана“») — так NPC называют фракции так же, как подписи в игре.
