# CONTRACTS — общий контракт модулей (обязателен для всех агентов)

Цель: `PLAN.md`. Платформа: **Windows**. Python 3.11 (CI). Без новых зависимостей:
HTTP только через stdlib (`urllib.request`, `json`, `base64`), Tk — `customtkinter`/`tkinter`.

## Владение файлами (НЕ редактировать чужие)

| Агент | Файлы |
|---|---|
| A (api) | `ai_client.py`, `models.py`, `list_models.py`, `cli_test.py` |
| B (gui) | `gui_launcher.py` |
| C (overlay) | `overlay.py`, `main.py`, `history.py` |
| D (platform) | `config_manager.py`, `screen_capture.py`, `requirements.txt`, `.gitignore`, `config.example.json`, `config.json`, `build_exe.py`, `.github/workflows/build.yml`, `README.md`, `smoke_test.py` |

## config.json (схема, владелец — D)

```json
{
  "provider": "opencode",
  "opencode_api_key": "",
  "gemini_api_key": "",
  "model": "deepseek-v4.1-flash",
  "accuracy_model": "claude-haiku-5-5",
  "reasoning_effort": "low",
  "favorite_models": ["deepseek-v4.1-flash", "hy4-flash", "glm-5.3-flash", "claude-haiku-5-5"],
  "trigger_hotkey": "<ctrl>+<alt>+z",
  "reveal_hotkey": "<alt>",
  "cycle_model_hotkey": "<ctrl>+<alt>+m",
  "retry_hotkey": "<ctrl>+<alt>+r",
  "overlay_position": "Top-Right",
  "overlay_offset_x": 50,
  "overlay_offset_y": 20,
  "overlay_opacity": 0.8,
  "overlay_size": 12,
  "overlay_font_size": 12,
  "overlay_text_color": "#00FF00",
  "max_image_width": 1568,
  "history_file": "history.jsonl",
  "log_level": "INFO"
}
```

`trigger_hotkey` обязан содержать обычную клавишу (не только модификаторы) — иначе `GlobalHotKeys` падает.
Все ключи с дефолтами; `load_config()` мержит недостающие ключи.

## config_manager.py (владелец — D)

```python
CONFIG_PATH: pathlib.Path   # рядом с exe при frozen, иначе рядом со скриптом
def load_config() -> dict    # merge с DEFAULT_CONFIG, не падать на битом json
def save_config(cfg: dict) -> None
def get_config_path() -> pathlib.Path
DEFAULT_CONFIG: dict         # ровно схема выше
```

## screen_capture.py (владелец — D)

```python
def capture_screen(max_width: int | None = None) -> bytes
```
Возвращает **JPEG bytes** (quality=85). `max_width` по умолчанию из конфига (`max_image_width`, 1568).
Первый монитор, RGBA/BGRA → RGB, LANCZOS resize. Ошибку `mss.exception.ScreenShotError`
пробрасывать наверх с понятным текстом (права/нет монитора).

## models.py (владелец — A)

```python
@dataclass(frozen=True)
class ModelInfo:
    id: str
    name: str
    api: str                  # "chat" | "messages" | "responses"
    supports_images: bool
    efforts: tuple[str, ...]  # пустой tuple = reasoning не настраивается
    supports_effort: bool
    supports_temperature: bool
    structured_output: bool
    monthly_limit_usd: int | None
    family: str

def get_models(force_refresh: bool = False) -> list[ModelInfo]   # кэш в файле models_cache.json, TTL 24ч
def get_vision_models() -> list[ModelInfo]                       # только supports_images, type=="chat"
def get_model(model_id: str) -> ModelInfo | None
```
Каталог: `GET https://opencode.ai/zen/go/v1/models`. `api` = `recommended_api`
(`chat-completions`→`"chat"`, `messages`→`"messages"`, `responses`→`"responses"`).
`monthly_limit_usd` = `go.monthly_usage["go"]`. Без сети и без кэша — вернуть `[]`, не бросать.

## ai_client.py (владелец — A)

```python
@dataclass
class AnswerResult:
    text: str
    model: str
    elapsed_ms: int
    error: str | None = None   # None | "key" | "limit" | "net" | "timeout" | "model" | "unknown"

def get_answer(image_bytes: bytes, model: str | None = None,
               effort: str | None = None, provider: str | None = None) -> AnswerResult
def test_api(model: str | None = None) -> tuple[bool, str]   # (ok, человекочитаемое сообщение)
def get_current_model() -> str
```
- Base URL: `https://opencode.ai/zen/go/v1`. Auth: `Authorization: Bearer <key>`.
  Для `messages`: `x-api-key` + `anthropic-version: 2023-06-01`.
- `provider="gemini"` — старая ветка через Gemini REST (stdlib), если `gemini_api_key` задан.
- Ленивая инициализация: **никаких** `raise` на импорте. Ключ берётся из конфига, затем `OPENCODE_API_KEY` env.
- Таймаут 25 с, 1 ретрай только на сетевые/5xx. HTTP 401/403 → `"key"`, 429 → `"limit"`,
  400 с текстом про model → `"model"`.
- `effort` передавать только если `supports_effort`; `temperature` — только если `supports_temperature`.
- Prompt: JSON-схема ответа, если `structured_output`, иначе текстовый формат `Q12: B | Q13: C`.
- `text` в `AnswerResult` — **уже готовый к показу** текст (JSON распарсен в `Q12: B | Q13: C`,
  при неудаче — сырой ответ). Не бросать исключений наружу.

## Очередь UI (контракт main ↔ overlay)

`ui_queue.put((action, payload))`:

| action | payload |
|---|---|
| `"status"` | `"IDLE"` \| `"LOADING"` \| `"READY"` |
| `"answer"` | `{"text": str, "model": str, "elapsed_ms": int}` |
| `"error"` | `str` (короткая причина, напр. `"limit"`) |
| `"alt"` | `bool` |
| `"exit"` | `None` |

Overlay показывает: первая строка `<model> · <seconds>s`, ниже `text`.

## history.py (владелец — C)

```python
def log_result(path: str, model: str, effort: str | None,
               elapsed_ms: int, answer: str, error: str | None) -> None
```
Одна JSON-строка в `history.jsonl`, потокобезопасно, ошибки записи глотать.
