"""Единая настройка логов для всех компонентов приложения.

Логи всегда пишутся в папку `logs/` рядом с exe (или рядом с исходниками):

* ``logs/app.log``   — всё подряд, уровень DEBUG (ротация 2 МБ x 5);
* ``logs/error.log`` — только WARNING и выше, для быстрого разбора;
* ``logs/crash.log`` — нативные падения (faulthandler), если процесс упал жёстко.

Файл пишется даже когда приложение запущено через ``pythonw.exe`` и консоли нет.
"""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import platform
import sys
import threading
from pathlib import Path

LOG_DIR_NAME = "logs"
APP_LOG = "app.log"
ERROR_LOG = "error.log"
CRASH_LOG = "crash.log"
MAX_BYTES = 2_000_000
BACKUP_COUNT = 5
FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"

_installed: list[logging.Handler] = []
_crash_file = None
_component = "app"


def get_base_dir() -> Path:
    """Директория exe при сборке, иначе директория этого файла (не cwd)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_log_dir() -> Path:
    """Папка logs/, создаётся при необходимости. При ошибке — рядом с exe."""
    directory = get_base_dir() / LOG_DIR_NAME
    try:
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    except OSError:
        return get_base_dir()


def _config_level(default: str = "INFO") -> int:
    try:
        from config_manager import load_config

        name = str(load_config().get("log_level") or default).strip().upper()
    except Exception:
        name = default
    if name in ("", "IDLE"):
        name = "INFO"
    return getattr(logging, name, logging.INFO)


def _install_crash_hooks(log_dir: Path) -> None:
    """Логируем необработанные исключения, в том числе из потоков и Tk."""

    def _excepthook(exc_type, exc, tb):
        logging.getLogger("crash").error(
            "Необработанное исключение", exc_info=(exc_type, exc, tb)
        )
        sys.__excepthook__(exc_type, exc, tb)

    def _thread_excepthook(args):
        name = getattr(args.thread, "name", "?")
        logging.getLogger("crash").error(
            "Необработанное исключение в потоке %s", name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _excepthook
    try:
        threading.excepthook = _thread_excepthook
    except Exception:
        pass

    global _crash_file
    try:
        if _crash_file is None:
            _crash_file = open(log_dir / CRASH_LOG, "a", encoding="utf-8")
            faulthandler.enable(file=_crash_file, all_threads=True)
    except Exception:
        logging.getLogger(__name__).debug("faulthandler недоступен", exc_info=True)


def install_tk_exception_hook(root) -> None:
    """Tkinter по умолчанию глотает ошибки колбэков — пишем их в лог."""
    try:
        def _report(exc_type, exc, tb):
            logging.getLogger("tk").error(
                "Ошибка в колбэке Tk", exc_info=(exc_type, exc, tb)
            )

        root.report_callback_exception = _report
    except Exception:
        logging.getLogger(__name__).debug("не удалось повесить Tk hook", exc_info=True)


def setup_logging(component: str = "app", level=None) -> logging.Logger:
    """Настраивает файловые логи (идемпотентно) и возвращает логгер компонента."""
    global _component
    _component = component

    log_dir = get_log_dir()
    root = logging.getLogger()

    for handler in _installed:
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    _installed.clear()

    formatter = logging.Formatter(FORMAT, DATEFMT)
    root.setLevel(logging.DEBUG)

    try:
        app_handler = logging.handlers.RotatingFileHandler(
            log_dir / APP_LOG, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
        app_handler.setLevel(logging.DEBUG)
        app_handler.setFormatter(formatter)
        root.addHandler(app_handler)
        _installed.append(app_handler)

        error_handler = logging.handlers.RotatingFileHandler(
            log_dir / ERROR_LOG, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
        error_handler.setLevel(logging.WARNING)
        error_handler.setFormatter(formatter)
        root.addHandler(error_handler)
        _installed.append(error_handler)
    except OSError:
        # Диск/права: продолжаем без файлов, но не падаем.
        pass

    console_level = level if isinstance(level, int) else _config_level()
    try:
        if sys.stderr is not None and sys.stderr.isatty():
            console = logging.StreamHandler(sys.stderr)
            console.setLevel(console_level)
            console.setFormatter(formatter)
            root.addHandler(console)
            _installed.append(console)
    except Exception:
        pass

    _install_crash_hooks(log_dir)

    logger = logging.getLogger(component)
    logger.info(
        "=== %s: старт | Python %s | %s | frozen=%s | cwd=%s | логи=%s ===",
        component, platform.python_version(), platform.platform(),
        getattr(sys, "frozen", False), Path.cwd(), log_dir,
    )
    return logger


def log_config_snapshot(logger: logging.Logger, config: dict) -> None:
    """Пишет в лог ключевые настройки (без секретов)."""
    safe = {
        key: value for key, value in (config or {}).items()
        if "key" not in key.lower() and "token" not in key.lower()
    }
    key_present = bool(str((config or {}).get("opencode_api_key") or "").strip())
    logger.info("Конфиг: %s | opencode_api_key задан: %s", safe, key_present)
