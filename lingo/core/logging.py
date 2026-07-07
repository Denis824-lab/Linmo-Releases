"""
Централизованное логирование Lingo с ротацией файлов.

Логи хранятся в %LOCALAPPDATA%\\Lingo\\logs\\ и автоматически ротируются
при достижении максимального размера.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys

_LOG_DIR: str | None = None
_configured = False


def _get_log_dir() -> str:
    """Получить папку для логов."""
    global _LOG_DIR
    if _LOG_DIR is not None:
        return _LOG_DIR

    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    local_app_data = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    _LOG_DIR = os.path.join(local_app_data, "Lingo", "logs")
    try:
        os.makedirs(_LOG_DIR, exist_ok=True)
    except OSError:
        pass
    return _LOG_DIR


def setup_logging(
    level: int = logging.INFO,
    max_bytes: int = 5 * 1024 * 1024,  # 5 MB
    backup_count: int = 3,
) -> logging.Logger:
    """Настроить логирование для приложения Lingo.

    Создаёт rotating file handler в %LOCALAPPDATA%\\Lingo\\logs\\lingo.log
    и console handler для вывода в stdout (при запуске из IDE).

    Возвращает корневой логгер приложения.
    """
    global _configured
    if _configured:
        return logging.getLogger("lingo")

    _configured = True
    log_dir = _get_log_dir()
    log_file = os.path.join(log_dir, "lingo.log")

    root_logger = logging.getLogger("lingo")
    root_logger.setLevel(level)

    # File handler с ротацией
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler.setFormatter(file_formatter)
        root_logger.addHandler(file_handler)
    except OSError:
        # Some sandboxed environments cannot open a writable log file. Console logging still works.
        pass

    # Console handler (только при запуске из IDE / терминала)
    if sys.stdout is not None and not getattr(sys, "frozen", False):
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_formatter = logging.Formatter(
            "[%(levelname)s] %(name)s: %(message)s",
        )
        console_handler.setFormatter(console_formatter)
        root_logger.addHandler(console_handler)

    root_logger.info("Логирование инициализировано. Лог-файл: %s", log_file)
    return root_logger


def get_logger(name: str) -> logging.Logger:
    """Получить логгер для модуля."""
    if not _configured:
        setup_logging()
    return logging.getLogger(f"lingo.{name}")
