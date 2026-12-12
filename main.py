import logging
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from logging_setup import setup_logging, log_config_snapshot, install_tk_exception_hook
from single_instance import InstanceGuard, WORKER_PORT

# Логи включаем до тяжёлых импортов: падения импортов тоже должны попасть в файл.
setup_logging("worker")

from pynput import keyboard

from screen_capture import capture_screen
from ai_client import get_answer
from overlay import Overlay
from config_manager import load_config, save_config
from history import log_result

logger = logging.getLogger(__name__)

try:
    import pystray
    from PIL import Image, ImageDraw
    _TRAY_IMPORT_ERROR = None
except Exception as exc:  # pragma: no cover - depends on platform/backend
    pystray = None
    Image = None
    ImageDraw = None
    _TRAY_IMPORT_ERROR = exc

# --------------------------------------------------------------------------- #
# Global state
# --------------------------------------------------------------------------- #
ui_queue = queue.Queue()
config = {}

app = None
tray_icon = None
hotkey_listener = None
key_listener = None

last_image_bytes = None
_image_lock = threading.Lock()

instance_guard: InstanceGuard | None = None

_loading = False
_request_lock = threading.Lock()

current_pressed_keys = set()
required_reveal_keys = set()
reveal_active = False

_MODIFIER_TOKENS = {
    "ctrl", "control", "alt", "shift", "cmd", "command", "win", "super", "meta",
}
_DEFAULT_TRIGGER = "<ctrl>+<alt>+z"
_DEFAULT_CYCLE = "<ctrl>+<alt>+m"
_DEFAULT_RETRY = "<ctrl>+<alt>+r"
_DEFAULT_REVEAL = "<alt>"


