"""Загрузка и сохранение config.json.

Путь к конфигу не зависит от текущей рабочей директории:
* frozen (PyInstaller, --onefile) — рядом с exe (`sys.executable`);
* обычный запуск из исходников — рядом с этим файлом.

Запись атомарная: сначала временный файл в той же директории, затем `os.replace`.
Недостающие ключи мержатся из `DEFAULT_CONFIG`, лишние пользовательские ключи
сохраняются как есть.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

CONFIG_FILENAME = "config.json"

#: Полная схема конфига. Любое отсутствующее в файле поле берётся отсюда.
DEFAULT_CONFIG: dict = {
    "provider": "opencode",
    "opencode_api_key": "",
    "opencode_session_id": "",
    "gemini_api_key": "",
    "model": "deepseek-v4.1-flash",
    "accuracy_model": "claude-haiku-5-5",
    "reasoning_effort": "low",
    "favorite_models": [
        "deepseek-v4.1-flash",
        "hy4-flash",
        "glm-5.3-flash",
        "claude-haiku-5-5",
    ],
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
    "max_tokens": 4096,
    "history_file": "history.jsonl",
    "log_level": "INFO",
}

#: Допустимые "чистые" модификаторы pynput. Комбинация только из них ломает GlobalHotKeys.
_MODIFIER_KEYS = {"<ctrl>", "<alt>", "<shift>", "<cmd>"}


def _default_config_dir() -> Path:
    """Директория конфига: рядом с exe при сборке, иначе рядом со скриптом."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


#: Модульная переменная, а не функция: тесты/скрипты могут её подменить.
CONFIG_PATH: Path = _default_config_dir() / CONFIG_FILENAME


def get_config_path() -> Path:
    """Путь к действующему config.json."""
    return CONFIG_PATH


def _sanitize_trigger_hotkey(value: object) -> str:
    """Гарантирует, что trigger_hotkey содержит обычную клавишу, а не только модификаторы."""
    default = DEFAULT_CONFIG["trigger_hotkey"]
    if not isinstance(value, str) or not value.strip():
        logger.warning(
            "trigger_hotkey=%r пустой или не строка — использую %s", value, default
        )
        return default

    hotkey = value.strip()
    parts = [part.strip().lower() for part in hotkey.split("+") if part.strip()]
    if not parts or all(part in _MODIFIER_KEYS for part in parts):
        logger.warning(
            "trigger_hotkey=%r состоит только из модификаторов — GlobalHotKeys с ним падает. "
            "Использую %s",
            value,
            default,
        )
        return default
    return hotkey


def _sanitize_opacity(value: object) -> float:
    """Округляет прозрачность до 2 знаков; мусор заменяет значением по умолчанию."""
    default = DEFAULT_CONFIG["overlay_opacity"]
    try:
        opacity = round(float(value), 2)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning("overlay_opacity=%r не число — использую %s", value, default)
        return default
    # NaN != NaN, бесконечность не проходит сравнение с 1.0.
    if opacity != opacity or not 0.0 <= opacity <= 1.0:
        logger.warning(
            "overlay_opacity=%r вне диапазона 0..1 — использую %s", value, default
        )
        return default
    return opacity


def _sanitize(cfg: dict) -> dict:
    """Приводит загруженный конфиг к безопасному виду. Мутирует переданный словарь."""
    cfg["overlay_opacity"] = _sanitize_opacity(
        cfg.get("overlay_opacity", DEFAULT_CONFIG["overlay_opacity"])
    )
    cfg["trigger_hotkey"] = _sanitize_trigger_hotkey(cfg.get("trigger_hotkey"))
    return cfg


def load_config() -> dict:
    """Читает config.json и мержит его с DEFAULT_CONFIG.

    Никогда не бросает исключений: битый или отсутствующий файл — лог + дефолты.
    """
    path = CONFIG_PATH

    if not path.exists():
        logger.info("Конфиг %s не найден — создаю с настройками по умолчанию.", path)
        fresh = copy.deepcopy(DEFAULT_CONFIG)
        save_config(fresh)
        return _sanitize(copy.deepcopy(DEFAULT_CONFIG))

    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("ожидался JSON-объект")
    except (json.JSONDecodeError, ValueError, OSError, UnicodeDecodeError) as exc:
        logger.error(
            "Не удалось прочитать %s (%s) — беру настройки по умолчанию.", path, exc
        )
        return _sanitize(copy.deepcopy(DEFAULT_CONFIG))

    merged = copy.deepcopy(DEFAULT_CONFIG)
    merged.update(data)  # пользовательские и неизвестные ключи сохраняются
    return _sanitize(merged)


def save_config(cfg: dict) -> None:
    """Атомарно пишет конфиг: временный файл рядом, затем os.replace()."""
    path = Path(CONFIG_PATH)
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".config-", suffix=".tmp", dir=str(path.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=4)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
        logger.info("Конфиг сохранён: %s", path)
    except (OSError, TypeError, ValueError) as exc:
        logger.error("Не удалось сохранить конфиг %s: %s", path, exc)
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


if __name__ == "__main__":  # ручная проверка: python config_manager.py
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(load_config(), ensure_ascii=False, indent=4))
