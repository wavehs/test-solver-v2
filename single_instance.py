"""Защита от двойного запуска и мини-IPC между копиями приложения.

Идея: экземпляр занимает локальный TCP-порт на 127.0.0.1. Второй запуск
не сможет забиндиться на тот же порт — и вместо своей копии отправит первому
команду (например, «покажи лаунчер»). Порт освобождается сам при выходе
процесса, «зависших» lock-файлов не остаётся.

Работает одинаково на Windows и Unix, только stdlib.
"""

from __future__ import annotations

import logging
import socket
import struct
import threading
import time

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
# Порты выбраны в свободном диапазоне и не пересекаются.
WORKER_PORT = 47821
LAUNCHER_PORT = 47822
MAX_MESSAGE_BYTES = 256
BIND_ATTEMPTS = 3
BIND_RETRY_DELAY = 0.15


def _abortive_close(conn: socket.socket) -> None:
    """Закрыть соединение через RST, не оставляя порт в TIME_WAIT.

    Иначе после выхода приложения порт «висит» минуту, и следующий запуск
    решил бы, что программа уже работает.
    """
    try:
        conn.setsockopt(
            socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
        )
    except OSError:
        pass
    try:
        conn.close()
    except OSError:
        pass


class InstanceGuard:
    """Эксклюзивный «замок» процесса + приём коротких сообщений от других копий."""

    def __init__(self, port: int, name: str = "app"):
        self.port = int(port)
        self.name = name
        self._socket: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._handler = None
        self._closed = False

    # ------------------------------------------------------------------ #
    # Захват / освобождение
    # ------------------------------------------------------------------ #
    def acquire(self, handler=None) -> bool:
        """True — мы единственный экземпляр. False — уже работает другой.

        ``handler(message: str)`` вызывается в фоновом потоке для каждой
        входящей команды; обновлять UI из него нельзя — только передавать
        работу в главный поток.
        """
        if self._socket is not None:
            return True

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        bound = False
        for attempt in range(BIND_ATTEMPTS):
            try:
                # SO_REUSEADDR намеренно не ставим: на Windows он разрешает
                # повторный bind и сломал бы проверку уникальности.
                sock.bind((HOST, self.port))
                bound = True
                break
            except OSError as exc:
                last_error = exc
                if attempt < BIND_ATTEMPTS - 1:
                    time.sleep(BIND_RETRY_DELAY)
        if not bound:
            sock.close()
            logger.info("%s: порт %s занят (%s)", self.name, self.port, last_error)
            return False

        try:
            sock.listen(5)
        except OSError as exc:
            sock.close()
            logger.info("%s: listen на порту %s не удался (%s)", self.name, self.port, exc)
            return False

        self._socket = sock
        self._handler = handler
        self._closed = False
        if handler is not None:
            self._thread = threading.Thread(
                target=self._serve, name=f"{self.name}-ipc", daemon=True
            )
            self._thread.start()
        logger.info("%s: экземпляр захватил порт %s", self.name, self.port)
        return True

    def set_handler(self, handler) -> None:
        """Позволяет задать обработчик после создания окна."""
        self._handler = handler

    def release(self) -> None:
        self._closed = True
        sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    # ------------------------------------------------------------------ #
    # Уведомление уже запущенного экземпляра
    # ------------------------------------------------------------------ #
    def notify(self, message: str, timeout: float = 1.5) -> bool:
        """Отправить команду первому экземпляру. True — сообщение доставлено."""
        try:
            conn = socket.create_connection((HOST, self.port), timeout=timeout)
        except OSError as exc:
            logger.warning("%s: не удалось связаться с первым экземпляром: %s", self.name, exc)
            return False
        try:
            conn.sendall((message.strip() + "\n").encode("utf-8"))
            logger.info("%s: отправлена команда %r", self.name, message)
            return True
        except OSError as exc:
            logger.warning("%s: команда не отправлена: %s", self.name, exc)
            return False
        finally:
            _abortive_close(conn)

    # ------------------------------------------------------------------ #
    # Внутреннее
    # ------------------------------------------------------------------ #
    def _serve(self) -> None:
        while not self._closed:
            sock = self._socket
            if sock is None:
                return
            try:
                conn, _addr = sock.accept()
            except OSError:
                return
            message = ""
            try:
                conn.settimeout(2.0)
                raw = conn.recv(MAX_MESSAGE_BYTES)
                message = raw.decode("utf-8", "replace").strip()
            except OSError:
                pass
            finally:
                _abortive_close(conn)
            if not message:
                continue
            handler = self._handler
            if handler is None:
                continue
            try:
                handler(message)
            except Exception:
                logger.exception("%s: обработчик команды упал", self.name)


def notify_existing(port: int, message: str) -> bool:
    """Помощник для второй копии: достучаться до первого экземпляра."""
    return InstanceGuard(port, "probe").notify(message)
