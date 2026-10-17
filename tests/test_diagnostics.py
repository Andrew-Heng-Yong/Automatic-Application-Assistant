import os
import subprocess
import sys
from pathlib import Path

from backend.diagnostics import RedactingFormatter


def run_diagnostic_script(tmp_path, script):
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "OPENAI_API_KEY": "fake-local-test-secret"}
    return subprocess.run(  # noqa: S603 - Only fixed test scripts and the current interpreter run.
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=12,
        check=False,
    )


def test_uncaught_exception_persists_redacted_traceback_after_process_exits(tmp_path):
    result = run_diagnostic_script(
        tmp_path,
        """
import sys
from pathlib import Path
from backend.diagnostics import Diagnostics
diagnostics = Diagnostics(Path(sys.argv[1]))
raise RuntimeError('Failure using fake-local-test-secret and sk-other-fake-key-12345678')
""",
    )
    assert result.returncode != 0
    log = next(tmp_path.glob("application-*.log")).read_text(encoding="utf-8")
    assert "Application started" in log
    assert "Unhandled exception" in log
    assert "Traceback (most recent call last)" in log
    assert "RuntimeError: Failure using [REDACTED] and [REDACTED]" in log
    assert "fake-local-test-secret" not in log
    assert "sk-other" not in log


def test_background_activity_and_errors_are_saved_without_gui_dispatch(tmp_path):
    result = run_diagnostic_script(
        tmp_path,
        """
import logging
import sys
import threading
from pathlib import Path
from backend.diagnostics import Diagnostics
from backend.agents.control import AgentControl
from main_window import TaskWorker
diagnostics = Diagnostics(Path(sys.argv[1]))
control = AgentControl()
control.activity('MODEL', 'Request started; fake-local-test-secret')
def fail():
    raise RuntimeError('Worker error with fake-local-test-secret')
worker = TaskWorker(fail, 'synthetic-job')
worker.run()
thread = threading.Thread(target=fail, name='test-background-thread')
thread.start()
thread.join()
logging.getLogger('synthetic-library').warning('Library warning fake-local-test-secret')
diagnostics.close()
""",
    )
    assert result.returncode == 0, result.stderr
    log = next(tmp_path.glob("application-*.log")).read_text(encoding="utf-8")
    assert "[MODEL] Request started; [REDACTED]" in log
    assert "Worker failed; job=synthetic-job" in log
    assert "Unhandled exception in thread test-background-thread" in log
    assert "RuntimeError: Worker error with [REDACTED]" in log
    assert "Library warning [REDACTED]" in log
    assert "fake-local-test-secret" not in log


def test_ui_watchdog_captures_a_blocked_event_loop_and_recovers(tmp_path):
    result = run_diagnostic_script(
        tmp_path,
        """
import sys
import time
from pathlib import Path
from backend.diagnostics import Diagnostics
from PySide6.QtCore import QCoreApplication, QTimer, qWarning
diagnostics = Diagnostics(Path(sys.argv[1]))
diagnostics.install_qt_logging()
app = QCoreApplication([])
diagnostics.start_watchdog(app, timeout_seconds=0.15, heartbeat_ms=20)
def block_event_loop():
    time.sleep(0.4)
QTimer.singleShot(50, block_event_loop)
QTimer.singleShot(700, app.quit)
qWarning('Synthetic Qt warning')
app.exec()
diagnostics.close()
""",
    )
    assert result.returncode == 0, result.stderr
    crash = next(tmp_path.glob("crash-*.log")).read_text(encoding="utf-8")
    log = next(tmp_path.glob("application-*.log")).read_text(encoding="utf-8")
    assert "Timeout" in crash
    assert "block_event_loop" in crash
    assert "UI recovered after" in log
    assert "Qt: Synthetic Qt warning" in log
    assert "Application started" in log


def test_rotated_logs_continue_redacting_library_messages(tmp_path):
    result = run_diagnostic_script(
        tmp_path,
        """
import logging
import sys
from pathlib import Path
from backend.diagnostics import Diagnostics
diagnostics = Diagnostics(Path(sys.argv[1]))
diagnostics.handler.maxBytes = 300
for index in range(12):
    diagnostics.logger.info('Application message %s fake-local-test-secret', index)
    logging.getLogger('synthetic-library').warning('Library message %s fake-local-test-secret', index)
diagnostics.close()
""",
    )
    assert result.returncode == 0, result.stderr
    logs = list(tmp_path.glob("application-*.log*"))
    assert len(logs) == 4
    content = "\n".join(path.read_text(encoding="utf-8") for path in logs)
    assert "Library message 11 [REDACTED]" in content
    assert "fake-local-test-secret" not in content


def test_formatter_redacts_exception_messages(monkeypatch):
    import logging

    monkeypatch.setenv("OPENAI_API_KEY", "test-credential-without-sk-prefix")
    try:
        raise ValueError("test-credential-without-sk-prefix")
    except ValueError:
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "Failed", (), sys.exc_info())
    formatted = RedactingFormatter("%(message)s").format(record)
    assert "ValueError: [REDACTED]" in formatted
    assert "test-credential" not in formatted
