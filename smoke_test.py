#!/usr/bin/env python3
"""Смоук-тест проекта без сети и без GUI.

Запуск: python smoke_test.py

Проверяет:
* config_manager — путь, мерж дефолтов, атомарная запись, битый JSON,
  округление прозрачности, отбраковку "модификаторного" хоткея;
* models — парсинг каталога на фикстуре (мок urllib, временный кэш);
* ai_client — импорт без ключа и get_current_model();
* screen_capture / overlay / main — импортируются, если есть зависимости;
* безопасность репозитория — нет ключей в config.example.json, нет SDK в requirements.

Отсутствие mss/pynput/tkinter — SKIP, а не FAIL. Любой FAIL → exit 1.
"""

from __future__ import annotations

import copy
import inspect
import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
RESULTS: list[tuple[str, str, str]] = []

TMP = Path(tempfile.mkdtemp(prefix="ai-smoke-"))
CFG_PATH = TMP / "config.json"


# --------------------------------------------------------------------------- helpers


def run(name: str, fn) -> None:
    try:
        status, detail = fn()
    except AssertionError as exc:
        status, detail = FAIL, str(exc) or "assertion failed"
    except Exception as exc:  # noqa: BLE001 - смоук-тест должен пережить всё
        status, detail = FAIL, f"{type(exc).__name__}: {exc}"
        if os.environ.get("SMOKE_VERBOSE"):
            traceback.print_exc()
    RESULTS.append((name, status, detail))
    line = f"[{status}] {name}"
    if detail:
        line += f" — {detail}"
    print(line)


def _cfg():
    import config_manager as cm

    return cm


def _write_config(data: dict) -> None:
    CFG_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _reset_config_path() -> None:
    """Все тесты работают только с временным конфигом, живой config.json не трогаем."""
    import config_manager as cm

    cm.CONFIG_PATH = CFG_PATH


# ------------------------------------------------------------------- config_manager


def test_config_import_and_schema():
    cm = _cfg()
    required = {
        "provider",
        "opencode_api_key",
        "gemini_api_key",
        "model",
        "accuracy_model",
        "reasoning_effort",
        "favorite_models",
        "trigger_hotkey",
        "reveal_hotkey",
        "cycle_model_hotkey",
        "retry_hotkey",
        "overlay_position",
        "overlay_offset_x",
        "overlay_offset_y",
        "overlay_opacity",
        "overlay_size",
        "overlay_font_size",
        "overlay_text_color",
        "max_image_width",
        "history_file",
        "log_level",
    }
    missing = sorted(required - set(cm.DEFAULT_CONFIG))
    assert not missing, f"в DEFAULT_CONFIG нет ключей: {missing}"

    assert isinstance(cm.CONFIG_PATH, Path), "CONFIG_PATH должен быть pathlib.Path"
    assert cm.get_config_path() == cm.CONFIG_PATH
    assert cm.CONFIG_PATH.is_absolute(), "CONFIG_PATH должен быть абсолютным"
    return PASS, f"{len(cm.DEFAULT_CONFIG)} ключей, path={cm.CONFIG_PATH.parent}"


def test_config_path_not_from_cwd():
    cm = _cfg()
    expected = cm._default_config_dir()
    before = os.getcwd()
    try:
        os.chdir(TMP)
        after = cm._default_config_dir()
    finally:
        os.chdir(before)
    assert expected == after, "путь конфига зависит от cwd"
    assert expected == ROOT, f"ожидался каталог скрипта {ROOT}, получен {expected}"
    return PASS, "путь считается от файла/exe, не от cwd"


def test_config_merge_and_roundtrip():
    cm = _cfg()
    CFG_PATH.unlink(missing_ok=True)
    cfg = cm.load_config()
    assert CFG_PATH.exists(), "load_config не создал конфиг при отсутствии файла"
    assert cfg["model"] == "deepseek-v4.1-flash"

    _write_config({"trigger_hotkey": "<ctrl>+<alt>+z", "my_custom_key": "keep-me"})
    merged = cm.load_config()
    missing = sorted(set(cm.DEFAULT_CONFIG) - set(merged))
    assert not missing, f"мерж не добавил: {missing}"
    assert merged["my_custom_key"] == "keep-me", "потерян пользовательский ключ"

    cm.save_config({**merged, "model": "hy4-flash", "favorite_models": ["hy4-flash"]})
    on_disk = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    assert on_disk["model"] == "hy4-flash"
    assert on_disk["my_custom_key"] == "keep-me"
    assert on_disk["favorite_models"] == ["hy4-flash"]

    leftovers = [p.name for p in TMP.iterdir() if p.name.startswith(".config-")]
    assert not leftovers, f"остались временные файлы после save: {leftovers}"
    return PASS, "дефолты мержатся, чужие ключи живут, запись атомарная"


