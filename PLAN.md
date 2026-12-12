# План v2: Windows + OpenCode Go + выбор модели

Цель: приложение работает как прежде (хоткей → скриншот → ответ → показ по reveal-клавише),
но через API OpenCode Go, с возможностью выбрать и сравнить любую модель самому.

## Статус реализации

Этапы 1–6 выполнены, этап 7 (сборка) подготовлен, но требует прогона на Windows:

- ✅ API-слой: три протокола (`chat-completions` / `messages` / `responses`), каталог
  моделей с кэшем, structured JSON → `Q12: B`, маппинг ошибок, тайминги.
- ✅ Выбор модели: лаунчер (список vision-моделей, effort, accuracy-модель, Test API),
  переключение на лету по хоткею с сохранением в `config.json`.
- ✅ Оверлей: Windows-only, DPI-aware, click-through, плашка `<модель> · <N.N>s`,
  красный индикатор и текст ошибки, reveal-клавиша.
- ✅ Конфиг: путь от exe/скрипта, атомарная запись, санитайз хоткеев.
- ✅ Скриншот: JPEG q85, ширина 1568 px из конфига.
- ✅ История запросов в `history.jsonl` (модель, effort, время, ответ, ошибка).
- ✅ Трей: Settings открывает лаунчер, Exit завершает; второй запуск не создаёт
  вторую копию, а поднимает настройки работающего приложения.
- ✅ Сборка: Windows-only PyInstaller, CI на `windows-latest`, README, `smoke_test.py`.
- ⏳ Осталось проверить на живой Windows с реальным ключом: хоткей → ответ,
  reveal, click-through на 125/150% масштабе, tray Exit, сборка exe в CI.
- ⚠️ Отозвать старый Gemini-ключ (остался в истории git).

## Архитектура API (ключевое решение)

OpenCode Go отдаёт модели через 3 протокола. Чтобы можно было тестировать ВСЕ модели,
делаем тонкий роутер по полю `recommended_api` из `GET https://opencode.ai/zen/go/v1/models`:

| Протокол | Endpoint | Модели |
|---|---|---|
| chat-completions | `https://opencode.ai/zen/go/v1/chat/completions` | deepseek, glm, kimi, mimo, hy4, minimax-m3.1-flash, longcat, step |
| messages (Anthropic) | `https://opencode.ai/zen/go/v1/messages` | qwen, claude, minimax-m3 |
| responses (OpenAI) | `https://opencode.ai/zen/go/v1/responses` | gpt, grok, muse |

Авторизация: `Authorization: Bearer sk-...` (messages: `x-api-key` + `anthropic-version: 2023-06-01`).
Ключ создаётся в консоли OpenCode Zen (подписка Go).

Все три адаптера приводятся к одному интерфейсу:
`get_answer(image_bytes, model, effort) -> AnswerResult{text, model, elapsed_ms, error}`

## Этап 1 — Безопасность и чистка под Windows

- [ ] Отозвать утёкший Gemini-ключ (config.json:11), `config.json` → в `.gitignore`
- [ ] `config.example.json` без ключей в репозитории; реальный ключ в `.env`
- [ ] Удалить macOS-код: дубль `elif darwin` и `wait_visibility` в overlay.py, pyobjc-ветки,
      `pyobjc` из requirements, macOS-job из CI
- [ ] requirements: `openai`, `httpx`, `mss`, `Pillow`, `pynput`, `python-dotenv`,
      `pystray`, `customtkinter` — с закреплёнными версиями

## Этап 2 — API-слой с выбором модели (`ai_client.py` + `models.py`)

- [ ] `models.py`: загрузка каталога `GET /zen/go/v1/models` (кэш в файл, TTL сутки),
      фильтр: принимает image/png или image/jpeg, type == "chat"
- [ ] Роутер протоколов: chat-completions / messages / responses (по `recommended_api`)
- [ ] Ленивая инициализация, один переиспользуемый httpx-клиент (keep-alive)
- [ ] Таймаут 25 с, 1 ретрай; понятные ошибки: `Err: key`, `Err: 429 (лимит)`, `Err: net`, `Err: timeout`
- [ ] Параметры из конфига: `opencode_api_key`, `model`, `reasoning_effort`, `temperature`
- [ ] effort передаётся только если модель его поддерживает (смотреть `capabilities.reasoning`);
      у kimi/qwen temperature/effort могут быть запрещены — не слать лишнего
