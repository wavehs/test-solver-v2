"""Сборка AI_Assistant.exe (Windows only) через PyInstaller.

Запуск: `python build_exe.py` (зависимости ставятся только если их реально нет).
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

APP_NAME = "AI_Assistant"
MAIN_SCRIPT = "gui_launcher.py"
EXAMPLE_CONFIG = "config.example.json"
REQUIRED_MODULES = ("mss", "PIL", "pynput", "pystray", "customtkinter", "dotenv")

ROOT = Path(__file__).resolve().parent


def missing_dependencies() -> list[str]:
    """Импортируемые имена пакетов, которых нет в текущем окружении."""
    missing = []
    for module in REQUIRED_MODULES:
        try:
            if importlib.util.find_spec(module) is None:
                missing.append(module)
        except (ImportError, ValueError):
            missing.append(module)
    return missing


def install_dependencies() -> None:
    """Ставит requirements.txt только если чего-то не хватает (и предупреждает об этом)."""
    missing = missing_dependencies()
    if not missing:
        print("Зависимости уже установлены — pip install пропущен.")
        return

    print(
        "ВНИМАНИЕ: не найдены модули: %s.\n"
        "Сейчас будет выполнен `pip install -r requirements.txt` (нужен интернет)."
        % ", ".join(missing)
    )
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
        cwd=str(ROOT),
    )


def _prepare_dist() -> Path:
    """Кладёт в dist/ конфиг, чтобы exe стартовал с настройками."""
    dist = ROOT / "dist"
    example = ROOT / EXAMPLE_CONFIG
    live = ROOT / "config.json"
    dist.mkdir(parents=True, exist_ok=True)

    if example.exists():
        shutil.copy2(example, dist / EXAMPLE_CONFIG)
        print(f"Скопирован {EXAMPLE_CONFIG} → dist/{EXAMPLE_CONFIG}")
    else:
        print(f"ВНИМАНИЕ: {EXAMPLE_CONFIG} не найден — exe стартует с дефолтами.")

    if live.exists():
        # Собственный конфиг (с ключом и настройками) — удобнее для локальной сборки.
        shutil.copy2(live, dist / "config.json")
        print("Скопирован config.json (ваши настройки) → dist/config.json")
    elif (dist / "config.json").exists():
        print("dist/config.json уже есть — оставляю как есть.")
    elif example.exists():
        shutil.copy2(example, dist / "config.json")
        print("Создан dist/config.json из примера (своих настроек ещё нет).")
    return dist


def build() -> None:
    if sys.platform != "win32":
        print(
            "Сборка поддерживается только на Windows (ожидается .exe).\n"
            f"Текущая платформа: {sys.platform}. Запустите скрипт на Windows "
            "или используйте CI (.github/workflows/build.yml)."
        )
        raise SystemExit(1)

    if not (ROOT / MAIN_SCRIPT).exists():
        print(f"Не найден {MAIN_SCRIPT} — нечего собирать.")
        raise SystemExit(1)

    install_dependencies()

    # Чистим старый spec, чтобы аргументы применялись к свежей сборке.
    for leftover in (ROOT / f"{APP_NAME}.spec",):
        if leftover.exists():
            leftover.unlink()

    print(f"Сборка {APP_NAME}.exe ...")
    args = [
        MAIN_SCRIPT,
        "--onefile",
        "--noconsole",
        "--name",
        APP_NAME,
        "--clean",
        # customtkinter грузит темы/шрифты из своих файлов в рантайме.
        "--collect-all",
        "customtkinter",
        # pystray выбирает бэкенд динамически, static-анализ его не видит.
        "--hidden-import",
        "pystray._win32",
        # Ленивые импорты внутри методов гуишника — на всякий случай.
        "--hidden-import",
        "ai_client",
        "--hidden-import",
        "models",
        "--hidden-import",
        "history",
        "--hidden-import",
        "single_instance",
        "--hidden-import",
        "logging_setup",
        "--hidden-import",
        "overlay",
        "--hidden-import",
        "main",
    ]
    subprocess.check_call(
        [sys.executable, "-m", "PyInstaller", *args],
        cwd=str(ROOT),
    )

    dist = _prepare_dist()
    exe_path = dist / f"{APP_NAME}.exe"
    if exe_path.exists():
        print(f"Готово: {exe_path}")
    else:
        print("Сборка завершилась, но exe не найден в dist/. Проверьте лог PyInstaller.")


if __name__ == "__main__":
    build()