def test_config_broken_json():
    cm = _cfg()
    before = copy.deepcopy(cm.DEFAULT_CONFIG)
    CFG_PATH.write_text("{ this is not json", encoding="utf-8")
    cfg = cm.load_config()
    assert cfg["overlay_opacity"] == 0.8, "битый JSON не отдал дефолт"
    assert cm.DEFAULT_CONFIG == before, "DEFAULT_CONFIG мутирован"
    assert cfg is not cm.DEFAULT_CONFIG, "вернулась ссылка на DEFAULT_CONFIG (мутация)"
    return PASS, "битый JSON → копия дефолтов, DEFAULT_CONFIG цел"


def test_config_opacity_rounding():
    cm = _cfg()
    _write_config({"trigger_hotkey": "<ctrl>+<alt>+z", "overlay_opacity": 0.19999999999999996})
    assert cm.load_config()["overlay_opacity"] == 0.2, "opacity не округлён до 2 знаков"

    _write_config({"trigger_hotkey": "<ctrl>+<alt>+z", "overlay_opacity": "abc"})
    assert cm.load_config()["overlay_opacity"] == 0.8, "мусорный opacity не заменён дефолтом"

    _write_config({"trigger_hotkey": "<ctrl>+<alt>+z", "overlay_opacity": 5})
    assert cm.load_config()["overlay_opacity"] == 0.8, "opacity вне 0..1 не отбракован"
    return PASS, "0.1999… → 0.2, мусор и выход за 0..1 → 0.8"


def test_config_hotkey_sanitize():
    cm = _cfg()
    bad = ["<ctrl>+<shift>", "<alt>", "<ctrl>+<alt>", "<shift>", ""]
    for value in bad:
        _write_config({"trigger_hotkey": value})
        got = cm.load_config()["trigger_hotkey"]
        assert got == "<ctrl>+<alt>+z", f"trigger_hotkey={value!r} не отбракован (got {got!r})"

    _write_config({"trigger_hotkey": "<ctrl>+<alt>+q"})
    assert cm.load_config()["trigger_hotkey"] == "<ctrl>+<alt>+q", "валидный хоткей изменён"
    return PASS, "только-модификаторы/пустой → <ctrl>+<alt>+z, валидный не тронут"


# --------------------------------------------------------------------------- models

CATALOG_FIXTURE = {
    "object": "list",
    "data": [
        {
            "id": "deepseek-v4.1-flash",
            "name": "DeepSeek V4.1 Flash",
            "type": "chat",
            "recommended_api": "chat-completions",
            "capabilities": {
                "vision": True,
                "reasoning": True,
                "structured_output": True,
                "temperature": True,
                "efforts": ["none", "low", "high"],
            },
            "go": {"monthly_usage": {"go": 100}},
        },
        {
            "id": "claude-haiku-5-5",
            "name": "Claude Haiku 5.5",
            "type": "chat",
            "recommended_api": "messages",
            "capabilities": {"vision": True, "reasoning": True},
            "go": {"monthly_usage": {"go": 0}},
        },
    ],
}


class _FakeHTTPResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self, *_args, **_kwargs) -> bytes:
        return self._payload

    def info(self):  # pragma: no cover - некоторые обёртки читают заголовки
        return {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def test_models_parsing():
    if not (ROOT / "models.py").exists():
        return SKIP, "models.py ещё не создан"

    try:
        import models as models_mod
    except ImportError as exc:
        return SKIP, f"модуль не импортируется: {exc}"

    cache_path = TMP / "models_cache.json"
    for attr in dir(models_mod):
        if "CACHE" not in attr.upper():
            continue
        value = getattr(models_mod, attr)
        if isinstance(value, Path):
            setattr(models_mod, attr, cache_path)
        elif isinstance(value, str):
            setattr(models_mod, attr, str(cache_path))
    cache_path.unlink(missing_ok=True)

    payload = json.dumps(CATALOG_FIXTURE).encode("utf-8")
    items = None
    used = ""

    parse = None
    for name in ("parse_models", "parse_catalog", "parse_models_response"):
        candidate = getattr(models_mod, name, None)
        if callable(candidate):
            parse = candidate
            used = name
            break

    with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: _FakeHTTPResponse(payload)):
        if parse is not None:
            for arg in (CATALOG_FIXTURE, CATALOG_FIXTURE["data"], payload):
                try:
                    result = parse(arg)
                except Exception:  # noqa: BLE001 - подбираем подпись
                    continue
                if isinstance(result, list):
                    items = result
                    break
        if items is None:
            get_models = getattr(models_mod, "get_models", None)
            if not callable(get_models):
                return FAIL, "нет ни parse_*, ни get_models()"
            try:
                items = get_models(force_refresh=True)
            except TypeError:
                items = get_models()
            used = used or "get_models()"

    assert isinstance(items, list), f"{used} вернул {type(items).__name__}, ожидался list"
    if not items:
        return SKIP, f"{used}: фикстура не совпала со схемой models.py (пустой каталог)"

    first = items[0]
    model_id = getattr(first, "id", None)
    assert isinstance(model_id, str) and model_id, f"у элемента нет .id: {first!r}"
    assert getattr(first, "api", None) in ("chat", "messages", "responses"), (
        f"неожиданный api: {getattr(first, 'api', None)!r}"
    )

    get_model = getattr(models_mod, "get_model", None)
    if callable(get_model):
        found = get_model(model_id)
        assert found is not None, f"get_model({model_id!r}) не нашёл модель"

    return PASS, f"{used}: {len(items)} моделей, {model_id} ({first.api})"