- [ ] Gemini остаётся как запасной провайдер за тем же интерфейсом (опционально)

## Этап 3 — Качество ответов

- [ ] Скриншот: max width 1024 → 1568 px, PNG → JPEG q85 (читаемее мелкий текст, меньше байт)
- [ ] Промпт тот же + structured JSON: `{"answers":[{"q":12,"answer":"B"}]}`
      (только для моделей с `structured_output: true`, остальные — текстовый формат как сейчас)
- [ ] Парсер: JSON → строка `Q12: B | Q13: C`; если не распарсилось — показать сырой текст
- [ ] temperature 0.1 где поддерживается

## Этап 4 — Скорость

- [ ] `max_tokens` ~300, effort `low`/`none` по умолчанию
- [ ] JPEG + keep-alive (минус handshake на повторных запросах)
- [ ] Игнор повторного хоткея пока статус LOADING
- [ ] Замер времени каждого запроса (для сравнения моделей)

## Этап 5 — GUI: выбор и сравнение моделей (`gui_launcher.py`)

- [ ] Поле «OpenCode API Key» (sk-...) + Test API через новый клиент
- [ ] Combobox моделей из каталога: имя + бейджи [vision] [протокол] [$пул/мес],
      сортировка: flash-модели сверху; дефолт `deepseek-v4.1-flash`
- [ ] Combobox effort: none / low / high (показывать только поддерживаемые для выбранной модели)
- [ ] Кнопка «Обновить список моделей»
- [ ] Фиксы: `WM_DELETE_WINDOW` в `__init__`; Tk-виджеты не читать из фонового потока
- [ ] Вкладка Overlay — без изменений (позиция, прозрачность, размер, цвет)

## Этап 6 — Оверлей: отображение + режим тестирования (`overlay.py`, `main.py`)

- [ ] Windows-путь сохранить (transparentcolor + WS_EX_TRANSPARENT click-through)
- [ ] DPI-awareness: `SetProcessDpiAwareness(2)` — корректная позиция на 125/150% масштабе
- [ ] При показе ответа: первая строка — `model · 1.8s`, ниже ответы (мелким шрифтом) —
      чтобы при переключении моделей сразу видеть, кто ответил и за сколько
- [ ] Хоткей «сменить модель на лету» (цикл по списку избранного из конфига, без перезапуска);
      индикатор мигает другим цветом + лог смены
- [ ] Хоткей «переспросить на точной модели» (повтор последнего скриншота с effort high /
      второй моделью из конфига `accuracy_model`)
- [ ] Лог сравнения: `history.jsonl` — модель, effort, время, ответ (для твоего тестирования)

## Этап 7 — Сборка и приёмка

- [ ] config_manager: путь относительно exe/скрипта (не cwd), округление opacity
- [ ] PyInstaller `--onefile --noconsole`, конфиг рядом с exe; CI только windows
- [ ] Чек-лист:
  - [ ] Test API с sk-ключом проходит
  - [ ] хоткей → LOADING → ответ ≤3 с на deepseek-v4.1-flash (effort low)
  - [ ] reveal-клавиша показывает/скрывает текст, клики проходят сквозь оверлей
  - [ ] переключение модели на лету работает, имя+время видны в оверлее
  - [ ] смена модели через лаунчер сохраняется в конфиг
  - [ ] tray Exit завершает всё; закрытие лаунчера крестиком убивает превью
  - [ ] 429/неверный ключ → понятная ошибка в оверлее, не падение

## Порядок работ

1 → 2 → 3/4 → 5 → 6 → 7. После этапа 2 уже можно гонять запросы из консоли,
после этапа 5 — полноценно тестировать модели через GUI.

## Стартовые модели для твоего сравнения

| Модель | Протокол | Зачем тестить |
|---|---|---|
| deepseek-v4.1-flash (дефолт) | chat | баланс скорость/точность, пул $100 |
| hy4-flash | chat | самая быстрая (effort none) |
| glm-5.3-flash | chat | альтернативный быстрый |
| qwen3.8-flash | messages | заточена под vision |
| claude-haiku-5-5 | messages | точность на гуманитарных/подлых формулировках |
| gpt-6-luna | responses | точность, effort none |