# --------------------------------------------------------------------------- #
# Tray
# --------------------------------------------------------------------------- #
def create_image():
    width = 64
    height = 64
    color1 = "black"
    color2 = "white"
    image = Image.new("RGB", (width, height), color1)
    dc = ImageDraw.Draw(image)
    dc.rectangle((width // 2, 0, width, height // 2), fill=color2)
    dc.rectangle((0, height // 2, width // 2, height), fill=color2)
    return image


def on_quit(icon, item):
    logger.info("Exit requested via tray.")
    _stop_listeners()
    ui_queue.put(("exit", None))
    try:
        if icon is not None:
            icon.stop()
    except Exception as exc:
        logger.warning("Could not stop tray icon: %s", exc)


def _python_for_gui():
    """pythonw.exe on Windows so the launcher opens without a console window."""
    if sys.platform == "win32":
        candidate = Path(sys.executable).with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _show_message(text):
    """Best-effort user notification when there is no console (pythonw)."""
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "AI Assistant", 0x40)
            return
    except Exception:
        pass
    logger.info(text)


def open_launcher():
    """Start the settings window (the app's normal entry point)."""
    try:
        if getattr(sys, "frozen", False):
            command = [sys.executable]
            workdir = os.path.dirname(sys.executable)
        else:
            launcher = Path(__file__).resolve().with_name("gui_launcher.py")
            command = [_python_for_gui(), str(launcher)]
            workdir = str(launcher.parent)
        logger.info("Открываю лаунчер: %s", command)
        subprocess.Popen(command, cwd=workdir)
        return True
    except Exception as exc:
        logger.exception("Не удалось открыть лаунчер")
        _show_message(f"Не удалось открыть лаунчер: {exc}")
        return False


def on_open_launcher(icon=None, item=None):
    open_launcher()


def on_ipc_message(message):
    """Команда от второй копии приложения (фоновый поток, без Tk)."""
    logger.info("Команда от другой копии: %r", message)
    if message.strip().lower() in ("show-launcher", "open-launcher", "show"):
        open_launcher()
    else:
        logger.warning("Неизвестная команда IPC: %r", message)


def setup_tray():
    global tray_icon
    if pystray is None:
        logger.warning("Tray icon disabled (pystray unavailable: %s).", _TRAY_IMPORT_ERROR)
        return
    try:
        image = create_image()
        menu = pystray.Menu(
            pystray.MenuItem("Settings", on_open_launcher, default=True),
            pystray.MenuItem("Exit", on_quit),
        )
        tray_icon = pystray.Icon("AI Assistant", image, "Desktop AI Assistant", menu)
        tray_icon.run()
    except Exception as exc:
        logger.error("Tray icon failed to start: %s", exc)


def _stop_listeners():
    global hotkey_listener, key_listener
    for listener in (hotkey_listener, key_listener):
        if listener is None:
            continue
        try:
            listener.stop()
        except Exception as exc:
            logger.warning("Could not stop listener: %s", exc)
    hotkey_listener = None
    key_listener = None


# --------------------------------------------------------------------------- #
# Request state (double-trigger protection)
# --------------------------------------------------------------------------- #
def _begin_request():
    global _loading
    with _request_lock:
        if _loading:
            return False
        _loading = True
        return True


def _end_request():
    global _loading
    with _request_lock:
        _loading = False


# --------------------------------------------------------------------------- #
# Hotkey handlers (must stay light: they run on the pynput thread)
# --------------------------------------------------------------------------- #
def on_activate():
    if not _begin_request():
        logger.info("Request already in progress; trigger hotkey ignored.")
        return
    logger.info("Hotkey pressed! Triggering capture...")
    ui_queue.put(("status", "LOADING"))
    try:
        threading.Thread(target=process_request, daemon=True).start()
    except Exception as exc:
        logger.error("Could not start worker thread: %s", exc)
        _end_request()
        ui_queue.put(("error", "unknown"))


def on_retry():
    model = config.get("accuracy_model") or config.get("model")
    with _image_lock:
        image_bytes = last_image_bytes

    if image_bytes is None:
        logger.info("Retry requested, but there is no screenshot to resend yet.")
        return

    if not _begin_request():
        logger.info("Request already in progress; retry hotkey ignored.")
        return

    logger.info("Retry: resending last screenshot to accuracy model %r (effort=high).", model)
    ui_queue.put(("status", "LOADING"))
    try:
        threading.Thread(
            target=process_request,
            args=(image_bytes, model, "high"),
            daemon=True,
        ).start()
    except Exception as exc:
        logger.error("Could not start retry thread: %s", exc)
        _end_request()
        ui_queue.put(("error", "unknown"))


def on_cycle_model():
    favorites = config.get("favorite_models") or []
    if not isinstance(favorites, (list, tuple)) or not favorites:
        logger.warning("cycle_model_hotkey: 'favorite_models' is empty; nothing to cycle.")
        return

    favorites = list(favorites)
    current = config.get("model")
    if current in favorites:
        index = (favorites.index(current) + 1) % len(favorites)
    else:
        index = 0
    new_model = favorites[index]

    config["model"] = new_model
    logger.info("Model switched on the fly: %s -> %s", current, new_model)

    # Persist so the choice survives a restart and stays in sync with the launcher.
    try:
        save_config(config)
    except Exception as exc:  # save_config already logs; keep the hotkey thread alive
        logger.warning("Could not persist the model switch: %s", exc)

    ui_queue.put(("status", "IDLE"))


# --------------------------------------------------------------------------- #
# Worker (background thread: no Tk access, queue only)
# --------------------------------------------------------------------------- #
def process_request(image_bytes=None, model=None, effort=None):
    global last_image_bytes
    used_model = model or config.get("model") or ""
    used_effort = effort if effort is not None else config.get("reasoning_effort")
    history_path = config.get("history_file", "history.jsonl")

    try:
        if image_bytes is None:
            logger.debug("Starting screen capture...")
            img = capture_screen()
            with _image_lock:
                last_image_bytes = img
            logger.debug("Screen capture finished.")
        else:
            img = image_bytes

        logger.debug("Sending request: model=%r effort=%r", used_model, used_effort)
        result = get_answer(img, model=used_model or None, effort=used_effort or None)

        if isinstance(result, str):  # defensive: pre-contract ai_client
            text, reported_model, elapsed_ms, error = result, used_model, 0, None
        else:
            text = getattr(result, "text", "") or ""
            reported_model = getattr(result, "model", None) or used_model
            elapsed_ms = getattr(result, "elapsed_ms", 0) or 0
            error = getattr(result, "error", None)

        try:
            elapsed_ms = int(elapsed_ms)
        except (TypeError, ValueError):
            elapsed_ms = 0

        logger.info(
            "AI response: model=%s elapsed=%sms error=%s text=%r",
            reported_model, elapsed_ms, error, text[:200],
        )

        log_result(history_path, reported_model, used_effort, elapsed_ms, text, error)

        if error:
            ui_queue.put(("error", text or str(error)))
        else:
            ui_queue.put((
                "answer",
                {"text": text, "model": reported_model, "elapsed_ms": elapsed_ms},
            ))
    except Exception as exc:
        logger.error("Error during processing: %s", exc, exc_info=True)
        log_result(history_path, used_model, used_effort, 0, "", "unknown")
        ui_queue.put(("error", "unknown"))
    finally:
        _end_request()


# --------------------------------------------------------------------------- #
# Reveal key handling
# --------------------------------------------------------------------------- #
def get_key_name(key):
    char = getattr(key, "char", None)
    if char:
        return char.lower()

    name = str(key).replace("Key.", "").replace("KeyCode.", "")
    if name.endswith("_l") or name.endswith("_r"):
        name = name[:-2]  # alt_l -> alt, shift_r -> shift

    return f"<{name}>"


def parse_reveal_keys(spec):
    keys = set()
    for raw in str(spec or "").split("+"):
        token = raw.strip().lower()
        if not token:
            continue
        token = token.strip("<>")
        if token.endswith("_l") or token.endswith("_r"):
            token = token.rsplit("_", 1)[0]
        if not token:
            continue
        keys.add(token if len(token) == 1 else f"<{token}>")
    return keys


def _update_reveal_state():
    global reveal_active
    active = bool(required_reveal_keys) and required_reveal_keys.issubset(current_pressed_keys)
    if active != reveal_active:
        reveal_active = active
        ui_queue.put(("alt", active))


def on_key_press(key):
    current_pressed_keys.add(get_key_name(key))
    _update_reveal_state()


def on_key_release(key):
    current_pressed_keys.discard(get_key_name(key))
    _update_reveal_state()


# --------------------------------------------------------------------------- #
# Hotkeys from config
# --------------------------------------------------------------------------- #
def _combo_has_regular_key(combo):
    tokens = []
    for raw in str(combo or "").split("+"):
        token = raw.strip().strip("<>").lower()
        if token:
            tokens.append(token)
    return any(token not in _MODIFIER_TOKENS for token in tokens)


def _validate_hotkey(combo, fallback, label):
    if not combo or not _combo_has_regular_key(combo):
        logger.error(
            "Invalid %s hotkey %r: it must contain a non-modifier key. "
            "Falling back to %r.",
            label, combo, fallback,
        )
        return fallback
    return combo


def setup_hotkeys():
    global hotkey_listener

    trigger = _validate_hotkey(
        config.get("trigger_hotkey"), _DEFAULT_TRIGGER, "trigger"
    )
    config["trigger_hotkey"] = trigger

    bindings = {trigger: on_activate}

    extra = (
        ("cycle_model_hotkey", on_cycle_model, _DEFAULT_CYCLE, "cycle-model"),
        ("retry_hotkey", on_retry, _DEFAULT_RETRY, "retry"),
    )
    for key, callback, default, label in extra:
        combo = _validate_hotkey(config.get(key), default, label)
        if combo in bindings:
            logger.warning(
                "Hotkey %r is already bound (%s); skipping duplicate.", combo, label
            )
            continue
        bindings[combo] = callback

    try:
        hotkey_listener = keyboard.GlobalHotKeys(bindings)
        hotkey_listener.start()
        logger.info("Bound hotkeys: %s", ", ".join(bindings))
    except Exception as exc:
        logger.error("Failed to bind hotkeys %s: %s", list(bindings), exc)
        hotkey_listener = None
        # Last resort: at least the trigger should work.
        try:
            hotkey_listener = keyboard.GlobalHotKeys({trigger: on_activate})
            hotkey_listener.start()
            logger.info("Bound only the trigger hotkey: %s", trigger)
        except Exception as exc2:
            logger.error("Failed to bind even the trigger hotkey %r: %s", trigger, exc2)
            hotkey_listener = None


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def main():
    global app, key_listener, config, required_reveal_keys, instance_guard

    config = load_config()
    level_name = str(config.get("log_level") or "INFO").strip().upper()
    level = logging.INFO if level_name in ("", "IDLE") else getattr(logging, level_name, logging.INFO)
    setup_logging("worker", level)
    log_config_snapshot(logger, config)

    guard = InstanceGuard(WORKER_PORT, "worker")
    if not guard.acquire(on_ipc_message):
        logger.warning("Приложение уже запущено — поднимаю лаунчер вместо второй копии.")
        if not guard.notify("show-launcher"):
            _show_message(
                "AI Assistant уже запущен.\n\nИконка приложения — в системном трее "
                "(рядом с часами). Правый клик → Settings."
            )
        return
    instance_guard = guard

    logger.info(
        "Loaded config: trigger=%r reveal=%r cycle=%r retry=%r model=%r",
        config.get("trigger_hotkey"),
        config.get("reveal_hotkey"),
        config.get("cycle_model_hotkey"),
        config.get("retry_hotkey"),
        config.get("model"),
    )

    required_reveal_keys = parse_reveal_keys(config.get("reveal_hotkey", _DEFAULT_REVEAL))
    if not required_reveal_keys:
        logger.warning("Reveal hotkey is empty; falling back to %r.", _DEFAULT_REVEAL)
        required_reveal_keys = parse_reveal_keys(_DEFAULT_REVEAL)
    logger.info("Reveal keys: %s", sorted(required_reveal_keys))

    logger.info("Initializing Overlay...")
    app = Overlay()
    install_tk_exception_hook(app.root)
    app.listen_to_queue(ui_queue)

    setup_hotkeys()

    try:
        key_listener = keyboard.Listener(
            on_press=on_key_press,
            on_release=on_key_release,
        )
        key_listener.start()
    except Exception as exc:
        logger.error("Failed to start reveal key listener: %s", exc)
        key_listener = None

    threading.Thread(target=setup_tray, daemon=True).start()

    logger.info("Desktop AI Assistant started in background.")

    try:
        app.run()
    except KeyboardInterrupt:
        logger.info("Application stopped by user.")
    finally:
        logger.info("Shutting down...")
        _stop_listeners()
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                pass
        if instance_guard is not None:
            instance_guard.release()


if __name__ == "__main__":
    main()
