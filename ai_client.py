"""OpenCode Go API client with a thin router over the three protocols."""

import base64
import http.client
import io
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

import models

logger = logging.getLogger(__name__)

BASE_URL = "https://opencode.ai/zen/go/v1"
CHAT_URL = f"{BASE_URL}/chat/completions"
MESSAGES_URL = f"{BASE_URL}/messages"
RESPONSES_URL = f"{BASE_URL}/responses"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_GEMINI_MODEL = "gemini-2.5-pro"
TIMEOUT_SECONDS = 60
# Reasoning models spend part of the budget on thinking before the answer,
# so a small cap can produce an empty completion.
MAX_TOKENS = 4096
TRUNCATION_CEILING = 16384
TRUNCATION_RETRY_MAX_MS = 20000
TEMPERATURE = 0.1
DEBUG_LOG_NAME = "api_debug.log"
DEBUG_LOG_MAX_BYTES = 2 * 1024 * 1024

# Один короткий промпт на все модели: длинные инструкции и JSON-схема
# заставляют reasoning-модели «думать» дольше, а на скорость это влияет сильнее
# всего (вход ~1000 токенов, вся задержка — в reasoning).
PROMPT = """Solve the multiple-choice questions in this screenshot.

Answer immediately: no step-by-step reasoning, no explanations, no markdown.

Output one line per question and nothing else:
Q12: B
Q13: C

Rules:
- Use the question number shown in the screenshot; if there is none, output the option letter only.
- Output the option letter (A, B, C, D, ...). If the options have no letters, output the option text briefly.
- Watch for "NOT", "EXCEPT" and "all that apply" phrasing and answer accordingly.
- If several questions are visible, list them in reading order.
- If unsure, still choose the single most likely option.
"""

# Backwards-compatible alias (older code/tests referred to SYSTEM_PROMPT).
SYSTEM_PROMPT = PROMPT

# A valid 1x1 JPEG used only by test_api.
TEST_IMAGE_B64 = (
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0"
    "aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)

_ERROR_TEXT = {
    "key": "Err: API-ключ не задан или неверный",
    "limit": "Err: лимит запросов (429), попробуйте позже",
    "net": "Err: нет связи с API",
    "timeout": f"Err: модель не ответила за {TIMEOUT_SECONDS} с",
    "model": "Err: модель недоступна для этого ключа",
    "session": "Err: API требует x-opencode-session (обновите ai_client.py)",
    "entitlement": "Err: модель запрещена настройками workspace — включите Global в Settings › Privacy",
    "truncated": "Err: модель израсходовала бюджет на размышление — выберите hy4-flash (effort none) или поднимите max_tokens",
    "unknown": "Err: пустой или непонятный ответ модели",
}

# Hints that a 400 was caused by an optional parameter the gateway rejected.
_PARAM_HINTS = re.compile(
    r"reasoning|effort|temperature|max_tokens|max_output_tokens|unexpected|"
    r"unknown|unsupported|invalid|not supported|extra|unrecognized",
    re.IGNORECASE,
)

_dotenv_loaded = False
_png_magic = b"\x89PNG\r\n\x1a\n"
_session_id: str | None = None


def _get_session_id() -> str:
    """Stable session id for the whole app run.

    OpenCode Go requires `x-opencode-session` on inference requests to route
    traffic and reuse prompt cache. One id per process = one conversation.
    """
    global _session_id
    if _session_id is None:
        configured = ""
        try:
            configured = str(_load_config().get("opencode_session_id") or "").strip()
        except Exception:
            configured = ""
        _session_id = configured or uuid.uuid4().hex
    return _session_id


def _debug_dir() -> Path:
    """Папка logs/ рядом с exe/скриптом (общая с остальными логами)."""
    try:
        from logging_setup import get_log_dir

        return get_log_dir()
    except Exception:
        return Path(__file__).resolve().parent


def _debug_log(event: str, payload) -> None:
    """Append a diagnostic line to api_debug.log. Never raises, never logs keys."""
    try:
        path = _debug_dir() / DEBUG_LOG_NAME
        if path.exists() and path.stat().st_size > DEBUG_LOG_MAX_BYTES:
            path.write_text("", encoding="utf-8")
        line = json.dumps(
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, "data": payload},
            ensure_ascii=False,
            default=str,
        )
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:
        logger.debug("could not write %s", DEBUG_LOG_NAME, exc_info=True)


