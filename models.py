"""OpenCode Go model catalog with a file cache (stdlib only)."""

import json
import logging
import os
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

CATALOG_URL = "https://opencode.ai/zen/go/v1/models"
CACHE_TTL_SECONDS = 24 * 60 * 60
FETCH_TIMEOUT_SECONDS = 15


def _base_dir() -> Path:
    """Рядом с exe в собранной версии, иначе рядом с этим модулем.

    В onefile-сборке ``__file__`` указывает во временную папку распаковки,
    которая удаляется при выходе — кэш там смысла не имеет.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


CACHE_PATH = _base_dir() / "models_cache.json"


@dataclass(frozen=True)
class ModelInfo:
    id: str
    name: str
    api: str                  # "chat" | "messages" | "responses"
    supports_images: bool
    efforts: tuple[str, ...]  # empty tuple = reasoning is not configurable
    supports_effort: bool
    supports_temperature: bool
    structured_output: bool
    monthly_limit_usd: int | None
    family: str


_models: list[ModelInfo] | None = None
_model_types: dict[str, str] = {}


def get_models(force_refresh: bool = False) -> list[ModelInfo]:
    """Return the catalog, from memory, cache file or the network. Never raises."""
    global _models, _model_types
    try:
        if _models is not None and not force_refresh:
            return list(_models)

        entries = None
        if not force_refresh:
            entries = _read_cache(fresh_only=True)
        if entries is None:
            entries = _fetch_catalog()
            if entries is not None:
                _write_cache(entries)
            else:
                entries = _read_cache(fresh_only=False)

        parsed, types = _parse_entries(entries or [])
        if parsed:
            _models = parsed
            _model_types = types
            return list(parsed)

        if _models is not None:
            return list(_models)
        _models = []
        return []
    except Exception:
        logger.exception("model catalog failed")
        return list(_models or [])


def get_vision_models() -> list[ModelInfo]:
    """Models that accept images and are plain chat models."""
    try:
        return [
            model
            for model in get_models()
            if model.supports_images and _model_types.get(model.id, "chat") == "chat"
        ]
    except Exception:
        logger.exception("vision model lookup failed")
        return []


def get_model(model_id: str) -> ModelInfo | None:
    """Find a model by id (exact match first, then case-insensitive)."""
    if not model_id:
        return None
    try:
        target = str(model_id).strip()
        available = get_models()
        for model in available:
            if model.id == target:
                return model
        lowered = target.lower()
        for model in available:
            if model.id.lower() == lowered:
                return model
    except Exception:
        logger.exception("model lookup failed")
    return None


def _fetch_catalog() -> list[dict] | None:
    headers = {
        "Accept": "application/json",
        "User-Agent": "test-solver/2.0",
    }
    key = _api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        request = urllib.request.Request(CATALOG_URL, headers=headers)
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            raw = response.read()
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:
        logger.warning("model catalog fetch failed: %s", exc)
        return None
    return _extract_entries(data)


def _extract_entries(data) -> list[dict]:
    if isinstance(data, list):
        return [entry for entry in data if isinstance(entry, dict)]
    if isinstance(data, dict):
        for marker in ("data", "models", "result"):
            value = data.get(marker)
            if isinstance(value, list):
                return [entry for entry in value if isinstance(entry, dict)]
    return []


def _parse_entries(entries: list[dict]) -> tuple[list[ModelInfo], dict[str, str]]:
    parsed: list[ModelInfo] = []
    types: dict[str, str] = {}
    seen: set[str] = set()
    for entry in entries:
        model = _parse_entry(entry)
        if model is None or model.id in seen:
            continue
        seen.add(model.id)
        parsed.append(model)
        types[model.id] = str(entry.get("type") or "chat").strip().lower()
    return parsed, types


def _parse_entry(entry: dict) -> ModelInfo | None:
    model_id = str(entry.get("id") or entry.get("model") or "").strip()
    if not model_id:
        return None

    api = _normalize_api(entry.get("recommended_api") or entry.get("api"))

    modalities = entry.get("modalities")
    inputs = modalities.get("input") if isinstance(modalities, dict) else None
    if not isinstance(inputs, list):
        inputs = []
    supports_images = any(
        str(item).strip().lower() in ("image", "image/png", "image/jpeg", "image/*")
        for item in inputs
    )

    capabilities = entry.get("capabilities")
    capabilities = capabilities if isinstance(capabilities, dict) else {}
    reasoning = capabilities.get("reasoning")
    reasoning = reasoning if isinstance(reasoning, dict) else {}

    raw_efforts = reasoning.get("effort") or reasoning.get("efforts") or []
    if isinstance(raw_efforts, str):
        raw_efforts = [raw_efforts]
    efforts = tuple(
        str(item).strip().lower() for item in raw_efforts if str(item).strip()
    ) if isinstance(raw_efforts, list) else ()

    supports_effort = _truthy(reasoning.get("supported")) and bool(efforts)

    go = entry.get("go")
    go = go if isinstance(go, dict) else {}
    usage = go.get("monthly_usage")
    usage = usage if isinstance(usage, dict) else {}
    limit = usage.get("go")
    if isinstance(limit, bool) or not isinstance(limit, (int, float)):
        limit = None
    else:
        limit = int(limit)

    return ModelInfo(
        id=model_id,
        name=str(entry.get("name") or model_id),
        api=api,
        supports_images=supports_images,
        efforts=efforts,
        supports_effort=supports_effort,
        supports_temperature=_truthy(capabilities.get("temperature")),
        structured_output=_truthy(capabilities.get("structured_output")),
        monthly_limit_usd=limit,
        family=str(entry.get("family") or ""),
    )


def _normalize_api(value) -> str:
    api = str(value or "").strip().lower()
    if api.startswith("messages") or api == "anthropic":
        return "messages"
    if api.startswith("responses"):
        return "responses"
    return "chat"


def _truthy(value) -> bool:
    if isinstance(value, dict):
        for marker in ("supported", "enabled", "available"):
            if marker in value:
                return bool(value[marker])
        return bool(value)
    return bool(value)


def _read_cache(fresh_only: bool) -> list[dict] | None:
    try:
        if not CACHE_PATH.is_file():
            return None
        with CACHE_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        entries = data.get("models")
        if not isinstance(entries, list):
            return None
        if fresh_only:
            try:
                fetched_at = float(data.get("fetched_at"))
            except (TypeError, ValueError):
                return None
            if time.time() - fetched_at > CACHE_TTL_SECONDS:
                return None
        return [entry for entry in entries if isinstance(entry, dict)]
    except Exception as exc:
        logger.debug("ignoring model cache: %s", exc)
        return None


def _write_cache(entries: list[dict]) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"fetched_at": time.time(), "models": entries}
        with CACHE_PATH.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
    except Exception as exc:
        logger.debug("cannot write model cache: %s", exc)


def _api_key() -> str:
    key = ""
    try:
        from config_manager import load_config

        key = str(load_config().get("opencode_api_key") or "").strip()
    except Exception:
        key = ""
    if key:
        return key
    key = os.environ.get("OPENCODE_API_KEY", "").strip()
    if key:
        return key
    try:
        from dotenv import load_dotenv

        load_dotenv()
        key = os.environ.get("OPENCODE_API_KEY", "").strip()
    except ImportError:
        pass
    except Exception:
        pass
    return key