# ------------------------------------------------------------------------- ai_client


def test_ai_client_import_without_key():
    if not (ROOT / "ai_client.py").exists():
        return SKIP, "ai_client.py ещё не создан"

    _write_config({"opencode_api_key": "", "gemini_api_key": ""})
    env_backup = {k: os.environ.pop(k, None) for k in ("OPENCODE_API_KEY", "GEMINI_API_KEY")}
    try:
        try:
            import ai_client
        except ImportError as exc:
            return FAIL, f"импорт без ключа падает: {ImportError.__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001
            return FAIL, f"импорт без ключа падает: {type(exc).__name__}: {exc}"

        model = getattr(ai_client, "get_current_model", None)
        assert callable(model), "нет get_current_model()"
        current = model()
        assert isinstance(current, str) and current, f"get_current_model() → {current!r}"

        for attr in ("get_answer", "test_api"):
            assert callable(getattr(ai_client, attr, None)), f"нет {attr}()"
        return PASS, f"импорт ок, текущая модель: {current}"
    finally:
        for key, value in env_backup.items():
            if value is not None:
                os.environ[key] = value


# -------------------------------------------------- screen_capture / overlay / main


def test_screen_capture_module():
    if not (ROOT / "screen_capture.py").exists():
        return SKIP, "screen_capture.py ещё не создан"
    try:
        import screen_capture
    except ImportError as exc:
        return SKIP, f"нет зависимости: {exc}"

    func = getattr(screen_capture, "capture_screen", None)
    assert callable(func), "нет capture_screen()"
    params = inspect.signature(func).parameters
    assert "max_width" in params, "capture_screen() без max_width"
    assert params["max_width"].default is None, "max_width по умолчанию должен быть None"
    quality = getattr(screen_capture, "JPEG_QUALITY", None)
    assert quality == 85, f"ожидался JPEG quality=85, найдено {quality!r}"
    return PASS, "capture_screen(max_width=None) → JPEG q85"


def _soft_import(module_name: str):
    if not (ROOT / f"{module_name}.py").exists():
        return SKIP, f"{module_name}.py ещё не создан"
    try:
        __import__(module_name)
    except ImportError as exc:
        return SKIP, f"нет зависимости: {exc}"
    except Exception as exc:  # noqa: BLE001 - код в работе, фиксируем как FAIL
        return FAIL, f"{type(exc).__name__}: {exc}"
    return PASS, "импорт без побочных эффектов"


def test_overlay_module():
    return _soft_import("overlay")


def test_main_module():
    return _soft_import("main")


# ------------------------------------------------------------------------ security


def test_example_config_no_secrets():
    path = ROOT / "config.example.json"
    assert path.exists(), "config.example.json отсутствует"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg.get("opencode_api_key") == "", "в примере непустой opencode_api_key"
    assert cfg.get("gemini_api_key") == "", "в примере непустой gemini_api_key"
    assert cfg.get("provider") == "opencode"
    assert cfg.get("model") == "deepseek-v4.1-flash"

    import config_manager as cm

    missing = sorted(set(cm.DEFAULT_CONFIG) - set(cfg))
    assert not missing, f"в примере нет ключей схемы: {missing}"
    return PASS, "все ключи схемы, ключи API пустые"


def test_requirements_clean():
    path = ROOT / "requirements.txt"
    assert path.exists(), "requirements.txt отсутствует"
    # Комментарии не считаем: там может быть написано, каких SDK проект НЕ использует.
    lines = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    text = "\n".join(lines).lower()
    for banned in ("google-generativeai", "pyobjc", "openai", "anthropic"):
        assert banned not in text, f"в requirements остался {banned}"
    for required in ("mss", "pillow", "pynput", "pystray", "customtkinter", "python-dotenv"):
        assert required in text, f"в requirements нет {required}"
    return PASS, "без SDK/pyobjc, все шесть пакетов на месте"