def _test_image() -> bytes:
    """A small but real JPEG with text, so vision models have something to read."""
    try:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (320, 120), "white")
        draw = ImageDraw.Draw(img)
        draw.text((20, 45), "API TEST 42", fill="black")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()
    except Exception:
        logger.debug("PIL unavailable, falling back to a 1x1 test image")
        return base64.b64decode(TEST_IMAGE_B64)


@dataclass
class AnswerResult:
    text: str
    model: str
    elapsed_ms: int
    error: str | None = None


def get_answer(image_bytes: bytes, model: str | None = None,
               effort: str | None = None, provider: str | None = None) -> AnswerResult:
    """Send a screenshot to the selected model and return display-ready text."""
    started = time.perf_counter()
    config = _load_config()
    provider_name = str(provider or config.get("provider") or "opencode").strip().lower()

    image = _coerce_image(image_bytes)
    if not image:
        return _fail("unknown", model or _model_from_config(config), started)

    try:
        if provider_name == "gemini":
            return _answer_gemini(image, model, config, started)
        return _answer_opencode(image, model, effort, config, started)
    except Exception:
        logger.exception("unexpected failure while asking the model")
        return _fail("unknown", model or _model_from_config(config), started)


TEST_PROMPT = (
    "Connectivity test. The image contains a short text. Reply with exactly: OK"
)


def test_api(model: str | None = None) -> tuple[bool, str]:
    """Make a small real request (image + text) and report whether key/model work."""
    config = _load_config()
    provider_name = str(config.get("provider") or "opencode").strip().lower()
    if provider_name not in ("opencode", "gemini"):
        provider_name = "opencode"
    started = time.perf_counter()
    try:
        image = _test_image()
        if provider_name == "gemini":
            result = _answer_gemini(image, model, config, started)
        else:
            result = _answer_opencode(
                image, model, config.get("reasoning_effort"), config, started,
                prompt=TEST_PROMPT, max_tokens=1024,
            )
    except Exception as exc:
        logger.exception("test_api failed")
        return False, f"Ошибка: {exc}"

    if result.error:
        return False, (
            f"Ошибка: {result.error} — {result.text}\n"
            f"Подробности запроса/ответа: {DEBUG_LOG_NAME} рядом с config.json"
        )

    preview = " ".join(result.text.split())
    if len(preview) > 80:
        preview = preview[:77] + "..."
    return True, f"OK: {result.model} ответил за {result.elapsed_ms} мс — {preview}"


def get_current_model() -> str:
    """Model configured for normal hotkey use."""
    return _model_from_config(_load_config())


def _model_from_config(config: dict) -> str:
    return str(config.get("model") or DEFAULT_MODEL).strip()


def _coerce_image(image_bytes) -> bytes:
    if hasattr(image_bytes, "getvalue"):
        try:
            image_bytes = image_bytes.getvalue()
        except Exception:
            return b""
    if isinstance(image_bytes, (bytes, bytearray)):
        return bytes(image_bytes)
    return b""


