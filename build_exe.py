"""Сборка AI_Assistant.exe (Windows only) через PyInstaller.

По умолчанию собирается ОДИН файл: dist\\AI_Assistant.exe.
Опционально — папка (`--onedir`): стартует быстрее, но это много файлов.

    python build_exe.py            -> dist\\AI_Assistant.exe (один файл)
    python build_exe.py --onedir   -> dist\\AI_Assistant\\ (папка, быстрый старт)

Зависимости ставятся только если их реально нет.
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

APP_NAME = "AI_Assistant"
MAIN_SCRIPT = "gui_launcher.py"
EXAMPLE_CONFIG = "config.example.json"
REQUIRED_MODULES = ("mss", "PIL", "pynput", "pystray", "customtkinter", "dotenv")

# Модули, которые нам не нужны, но PyInstaller их подхватывает.
# AVIF-кодек Pillow — 7.5 МБ ради формата, который приложение не открывает.
EXCLUDES = (
    "PIL._avif",
    "PIL.AvifImagePlugin",
    "pydoc_data",
    "lib2to3",
    "tkinter.test",
)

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


def target_dir(onefile: bool) -> Path:
    """Куда PyInstaller положит результат.

    * onedir: dist/AI_Assistant/ (exe + _internal)
    * onefile: dist/
    """
    return ROOT / "dist" if onefile else ROOT / "dist" / APP_NAME


def _prepare_configs(onefile: bool) -> Path:
    """Кладёт конфиг рядом с exe — приложение читает его из своей папки."""
    destination = target_dir(onefile)
    example = ROOT / EXAMPLE_CONFIG
    live = ROOT / "config.json"
    destination.mkdir(parents=True, exist_ok=True)
    shown = destination.relative_to(ROOT)

    if example.exists():
        shutil.copy2(example, destination / EXAMPLE_CONFIG)
        print(f"Скопирован {EXAMPLE_CONFIG} → {shown}\\{EXAMPLE_CONFIG}")
    else:
        print(f"ВНИМАНИЕ: {EXAMPLE_CONFIG} не найден — exe стартует с дефолтами.")

    if live.exists():
        # Собственный конфиг (с ключом и настройками) — удобнее для локальной сборки.
        shutil.copy2(live, destination / "config.json")
        print(f"Скопирован config.json (ваши настройки) → {shown}\\config.json")
    elif (destination / "config.json").exists():
        print(f"{shown}\\config.json уже есть — оставляю как есть.")
    elif example.exists():
        shutil.copy2(example, destination / "config.json")
        print(f"Создан {shown}\\config.json из примера (своих настроек ещё нет).")
    return destination


def build(onefile: bool = False) -> None:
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

    mode = "один файл (--onefile)" if onefile else "папка (--onedir, быстрый старт)"
    print(f"Сборка {APP_NAME}.exe — {mode} ...")
    args = [
        MAIN_SCRIPT,
        "--onefile" if onefile else "--onedir",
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
    for module in EXCLUDES:
        args.extend(["--exclude-module", module])
    subprocess.check_call(
        [sys.executable, "-m", "PyInstaller", *args],
        cwd=str(ROOT),
    )

    destination = _prepare_configs(onefile)
    exe_path = destination / f"{APP_NAME}.exe"
    if not exe_path.exists():
        print(f"Сборка завершилась, но exe не найден в {destination}. Проверьте лог PyInstaller.")
        raise SystemExit(1)

    print(f"Готово: {exe_path}")
    if onefile:
        stale = ROOT / "dist" / APP_NAME
        if stale.exists():
            print(f"Подсказка: старая папка {stale.name} в dist\\ больше не нужна — её можно удалить.")
        print(f"Размер: {exe_path.stat().st_size / 1048576:.1f} МБ, один файл.")
    else:
        total = sum(f.stat().st_size for f in destination.rglob("*") if f.is_file())
        print(f"Размер папки: {total / 1048576:.1f} МБ (exe + _internal)")
        print("Для переноса копируйте всю папку dist\\AI_Assistant целиком.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Собрать AI_Assistant.exe для Windows.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--onefile",
        action="store_true",
        help="собрать один файл dist\\AI_Assistant.exe (по умолчанию)",
    )
    mode_group.add_argument(
        "--onedir",
        action="store_true",
        help="собрать папку dist\\AI_Assistant (быстрый старт, много файлов)",
    )
    build(onefile=not parser.parse_args().onedir)