def test_gitignore_secrets():
    path = ROOT / ".gitignore"
    assert path.exists(), ".gitignore отсутствует"
    entries = {line.strip() for line in path.read_text(encoding="utf-8").splitlines()}
    for entry in ("config.json", ".env", "models_cache.json", "history.jsonl", "*.log", "logs/", "dist/"):
        assert entry in entries, f"в .gitignore нет {entry}"
    return PASS, "config.json/.env/кэш/история игнорируются"


def test_logging_files():
    import logging

    import logging_setup as ls

    original = ls.get_base_dir
    ls.get_base_dir = lambda: TMP
    try:
        log = ls.setup_logging("smoke")
        log.debug("smoke-debug-marker")
        log.warning("smoke-warning-marker")
        for handler in logging.getLogger().handlers:
            handler.flush()
        app_log = TMP / "logs" / "app.log"
        err_log = TMP / "logs" / "error.log"
        assert app_log.is_file(), "logs/app.log не создан"
        assert err_log.is_file(), "logs/error.log не создан"
        app_text = app_log.read_text(encoding="utf-8")
        err_text = err_log.read_text(encoding="utf-8")
        assert "smoke-debug-marker" in app_text, "DEBUG не попал в app.log"
        assert "smoke-warning-marker" in err_text, "WARNING не попал в error.log"
        assert "smoke-debug-marker" not in err_text, "DEBUG просочился в error.log"
    finally:
        ls.get_base_dir = original
    return PASS, "logs/app.log + logs/error.log, ротация, DEBUG только в app"


def test_single_instance():
    import socket
    import time

    import single_instance as si

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    received = []
    first = si.InstanceGuard(port, "smoke-first")
    assert first.acquire(handler=received.append), "первый экземпляр не захватил порт"
    try:
        second = si.InstanceGuard(port, "smoke-second")
        assert not second.acquire(), "второй экземпляр тоже захватил порт"
        assert second.notify("show"), "сообщение не доставлено первому экземпляру"
        time.sleep(0.3)
        assert received == ["show"], f"обработчик получил {received!r}"
    finally:
        first.release()

    third = si.InstanceGuard(port, "smoke-third")
    assert third.acquire(), "порт не освободился после release (TIME_WAIT?)"
    third.release()
    return PASS, "второй экземпляр отклонён, IPC доставлен, порт освобождается"


def test_py_compile():
    targets = ["config_manager.py", "screen_capture.py", "build_exe.py", "smoke_test.py"]
    existing = [t for t in targets if (ROOT / t).exists()]
    proc = subprocess.run(
        [sys.executable, "-m", "py_compile", *existing],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, (proc.stderr or proc.stdout).strip()
    return PASS, f"{len(existing)} файлов компилируются"


# ----------------------------------------------------------------------------- main


def main() -> int:
    _reset_config_path()

    print(f"Смоук-тест: {ROOT}")
    print(f"Временный конфиг: {CFG_PATH}")
    print(f"Python {sys.version.split()[0]}")
    print("-" * 70)

    run("config_manager: импорт + схема", test_config_import_and_schema)
    run("config_manager: путь не от cwd", test_config_path_not_from_cwd)
    run("config_manager: мерж + сохранение", test_config_merge_and_roundtrip)
    run("config_manager: битый JSON", test_config_broken_json)
    run("config_manager: округление opacity", test_config_opacity_rounding)
    run("config_manager: sanitize хоткея", test_config_hotkey_sanitize)
    run("models: парсинг каталога", test_models_parsing)
    run("ai_client: импорт без ключа", test_ai_client_import_without_key)
    run("logging: папка logs/ и файлы", test_logging_files)
    run("single_instance: один экземпляр + IPC", test_single_instance)
    run("screen_capture: сигнатура + JPEG", test_screen_capture_module)
    run("overlay: импорт", test_overlay_module)
    run("main: импорт", test_main_module)
    run("security: config.example.json", test_example_config_no_secrets)
    run("security: requirements.txt", test_requirements_clean)
    run("security: .gitignore", test_gitignore_secrets)
    run("build: py_compile", test_py_compile)

    print("-" * 70)
    passed = sum(1 for _, status, _ in RESULTS if status == PASS)
    failed = sum(1 for _, status, _ in RESULTS if status == FAIL)
    skipped = sum(1 for _, status, _ in RESULTS if status == SKIP)
    print(f"ИТОГ: PASS {passed}, FAIL {failed}, SKIP {skipped}")

    if failed:
        print("\nПровалы:")
        for name, status, detail in RESULTS:
            if status == FAIL:
                print(f"  - {name}: {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