def _answer_opencode(image: bytes, model: str | None, effort: str | None,
                     config: dict, started: float, prompt: str | None = None,
                     max_tokens: int | None = None) -> AnswerResult:
    model_id = str(model or _model_from_config(config)).strip()

    key = _api_key()
    if not key:
        return _fail("key", model_id, started)

    info = models.get_model(model_id)
    if info is not None:
        api = info.api
    else:
        api = _guess_api(model_id)
        logger.info("model %s missing from catalog, guessing api=%s", model_id, api)

    if prompt is None:
        prompt = PROMPT
    requested_effort = _resolve_effort(
        effort if effort is not None else config.get("reasoning_effort"), info
    )
    temperature = _resolve_temperature(config, info)
    token_limit = _resolve_max_tokens(config, max_tokens)

    budgets = [token_limit]
    retry_budget = min(token_limit * 2, TRUNCATION_CEILING)
    if retry_budget > token_limit:
        budgets.append(retry_budget)

    logger.debug(
        "request model=%s api=%s effort=%s temperature=%s bytes=%d budget=%s",
        model_id, api, requested_effort, temperature, len(image), budgets,
    )

    truncated = False
    for attempt, budget in enumerate(budgets, start=1):
        url, headers, payload = _build_request(
            api=api,
            model_id=model_id,
            prompt=prompt,
            image=image,
            effort=requested_effort,
            temperature=temperature,
            key=key,
            max_tokens=budget,
        )
        meta = {"model": model_id, "api": api, "effort": requested_effort,
                "temperature": temperature, "max_tokens": budget,
                "image_bytes": len(image), "attempt": attempt}

        data, error, detail = _post_json(url, headers, payload, meta)

        # Some gateways reject optional parameters with a 400. Retry once without them.
        if error in ("unknown", "model") and detail and _PARAM_HINTS.search(detail):
            stripped = {k: v for k, v in payload.items()
                        if k not in ("reasoning_effort", "reasoning", "temperature")}
            if stripped != payload:
                logger.info("retrying without optional params after 400: %s", detail[:200])
                _debug_log("param_retry", {"meta": meta, "body": detail[:1000]})
                data, error, detail = _post_json(url, headers, stripped, meta)

        if error:
            return _fail(error, model_id, started)

        text = _extract_answer_text(api, data).strip()
        if text:
            # Some models still wrap the answer in JSON — normalise it if possible.
            formatted = _format_structured(text)
            if formatted:
                text = formatted
            elapsed = _elapsed_ms(started)
            logger.info(
                "model=%s api=%s elapsed=%dms chars=%d attempt=%d",
                model_id, api, elapsed, len(text), attempt,
            )
            return AnswerResult(text=text, model=model_id, elapsed_ms=elapsed, error=None)

        finish = _finish_reason(api, data)
        truncated = finish in ("length", "max_tokens", "max_output_tokens")
        _debug_log("empty_answer", {"meta": meta, "finish_reason": finish, "response": data})
        spent_ms = _elapsed_ms(started)
        if truncated and attempt < len(budgets):
            # A retry doubles the wait. If the first attempt already took long,
            # fail fast with an actionable error instead of freezing the overlay.
            if spent_ms > TRUNCATION_RETRY_MAX_MS:
                logger.warning(
                    "answer truncated after %dms — not retrying (limit %dms)",
                    spent_ms, TRUNCATION_RETRY_MAX_MS,
                )
                break
            logger.warning(
                "answer truncated at %s tokens (finish=%s) in %dms; retrying with %s",
                budget, finish, spent_ms, budgets[attempt],
            )
            continue
        break

    return _fail("truncated" if truncated else "unknown", model_id, started)


def _answer_gemini(image: bytes, model: str | None, config: dict,
                   started: float) -> AnswerResult:
    model_id = str(model or config.get("gemini_model") or DEFAULT_GEMINI_MODEL).strip()
    key = _gemini_key(config)
    if not key:
        return _fail("key", model_id, started)

    url = GEMINI_URL.format(model=model_id)
    media_type = _media_type(image)
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": SYSTEM_PROMPT},
                    {"inline_data": {
                        "mime_type": media_type,
                        "data": base64.b64encode(image).decode("ascii"),
                    }},
                ],
            }
        ],
        "generationConfig": {"temperature": TEMPERATURE, "maxOutputTokens": MAX_TOKENS},
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-goog-api-key": key,
    }

    data, error, _detail = _post_json(url, headers, payload, {"model": model_id, "api": "gemini"})
    if error:
        return _fail(error, model_id, started)

    text = _parse_gemini(data).strip()
    if not text:
        _debug_log("empty_answer", {"meta": {"model": model_id, "api": "gemini"}, "response": data})
        return _fail("unknown", model_id, started)

    elapsed = _elapsed_ms(started)
    logger.info("model=%s provider=gemini elapsed=%dms chars=%d", model_id, elapsed, len(text))
    return AnswerResult(text=text, model=model_id, elapsed_ms=elapsed, error=None)


def _build_request(api: str, model_id: str, prompt: str, image: bytes,
                   effort: str | None, temperature: float | None,
                   key: str, max_tokens: int = MAX_TOKENS) -> tuple[str, dict, dict]:
    image_b64 = base64.b64encode(image).decode("ascii")
    media_type = _media_type(image)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "test-solver/2.0",
        "x-opencode-session": _get_session_id(),
    }

    if api == "messages":
        payload = {
            "model": model_id,
            "system": prompt,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Solve the multiple-choice questions on this screenshot."},
                        {"type": "image", "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": image_b64,
                        }},
                    ],
                }
            ],
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
        return MESSAGES_URL, headers, payload

    if api == "responses":
        payload = {
            "model": model_id,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {"type": "input_image", "image_url": f"data:{media_type};base64,{image_b64}"},
                    ],
                }
            ],
            "max_output_tokens": max_tokens,
        }
        if effort:
            payload["reasoning"] = {"effort": effort}
        if temperature is not None:
            payload["temperature"] = temperature
        headers["Authorization"] = f"Bearer {key}"
        return RESPONSES_URL, headers, payload

    payload = {
        "model": model_id,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{image_b64}"}},
                ],
            }
        ],
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if effort:
        payload["reasoning_effort"] = effort
    headers["Authorization"] = f"Bearer {key}"
    return CHAT_URL, headers, payload


