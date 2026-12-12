"""Захват экрана: первый монитор → JPEG-байты (quality=85)."""

from __future__ import annotations

import io
import logging

import mss
import mss.exception
from PIL import Image

from config_manager import load_config

logger = logging.getLogger(__name__)

JPEG_QUALITY = 85
DEFAULT_MAX_WIDTH = 1568


def _resolve_max_width(max_width: int | None) -> int:
    """Явный аргумент важнее конфига; мусор и неположительные значения → 1568."""
    if max_width is not None:
        try:
            value = int(max_width)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
        logger.warning(
            "max_width=%r некорректен — использую %s", max_width, DEFAULT_MAX_WIDTH
        )
        return DEFAULT_MAX_WIDTH

    try:
        value = int(load_config().get("max_image_width", DEFAULT_MAX_WIDTH))
    except (TypeError, ValueError, OSError):
        value = DEFAULT_MAX_WIDTH

    if value <= 0:
        logger.warning(
            "max_image_width=%r некорректен — использую %s", value, DEFAULT_MAX_WIDTH
        )
        return DEFAULT_MAX_WIDTH
    return value


def capture_screen(max_width: int | None = None) -> bytes:
    """Снимает первый монитор и возвращает JPEG-байты.

    Args:
        max_width: максимальная ширина результата в пикселях.
            По умолчанию берётся ``max_image_width`` из конфига (1568).

    Returns:
        bytes: содержимое JPEG-файла, готовое к base64/отправке в API.

    Raises:
        RuntimeError: нет доступа к экрану/монитору (права, Screen Recording,
            RDP-сессия без дисплея и т.п.).
    """
    width_limit = _resolve_max_width(max_width)

    try:
        with mss.mss() as sct:
            monitors = sct.monitors
            if len(monitors) < 2:
                raise RuntimeError(
                    "Не удалось захватить экран: не найден ни один монитор. "
                    "Проверьте подключение дисплея."
                )
            logger.debug("Захват монитора: %s", monitors[1])
            shot = sct.grab(monitors[1])
    except mss.exception.ScreenShotError as exc:
        logger.error("Захват экрана не удался: %s", exc)
        raise RuntimeError(
            "Не удалось захватить экран: нет прав на запись экрана или монитор "
            "недоступен. На Windows разрешите приложению доступ к экрану "
            "(параметры конфиденциальности) и проверьте, что дисплей подключён. "
            f"Детали: {exc}"
        ) from exc

    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    original_size = img.size

    if img.width > width_limit:
        new_height = max(1, int(img.height * (width_limit / img.width)))
        img = img.resize((width_limit, new_height), Image.Resampling.LANCZOS)
        logger.debug("Изображение уменьшено %s → %s", original_size, img.size)
    else:
        logger.debug("Размер изображения %s в пределах лимита.", original_size)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY)
    data = buf.getvalue()
    logger.debug(
        "Скриншот готов: %s, JPEG q%d, %d байт", img.size, JPEG_QUALITY, len(data)
    )
    return data
