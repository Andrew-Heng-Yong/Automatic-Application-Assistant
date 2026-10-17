"""Local diagnostics for GUI failures, worker errors, and unresponsive event loops."""

from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "application_assistant"


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log_directory() -> Path:
    base = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent.parent
    )
    return base / "data" / "logs"


def redact_secrets(text: str, *extra_secrets: str) -> str:
    for secret in (os.environ.get("OPENAI_API_KEY", ""), *extra_secrets):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", text)


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Format first so exception messages are redacted as well as ordinary log entries.
        return redact_secrets(super().format(record))


class Diagnostics:
    def __init__(self, directory: Path | None = None):
        self.directory = directory or log_directory()
        self.directory.mkdir(parents=True, exist_ok=True)
        run_id = f"{datetime.now().astimezone():%Y%m%d-%H%M%S-%f}-{os.getpid()}"
        # Separate files prevent multiple app instances from contending during rotation.
        self.activity_path = self.directory / f"application-{run_id}.log"
        self.crash_path = self.directory / f"crash-{run_id}.log"
        self.handler = RotatingFileHandler(
            self.activity_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        self.handler.setFormatter(
            RedactingFormatter("%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s")
        )
        self.logger = get_logger()
        self._previous_level = self.logger.level
        self._previous_propagate = self.logger.propagate
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        self.logger.addHandler(self.handler)
        # Retain library warnings/errors without enabling verbose request/payload logging.
        # Forward to the rotating handler so the stream cannot become stale after rollover.
        self.library_handler = _LibraryHandler(self.handler)
        logging.getLogger().addHandler(self.library_handler)
        self.crash_file = self.crash_path.open("a", encoding="utf-8", buffering=1)
        self.crash_file.write(
            f"Diagnostics started {datetime.now().astimezone().isoformat()} pid={os.getpid()}\n"
            "Fatal errors and event-loop stalls are captured below; stack traces omit local values.\n"
        )
        fault_options = {"c_stack": False} if sys.version_info >= (3, 14) else {}
        faulthandler.enable(file=self.crash_file, all_threads=True, **fault_options)
        self._previous_excepthook = sys.excepthook
        self._previous_thread_hook = threading.excepthook
        sys.excepthook = self._uncaught_exception
        threading.excepthook = self._thread_exception
        self._timer = None
        self._qt_handler_installed = False
        self._closed = False
        atexit.register(self.close)
        self.logger.info(
            "Application started pid=%s python=%s frozen=%s",
            os.getpid(),
            sys.version.split()[0],
            bool(getattr(sys, "frozen", False)),
        )

    def _uncaught_exception(self, exc_type, exc_value, exc_traceback) -> None:
        self.logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_traceback))
        if sys.stderr is not None:
            self._previous_excepthook(exc_type, exc_value, exc_traceback)

    def _thread_exception(self, args) -> None:
        self.logger.critical(
            "Unhandled exception in thread %s",
            args.thread.name if args.thread else "unknown",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    def install_qt_logging(self) -> None:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        levels = {
            QtMsgType.QtDebugMsg: logging.DEBUG,
            QtMsgType.QtInfoMsg: logging.INFO,
            QtMsgType.QtWarningMsg: logging.WARNING,
            QtMsgType.QtCriticalMsg: logging.ERROR,
            QtMsgType.QtFatalMsg: logging.CRITICAL,
        }

        def qt_message(kind, context, message):
            self.logger.log(levels.get(kind, logging.WARNING), "Qt: %s", message)

        self._qt_message = qt_message
        self._previous_qt_handler = qInstallMessageHandler(qt_message)
        self._qt_handler_installed = True

    def start_watchdog(self, app, *, timeout_seconds: float = 30, heartbeat_ms: int = 5000) -> None:
        from PySide6.QtCore import QTimer

        self._timeout_seconds = timeout_seconds
        self._last_heartbeat = time.monotonic()
        self._timer = QTimer(app)
        self._timer.setInterval(heartbeat_ms)
        self._timer.timeout.connect(self._heartbeat)
        app.aboutToQuit.connect(self.stop_watchdog)
        self._heartbeat()
        self._timer.start()
        self.logger.info(
            "UI watchdog started; thread stacks captured after %ss without a heartbeat",
            timeout_seconds,
        )

    def _heartbeat(self) -> None:
        elapsed = time.monotonic() - self._last_heartbeat
        self._last_heartbeat = time.monotonic()
        if elapsed >= self._timeout_seconds:
            self.logger.warning(
                "UI recovered after %.1fs without a heartbeat; see crash log", elapsed
            )
        # faulthandler uses a native watchdog, so it also works when another thread holds the GIL.
        faulthandler.dump_traceback_later(self._timeout_seconds, file=self.crash_file)

    def stop_watchdog(self) -> None:
        faulthandler.cancel_dump_traceback_later()
        if self._timer is not None:
            try:
                self._timer.stop()
            except RuntimeError:
                pass  # QApplication may already have destroyed its timer during shutdown.
            self._timer = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop_watchdog()
        if self._qt_handler_installed:
            from PySide6.QtCore import qInstallMessageHandler

            qInstallMessageHandler(self._previous_qt_handler)
        sys.excepthook = self._previous_excepthook
        threading.excepthook = self._previous_thread_hook
        self.logger.info("Diagnostics closed")
        faulthandler.disable()
        self.crash_file.close()
        logging.getLogger().removeHandler(self.library_handler)
        self.logger.removeHandler(self.handler)
        self.handler.close()
        self.logger.setLevel(self._previous_level)
        self.logger.propagate = self._previous_propagate
        atexit.unregister(self.close)


class _LibraryHandler(logging.Handler):
    def __init__(self, target: logging.Handler):
        super().__init__(logging.WARNING)
        self.target = target

    def emit(self, record: logging.LogRecord) -> None:
        self.target.handle(record)