def _post_json(url: str, headers: dict, payload: dict,
               meta: dict | None = None) -> tuple[dict | None, str | None, str]:
    """POST JSON with one retry on network/5xx errors. Returns (data, error, detail)."""
    body = json.dumps(payload).encode("utf-8")
    last_error = "unknown"

    for attempt in (0, 1):
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read()
            try:
                return json.loads(raw.decode("utf-8", "replace")), None, ""
            except (ValueError, UnicodeDecodeError):
                logger.warning("invalid JSON response from %s", url)
                _debug_log("bad_json", {"url": url, "meta": meta,
                                        "body": raw.decode("utf-8", "replace")[:2000]})
                return None, "unknown", "invalid JSON in response"
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            detail = _read_http_error(exc)
            logger.warning("HTTP %s from %s: %s", status, url, detail[:300])
            _debug_log("http_error", {"url": url, "status": status, "meta": meta,
                                      "body": detail[:4000]})
            if status >= 500 and attempt == 0:
                last_error = "net"
                continue
            return None, _map_http_error(status, detail), f"HTTP {status}: {detail[:500]}"
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            is_timeout = (
                isinstance(reason, TimeoutError)
                or isinstance(exc, TimeoutError)
                or "timed out" in str(reason).lower()
                or "timeout" in str(reason).lower()
            )
            logger.warning("request to %s failed: %s", url, reason)
            _debug_log("network_error", {"url": url, "meta": meta, "reason": str(reason)})
            last_error = "timeout" if is_timeout else "net"
            if attempt == 0:
                continue
            return None, last_error, str(reason)

    return None, last_error, ""


def _read_http_error(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read()
    except Exception:
        return ""
    if not raw:
        return ""
    try:
        return raw.decode("utf-8", "replace")
    except Exception:
        return ""


def _map_http_error(status: int, body: str) -> str:
    lowered = (body or "").lower()
    if "missingsessionid" in lowered or "x-opencode-session" in lowered:
        return "session"
    if status == 403 and ("entitlement" in lowered or "subscription" in lowered
                          or "region" in lowered or "privacy" in lowered):
        return "entitlement"
    if status in (401, 403):
        return "key"
    if status == 429:
        return "limit"
    if status in (400, 404, 422):
        if "does not support" in lowered or "not supported" in lowered:
            return "model"
        if "model" in lowered:
            return "model"
        return "unknown"
    if status >= 500:
        return "net"
    return "unknown"


def _extract_answer_text(api: str, data: dict | None) -> str:
    if not isinstance(data, dict):
        return ""
    if api == "chat":
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0] if isinstance(choices[0], dict) else {}
            message = first.get("message")
            if isinstance(message, dict):
                return _flatten(message.get("content"))
            return _flatten(first.get("text"))
        return ""
    if api == "messages":
        return _flatten(data.get("content"))
    if api == "responses":
        direct = data.get("output_text")
        if isinstance(direct, str) and direct.strip():
            return direct
        return _flatten(data.get("output"))
    return _flatten(data)


