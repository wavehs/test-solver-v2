import datetime
import json
import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

_lock = threading.Lock()


def _base_dir() -> str:
    """Directory of the script (or of the frozen exe), never the cwd."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _resolve_path(path: str) -> str:
    path = str(path or "history.jsonl")
    if not os.path.isabs(path):
        path = os.path.join(_base_dir(), path)
    return path


def log_result(path: str, model: str, effort: str | None,
               elapsed_ms: int, answer: str, error: str | None) -> None:
    """Append one JSON line about an API call. Never raises."""
    entry = {
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "effort": effort,
        "elapsed_ms": int(elapsed_ms or 0),
        "answer": answer,
        "error": error,
    }

    try:
        full_path = _resolve_path(path)
        directory = os.path.dirname(full_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False)
        with _lock:
            with open(full_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception as exc:
        logger.warning("Could not write history to %r: %s", path, exc)