def _flatten(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        parts = (_flatten(item) for item in value)
        return "\n".join(part for part in parts if part)
    if isinstance(value, dict):
        for marker in ("text", "content", "output_text", "value"):
            if marker in value:
                inner = _flatten(value[marker])
                if inner:
                    return inner
        return ""
    return ""


def _parse_gemini(data: dict | None) -> str:
    if not isinstance(data, dict):
        return ""
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    first = candidates[0] if isinstance(candidates[0], dict) else {}
    content = first.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    chunks = []
    for part in parts or []:
        if not isinstance(part, dict) or part.get("thought"):
            continue
        text = _flatten(part.get("text"))
        if text:
            chunks.append(text)
    return "\n".join(chunks)


def _format_structured(text: str) -> str | None:
    """Turn {"answers": [...]} into "Q12: B | Q13: C"; None if unparseable."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(cleaned[start:end + 1])
    except (ValueError, TypeError):
        return None

    if isinstance(payload, dict):
        answers = payload.get("answers", payload.get("answer"))
    else:
        answers = payload
    if isinstance(answers, dict):
        answers = [{"q": key, "answer": value} for key, value in answers.items()]
    if not isinstance(answers, list) or not answers:
        return None

    parts = []
    for item in answers:
        if isinstance(item, dict):
            question = item.get("q", item.get("question"))
            answer = item.get("answer", item.get("a"))
            if answer is None:
                continue
            parts.append(f"Q{question}: {answer}" if question is not None else str(answer))
        elif isinstance(item, str) and item.strip():
            parts.append(item.strip())
    return " | ".join(parts) if parts else None


def _resolve_max_tokens(config: dict, explicit: int | None = None) -> int:
    """Reasoning models need headroom: thinking tokens count against the cap."""
    if explicit is not None:
        try:
            value = int(explicit)
        except (TypeError, ValueError):
            value = MAX_TOKENS
    else:
        try:
            value = int(config.get("max_tokens", MAX_TOKENS))
        except (TypeError, ValueError):
            value = MAX_TOKENS
    return max(256, min(TRUNCATION_CEILING, value))


def _finish_reason(api: str, data: dict | None) -> str:
    """Why the model stopped: 'length'/'max_tokens' means the answer was cut off."""
    if not isinstance(data, dict):
        return ""
    if api == "chat":
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            return str(choices[0].get("finish_reason") or "")
        return ""
    if api == "messages":
        return str(data.get("stop_reason") or "")
    if api == "responses":
        details = data.get("incomplete_details")
        if isinstance(details, dict):
            return str(details.get("reason") or "")
        return str(data.get("status") or "")
    return ""


def _resolve_effort(value, info: models.ModelInfo | None) -> str | None:
    if value is None or info is None:
        return None
    effort = str(value).strip().lower()
    if not effort or not info.supports_effort:
        return None
    if effort not in info.efforts:
        logger.debug("effort %s not supported by %s (%s)", effort, info.id, info.efforts)
        return None
    return effort


def _resolve_temperature(config: dict, info: models.ModelInfo | None) -> float | None:
    if info is None or not info.supports_temperature:
        return None
    try:
        value = float(config.get("temperature", TEMPERATURE))
    except (TypeError, ValueError):
        value = TEMPERATURE
    return max(0.0, min(2.0, value))


def _guess_api(model_id: str) -> str:
    name = model_id.lower()
    if name.startswith(("qwen", "claude", "minimax-m3")):
        return "messages"
    if name.startswith(("gpt", "grok", "muse", "o1", "o3", "o4")):
        return "responses"
    return "chat"


def _media_type(image: bytes) -> str:
    return "image/png" if image.startswith(_png_magic) else "image/jpeg"


def _api_key() -> str:
    key = str(_load_config().get("opencode_api_key") or "").strip()
    if key:
        return key
    key = os.environ.get("OPENCODE_API_KEY", "").strip()
    if key:
        return key
    _ensure_dotenv()
    return os.environ.get("OPENCODE_API_KEY", "").strip()


def _gemini_key(config: dict) -> str:
    key = str(config.get("gemini_api_key") or "").strip()
    if key:
        return key
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    _ensure_dotenv()
    return os.environ.get("GEMINI_API_KEY", "").strip()


def _ensure_dotenv() -> None:
    global _dotenv_loaded
    if _dotenv_loaded:
        return
    _dotenv_loaded = True
    try:
        from dotenv import load_dotenv
    except ImportError:
        logger.debug("python-dotenv is not installed")
        return
    try:
        load_dotenv()
    except Exception:
        logger.debug("dotenv load failed", exc_info=True)


def _load_config() -> dict:
    try:
        from config_manager import load_config

        config = load_config()
        return config if isinstance(config, dict) else {}
    except Exception:
        logger.debug("config unavailable", exc_info=True)
        return {}


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _friendly(error: str) -> str:
    return _ERROR_TEXT.get(error, f"Err: {error}")


def _fail(error: str, model_id: str, started: float) -> AnswerResult:
    return AnswerResult(
        text=_friendly(error),
        model=model_id,
        elapsed_ms=_elapsed_ms(started),
        error=error,
    )
